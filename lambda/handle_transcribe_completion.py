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
BEDROCK_MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "amazon.nova-lite-v1:0")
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


COMPREHEND_SECTION_TARGET_CHARS = 6000
COMPREHEND_SECTION_MAX_CHARS = 8500
MAX_TOPIC_CANDIDATES_FOR_BEDROCK = 40

SECTION_SIGNAL_PATTERNS = [
    r"\bwe'?re gonna cover\b",
    r"\bwe will discuss\b",
    r"\bwe'll discuss\b",
    r"\bthe topic\b",
    r"\bexamples of\b",
    r"\bwe'll be covering\b",
    r"\bwe're gonna talk about\b",
    r"\bfinally\b",
    r"\bwhat this course is about\b",
]

def split_transcript_into_sections(transcript_text):
    """
    Split the transcript into meaningful lecture sections instead of raw
    overlapping character chunks. This preserves topical boundaries better.
    """
    cleaned = re.sub(r"\s+", " ", transcript_text).strip()
    if not cleaned:
        return []

    sentences = re.split(r"(?<=[.!?])\s+", cleaned)

    sections = []
    current_sentences = []
    current_length = 0

    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue

        sentence_len = len(sentence)

        should_start_new = False

        if current_sentences and current_length >= COMPREHEND_SECTION_TARGET_CHARS:
            should_start_new = True

        if current_sentences and current_length + sentence_len > COMPREHEND_SECTION_MAX_CHARS:
            should_start_new = True

        if should_start_new:
            section_text = " ".join(current_sentences).strip()
            if section_text:
                sections.append(section_text)
            current_sentences = []
            current_length = 0

        current_sentences.append(sentence)
        current_length += sentence_len + 1

    if current_sentences:
        section_text = " ".join(current_sentences).strip()
        if section_text:
            sections.append(section_text)

    return sections


def section_signal_boost(section_text):
    lowered = section_text.lower()
    boost = 0.0

    for pattern in SECTION_SIGNAL_PATTERNS:
        if re.search(pattern, lowered):
            boost += 1.0

    return boost


def extract_ranked_topic_candidates(transcript_text):
    """
    Use Comprehend to extract a broad candidate pool from meaningful lecture
    sections. Bedrock will later choose the final normalized themes.
    """
    logger.info("Running section-based Comprehend topic extraction")

    sections = split_transcript_into_sections(transcript_text)

    if not sections:
        logger.warning("Transcript produced no sections")
        return []

    logger.info("Transcript split into %d sections for Comprehend", len(sections))

    topic_stats = defaultdict(lambda: {
        "text": "",
        "section_count": 0,
        "score_total": 0.0,
        "max_score": 0.0,
        "section_indexes": [],
        "section_signal_score": 0.0,
    })

    for section_index, section_text in enumerate(sections):
        logger.info("Running Comprehend on section %d of %d", section_index + 1, len(sections))

        response = comprehend.detect_key_phrases(
            Text=section_text,
            LanguageCode="en",
        )

        phrases = response.get("KeyPhrases", [])
        seen_in_section = set()
        signal_boost = section_signal_boost(section_text)

        for phrase in phrases:
            raw_text = (phrase.get("Text") or "").strip()
            score = float(phrase.get("Score", 0.0))

            normalized = normalize_topic_phrase(raw_text)
            if not normalized:
                continue

            normalized_key = normalized.lower()
            if normalized_key in seen_in_section:
                continue

            seen_in_section.add(normalized_key)

            stats = topic_stats[normalized_key]
            stats["text"] = normalized
            stats["section_count"] += 1
            stats["score_total"] += score
            stats["max_score"] = max(stats["max_score"], score)
            stats["section_indexes"].append(section_index)
            stats["section_signal_score"] += signal_boost

    if not topic_stats:
        logger.warning("Comprehend produced no topic candidates")
        return []

    candidates = []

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

        average_score = stats["score_total"] / stats["section_count"]

        multiword_bonus = 1.4 if 2 <= word_count <= 5 else 0.0
        concise_phrase_bonus = 0.5 if 10 <= char_count <= 50 else 0.0
        one_word_penalty = -1.0 if word_count == 1 else 0.0
        very_long_penalty = -0.75 if word_count >= 7 else 0.0
        first_word = words[0].lower()
        weak_starter_penalty = -2.5 if first_word in {
            "this", "that", "these", "those",
            "your", "our", "some", "same"
        } else 0.0

        candidate_rank = (
            stats["section_count"] * 7.0 +
            average_score * 2.0 +
            stats["max_score"] * 0.5 +
            stats["section_signal_score"] * 1.5 +
            multiword_bonus +
            concise_phrase_bonus +
            one_word_penalty +
            very_long_penalty +
            weak_starter_penalty
        )

        candidates.append({
            "text": stats["text"],
            "section_count": stats["section_count"],
            "average_score": average_score,
            "max_score": stats["max_score"],
            "section_indexes": stats["section_indexes"],
            "section_signal_score": stats["section_signal_score"],
            "candidate_rank": candidate_rank,
        })

    candidates.sort(key=lambda item: item["candidate_rank"], reverse=True)
    candidates = candidates[:MAX_TOPIC_CANDIDATES_FOR_BEDROCK]

    logger.info("Top topic candidates: %s", [item["text"] for item in candidates[:15]])
    return candidates


def build_topic_selection_prompt(transcript_text, topic_candidates, limit=TOP_TOPIC_COUNT):
    candidate_lines = []
    for idx, candidate in enumerate(topic_candidates, start=1):
        candidate_lines.append(
            f"{idx}. {candidate['text']} "
            f"(sections={candidate['section_count']}, "
            f"avg_score={candidate['average_score']:.4f}, "
            f"signal={candidate['section_signal_score']:.2f})"
        )

    candidate_block = "\n".join(candidate_lines)

    return f"""
You are analyzing a college lecture transcript.

Below is a ranked list of candidate phrases extracted by Amazon Comprehend.
These candidates are NOT guaranteed to be the actual main themes of the lecture.

Your task:
- Choose the {limit} best lecture themes
- Prefer major lecture concepts, recurring academic themes, and clear topic labels
- Avoid vague conversational phrases, filler phrases, logistics phrases, and context-only wording
- If multiple candidates overlap, choose the best representative phrase
- Normalize the final labels so they read like clear lecture themes

Return ONLY valid JSON in this format:
{{
  "topics": [
    {{
      "label": "Clear normalized theme name",
      "source_candidates": ["candidate 1", "candidate 2"],
      "why": "short explanation"
    }}
  ]
}}

Candidate phrases:
{candidate_block}

Full lecture transcript:
{transcript_text}
""".strip()

def extract_json_object(text):
    text = text.strip()

    # Remove markdown fences if present
    text = re.sub(r"^```json\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^```\s*", "", text)
    text = re.sub(r"\s*```$", "", text)

    start = text.find("{")
    end = text.rfind("}")

    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object found in Bedrock response")

    return text[start:end + 1]


def select_best_topics_with_bedrock(transcript_text, topic_candidates, limit=TOP_TOPIC_COUNT):
    prompt = build_topic_selection_prompt(transcript_text, topic_candidates, limit=limit)

    body = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"text": prompt}
                ]
            }
        ],
        "inferenceConfig": {
            "max_new_tokens": 800,
            "temperature": 0.1,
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
        raise ValueError("Bedrock returned no topic selection content")

    text_parts = []
    for block in content:
        text = block.get("text", "").strip()
        if text:
            text_parts.append(text)

    raw_text = "\n".join(text_parts).strip()
    if not raw_text:
        raise ValueError("Bedrock returned empty topic selection content")

    parsed = json.loads(extract_json_object(raw_text))
    topics = parsed.get("topics", [])

    if not topics:
        raise ValueError("Bedrock returned no selected topics")

    normalized_topics = []
    for item in topics[:limit]:
        label = (item.get("label") or "").strip()
        if not label:
            continue

        normalized_topics.append({
            "label": label,
            "source_candidates": item.get("source_candidates", []),
            "why": item.get("why", "")
        })

    if not normalized_topics:
        raise ValueError("No valid normalized topics returned by Bedrock")

    return normalized_topics


def build_bedrock_prompt(transcript_text, selected_topics, topic_summaries):
    topic_block = "\n".join(
        f"- {topic['label']}"
        for topic in selected_topics
    )

    topic_summary_block = "\n\n".join(
        f"Theme: {item['topic']}\nShort summary: {item['summary']}"
        for item in topic_summaries
    )

    return f"""
You are creating detailed study notes for a college lecture.

The lecture has already been analyzed and the main themes were identified.

Normalized lecture themes:
{topic_block}

Short summaries of those themes:
{topic_summary_block}

Using the full lecture transcript, write a thorough lecture summary for a student.

Your response must include these sections in order:

1. Overall Summary
2. Main Themes and Details
3. Relationships Across Themes
4. Key Takeaways

Instructions:
- Focus on academic content and substantive lecture themes
- Do not over-emphasize logistics, filming notes, scheduling details, or casual filler
- Be detailed, organized, accurate, and useful for studying
- Do not invent details not supported by the transcript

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
    label = topic["label"]
    source_candidates = ", ".join(topic.get("source_candidates", []))

    return f"""
You are helping create study notes for a college lecture.

Normalized lecture theme:
{label}

Original candidate phrases related to this theme:
{source_candidates}

Using the lecture transcript below, write a short summary of this theme.
Keep it to 3-5 sentences.
Focus on what the lecture says about this specific theme.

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

            topic_candidates = extract_ranked_topic_candidates(transcript_text)
            save_ranked_topics_to_s3(job_id, topic_candidates)

            try:
                selected_topics = select_best_topics_with_bedrock(
                    transcript_text,
                    topic_candidates,
                    limit=TOP_TOPIC_COUNT
                )
            except Exception:
                logger.exception("Bedrock topic selection failed, falling back to top candidates")
                selected_topics = [
                    {
                        "label": item["text"],
                        "source_candidates": [item["text"]],
                        "why": "Fallback from ranked Comprehend candidates"
                    }
                    for item in topic_candidates[:TOP_TOPIC_COUNT]
                ]

            topic_labels = [item["label"] for item in selected_topics]

            table.update_item(
                Key={
                    "UserID": user_id,
                    "JobID": job_id
                },
                UpdateExpression="""
                    SET #status = :status,
                        topics = :topics,
                        normalizedTopics = :normalized_topics,
                        updatedAt = :updated_at
                """,
                ExpressionAttributeNames={
                    "#status": "Status"
                },
                ExpressionAttributeValues={
                    ":status": "SUMMARIZING",
                    ":topics": topic_labels,
                    ":normalized_topics": selected_topics,
                    ":updated_at": now_iso()
                }
            )

            topic_summaries = []

            for idx, topic in enumerate(selected_topics, start=1):
                topic_summary = generate_topic_summary(topic, transcript_text)
                s3_keys = save_topic_summary_to_s3(job_id, idx, topic["label"], topic_summary)

                topic_summaries.append({
                    "topic": topic["label"],
                    "summary": topic_summary,
                    "summaryKey": s3_keys["summaryKey"],
                    "metadataKey": s3_keys["metadataKey"],
                    "sourceCandidates": topic.get("source_candidates", []),
                    "why": topic.get("why", "")
                })

            # Step 6: run Bedrock for the final lecture summary using topics + topic summaries + full transcript.
            summary_text = generate_summary(transcript_text, selected_topics, topic_summaries)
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