import os
import requests
from jose import jwt

COGNITO_DOMAIN = os.environ.get("COGNITO_DOMAIN","")
COGNITO_DOMAIN = f"https://{COGNITO_DOMAIN}.auth.us-east-1.amazoncognito.com"

CLIENT_ID = os.environ.get("CLIENT_ID","")
USER_POOL_ID = os.environ.get("USER_POOL_ID","")

# route cognito will come back to.
REDIRECT_URI = "http://localhost:80/callback"

# grab public keys from AWS for cognito token verification
JWKS_URL = f"https://cognito-idp.us-east-1.amazonaws.com/{USER_POOL_ID}/.well-known/jwks.json"
jwks = requests.get(JWKS_URL).json()

def verify_token(token):
    headers = jwt.get_unverified_header(token)
    key = next(k for k in jwks["keys"] if k["kid"] == headers["kid"])

    return jwt.decode(
        token,
        key,
        algorithms=["RS256"],
        audience="<client_id>",
        issuer="https://cognito-idp.us-east-1.amazonaws.com/<user_pool_id>"
    )

