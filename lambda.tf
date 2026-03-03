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

# Creates the log group ahead of time so Terraform manages it. For CloudWatch

resource "aws_cloudwatch_log_group" "lambda_logs" {
  name = "/aws/lambda/summarizeme-process-lecture"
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

  tags = {
    Project = "SummarizeMe"
    Env = var.env
  }
}
