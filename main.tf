# Provider Configuration
# Specifies the AWS provider and region for Terraform to manage resources in.
provider "aws" {
  region = var.aws_region
}

terraform {
  backend "s3" { }
}
