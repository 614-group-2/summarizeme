from flask import Flask, render_template, request, redirect, flash, jsonify, make_response
import boto3
import urllib.parse
import uuid
import os
import requests as http_requests
from datetime import datetime
from boto3.dynamodb.conditions import Key
import json
import cognito_utils

app = Flask(__name__)
app.secret_key = "summarizeme-dev-key"
app.config['MAX_CONTENT_LENGTH'] = 700 * 1024 * 1024  # 700 MB limit

API_URL = os.environ.get("API_URL", "http://localhost").rstrip("/")
# TODO(Cognito): Replace static env token with per-session ID tokens or access tokens from Cognito after login (Hosted UI or custom auth).
# Optional Bearer token for API Gateway when COGNITO_USER_POOLS authorizer is enabled (set on EC2 when Cognito is wired).
API_GATEWAY_AUTHORIZATION_TOKEN = os.environ.get("API_GATEWAY_AUTHORIZATION_TOKEN", "").strip()

# AWS clients
s3 = boto3.client("s3", region_name="us-east-1")
dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

# These will need to be set via environment variables on EC2
BUCKET_NAME = os.environ.get("BUCKET_NAME", "")
TABLE_NAME = os.environ.get("TABLE_NAME", "SummarizeMe-Lectures")
table = dynamodb.Table(TABLE_NAME)

@app.route("/")
def home():
    # TODO: figure out how to check this
    if not logged_in:
        return redirect("/login")
    else:
        return redirect("/dashboard")

@app.route("/login")
def login():
    params = {
        "client_id": cognito_utils.CLIENT_ID,
        "response_type": "code",
        "scope": "openid email profile",
        "redirect_uri": cognito_utils.REDIRECT_URI,
    }

    login_url = f"{cognito_utils.COGNITO_DOMAIN}/login?{urllib.parse.urlencode(params)}"
    return redirect(login_url)

@app.route("/callback")
def callback():
    TOKEN_URL = f"{COGNITO_DOMAIN}/oauth2/token"
    
    code = request.args.get("code")

    data = {
        "grant_type": "authorization_code",
        "client_id": CLIENT_ID,
        "code": code,
        "redirect_uri": REDIRECT_URI,
    }

    headers = {
        "Content-Type": "application/x-www-form-urlencoded"
    }

    response = http_requests.post(TOKEN_URL, data=data, headers=headers)
    tokens = response.json()

    response = make_response(redirect("/dashboard"))

    # set the cookie so we can get our token later, then redirect to dashboard
    response.set_cookie( "id_token", tokens["id_token"], httponly=True, secure=True, samesite="Lax")
    
    return response


@app.route("/upload", methods=["GET", "POST"])
def upload():
    return render_template("upload.html")

@app.route("/presign", methods=["POST"])
def presign():
    data = request.get_json()
    title = data.get("title", "Untitled Lecture")
    filename = data.get("filename", "recording.mp3")
    
    # TODO(Cognito): Use the authenticated user's sub (or custom claim) as UserID instead of a demo constant.
    user_id = "demo-user-123"
    job_id = str(uuid.uuid4())
    s3_key = f"uploads/{job_id}/{filename}"
    
    presigned_url = s3.generate_presigned_url(
        "put_object",
        Params={
            "Bucket": BUCKET_NAME,
            "Key": s3_key,
            "ContentType": "application/octet-stream"
        },
        ExpiresIn=600
    )
    
    table.put_item(Item={
        "UserID": user_id,
        "JobID": job_id,
        "Status": "UPLOADING",
        "title": title,
        "filename": filename,
        "createdAt": datetime.now().isoformat(),
        "sourceS3Key": s3_key
    })
    
    return jsonify({
        "presignedUrl": presigned_url,
        "jobId": job_id,
        "s3Key": s3_key,
        "userId": user_id
    })

def _api_gateway_headers():
    # TODO(Cognito): Use the logged-in user's JWT (refresh before call if expired) instead of a single global token.
    headers = {"Content-Type": "application/json"}
    if API_GATEWAY_AUTHORIZATION_TOKEN:
        headers["Authorization"] = f"Bearer {API_GATEWAY_AUTHORIZATION_TOKEN}"
    return headers


@app.route("/start-processing", methods=["POST"])
def start_processing():
    data = request.get_json()

    table.update_item(
        Key={"UserID": data["userId"], "JobID": data["jobId"]},
        UpdateExpression="SET #s = :val",
        ExpressionAttributeNames={"#s": "Status"},
        ExpressionAttributeValues={":val": "UPLOADED"},
    )

    process_url = f"{API_URL}/process"
    payload = {
        "userId": data["userId"],
        "jobId": data["jobId"],
        "s3Key": data["s3Key"],
    }

    print(f"Calling API Gateway: {process_url}")
    print(f"Payload: {payload}")

    try:
        resp = http_requests.post(
            process_url,
            json=payload,
            headers=_api_gateway_headers(),
            timeout=60,
        )
        resp.raise_for_status()
    except http_requests.HTTPError as e:
        body = e.response.text if e.response is not None else ""
        print(f"HTTP error calling /process: {e} body={body}")
        return jsonify({"status": "error", "message": "Failed to start processing pipeline"}), 502
    except Exception as e:
        print(f"Error calling /process: {e}")
        return jsonify({"status": "error", "message": str(e)}), 502

    return jsonify({"status": "ok"})


@app.route("/api/jobs/<user_id>/<job_id>", methods=["GET"])
def api_job_proxy(user_id, job_id):
    """Server-side proxy to API Gateway GET /jobs/{userId}/{jobId} (optional; same auth as start-processing)."""
    # TODO(Cognito): Enforce that user_id matches the authenticated session (authorization) before proxying.
    url = f"{API_URL}/jobs/{user_id}/{job_id}"
    try:
        resp = http_requests.get(url, headers=_api_gateway_headers(), timeout=30)
        try:
            data = resp.json()
        except ValueError:
            return jsonify({"message": "Invalid upstream response"}), 502
        return jsonify(data), resp.status_code
    except http_requests.RequestException as e:
        return jsonify({"message": str(e)}), 502

@app.route("/dashboard")
def dashboard():
    # TODO(Cognito): Replace with Cognito user id (session) and align with presign / DynamoDB UserID.
    user_id = "demo-user-123"
    
    response = table.query(
        KeyConditionExpression=boto3.dynamodb.conditions.Key("UserID").eq(user_id)
    )
    lectures = response.get("Items", [])
    
    return render_template("dashboard.html", lectures=lectures)

@app.route("/results/<job_id>")
def results(job_id):
    user_id = "demo-user-123"
    
    # Use Leon's API Gateway to get job data
    try:
        resp = http_requests.get(
            f"{API_URL}/jobs/{user_id}/{job_id}",
            headers=_api_gateway_headers(),
            timeout=30
        )
        result = resp.json()
    except Exception as e:
        print(f"Error fetching job: {e}")
        result = {}
    
    # Read transcript from S3
    transcript = ""
    transcript_key = result.get("transcriptS3Key", "")
    if transcript_key:
        try:
            obj = s3.get_object(Bucket=BUCKET_NAME, Key=transcript_key)
            transcript_data = json.loads(obj["Body"].read().decode("utf-8"))
            transcript = transcript_data.get("results", {}).get("transcripts", [{}])[0].get("transcript", "")
        except Exception as e:
            print(f"Error reading transcript: {e}")
    
    # Generate a temporary URL for the Polly MP3 if it exists
    polly_audio_url = ""
    polly_audio_key = result.get("pollyAudioKey")
    if polly_audio_key:
        try:
            polly_audio_url = s3.generate_presigned_url(
                "get_object",
                Params={"Bucket": BUCKET_NAME, "Key": polly_audio_key},
                ExpiresIn=3600
            )
        except Exception as e:
            print(f"Failed to generate presigned URL: {e}")

    return render_template("result.html", result=result, transcript=transcript, polly_audio_url=polly_audio_url)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=80, debug=True)

