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

# AWS clients
s3 = boto3.client("s3", region_name="us-east-1")
dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
cognito = boto3.client("cognito-idp", region_name="us-east-1")

# These will need to be set via environment variables on EC2
BUCKET_NAME = os.environ.get("BUCKET_NAME", "")
TABLE_NAME = os.environ.get("TABLE_NAME", "SummarizeMe-Lectures")
table = dynamodb.Table(TABLE_NAME)

@app.route("/")
def home():
    return redirect("/dashboard" if cognito_utils.is_logged_in() else "/login")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html")

    username = request.form.get("email")
    password = request.form.get("password")

    try:
        response = cognito.initiate_auth(
            ClientId=cognito_utils.CLIENT_ID,
            AuthFlow="USER_PASSWORD_AUTH",
            AuthParameters={
                "USERNAME": username,
                "PASSWORD": password
            }
        )

        auth_result = response["AuthenticationResult"]

        id_token = auth_result["IdToken"]
        access_token = auth_result["AccessToken"]

        # Create response and set cookies
        resp = make_response(redirect("/dashboard"))

        resp.set_cookie(
            "id_token",
            id_token,
            httponly=True,
            secure=False,
            samesite="Lax"
        )

        resp.set_cookie(
            "access_token",
            access_token,
            httponly=True,
            secure=False,
            samesite="Lax"
        )

        return resp

    except cognito.exceptions.NotAuthorizedException:
        return render_template("login.html", error="Invalid email or password")

    except cognito.exceptions.UserNotFoundException:
        return render_template("login.html", error="No account found with that email")

    except Exception as e:
        print("Login error:", e)
        return render_template("login.html", error="Login failed, please try again")

@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "GET":
        return render_template("signup.html")

    email = request.form.get("email")
    password = request.form.get("password")
    confirm  = request.form.get("confirm_password")

    if password != confirm:
        return render_template("signup.html", error="Passwords do not match")

    try:
        # Create user
        response = cognito.sign_up(
            ClientId=cognito_utils.CLIENT_ID,
            Username=email,
            Password=password,
            UserAttributes=[
                {
                    "Name": "email",
                    "Value": email
                }
            ]
        )

        # auto confirm user to skip needing email verification for now
        cognito.admin_confirm_sign_up(
            UserPoolId=cognito_utils.USER_POOL_ID,
            Username=email
        )

        return redirect("/login")

    except cognito.exceptions.UsernameExistsException:
        return render_template("signup.html", error="An account with this email already exists")

    except Exception as e:
        print("Signup error:", e)
        return render_template("signup.html", error="Signup failed, please try again")


@app.route("/upload", methods=["GET", "POST"])
def upload():
    return render_template("upload.html")

@app.route("/presign", methods=["POST"])
def presign():
    data = request.get_json()
    title = data.get("title", "Untitled Lecture")
    filename = data.get("filename", "recording.mp3")
 
    try:
        token = request.cookies.get("id_token")
        if not token:
            raise Exception()
        decoded = cognito_utils.verify_token(token)
    except:
        return jsonify({"error": "Unauthorized"}), 401

    user_id = decoded["sub"]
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
    headers = {"Content-Type": "application/json"}
    if cognito_utils.is_logged_in():
        token = request.cookies.get("access_token")
        headers["Authorization"] = f"Bearer {token}"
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
    token = request.cookies.get("id_token")
    try:
        decoded = cognito_utils.verify_token(token)
        if decoded["sub"] != user_id:
            raise Exception()
    except:
        return jsonify({"message": "Unauthorized"}), 401 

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
    token = request.cookies.get("id_token")
    try:
        decoded = cognito_utils.verify_token(token)
    except:
        return redirect("/login")

    user_id = decoded["sub"]
    
    response = table.query(
        KeyConditionExpression=boto3.dynamodb.conditions.Key("UserID").eq(user_id)
    )
    lectures = response.get("Items", [])
    
    return render_template("dashboard.html", lectures=lectures)

@app.route("/results/<job_id>")
def results(job_id):
    token = request.cookies.get("id_token")
    try:
        decoded = cognito_utils.verify_token(token)
    except:
        return redirect("/login")

    user_id = decoded["sub"]
    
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

