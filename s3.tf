
# S3 bucket must be globally unique to avoid conflicts with other AWS accounts. 

resource "random_id" "app_bucket_suffix" {
    byte_length = 4
}

# Create the Application S3 bucket

resource "aws_s3_bucket" "app_storage" {
    bucket = "summarizeme-${var.env}-app-${random_id.app_bucket_suffix.hex}"
    force_destroy = true

    tags = {
        Project = "summarizeme"
        Env = var.env
    }
}

# Make sure the bucket is private
# Blocks all public access to the bucket
# Users will access files through our backend services

resource "aws_s3_bucket_public_access_block" "app_storage" {
  bucket = aws_s3_bucket.app_storage.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Enables versioning

resource "aws_s3_bucket_versioning" "app_storage" {
  bucket = aws_s3_bucket.app_storage.id

  versioning_configuration {
    status = "Enabled"
  }
}

# Enabled default encryption

resource "aws_s3_bucket_server_side_encryption_configuration" "app_storage" {
  bucket = aws_s3_bucket.app_storage.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_cors_configuration" "app_storage" {
  bucket = aws_s3_bucket.app_storage.id

  cors_rule {
    allowed_headers = ["*"]
    allowed_methods = ["PUT", "POST", "GET"]
    allowed_origins = ["*"]
    max_age_seconds = 3000
  }
}