
# Allow HTTP traffic from the internet
resource "aws_security_group" "allow_http" {
  name        = "allow_http"
  description = "Allow HTTP inbound traffic"

  # Ingress rule for SSH access (port 22)
  ingress {
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"

    cidr_blocks = ["0.0.0.0/0"] 
    description = "Allow SSH inbound traffic" 
  }

  ingress {
    description = "HTTP from anywhere"
    from_port   = 5000
    to_port     = 5000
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
    ami           = data.aws_ami.amazonlinux.id  # Use the AMI ID from the data source
    instance_type = var.instance_type            # Use the instance type from variables
    key_name      = var.ec2_key_name          # Specify the SSH key pair name
    user_data = templatefile("./startup.sh.tpl", {
      api_url = aws_api_gateway_stage.api.invoke_url,
      git_username = var.git_username,
      gh_token = var.gh_token
  })

    vpc_security_group_ids = [aws_security_group.allow_http.id]
  
    # Add tags to the EC2 instance for identification
    tags = {
      Name = "summarizeme-app-${var.env}"
  }                  
}
