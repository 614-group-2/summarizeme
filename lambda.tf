# =============================================================
# Lambda Function - SummarizeMe Lecture Processing
# =============================================================
# This Lambda function handles the lecture processing pipeline.
# For Check-in #1, it's a placeholder that returns a JSON response.
# The plan later is to have it wired up to S3 triggers and call
# Transcribe, Comprehend, Bedrock, and Polly.
# =============================================================

# Setting up IAM Role

resource "aws_iam_role" "lambda_role" {
  name = "summarizeme-lambda-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Action = "sts:AssumeRole"
        Effect = "Allow"
        Principal = {
          Service = "lambda.amazonaws.com"
        }
      }
    ]
  })

  tags = {
    Project = "SummarizeMe"
    Env = var.env
  }
}

# Lets Lambda write logs to debug in CloudWatch.

resource "aws_iam_role_policy_attachment" "lambda_basic_execution" {
  role = aws_iam_role.lambda_role.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}


# Additional permissions so Lambda can:
# - start/check AWS Transcribe jobs
# - update DynamoDB job state
# - read/write files in S3

resource "aws_iam_role_policy" "lambda_app_policy" {
  name = "summarizeme-lambda-app-policy"
  role = aws_iam_role.lambda_role.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "transcribe:StartTranscriptionJob",
          "transcribe:GetTranscriptionJob"
        ]
        Resource = "*"
      },
      {
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem"
        ]
        Resource = aws_dynamodb_table.lectures.arn
      },
      {
        Effect = "Allow"
        Action = [
          "s3:GetObject",
          "s3:PutObject",
          "s3:ListBucket"
        ]
        Resource = [
          aws_s3_bucket.app_storage.arn,
          "${aws_s3_bucket.app_storage.arn}/*"
        ]
      },
      {
        Effect = "Allow"
        Action = [
          "comprehend:DetectKeyPhrases"
        ]
        Resource = "*"
      },
      {
        Effect = "Allow"
        Action = [
          "bedrock:InvokeModel"
        ]
        Resource = "*"
      },
      {
        Effect = "Allow"
        Action = [
          "polly:SynthesizeSpeech"
        ]
        Resource = "*"
      }
    ]
  })
}

# Creates the log group ahead of time so Terraform manages it. For CloudWatch

resource "aws_cloudwatch_log_group" "lambda_logs" {
  name = "/aws/lambda/summarizeme-process-lecture"
  retention_in_days = 7

  tags = {
    Project = "SummarizeMe"
    Env = var.env
  }
}

# Separate log group for the Transcribe completion Lambda

resource "aws_cloudwatch_log_group" "lambda_completion_logs" {
  name = "/aws/lambda/summarizeme-handle-transcribe-completion"
  retention_in_days = 7

  tags = {
    Project = "SummarizeMe"
    Env = var.env
  }
}

# Automatically zipping file to upload to Lambda as Terraform needs a zip file.

data "archive_file" "lambda_zip" {
  type = "zip"
  source_file = "${path.module}/lambda/process_lecture.py"
  output_path = "${path.module}/lambda/process_lecture.zip"
}

# Zip file for completion handler Lambda

data "archive_file" "lambda_completion_zip" {
  type = "zip"
  source_file = "${path.module}/lambda/handle_transcribe_completion.py"
  output_path = "${path.module}/lambda/handle_transcribe_completion.zip"
}

data "archive_file" "lambda_get_job_zip" {
  type        = "zip"
  source_file = "${path.module}/lambda/get_lecture_job.py"
  output_path = "${path.module}/lambda/get_lecture_job.zip"
}

resource "aws_cloudwatch_log_group" "lambda_get_job_logs" {
  name              = "/aws/lambda/summarizeme-get-lecture-job"
  retention_in_days = 7

  tags = {
    Project = "SummarizeMe"
    Env     = var.env
  }
}

resource "aws_lambda_function" "get_lecture_job" {
  filename         = data.archive_file.lambda_get_job_zip.output_path
  function_name    = "summarizeme-get-lecture-job"
  role             = aws_iam_role.lambda_role.arn
  handler          = "get_lecture_job.handler"
  source_code_hash = data.archive_file.lambda_get_job_zip.output_base64sha256
  runtime          = "python3.12"
  timeout          = 10
  memory_size      = 128

  environment {
    variables = {
      LECTURES_TABLE = aws_dynamodb_table.lectures.name
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.lambda_get_job_logs
  ]

  tags = {
    Project = "SummarizeMe"
    Env     = var.env
  }
}

# Lamda Function

resource "aws_lambda_function" "process_lecture" {
  filename = data.archive_file.lambda_zip.output_path
  function_name = "summarizeme-process-lecture"
  role = aws_iam_role.lambda_role.arn
  handler  = "process_lecture.handler"
  source_code_hash = data.archive_file.lambda_zip.output_base64sha256
  runtime = "python3.12"
  timeout = 30
  memory_size = 128

  environment {
    variables = {
      LECTURES_TABLE           = aws_dynamodb_table.lectures.name
      LECTURES_BUCKET          = aws_s3_bucket.app_storage.bucket
      TRANSCRIPT_OUTPUT_BUCKET = aws_s3_bucket.app_storage.bucket
      TRANSCRIPT_OUTPUT_PREFIX = "transcripts/"
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.lambda_logs
  ]

  tags = {
    Project = "SummarizeMe"
    Env = var.env
  }
}

# =============================================================
# Lambda Function - Handle AWS Transcribe Completion
# =============================================================
# This Lambda runs after Transcribe finishes or fails.
# It updates DynamoDB with the final job state and transcript location.
# =============================================================

resource "aws_lambda_function" "handle_transcribe_completion" {
  filename = data.archive_file.lambda_completion_zip.output_path
  function_name = "summarizeme-handle-transcribe-completion"
  role = aws_iam_role.lambda_role.arn
  handler = "handle_transcribe_completion.handler"
  source_code_hash = data.archive_file.lambda_completion_zip.output_base64sha256
  runtime = "python3.12"
  timeout = 300
  memory_size = 512


  environment {
    variables = {
      LECTURES_TABLE           = aws_dynamodb_table.lectures.name
      TRANSCRIPT_OUTPUT_BUCKET = aws_s3_bucket.app_storage.bucket
      TRANSCRIPT_OUTPUT_PREFIX = "transcripts/"
      SUMMARY_OUTPUT_PREFIX    = "summaries/"
      POLLY_OUTPUT_PREFIX      = "tts/"
      BEDROCK_MODEL_ID         = "amazon.nova-lite-v1:0"
      POLLY_VOICE_ID           = "Joanna"
      TOP_TOPIC_COUNT          = "5"
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.lambda_completion_logs
  ]

  tags = {
    Project = "SummarizeMe"
    Env = var.env
  }
}

# =============================================================
# EventBridge Rule - Listen for AWS Transcribe Job Completion
# =============================================================
# This captures COMPLETED and FAILED events from AWS Transcribe
# and sends them to the completion Lambda.
# =============================================================

resource "aws_cloudwatch_event_rule" "transcribe_job_state_change" {
  name = "summarizeme-transcribe-job-state-change"
  description = "Trigger Lambda when Transcribe job completes or fails"

  event_pattern = jsonencode({
    source = ["aws.transcribe"]
    "detail-type" = ["Transcribe Job State Change"]
    detail = {
      TranscriptionJobStatus = ["COMPLETED", "FAILED"]
    }
  })
}

resource "aws_cloudwatch_event_target" "transcribe_completion_target" {
  rule = aws_cloudwatch_event_rule.transcribe_job_state_change.name
  target_id = "HandleTranscribeCompletionLambda"
  arn = aws_lambda_function.handle_transcribe_completion.arn
}

resource "aws_lambda_permission" "allow_eventbridge_to_invoke_completion_lambda" {
  statement_id = "AllowEventBridgeInvokeCompletionLambda"
  action = "lambda:InvokeFunction"
  function_name = aws_lambda_function.handle_transcribe_completion.function_name
  principal = "events.amazonaws.com"
  source_arn = aws_cloudwatch_event_rule.transcribe_job_state_change.arn
}
