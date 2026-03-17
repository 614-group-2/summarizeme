import json
import logging
import boto3
import uuid
import base64
import os
from datetime import datetime

# Set up logging — this automatically goes to CloudWatch
logger = logging.getLogger()
logger.setLevel(logging.INFO)

BUCKET_NAME = os.environ.get('S3_BUCKET', 'summarizeme')
TABLE_NAME = os.environ.get('DYNAMO_TABLE', 'SummarizeMe-Lectures')

s3 = boto3.client('s3')
dynamodb = boto3.resource('dynamodb')
table = dynamodb.Table(TABLE_NAME)

def handler(event, context):
    """
    SummarizeMe - Lecture Processing Lambda
    
    Handles lecture upload:
    1. Receives file info from API Gateway
    2. Uploads file to S3
    3. Creates job record in DynamoDB
    
    Future: Will trigger Transcribe → Comprehend → Bedrock → Polly pipeline
    """
    
    logger.info(f"Received event: {json.dumps(event)}")
    
    try:
        body = json.loads(event.get('body', '{}'))
        
        user_id = body.get('user_id', 'demo-user-123')
        title = body.get('title', 'Untitled Lecture')
        filename = body.get('filename', 'recording.mp3')
        file_data = body.get('file_data', None)
        
        job_id = str(uuid.uuid4())
        s3_key = f"recordings/{job_id}/{filename}"
        
        if file_data:
            file_bytes = base64.b64decode(file_data)
            s3.put_object(
                Bucket=BUCKET_NAME,
                Key=s3_key,
                Body=file_bytes
            )
            logger.info(f"File uploaded to s3://{BUCKET_NAME}/{s3_key}")
        
        table.put_item(Item={
            'UserID': user_id,
            'JobID': job_id,
            'status': 'UPLOADED',
            'title': title,
            'filename': filename,
            'created_at': datetime.now().isoformat(),
            's3_recording_key': s3_key
        })
        logger.info(f"DynamoDB record created: {job_id}")
        
        return {
            'statusCode': 200,
            'headers': {'Content-Type': 'application/json'},
            'body': json.dumps({
                'message': 'Lecture uploaded successfully',
                'job_id': job_id,
                'status': 'UPLOADED'
            })
        }
        
    except Exception as e:
        logger.error(f"Error: {str(e)}")
        return {
            'statusCode': 500,
            'body': json.dumps({'error': str(e)})
        }