import json
import logging
import os
import io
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
BEDROCK_MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "amazon.nova-pro-v1:0")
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

# Keep a larger ranked pool from Comprehend, then choose the best few.
MAX_DETECTED_TOPICS_TO_KEEP = 100
TOP_TOPIC_COUNT = int(os.environ.get("TOP_TOPIC_COUNT", "5"))



def normalize_topic_phrase(text):
    """
    Light normalization only:
    - collapse repeated whitespace
    - trim punctuation/spaces
    - remove leading articles

    Important: this does NOT do domain-specific rewriting or filtering.
    """
    if not text:
        return ""

    cleaned = re.sub(r"\s+", " ", text).strip()
    cleaned = cleaned.strip(" .,:;!?-()[]{}\"'")

    if not cleaned:
        return ""

    cleaned = re.sub(r"^(a|an|the)\s+", "", cleaned, flags=re.IGNORECASE).strip()

    return cleaned


def chunk_text_for_comprehend(text, chunk_size=COMPREHEND_CHUNK_SIZE, overlap=COMPREHEND_CHUNK_OVERLAP):
    """
    Split a long transcript into overlapping chunks so Comprehend can analyze
    the full lecture rather than only the beginning.
    """
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return []

    chunks = []
    start = 0
    text_length = len(cleaned)

    while start < text_length:
        end = min(start + chunk_size, text_length)

        # Prefer to stop at a space if possible so we do not split words awkwardly.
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


def extract_ranked_topics(transcript_text):
    """
    Detect a broad ranked topic list using Comprehend only.
    We keep many candidates, then choose the best 5 later.
    """
    logger.info("Running chunked Comprehend key phrase extraction")

    chunks = chunk_text_for_comprehend(transcript_text)

    if not chunks:
        logger.warning("Transcript was empty after chunking")
        return []

    logger.info("Transcript split into %d chunks for Comprehend", len(chunks))

    topic_stats = defaultdict(lambda: {
        "text": "",
        "chunk_count": 0,
        "score_total": 0.0,
        "max_score": 0.0,
    })

    for chunk_index, chunk in enumerate(chunks):
        logger.info("Running Comprehend on chunk %d of %d", chunk_index + 1, len(chunks))

        response = comprehend.detect_key_phrases(
            Text=chunk,
            LanguageCode="en",
        )

        phrases = response.get("KeyPhrases", [])
        chunk_seen = set()

        for phrase in phrases:
            raw_text = (phrase.get("Text") or "").strip()
            score = float(phrase.get("Score", 0.0))

            normalized = normalize_topic_phrase(raw_text)
            if not normalized:
                continue

            normalized_key = normalized.lower()
            if normalized_key in chunk_seen:
                continue

            chunk_seen.add(normalized_key)

            stats = topic_stats[normalized_key]
            stats["text"] = normalized
            stats["chunk_count"] += 1
            stats["score_total"] += score
            stats["max_score"] = max(stats["max_score"], score)

    if not topic_stats:
        logger.warning("Comprehend produced no topics")
        return []

    ranked_topics = []

    for _, stats in topic_stats.items():
        text = stats["text"].strip()
        words = text.split()
        word_count = len(words)
        char_count = len(text)

        if not text:
            continue
        if char_count < 4:
            continue
        if word_count > 10:
            continue

        average_score = stats["score_total"] / stats["chunk_count"]

        multiword_bonus = 1.4 if 2 <= word_count <= 5 else 0.0
        concise_phrase_bonus = 0.5 if 10 <= char_count <= 50 else 0.0
        one_word_penalty = -1.0 if word_count == 1 else 0.0
        very_long_penalty = -0.75 if word_count >= 7 else 0.0
        single_occurrence_penalty = -2.5 if stats["chunk_count"] == 1 else 0

        rank = (
            stats["chunk_count"] * 6.0 +
            average_score * 2.5 +
            stats["max_score"] * 0.75 +
            multiword_bonus +
            concise_phrase_bonus +
            one_word_penalty +
            very_long_penalty +
            single_occurrence_penalty
        )

        ranked_topics.append({
            "text": stats["text"],
            "chunk_count": stats["chunk_count"],
            "average_score": average_score,
            "max_score": stats["max_score"],
            "rank": rank,
        })

    ranked_topics.sort(key=lambda item: item["rank"], reverse=True)

    ranked_topics = ranked_topics[:MAX_DETECTED_TOPICS_TO_KEEP]

    logger.info(
        "Top ranked topics: %s",
        [item["text"] for item in ranked_topics[:15]]
    )
    return ranked_topics


def choose_best_topics(ranked_topics, limit=TOP_TOPIC_COUNT):
    return [item["text"] for item in ranked_topics[:limit]]


def build_bedrock_prompt(transcript_text, topics, topic_summaries):
    """
    Build a more detailed prompt that uses:
    - best 5 topics
    - short topic summaries
    - full transcript text
    """
    joined_topics = "\n".join(f"- {topic}" for topic in topics)

    topic_summary_block = "\n\n".join(
        f"Topic: {item['topic']}\nShort summary: {item['summary']}"
        for item in topic_summaries
    )

    return f"""
You are creating detailed study notes for a college lecture.

The lecture has already been analyzed and the most important topics were identified.

Top 5 lecture topics:
{joined_topics}

Short summaries of those topics:
{topic_summary_block}

Using the full lecture transcript, write a thorough lecture summary for a student.

Your response must include:
1. An overall summary of the lecture
2. A section called "Main Topics and Details"
3. A subsection for each major topic with key ideas, definitions, and supporting details
4. A section called "Key Takeaways"

Be detailed, organized, and useful for studying.
Do not omit important concepts that appear in the transcript.

Full lecture transcript:
{transcript_text}
""".strip()


def generate_summary(transcript_text, topics, topic_summaries):
    """
    Call Bedrock to generate the final lecture summary text.
    """
    prompt = build_bedrock_prompt(transcript_text, topics, topic_summaries)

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
        "max_new_tokens": 1200,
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

def slugify_topic(text):
    cleaned = re.sub(r"[^a-zA-Z0-9\s-]", "", text).strip().lower()
    cleaned = re.sub(r"\s+", "-", cleaned)
    return cleaned[:80] or "topic"


def build_topic_summary_prompt(topic, transcript_text):
    return f"""
You are helping create study notes for a college lecture.

Topic:
{topic}

Using the lecture transcript below, write a short summary of this topic.
Keep it to 3-5 sentences.
Focus on what the lecture says about this specific topic.

Lecture transcript:
{transcript_text}
""".strip()


def generate_topic_summary(topic, transcript_text):
    prompt = build_topic_summary_prompt(topic, transcript_text)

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
            "max_new_tokens": 275,
            "temperature": 0.2,
            "top_p": 0.9
        }
    }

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
        raise ValueError(f"No Bedrock topic summary returned for topic: {topic}")

    summary_parts = []
    for block in content:
        text = block.get("text", "").strip()
        if text:
            summary_parts.append(text)

    summary_text = "\n".join(summary_parts).strip()

    if not summary_text:
        raise ValueError(f"Empty Bedrock topic summary returned for topic: {topic}")

    return summary_text


def save_ranked_topics_to_s3(job_id, ranked_topics):
    ranked_topics_key = f"{SUMMARY_PREFIX}{job_id}/topics/ranked_topics.json"

    s3.put_object(
        Bucket=TRANSCRIPT_BUCKET,
        Key=ranked_topics_key,
        Body=json.dumps(ranked_topics, indent=2).encode("utf-8"),
        ContentType="application/json"
    )

    return ranked_topics_key


def save_topic_summary_to_s3(job_id, topic_index, topic, topic_summary):
    topic_slug = slugify_topic(topic)
    topic_base_key = f"{SUMMARY_PREFIX}{job_id}/topics/{topic_index:02d}-{topic_slug}"

    summary_key = f"{topic_base_key}/summary.txt"
    metadata_key = f"{topic_base_key}/metadata.json"

    s3.put_object(
        Bucket=TRANSCRIPT_BUCKET,
        Key=summary_key,
        Body=topic_summary.encode("utf-8"),
        ContentType="text/plain; charset=utf-8"
    )

    s3.put_object(
        Bucket=TRANSCRIPT_BUCKET,
        Key=metadata_key,
        Body=json.dumps({
            "topicIndex": topic_index,
            "topic": topic,
            "summaryKey": summary_key
        }, indent=2).encode("utf-8"),
        ContentType="application/json"
    )

    return {
        "summaryKey": summary_key,
        "metadataKey": metadata_key
    }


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


def split_text_for_polly(text, target_chunk_chars=2500):
    """
    Split long summary text into sentence-based chunks that stay safely
    below synchronous Polly limits.
    """
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []

    sentences = re.split(r"(?<=[.!?])\s+", text)

    chunks = []
    current = ""

    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue

        if len(sentence) > target_chunk_chars:
            if current:
                chunks.append(current.strip())
                current = ""

            start = 0
            while start < len(sentence):
                end = start + target_chunk_chars
                chunks.append(sentence[start:end].strip())
                start = end
            continue

        candidate = f"{current} {sentence}".strip() if current else sentence

        if len(candidate) <= target_chunk_chars:
            current = candidate
        else:
            if current:
                chunks.append(current.strip())
            current = sentence

    if current:
        chunks.append(current.strip())

    return chunks


def synthesize_summary_audio(job_id, summary_text):
    """
    Use Polly to synthesize the full summary synchronously by splitting
    the text into multiple safe chunks and concatenating the MP3 bytes.
    """
    chunks = split_text_for_polly(summary_text)

    if not chunks:
        raise ValueError("No summary text available for Polly synthesis")

    combined_audio = io.BytesIO()

    for idx, chunk in enumerate(chunks, start=1):
        logger.info("Synthesizing Polly chunk %d of %d", idx, len(chunks))

        response = polly.synthesize_speech(
            Text=chunk,
            OutputFormat="mp3",
            VoiceId=POLLY_VOICE_ID,
            Engine="standard"
        )

        audio_stream = response.get("AudioStream")
        if not audio_stream:
            raise ValueError(f"Polly did not return an audio stream for chunk {idx}")

        chunk_bytes = audio_stream.read()
        if not chunk_bytes:
            raise ValueError(f"Polly returned empty audio for chunk {idx}")

        combined_audio.write(chunk_bytes)

    audio_key = f"{POLLY_PREFIX}{job_id}/summary.mp3"

    s3.put_object(
        Bucket=TRANSCRIPT_BUCKET,
        Key=audio_key,
        Body=combined_audio.getvalue(),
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

            # Step 3: run Comprehend across the transcript and keep a broad ranked list.
            ranked_topics = extract_ranked_topics(transcript_text)
            save_ranked_topics_to_s3(job_id, ranked_topics)

            # Step 4: choose the best 5 topics.
            topics = choose_best_topics(ranked_topics, limit=TOP_TOPIC_COUNT)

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

            # Step 5: generate short summaries for each selected topic and store in S3.
            topic_summaries = []

            for idx, topic in enumerate(topics, start=1):
                topic_summary = generate_topic_summary(topic, transcript_text)
                s3_keys = save_topic_summary_to_s3(job_id, idx, topic, topic_summary)

                topic_summaries.append({
                    "topic": topic,
                    "summary": topic_summary,
                    "summaryKey": s3_keys["summaryKey"],
                    "metadataKey": s3_keys["metadataKey"]
                })

            # Step 6: run Bedrock for the final lecture summary using topics + topic summaries + full transcript.
            summary_text = generate_summary(transcript_text, topics, topic_summaries)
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
                        topicSummaries = :topic_summaries,
                        updatedAt = :updated_at
                """,
                ExpressionAttributeNames={
                    "#status": "Status"
                },
                ExpressionAttributeValues={
                    ":status": "SUMMARIZING",
                    ":summary": summary_text,
                    ":summary_key": summary_key,
                    ":topic_summaries": topic_summaries,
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