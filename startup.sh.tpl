#!/bin/bash
echo "API_URL=${api_url}" >> /etc/environment
export API_URL="${api_url}"

echo y | sudo yum install git

echo ${gh_token}

# clone repo and cd to flask
git clone https://x-access-token:${gh_token}@github.com/614-group-2/summarizeme.git

cd summarizeme

# TODO: remove this line before merge
git checkout connect-ec2
git pull

cd flask-app

# start a venv, and install requirements
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# start the app
python3 app.py
