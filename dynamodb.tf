resource "aws_dynamodb_table" "lectures" {
  name         = "SummarizeMe-Lectures"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "UserID"
  range_key    = "JobID"

  attribute {
    name = "UserID"
    type = "S"
  }

  attribute {
    name = "JobID"
    type = "S"
  }

  tags = {
    Project = "SummarizeMe"
    Env     = var.env
  }
}