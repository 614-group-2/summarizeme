import json
import logging
import os
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

# Set up logging — this automatically goes to CloudWatch
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# AWS clients/resources
transcribe = boto3.client("transcribe")
dynamodb = boto3.resource("dynamodb")

# Environment variables
TABLE_NAME = os.environ["LECTURES_TABLE"]
SOURCE_BUCKET = os.environ["LECTURES_BUCKET"]
TRANSCRIPT_BUCKET = os.environ["TRANSCRIPT_OUTPUT_BUCKET"]
TRANSCRIPT_PREFIX = os.environ.get("TRANSCRIPT_OUTPUT_PREFIX", "transcripts/")

table = dynamodb.Table(TABLE_NAME)

def build_response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body)
    }

def handler(event, context):
    """
    SummarizeMe - Lecture Processing Lambda
    
    This function will eventually handle the full pipeline:
    1. Receive S3 upload event
    2. Start Transcribe job
    3. Run Comprehend for topic extraction
    4. Call Bedrock for summarization
    5. Trigger Polly for text-to-speech
    6. Update DynamoDB with results
    
    For now, it logs the event and returns a JSON response
    to confirm the function is deployed and working.

    Current implementation now includes the Transcribe portion
    of the pipeline so the lecture transcription story can be completed.
    """
    
    logger.info(f"Received event: {json.dumps(event)}")
    
    try:
        body = json.loads(event.get("body", "{}"))

        user_id = body["userId"]
        job_id = body["jobId"]
        s3_key = body["s3Key"]

        media_format = body.get("mediaFormat", "mp4")
        language_code = body.get("languageCode", "en-US")

        transcription_job_name = f"{user_id}__{job_id}"
        media_uri = f"s3://{SOURCE_BUCKET}/{s3_key}"
        transcript_s3_key = f"{TRANSCRIPT_PREFIX}{transcription_job_name}.json"

        logger.info(f"Starting Transcribe job: {transcription_job_name}")
        logger.info(f"Media URI: {media_uri}")

        transcribe.start_transcription_job(
            TranscriptionJobName=transcription_job_name,
            Media={"MediaFileUri": media_uri},
            MediaFormat=media_format,
            LanguageCode=language_code,
            OutputBucketName=TRANSCRIPT_BUCKET,
            OutputKey=TRANSCRIPT_PREFIX
        )

        table.update_item(
            Key={
                "UserID": user_id,
                "JobID": job_id
            },
            UpdateExpression="""
                SET #status = :status,
                    sourceS3Key = :source_s3_key,
                    transcriptionJobName = :job_name,
                    transcriptS3Bucket = :transcript_bucket,
                    transcriptS3Key = :transcript_key,
                    updatedAt = :updated_at
            """,
            ExpressionAttributeNames={
                "#status": "Status"
            },
            ExpressionAttributeValues={
                ":status": "TRANSCRIBING",
                ":source_s3_key": s3_key,
                ":job_name": transcription_job_name,
                ":transcript_bucket": TRANSCRIPT_BUCKET,
                ":transcript_key": transcript_s3_key,
                ":updated_at": datetime.now(timezone.utc).isoformat()
            }
        )

        return build_response(
            202,
            {
                "message": "SummarizeMe processing function started transcription successfully",
                "project": "SummarizeMe",
                "status": "TRANSCRIBING",
                "pipeline_stages": [
                    "Transcribe",
                    "Comprehend",
                    "Bedrock",
                    "Polly"
                ],
                "userId": user_id,
                "jobId": job_id,
                "transcriptionJobName": transcription_job_name,
                "transcriptS3Key": transcript_s3_key
            }
        )

    except KeyError as e:
        logger.exception("Missing required request field")
        return build_response(
            400,
            {
                "message": f"Missing required field: {str(e)}",
                "project": "SummarizeMe",
                "status": "BAD_REQUEST"
            }
        )

    except ClientError as e:
        logger.exception("AWS error while starting transcription")
        return build_response(
            500,
            {
                "message": "Failed to start transcription job",
                "project": "SummarizeMe",
                "status": "ERROR",
                "error": str(e)
            }
        )

    except Exception as e:
        logger.exception("Unhandled error")
        return build_response(
            500,
            {
                "message": "Internal server error",
                "project": "SummarizeMe",
                "status": "ERROR",
                "error": str(e)
            }
        )
