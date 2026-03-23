output "api_gateway_invoke_url" {
  description = "Full invoke URL for the /process endpoint"
  value       = "${aws_api_gateway_stage.api.invoke_url}${aws_api_gateway_resource.process.path}"
}

output "api_gateway_id" {
  description = "REST API ID"
  value       = aws_api_gateway_rest_api.summarizeme.id
}

output "ec2_public_ip" {
  value = aws_instance.flask_server.public_ip
}

