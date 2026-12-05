from functools import lru_cache
import os

from flask import request
from google.auth.exceptions import GoogleAuthError
from google.auth.identity_pool import Credentials, SubjectTokenSupplier


class VercelToken(SubjectTokenSupplier):
    def __init__(self, value):
        self.value = value

    def get_subject_token(self, context, auth_request):
        return self.value


def request_token():
    token = request.headers.get("X-Vercel-OIDC-Token") or os.environ.get("VERCEL_OIDC_TOKEN")
    if not token:
        raise GoogleAuthError("Vercel workload identity is unavailable.")
    return token


@lru_cache(maxsize=6)
def workload_credentials(audience, token, scope):
    return Credentials(
        audience=audience,
        subject_token_type="urn:ietf:params:oauth:token-type:jwt",
        token_url="https://sts.googleapis.com/v1/token",
        scopes=[scope],
        subject_token_supplier=VercelToken(token),
    )
