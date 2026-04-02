import os
import requests
from jose import jwt
from flask import request

COGNITO_DOMAIN = os.environ.get("COGNITO_DOMAIN","")
COGNITO_DOMAIN = f"https://{COGNITO_DOMAIN}.auth.us-east-1.amazoncognito.com"

CLIENT_ID = os.environ.get("COGNITO_CLIENT_ID","")
USER_POOL_ID = os.environ.get("COGNITO_USER_POOL_ID","")

# route cognito will come back to.
EC2_IP = os.environ.get("EC2_IP","")
REDIRECT_URI = f"http://{EC2_IP}/callback"

# grab public keys from AWS for cognito token verification once on startup
JWKS_URL = f"https://cognito-idp.us-east-1.amazonaws.com/{USER_POOL_ID}/.well-known/jwks.json"
jwks = requests.get(JWKS_URL).json()

def verify_token(token):
    headers = jwt.get_unverified_header(token)
    key = next(k for k in jwks["keys"] if k["kid"] == headers["kid"])

    # will throw an exception if token is invalid, need to catch it and route to login everywhere
    return jwt.decode(
        token,
        key,
        algorithms=["RS256"],
        audience=f"{CLIENT_ID}",
        issuer=f"https://cognito-idp.us-east-1.amazonaws.com/{USER_POOL_ID}"
    )

def is_logged_in():
    token = request.cookies.get("id_token")
    if not token:
        return False
    try:
        verify_token(token)
        return True
    except:
        return False


