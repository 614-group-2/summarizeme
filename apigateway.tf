# Create the REST API that serves as the entry point for the backend.

resource "aws_api_gateway_rest_api" "summarizeme" {
  name        = "summarizeme-api"
  description = "REST API for the SummarizeMe lecture processing pipeline"

  tags = {
    Project = "SummarizeMe"
    Env     = var.env
  }
}

# Define the /process resource path that clients will call.

resource "aws_api_gateway_resource" "process" {
  rest_api_id = aws_api_gateway_rest_api.summarizeme.id
  parent_id   = aws_api_gateway_rest_api.summarizeme.root_resource_id
  path_part   = "process"
}

# Set up POST method on /process. No auth for now, can add Cognito later.

resource "aws_api_gateway_method" "process_post" {
  rest_api_id   = aws_api_gateway_rest_api.summarizeme.id
  resource_id   = aws_api_gateway_resource.process.id
  http_method   = "POST"
  authorization = "NONE"
}

# Wire up the POST method to invoke the Lambda using proxy integration.
# AWS_PROXY passes the full request to Lambda and returns its response directly.

resource "aws_api_gateway_integration" "lambda" {
  rest_api_id             = aws_api_gateway_rest_api.summarizeme.id
  resource_id             = aws_api_gateway_resource.process.id
  http_method             = aws_api_gateway_method.process_post.http_method
  integration_http_method = "POST"
  type                    = "AWS_PROXY"
  uri                     = aws_lambda_function.process_lecture.invoke_arn
}

# Give API Gateway permission to invoke the Lambda function.

resource "aws_lambda_permission" "apigw" {
  statement_id  = "AllowAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.process_lecture.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.summarizeme.execution_arn}/*/${aws_api_gateway_method.process_post.http_method}${aws_api_gateway_resource.process.path}"
}

# Deploy the API. Uses a hash trigger so it redeploys when config changes.

resource "aws_api_gateway_deployment" "api" {
  rest_api_id = aws_api_gateway_rest_api.summarizeme.id

  triggers = {
    redeployment = sha1(jsonencode([
      aws_api_gateway_resource.process.id,
      aws_api_gateway_method.process_post.id,
      aws_api_gateway_integration.lambda.id,
    ]))
  }

  lifecycle {
    create_before_destroy = true
  }
}

# Create the stage (dev, prod, etc.) based on the env variable.

resource "aws_api_gateway_stage" "api" {
  deployment_id = aws_api_gateway_deployment.api.id
  rest_api_id   = aws_api_gateway_rest_api.summarizeme.id
  stage_name    = var.env

  tags = {
    Project = "SummarizeMe"
    Env     = var.env
  }
}








