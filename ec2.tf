
# Allow HTTP traffic from the internet
resource "aws_security_group" "allow_http" {
  name        = "allow_http"
  description = "Allow HTTP inbound traffic"

  # Ingress rule for SSH access (port 22)
  ingress {
    from_port = 22
    to_port   = 22
    protocol  = "tcp"

    cidr_blocks = ["0.0.0.0/0"]
    description = "Allow SSH inbound traffic"
  }

  ingress {
    description = "HTTP from anywhere"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"] # Open to public
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# EC2 instance resource definition
resource "aws_instance" "flask_server" {
  ami                         = data.aws_ami.amazonlinux.id # Use the AMI ID from the data source
  instance_type               = var.instance_type           # Use the instance type from variables
  key_name                    = var.ec2_key_name            # Specify the SSH key pair name
  iam_instance_profile        = aws_iam_instance_profile.ec2_profile.name
  associate_public_ip_address = false
  user_data = templatefile("./startup.sh.tpl", {
    api_url              = aws_api_gateway_stage.api.invoke_url
    gh_token             = var.gh_token
    bucket_name          = aws_s3_bucket.app_storage.bucket
    table_name           = aws_dynamodb_table.lectures.name
    cognito_domain       = aws_cognito_user_pool_domain.main.domain
    cognito_client_id    = aws_cognito_user_pool_client.client.id
    cognito_user_pool_id = aws_cognito_user_pool.main.id
  })

  vpc_security_group_ids = [aws_security_group.allow_http.id]

  # Add tags to the EC2 instance for identification
  tags = {
    Name = "summarizeme-app-${var.env}"
  }
}

# IAM role for EC2 to access S3 and DynamoDB
resource "aws_iam_role" "ec2_role" {
  name = "summarizeme-ec2-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action = "sts:AssumeRole"
      Effect = "Allow"
      Principal = {
        Service = "ec2.amazonaws.com"
      }
    }]
  })
}

resource "aws_iam_role_policy" "ec2_app_policy" {
  name = "summarizeme-ec2-app-policy"
  role = aws_iam_role.ec2_role.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:GetObject"]
        Resource = "${aws_s3_bucket.app_storage.arn}/*"
      },
      {
        Effect = "Allow"
        Action = [
          "cognito-idp:SignUp",
          "cognito-idp:ConfirmSignUp",
          "cognito-idp:InitiateAuth",
          "cognito-idp:RespondToAuthChallenge",
          "cognito-idp:AdminConfirmSignUp"
        ]
        Resource = "*"
      },
      {
        Effect   = "Allow"
        Action   = ["dynamodb:PutItem", "dynamodb:Query", "dynamodb:GetItem", "dynamodb:UpdateItem"]
        Resource = aws_dynamodb_table.lectures.arn
      },
      {
        Effect = "Allow"
        Action = [
          "logs:CreateLogGroup",
          "logs:CreateLogStream",
          "logs:PutLogEvents",
          "logs:DescribeLogStreams"
        ]
        Resource = "*"
      }
    ]
  })
}

resource "aws_iam_instance_profile" "ec2_profile" {
  name = "summarizeme-ec2-profile"
  role = aws_iam_role.ec2_role.name
}

resource "aws_cloudwatch_log_group" "app" {
  name              = "/summarizeme/flask-app"
  retention_in_days = 14
}

