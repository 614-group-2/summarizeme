import json
import logging
import os
from datetime import datetime, timezone

import boto3

# Set up logging — this automatically goes to CloudWatch
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# AWS resources
dynamodb = boto3.resource("dynamodb")

# Environment variables
TABLE_NAME = os.environ["LECTURES_TABLE"]
TRANSCRIPT_BUCKET = os.environ["TRANSCRIPT_OUTPUT_BUCKET"]
TRANSCRIPT_PREFIX = os.environ.get("TRANSCRIPT_OUTPUT_PREFIX", "transcripts/")

table = dynamodb.Table(TABLE_NAME)


def handler(event, context):
    """
    SummarizeMe - Transcribe Completion Handler
    
    This Lambda is triggered when AWS Transcribe emits a job state
    change event through EventBridge.
    
    Responsibilities:
    1. Read the completed/failed transcription event
    2. Parse the TranscriptionJobName back into userId/jobId
    3. Update DynamoDB with final status
    4. Store transcript location if transcription succeeded
    
    Future downstream processing may continue from here:
    - Comprehend
    - Bedrock
    - Polly
    """
    
    logger.info(f"Received EventBridge event: {json.dumps(event)}")

    detail = event.get("detail", {})
    transcription_job_name = detail.get("TranscriptionJobName")
    transcription_job_status = detail.get("TranscriptionJobStatus")
    failure_reason = detail.get("FailureReason", "")

    if not transcription_job_name or "__" not in transcription_job_name:
        logger.error(f"Invalid transcription job name: {transcription_job_name}")
        return {
            "statusCode": 400,
            "body": "Invalid TranscriptionJobName"
        }

    user_id, job_id = transcription_job_name.split("__", 1)
    transcript_s3_key = f"{TRANSCRIPT_PREFIX}{transcription_job_name}.json"

    if transcription_job_status == "COMPLETED":
        table.update_item(
            Key={
                "UserID": user_id,
                "JobID": job_id
            },
            UpdateExpression="""
                SET #status = :status,
                    transcriptS3Bucket = :bucket,
                    transcriptS3Key = :key,
                    updatedAt = :updated_at
            """,
            ExpressionAttributeNames={
                "#status": "Status"
            },
            ExpressionAttributeValues={
                ":status": "TRANSCRIBED",
                ":bucket": TRANSCRIPT_BUCKET,
                ":key": transcript_s3_key,
                ":updated_at": datetime.now(timezone.utc).isoformat()
            }
        )

        logger.info(f"Marked job {transcription_job_name} as TRANSCRIBED")

    elif transcription_job_status == "FAILED":
        table.update_item(
            Key={
                "UserID": user_id,
                "JobID": job_id
            },
            UpdateExpression="""
                SET #status = :status,
                    errorMessage = :error_message,
                    updatedAt = :updated_at
            """,
            ExpressionAttributeNames={
                "#status": "Status"
            },
            ExpressionAttributeValues={
                ":status": "FAILED",
                ":error_message": failure_reason,
                ":updated_at": datetime.now(timezone.utc).isoformat()
            }
        )

        logger.info(f"Marked job {transcription_job_name} as FAILED")

    else:
        logger.info(f"Ignoring unsupported status: {transcription_job_status}")

    return {
        "statusCode": 200,
        "body": json.dumps({
            "message": "Transcribe completion processed",
            "transcriptionJobName": transcription_job_name,
            "status": transcription_job_status
        })
    }