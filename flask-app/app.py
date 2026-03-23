from flask import Flask, render_template, request, redirect, flash
import boto3
import uuid
import os
import requests as http_requests
from datetime import datetime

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
    if request.method == "POST":
        file = request.files.get("lecture_file")
        title = request.form.get("title", "Untitled Lecture")
        
        if file:
            user_id = "demo-user-123"  # TODO: replace with Cognito user
            job_id = str(uuid.uuid4())
            s3_key = f"uploads/{job_id}/{file.filename}"
            
            # 1. Upload file to S3
            s3.upload_fileobj(file, BUCKET_NAME, s3_key)
            
            # 2. Create DynamoDB record
            table.put_item(Item={
                "UserID": user_id,
                "JobID": job_id,
                "Status": "UPLOADED",
                "title": title,
                "filename": file.filename,
                "createdAt": datetime.now().isoformat(),
                "sourceS3Key": s3_key
            })
            
            # 3. Call API Gateway to start processing
            http_requests.post(f"{API_URL}/process", json={
                "userId": user_id,
                "jobId": job_id,
                "s3Key": s3_key
            })
            
            flash(f"'{title}' uploaded! Processing will begin shortly.", "success")
            return redirect("/dashboard")
        else:
            flash("Please select a file.", "error")
    
    return render_template("upload.html")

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

