# Variable definition for EC2 instance type
variable "instance_type" {
  type        = string
  description = "Instance type for the EC2 instance"
  default     = "t2.micro"  # Default to t2.micro if no value is provided
}

variable "aws_region" {
    type = string
  }

variable "ec2_key_name" {
    type = string
  }

variable "gh_token" {
    type = string
  }

variable "env" {
  type        = string
  default     = "dev"
  description = "Deployment environment"
}

# TODO(Cognito): Set this after creating aws_cognito_user_pool (or pass via tfvars) so API Gateway uses COGNITO_USER_POOLS instead of NONE.
variable "cognito_user_pool_arn" {
  type        = string
  default     = ""
  description = "Cognito User Pool ARN for API Gateway COGNITO_USER_POOLS authorizer; leave empty to use NONE auth until Cognito exists"
}

variable "alert_emails" {
  type        = list(string)
  description = "Email addresses linked to SNS alarms, confirm the AWS subscription to work. Use [] to skip."
  sensitive   = true
  default     = []
}
