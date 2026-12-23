import base64
import hashlib
import secrets


def new_verifier() -> str:
    return secrets.token_urlsafe(64)  # 86 chars, within RFC 7636's 43-128


def challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
