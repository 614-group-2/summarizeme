from flask import Flask, render_template, request, redirect, flash, jsonify
import boto3
import uuid
import os
import requests as http_requests
from datetime import datetime
from boto3.dynamodb.conditions import Key

app = Flask(__name__)
app.secret_key = "summarizeme-dev-key"
app.config['MAX_CONTENT_LENGTH'] = 700 * 1024 * 1024  # 700 MB limit

API_URL = os.environ.get("API_URL", "http://localhost")

# AWS clients
s3 = boto3.client("s3", region_name="us-east-1")
dynamodb = boto3.resource("dynamodb", region_name="us-east-1")

# These will need to be set via environment variables on EC2
BUCKET_NAME = os.environ.get("BUCKET_NAME", "")
TABLE_NAME = os.environ.get("TABLE_NAME", "SummarizeMe-Lectures")
table = dynamodb.Table(TABLE_NAME)

@app.route("/")
def home():
    return redirect("/dashboard")

@app.route("/upload", methods=["GET", "POST"])
def upload():
    return render_template("upload.html")

@app.route("/presign", methods=["POST"])
def presign():
    data = request.get_json()
    title = data.get("title", "Untitled Lecture")
    filename = data.get("filename", "recording.mp3")
    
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

@app.route("/start-processing", methods=["POST"])
def start_processing():
    data = request.get_json()
    
    table.update_item(
        Key={"UserID": data["userId"], "JobID": data["jobId"]},
        UpdateExpression="SET #s = :val",
        ExpressionAttributeNames={"#s": "Status"},
        ExpressionAttributeValues={":val": "UPLOADED"}
    )
    
    api_url = f"{API_URL}/process"
    payload = {
        "userId": data["userId"],
        "jobId": data["jobId"],
        "s3Key": data["s3Key"]
    }
    
    print(f"Calling API Gateway: {api_url}")
    print(f"Payload: {payload}")
    
    try:
        http_requests.post(f"{API_URL}/process", json={
            "userId": data["userId"],
            "jobId": data["jobId"],
            "s3Key": data["s3Key"]
        })
    except Exception as e:
        print(f"Error calling /process: {e}")
    
    return jsonify({"status": "ok"})

@app.route("/dashboard")
def dashboard():
    user_id = "demo-user-123"  # TODO: replace with Cognito user
    
    response = table.query(
        KeyConditionExpression=boto3.dynamodb.conditions.Key("UserID").eq(user_id)
    )
    lectures = response.get("Items", [])
    
    return render_template("dashboard.html", lectures=lectures)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=80, debug=True)

