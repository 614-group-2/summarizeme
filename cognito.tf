resource "aws_cognito_user_pool" "main" {
  name = "summarizeme-user-pool"

  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]

  password_policy {
    minimum_length    = 8
    require_lowercase = true
    require_uppercase = true
    require_numbers   = true
    require_symbols   = false
  }

  schema {
    attribute_data_type = "String"
    name                = "email"
    required            = true
    mutable             = false
  }

  verification_message_template {
    default_email_option = "CONFIRM_WITH_CODE"
  }
}

resource "aws_cognito_user_pool_client" "client" {
  name         = "client"
  user_pool_id = aws_cognito_user_pool.main.id

  generate_secret = false
  callback_urls = [
    "http://${aws_instance.flask_server.public_ip}/callback"
  ]
  logout_urls = [
    "http://${aws_instance.flask_server.public_ip}/"
  ]
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_scopes                 = ["openid", "email", "profile"]

  explicit_auth_flows = [
    "ALLOW_USER_PASSWORD_AUTH",
    "ALLOW_REFRESH_TOKEN_AUTH",
    "ALLOW_USER_SRP_AUTH"
  ]
  prevent_user_existence_errors = "ENABLED"
}

resource "aws_cognito_user_group" "admin" {
  user_pool_id = aws_cognito_user_pool.main.id
  name         = "admin"
  description  = "Admin users"
  precedence   = 1
}

resource "aws_cognito_user_group" "user" {
  user_pool_id = aws_cognito_user_pool.main.id
  name         = "user"
  description  = "Regular users"
  precedence   = 2
}

resource "aws_cognito_user_pool_domain" "main" {
  domain       = "summarizeme-${random_id.app_bucket_suffix.hex}" # use bucket suffix for uniqueness
  user_pool_id = aws_cognito_user_pool.main.id
}
