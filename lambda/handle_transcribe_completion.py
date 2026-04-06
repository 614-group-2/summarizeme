import json
import logging
import os
from datetime import datetime, timezone

import re


import boto3
from botocore.exceptions import ClientError

# Set up logging — this automatically goes to CloudWatch
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# AWS resources
dynamodb = boto3.resource("dynamodb")
s3 = boto3.client("s3")
comprehend = boto3.client("comprehend")

bedrock_runtime = boto3.client(
    "bedrock-runtime",
    region_name=os.environ.get("AWS_REGION")
)
polly = boto3.client("polly")


# Environment variables
TABLE_NAME = os.environ["LECTURES_TABLE"]
TRANSCRIPT_BUCKET = os.environ["TRANSCRIPT_OUTPUT_BUCKET"]
TRANSCRIPT_PREFIX = os.environ.get("TRANSCRIPT_OUTPUT_PREFIX", "transcripts/")

SUMMARY_PREFIX = os.environ.get("SUMMARY_OUTPUT_PREFIX", "summaries/")
POLLY_PREFIX = os.environ.get("POLLY_OUTPUT_PREFIX", "tts/")
BEDROCK_MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "amazon.nova-micro-v1:0")
POLLY_VOICE_ID = os.environ.get("POLLY_VOICE_ID", "Joanna")

table = dynamodb.Table(TABLE_NAME)


def now_iso():
    """Return a UTC timestamp string for DynamoDB updates."""
    return datetime.now(timezone.utc).isoformat()


def mark_failed(user_id, job_id, message):
    """Centralized FAILED update so every downstream error is recorded consistently."""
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
            ":error_message": str(message),
            ":updated_at": now_iso()
        }
    )


def load_transcript_text(bucket, key):
    """
    Read the Transcribe JSON artifact from S3 and extract the transcript text.
    Transcribe output is typically stored under:
    results.transcripts[0].transcript
    """
    obj = s3.get_object(Bucket=bucket, Key=key)
    data = json.loads(obj["Body"].read())

    transcripts = data.get("results", {}).get("transcripts", [])
    if not transcripts:
        raise ValueError("No transcript text found in Transcribe output")

    transcript_text = transcripts[0].get("transcript", "").strip()
    if not transcript_text:
        raise ValueError("Transcript text is empty")

    return transcript_text


# -------------------------------------------------------------------
# Topic extraction cleanup rules
# -------------------------------------------------------------------

# Generic phrases that often appear in lectures but are weak as final UI topics.
GENERIC_TOPIC_STOPLIST = {
    "text",
    "code",
    "people",
    "person",
    "class",
    "course",
    "lecture",
    "lectures",
    "question",
    "questions",
    "term",
    "terms",
    "difference",
    "differences",
    "summary",
    "summaries",
    "topic",
    "topics",
    "key topic",
    "key topics",
    "recording",
    "student",
    "students",
    "teacher",
    "teachers",
    "instructor",
    "professor",
    "week",
    "semester",
    "today",
    "thing",
    "things",
    "part",
    "parts",
    "kind",
    "kinds",
    "example",
    "examples",
    "idea",
    "ideas",
    "information",
    "details",
    "material",
    "content",
    "chapter",
    "chapters",
    "book",
    "books",
    "reading",
    "readings",
    "assignment",
    "assignments",
    "exam",
    "exams",
    "midterm",
    "final",
    "review",
    "practice",
    "website",
    "audio",
    "video",
    "transcript",
    "note",
    "notes",
}

# Very broad generic words that usually do not make good single-word topics.
GENERIC_SINGLE_WORDS = {
    "text",
    "code",
    "people",
    "class",
    "course",
    "lecture",
    "question",
    "questions",
    "term",
    "terms",
    "difference",
    "differences",
    "summary",
    "summaries",
    "topic",
    "topics",
    "recording",
    "student",
    "students",
    "teacher",
    "teachers",
    "instructor",
    "professor",
    "week",
    "semester",
    "today",
    "thing",
    "things",
    "part",
    "parts",
    "kind",
    "kinds",
    "example",
    "examples",
    "idea",
    "ideas",
    "information",
    "details",
    "material",
    "content",
}

def normalize_topic_phrase(text):
    """
    Light normalization for display and deduplication.
    This is intentionally generic and not tied to any one lecture subject.
    """
    if not text:
        return ""

    # Collapse repeated whitespace
    cleaned = re.sub(r"\s+", " ", text).strip()

    # Strip obvious punctuation around the phrase
    cleaned = cleaned.strip(" .,:;!?-()[]{}\"'")

    if not cleaned:
        return ""

    # Remove leading articles like "a", "an", "the"
    cleaned = re.sub(r"^(a|an|the)\s+", "", cleaned, flags=re.IGNORECASE).strip()

    return cleaned


def is_low_value_topic(text):
    """
    Filter out weak topic phrases that are too generic, too short,
    or too noisy to show as final 'Key Topics'.
    """
    if not text:
        return True

    lowered = text.lower()

    # Exact stoplist match
    if lowered in GENERIC_TOPIC_STOPLIST:
        return True

    # Too short to be meaningful
    if len(lowered) <= 2:
        return True

    # Must contain at least one letter
    if not re.search(r"[a-zA-Z]", lowered):
        return True

    words = lowered.split()

    # Single-word topics are often weak unless they are clearly meaningful.
    # Generic single words are filtered out.
    if len(words) == 1 and lowered in GENERIC_SINGLE_WORDS:
        return True

    # Very long phrases usually make bad topic labels.
    if len(text) > 60:
        return True

    return False


def dedupe_topics(topics):
    """
    Remove exact duplicates and simple near-duplicates while preserving order.
    If one topic is fully contained inside a longer stronger phrase,
    prefer the longer phrase.
    """
    final_topics = []

    for topic in topics:
        normalized = topic.strip()
        lowered = normalized.lower()

        # Exact duplicate
        if any(existing.lower() == lowered for existing in final_topics):
            continue

        # If this topic is contained in an existing stronger phrase, skip it
        if any(lowered in existing.lower() and lowered != existing.lower() for existing in final_topics):
            continue

        # If this topic is the stronger version of an existing shorter phrase, replace it
        replaced = False
        for i, existing in enumerate(final_topics):
            existing_lower = existing.lower()
            if existing_lower in lowered and existing_lower != lowered:
                final_topics[i] = normalized
                replaced = True
                break

        if not replaced:
            final_topics.append(normalized)

    return final_topics


def extract_topics(transcript_text):
    """
    Use Comprehend to extract raw key phrases, then clean them up into
    better general-purpose lecture topics.

    This version is intentionally domain-agnostic:
    - no psychology-specific logic
    - no AWS-specific logic
    - just generic cleanup of weak phrases
    """
    logger.info("Running Comprehend key phrase extraction")

    # Keep the input under a safe size for DetectKeyPhrases
    comprehend_input = transcript_text[:45000]

    response = comprehend.detect_key_phrases(
        Text=comprehend_input,
        LanguageCode="en",
    )

    phrases = response.get("KeyPhrases", [])

    # Sort by confidence score from Comprehend
    phrases_sorted = sorted(
        phrases,
        key=lambda p: p.get("Score", 0.0),
        reverse=True,
    )

    cleaned_topics = []

    for phrase in phrases_sorted:
        raw_text = (phrase.get("Text") or "").strip()

        # Normalize spacing / articles / punctuation
        normalized = normalize_topic_phrase(raw_text)

        # Skip weak / generic phrases
        if is_low_value_topic(normalized):
            continue

        cleaned_topics.append(normalized)

    # Deduplicate similar phrases
    cleaned_topics = dedupe_topics(cleaned_topics)

    # Keep the list concise for the UI
    cleaned_topics = cleaned_topics[:10]

    # Safety fallback if everything was filtered away
    if not cleaned_topics:
        cleaned_topics = ["Main lecture concepts"]

    logger.info("Final cleaned topics: %s", cleaned_topics)
    return cleaned_topics


def build_bedrock_prompt(transcript_text, topics):
    """
    Build a prompt that uses both the transcript and the extracted topics.
    This keeps Bedrock focused on the most important lecture themes. Bedrock canno function
    without a prompt to insruct it what to do, so this is a critical step for generating a good summary.
    """
    joined_topics = ", ".join(topics[:5])

    return f"""
You are creating study notes for a college lecture.

Important topics detected in the lecture:
{joined_topics}

Write a concise lecture summary for a student.
Focus on the main ideas, definitions, and takeaways.
Keep the summary clear and useful for studying.

Lecture transcript:
{transcript_text[:12000]}
""".strip()


def generate_summary(transcript_text, topics):
    """
    Call Bedrock to generate the summary text.
    This example assumes Titan Text Lite.
    """
    prompt = build_bedrock_prompt(transcript_text, topics)

    body = {
    "messages": [
        {
            "role": "user",
            "content": [
                {
                    "text": prompt
                }
            ]
        }
    ],
    "inferenceConfig": {
        "max_new_tokens": 500,
        "temperature": 0.3,
        "top_p": 0.9
    }
}

    logger.info(f"Using Bedrock model: {BEDROCK_MODEL_ID}")
    logger.info(f"AWS region: {os.environ.get('AWS_REGION')}")

    response = bedrock_runtime.invoke_model(
        modelId=BEDROCK_MODEL_ID,
        body=json.dumps(body),
        contentType="application/json",
        accept="application/json"
    )

    response_body = json.loads(response["body"].read())

    output = response_body.get("output", {})
    message = output.get("message", {})
    content = message.get("content", [])

    if not content:
        raise ValueError("Nova returned no summary content")

    summary_parts = []
    for block in content:
        text = block.get("text", "").strip()
        if text:
            summary_parts.append(text)

    summary_text = "\n".join(summary_parts).strip()

    if not summary_text:
        raise ValueError("Nova returned an empty summary")

    return summary_text


def save_summary_to_s3(job_id, summary_text):
    """
    Save the summary artifact to S3 using the path your teammate expects.
    """
    summary_key = f"{SUMMARY_PREFIX}{job_id}/summary.txt"

    s3.put_object(
        Bucket=TRANSCRIPT_BUCKET,
        Key=summary_key,
        Body=summary_text.encode("utf-8"),
        ContentType="text/plain; charset=utf-8"
    )

    return summary_key


def synthesize_summary_audio(job_id, summary_text):
    """
    Use Polly to synthesize MP3 audio and store it in S3.
    """
    response = polly.synthesize_speech(
        Text=summary_text[:3000],
        OutputFormat="mp3",
        VoiceId=POLLY_VOICE_ID,
        Engine="standard"
    )

    audio_stream = response.get("AudioStream")
    if not audio_stream:
        raise ValueError("Polly did not return an audio stream")

    audio_bytes = audio_stream.read()
    if not audio_bytes:
        raise ValueError("Polly returned empty audio")

    audio_key = f"{POLLY_PREFIX}{job_id}/summary.mp3"

    s3.put_object(
        Bucket=TRANSCRIPT_BUCKET,
        Key=audio_key,
        Body=audio_bytes,
        ContentType="audio/mpeg"
    )

    return audio_key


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
        try:
            # Step 1: mark transcription complete and store transcript location.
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
                    ":updated_at": now_iso()
                }
            )

            logger.info(f"Marked job {transcription_job_name} as TRANSCRIBED")

            # Step 2: load transcript text from the Transcribe JSON artifact.
            transcript_text = load_transcript_text(TRANSCRIPT_BUCKET, transcript_s3_key)

            # Step 3: run Comprehend and save topics.
            topics = extract_topics(transcript_text)

            table.update_item(
                Key={
                    "UserID": user_id,
                    "JobID": job_id
                },
                UpdateExpression="""
                    SET #status = :status,
                        topics = :topics,
                        updatedAt = :updated_at
                """,
                ExpressionAttributeNames={
                    "#status": "Status"
                },
                ExpressionAttributeValues={
                    ":status": "SUMMARIZING",
                    ":topics": topics,
                    ":updated_at": now_iso()
                }
            )

            # Step 4: run Bedrock and save summary both in DynamoDB and S3.
            summary_text = generate_summary(transcript_text, topics)
            summary_key = save_summary_to_s3(job_id, summary_text)

            table.update_item(
                Key={
                    "UserID": user_id,
                    "JobID": job_id
                },
                UpdateExpression="""
                    SET #status = :status,
                        summary = :summary,
                        s3SummaryKey = :summary_key,
                        updatedAt = :updated_at
                """,
                ExpressionAttributeNames={
                    "#status": "Status"
                },
                ExpressionAttributeValues={
                    ":status": "SUMMARIZING",
                    ":summary": summary_text,
                    ":summary_key": summary_key,
                    ":updated_at": now_iso()
                }
            )

            # Step 5: run Polly and mark the job COMPLETE.
            audio_key = synthesize_summary_audio(job_id, summary_text)

            table.update_item(
                Key={
                    "UserID": user_id,
                    "JobID": job_id
                },
                UpdateExpression="""
                    SET #status = :status,
                        pollyAudioKey = :audio_key,
                        updatedAt = :updated_at
                """,
                ExpressionAttributeNames={
                    "#status": "Status"
                },
                ExpressionAttributeValues={
                    ":status": "COMPLETE",
                    ":audio_key": audio_key,
                    ":updated_at": now_iso()
                }
            )

            logger.info(f"Completed full AI pipeline for {transcription_job_name}")

        except Exception as e:
            logger.exception("Downstream AI pipeline failed after transcription")
            mark_failed(user_id, job_id, e)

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