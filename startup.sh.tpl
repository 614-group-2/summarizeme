#!/bin/bash
echo "DEBUG: Start time $(date)" >> /var/log/summarizeme-startup.log

echo "API_URL=${api_url}" >> /etc/environment
echo "BUCKET_NAME=${bucket_name}" >> /etc/environment
export BUCKET_NAME="${bucket_name}"
echo "TABLE_NAME=${table_name}" >> /etc/environment
export TABLE_NAME="${table_name}"
export API_URL="${api_url}"
echo "DEBUG: API_URL is ${api_url}" >> /var/log/summarizeme-startup.log
echo "DEBUG: BUCKET_NAME is ${bucket_name}" >> /var/log/summarizeme-startup.log
echo "DEBUG: TABLE_NAME is ${table_name}" >> /var/log/summarizeme-startup.log
echo "AWS_DEFAULT_REGION=us-east-1" >> /etc/environment
export AWS_DEFAULT_REGION="us-east-1"


echo "COGNITO_DOMAIN=${cognito_domain}" >> /etc/environment
echo "COGNITO_CLIENT_ID=${cognito_client_id}" >> /etc/environment
echo "COGNITO_USER_POOL_ID=${cognito_user_pool_id}" >> /etc/environment
export COGNITO_DOMAIN="${cognito_domain}"
export COGNITO_CLIENT_ID="${cognito_client_id}"
export COGNITO_USER_POOL_ID="${cognito_user_pool_id}"
# echo y | sudo yum install git

echo ${gh_token}

# clone repo and cd to flask
git clone -b feature/upload-options https://x-access-token:${gh_token}@github.com/614-group-2/summarizeme.git
cd summarizeme

# git pull

cd flask-app

# start a venv, and install requirements
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

echo "DEBUG: End time $(date)" >> /var/log/summarizeme-startup.log

# start the app
python3 app.py
