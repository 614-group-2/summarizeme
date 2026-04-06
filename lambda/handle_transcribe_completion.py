import json
import logging
import os
from datetime import datetime, timezone

from collections import defaultdict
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

# How much transcript text to send to Comprehend per chunk.
# Smaller chunks help avoid over-weighting only the beginning of the lecture.
COMPREHEND_CHUNK_SIZE = 18000

# Overlap between chunks so phrases near boundaries are not lost.
COMPREHEND_CHUNK_OVERLAP = 2000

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
    Normalize spacing and punctuation only.
    No domain-specific rewriting.
    """
    if not text:
        return ""

    cleaned = re.sub(r"\s+", " ", text).strip()
    cleaned = cleaned.strip(" .,:;!?-()[]{}\"'")

    if not cleaned:
        return ""

    # remove leading articles
    lowered = cleaned.lower()
    lowered = re.sub(r"^(a|an|the)\s+", "", lowered).strip()

    # return original casing but cleaned
    return lowered


def is_low_value_topic(text):
    """
    Filter out weak/generic phrases before they become final UI topics.
    """
    if not text:
        return True

    lowered = text.lower()

    if lowered in GENERIC_TOPIC_STOPLIST:
        return True

    if len(lowered) <= 2:
        return True

    if not re.search(r"[a-zA-Z]", lowered):
        return True

    if len(text) > 60:
        return True

    words = lowered.split()

    # Reject weak single-word generic phrases.
    if len(words) == 1 and lowered in GENERIC_SINGLE_WORDS:
        return True

    return False


def dedupe_topics(topics):
    """
    Remove exact duplicates and simple overlaps while preserving order.
    Prefer longer, more specific phrases over shorter ones.
    """
    final_topics = []

    for topic in topics:
        lowered = topic.lower()

        # Exact duplicate
        if any(existing.lower() == lowered for existing in final_topics):
            continue

        # Skip if already covered by a more specific existing topic
        if any(lowered in existing.lower() and lowered != existing.lower() for existing in final_topics):
            continue

        # Replace an existing shorter topic if this one is more specific
        replaced = False
        for i, existing in enumerate(final_topics):
            existing_lower = existing.lower()
            if existing_lower in lowered and existing_lower != lowered:
                final_topics[i] = topic
                replaced = True
                break

        if not replaced:
            final_topics.append(topic)

    return final_topics


def chunk_text_for_comprehend(text, chunk_size=COMPREHEND_CHUNK_SIZE, overlap=COMPREHEND_CHUNK_OVERLAP):
    """
    Split a long transcript into overlapping chunks so Comprehend can analyze
    the whole lecture instead of just the first part.
    """
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return []

    chunks = []
    start = 0
    text_length = len(cleaned)

    while start < text_length:
        end = min(start + chunk_size, text_length)

        # Try not to cut off in the middle of a word/sentence if possible.
        if end < text_length:
            last_space = cleaned.rfind(" ", start, end)
            if last_space > start + (chunk_size // 2):
                end = last_space

        chunk = cleaned[start:end].strip()
        if chunk:
            chunks.append(chunk)

        if end >= text_length:
            break

        start = max(0, end - overlap)

    return chunks


def extract_topics(transcript_text):
    """
    Detect key topics by running Comprehend across the transcript in chunks,
    then aggregating phrases by:
    - how often they appear across chunks
    - average Comprehend confidence score

    This improves topic selection for long lectures and reduces bias toward
    only the first part of the transcript.
    """
    logger.info("Running chunked Comprehend key phrase extraction")

    chunks = chunk_text_for_comprehend(transcript_text)

    if not chunks:
        logger.warning("Transcript was empty after chunking")
        return ["Main lecture concepts"]

    logger.info("Transcript split into %d chunks for Comprehend", len(chunks))

    # Store aggregated stats by normalized topic phrase.
    topic_stats = defaultdict(lambda: {
        "count": 0,
        "score_total": 0.0,
        "max_score": 0.0,
        "word_count": 0,
        "display_text": "",
    })

    for chunk_index, chunk in enumerate(chunks):
        logger.info("Running Comprehend on chunk %d of %d", chunk_index + 1, len(chunks))

        response = comprehend.detect_key_phrases(
            Text=chunk,
            LanguageCode="en",
        )

        phrases = response.get("KeyPhrases", [])

        # Prevent duplicate counting of the same phrase multiple times in one chunk.
        chunk_seen = set()

        for phrase in phrases:
            raw_text = (phrase.get("Text") or "").strip()
            score = float(phrase.get("Score", 0.0))

            normalized = normalize_topic_phrase(raw_text)
            lowered = normalized.lower()

            if not normalized:
                continue

            if is_low_value_topic(normalized):
                continue

            # Only count a normalized phrase once per chunk.
            if lowered in chunk_seen:
                continue

            chunk_seen.add(lowered)

            stats = topic_stats[lowered]
            stats["count"] += 1
            stats["score_total"] += score
            stats["max_score"] = max(stats["max_score"], score)
            stats["word_count"] = len(normalized.split())
            stats["display_text"] = normalized

    if not topic_stats:
        logger.warning("Comprehend produced no usable topics after filtering")
        return ["Main lecture concepts"]

    ranked_topics = []

    for _, stats in topic_stats.items():
        average_score = stats["score_total"] / stats["count"]

        # Ranking logic:
        # - phrases found in multiple chunks rank higher
        # - higher Comprehend confidence helps
        # - multi-word phrases get a small boost because they are often more conceptual
        final_rank = (
            stats["count"] * 3.0 +
            average_score * 2.0 +
            min(stats["word_count"], 4) * 0.25
        )

        ranked_topics.append({
            "text": stats["display_text"],
            "count": stats["count"],
            "average_score": average_score,
            "max_score": stats["max_score"],
            "rank": final_rank,
        })

    # Rank highest first.
    ranked_topics.sort(key=lambda x: x["rank"], reverse=True)

    cleaned_topics = [item["text"] for item in ranked_topics]

    # Final dedupe pass to remove overlaps like:
    # "psychology" vs "developmental psychology"
    cleaned_topics = dedupe_topics(cleaned_topics)

    # Keep the list concise for the UI.
    cleaned_topics = cleaned_topics[:10]

    if not cleaned_topics:
        cleaned_topics = ["Main lecture concepts"]

    logger.info("Final ranked topics: %s", cleaned_topics)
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