output "api_gateway_invoke_url" {
  description = "Full invoke URL for the /process endpoint"
  value       = "${aws_api_gateway_stage.api.invoke_url}${aws_api_gateway_resource.process.path}"
}

output "api_gateway_get_job_url_pattern" {
  description = "Invoke URL for GET /jobs/{userId}/{jobId} (append path segments)"
  value       = "${aws_api_gateway_stage.api.invoke_url}${aws_api_gateway_resource.jobs_job_id.path}"
}

output "api_gateway_id" {
  description = "REST API ID"
  value       = aws_api_gateway_rest_api.summarizeme.id
}

output "ec2_public_ip" {
  value = aws_instance.flask_server.public_ip
}

output "user_pool_id" {
  value = aws_cognito_user_pool.main.id
}

output "client_id" {
  value = aws_cognito_user_pool_client.client.id
}

output "cognito_domain" {
  value = aws_cognito_user_pool_domain.main.domain
}

