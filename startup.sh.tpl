#!/bin/bash
echo "API_URL=${api_url}" >> /etc/environment
export API_URL="${api_url}"

echo y | sudo yum install git

# clone repo and cd to flask
git clone https://${git_username}:${gh_token}@github.com/614-group-2/summarizeme.git
cd summarizeme/flask-app

# start a venv, and install requirements
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
deactivate
# start the app
# python3 app.py
