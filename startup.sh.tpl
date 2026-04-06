#!/bin/bash
echo "API_URL=${api_url}" >> /etc/environment
echo "BUCKET_NAME=${bucket_name}" >> /etc/environment
export BUCKET_NAME="${bucket_name}"
echo "TABLE_NAME=${table_name}" >> /etc/environment
export TABLE_NAME="${table_name}"
export API_URL="${api_url}"
# TODO(Cognito): Export API_GATEWAY_AUTHORIZATION_TOKEN (or fetch from SSM/Secrets Manager) once Cognito login issues tokens for the Flask app.
echo "DEBUG: API_URL is ${api_url}" >> /var/log/summarizeme-startup.log
echo "DEBUG: BUCKET_NAME is ${bucket_name}" >> /var/log/summarizeme-startup.log
echo "DEBUG: TABLE_NAME is ${table_name}" >> /var/log/summarizeme-startup.log
echo "AWS_DEFAULT_REGION=us-east-1" >> /etc/environment
export AWS_DEFAULT_REGION="us-east-1"

echo y | sudo yum install git

echo ${gh_token}

# clone repo and cd to flask
git clone --branch feature/ai-services-testing --single-branch https://x-access-token:${{ github.token }}@github.com/614-group-2/summarizeme.git summarizeme

cd summarizeme

git pull

cd flask-app

# start a venv, and install requirements
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# start the app
python3 app.py
