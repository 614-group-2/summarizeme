# Create the REST API that serves as the entry point for the backend.

# TODO(Cognito): When cognito_user_pool_arn is set, consider authorizer scopes / token validation (e.g. app client) and API Gateway CORS if browsers call these URLs directly.
locals {
  api_auth_type     = var.cognito_user_pool_arn != "" ? "COGNITO_USER_POOLS" : "NONE"
  api_authorizer_id = var.cognito_user_pool_arn != "" ? aws_api_gateway_authorizer.cognito[0].id : null
}

resource "aws_api_gateway_rest_api" "summarizeme" {
  name        = "summarizeme-api"
  description = "REST API for the SummarizeMe lecture processing pipeline"

  tags = {
    Project = "SummarizeMe"
    Env     = var.env
  }
}

# Optional Cognito authorizer (enabled when cognito_user_pool_arn is set).
# TODO(Cognito): Add aws_cognito_user_pool (and app client) resources here or in a separate module; wire ARN into var.cognito_user_pool_arn.

resource "aws_api_gateway_authorizer" "cognito" {
  count = var.cognito_user_pool_arn != "" ? 1 : 0

  name          = "summarizeme-cognito"
  rest_api_id   = aws_api_gateway_rest_api.summarizeme.id
  type          = "COGNITO_USER_POOLS"
  provider_arns = [var.cognito_user_pool_arn]
}

# --- /process (POST -> process_lecture Lambda) ---

resource "aws_api_gateway_resource" "process" {
  rest_api_id = aws_api_gateway_rest_api.summarizeme.id
  parent_id   = aws_api_gateway_rest_api.summarizeme.root_resource_id
  path_part   = "process"
}

resource "aws_api_gateway_method" "process_post" {
  rest_api_id   = aws_api_gateway_rest_api.summarizeme.id
  resource_id   = aws_api_gateway_resource.process.id
  http_method   = "POST"
  authorization = local.api_auth_type
  authorizer_id = local.api_authorizer_id
}

resource "aws_api_gateway_integration" "lambda" {
  rest_api_id             = aws_api_gateway_rest_api.summarizeme.id
  resource_id             = aws_api_gateway_resource.process.id
  http_method             = aws_api_gateway_method.process_post.http_method
  integration_http_method = "POST"
  type                    = "AWS_PROXY"
  uri                     = aws_lambda_function.process_lecture.invoke_arn
}

# --- /jobs/{userId}/{jobId} (GET -> get_lecture_job Lambda) ---

resource "aws_api_gateway_resource" "jobs" {
  rest_api_id = aws_api_gateway_rest_api.summarizeme.id
  parent_id   = aws_api_gateway_rest_api.summarizeme.root_resource_id
  path_part   = "jobs"
}

resource "aws_api_gateway_resource" "jobs_user_id" {
  rest_api_id = aws_api_gateway_rest_api.summarizeme.id
  parent_id   = aws_api_gateway_resource.jobs.id
  path_part   = "{userId}"
}

resource "aws_api_gateway_resource" "jobs_job_id" {
  rest_api_id = aws_api_gateway_rest_api.summarizeme.id
  parent_id   = aws_api_gateway_resource.jobs_user_id.id
  path_part   = "{jobId}"
}

resource "aws_api_gateway_method" "jobs_get" {
  rest_api_id   = aws_api_gateway_rest_api.summarizeme.id
  resource_id   = aws_api_gateway_resource.jobs_job_id.id
  http_method   = "GET"
  authorization = local.api_auth_type
  authorizer_id = local.api_authorizer_id
}

resource "aws_api_gateway_integration" "get_job_lambda" {
  rest_api_id             = aws_api_gateway_rest_api.summarizeme.id
  resource_id             = aws_api_gateway_resource.jobs_job_id.id
  http_method             = aws_api_gateway_method.jobs_get.http_method
  integration_http_method = "POST"
  type                    = "AWS_PROXY"
  uri                     = aws_lambda_function.get_lecture_job.invoke_arn
}

# Give API Gateway permission to invoke the Lambda functions.

resource "aws_lambda_permission" "apigw_process" {
  statement_id  = "AllowAPIGatewayInvokeProcess"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.process_lecture.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.summarizeme.execution_arn}/*/*"
}

resource "aws_lambda_permission" "apigw_get_job" {
  statement_id  = "AllowAPIGatewayInvokeGetJob"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.get_lecture_job.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.summarizeme.execution_arn}/*/*"
}

# Deploy the API. Uses a hash trigger so it redeploys when config changes.

resource "aws_api_gateway_deployment" "api" {
  rest_api_id = aws_api_gateway_rest_api.summarizeme.id

  triggers = {
    redeployment = sha1(jsonencode([
      aws_api_gateway_resource.process.id,
      aws_api_gateway_method.process_post.id,
      aws_api_gateway_integration.lambda.id,
      aws_api_gateway_resource.jobs.id,
      aws_api_gateway_resource.jobs_user_id.id,
      aws_api_gateway_resource.jobs_job_id.id,
      aws_api_gateway_method.jobs_get.id,
      aws_api_gateway_integration.get_job_lambda.id,
      var.cognito_user_pool_arn,
    ]))
  }

  lifecycle {
    create_before_destroy = true
  }
}

# Create the stage (dev, prod, etc.) based on the env variable.

resource "aws_api_gateway_stage" "api" {
  deployment_id = aws_api_gateway_deployment.api.id
  rest_api_id     = aws_api_gateway_rest_api.summarizeme.id
  stage_name      = var.env

  tags = {
    Project = "SummarizeMe"
    Env     = var.env
  }
}
