import json
import logging
import os
from decimal import Decimal

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

dynamodb = boto3.resource("dynamodb")
TABLE_NAME = os.environ["LECTURES_TABLE"]
table = dynamodb.Table(TABLE_NAME)


def _serialize_item(item):
    """Convert DynamoDB item (including Decimals) to JSON-serializable dict."""
    out = {}
    for k, v in item.items():
        if isinstance(v, Decimal):
            if v % 1 == 0:
                out[k] = int(v)
            else:
                out[k] = float(v)
        elif isinstance(v, dict):
            out[k] = _serialize_item(v)
        elif isinstance(v, list):
            out[k] = [
                _serialize_item(x) if isinstance(x, dict) else float(x) if isinstance(x, Decimal) else x
                for x in v
            ]
        else:
            out[k] = v
    return out


def build_response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def handler(event, context):
    params = event.get("pathParameters") or {}
    user_id = params.get("userId")
    job_id = params.get("jobId")

    if not user_id or not job_id:
        logger.warning("Missing userId or jobId in path")
        return build_response(400, {"message": "Missing userId or jobId", "project": "SummarizeMe"})

    try:
        resp = table.get_item(Key={"UserID": user_id, "JobID": job_id})
        item = resp.get("Item")
        if not item:
            return build_response(404, {"message": "Job not found", "project": "SummarizeMe"})

        return build_response(200, _serialize_item(item))
    except Exception as e:
        logger.exception("Failed to get lecture job")
        return build_response(
            500,
            {"message": "Internal server error", "project": "SummarizeMe", "error": str(e)},
        )
