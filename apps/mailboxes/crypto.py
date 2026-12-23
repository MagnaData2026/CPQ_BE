"""Token encryption at rest.

Every token is encrypted with an *encryption context* binding the ciphertext to one company and one mailbox row.
A blob copied to another row (or tenant) will not decrypt, in KMS (the context is checked server-side) and in the
local backend (the context is AES-GCM associated data).

Blob format: 2-byte backend tag + payload.   ``K1`` = AWS KMS ciphertext   ``L1`` = nonce(12) + AES-256-GCM ciphertext
"""

from __future__ import annotations

import base64
import os
from functools import lru_cache
from typing import Protocol

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

_PURPOSE = "mailbox-token"


class TokenDecryptionError(Exception):
    """Ciphertext is corrupt, was tampered with, or belongs to a different mailbox."""


class TokenCipher(Protocol):
    def encrypt(self, plaintext: str, *, company_id: str, connection_id: str) -> bytes: ...
    def decrypt(self, blob: bytes, *, company_id: str, connection_id: str) -> str: ...


def _context(company_id: str, connection_id: str) -> dict[str, str]:
    return {"purpose": _PURPOSE, "company_id": str(company_id), "connection_id": str(connection_id)}


class KmsCipher:
    TAG = b"K1"

    def __init__(self, key_id: str, client=None):
        if not key_id:
            raise ImproperlyConfigured("KMS_KEY_ID is required when TOKEN_ENCRYPTION_BACKEND=kms")
        self.key_id = key_id
        if client is None:
            import boto3

            client = boto3.client("kms", region_name=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION"))
        self.client = client

    def encrypt(self, plaintext: str, *, company_id: str, connection_id: str) -> bytes:
        resp = self.client.encrypt(KeyId=self.key_id, Plaintext=plaintext.encode(), EncryptionContext=_context(company_id, connection_id))
        return self.TAG + resp["CiphertextBlob"]

    def decrypt(self, blob: bytes, *, company_id: str, connection_id: str) -> str:
        blob = bytes(blob)
        if not blob.startswith(self.TAG):
            raise TokenDecryptionError("not a KMS blob")
        try:
            resp = self.client.decrypt(CiphertextBlob=blob[2:], KeyId=self.key_id, EncryptionContext=_context(company_id, connection_id))
        except Exception as exc:  # InvalidCiphertextException, context mismatch, access denied...
            raise TokenDecryptionError("KMS could not decrypt the token") from exc
        return resp["Plaintext"].decode()


class LocalCipher:
    """AES-256-GCM with a key from the environment. Development and tests only: the key lives next to the data."""

    TAG = b"L1"

    def __init__(self, b64_key: str):
        try:
            key = base64.b64decode(b64_key)
        except Exception as exc:
            raise ImproperlyConfigured("LOCAL_TOKEN_KEY must be base64") from exc
        if len(key) != 32:
            raise ImproperlyConfigured("LOCAL_TOKEN_KEY must decode to exactly 32 bytes")
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        self._aes = AESGCM(key)

    @staticmethod
    def _aad(company_id: str, connection_id: str) -> bytes:
        return f"{_PURPOSE}|{company_id}|{connection_id}".encode()

    def encrypt(self, plaintext: str, *, company_id: str, connection_id: str) -> bytes:
        nonce = os.urandom(12)
        return self.TAG + nonce + self._aes.encrypt(nonce, plaintext.encode(), self._aad(company_id, connection_id))

    def decrypt(self, blob: bytes, *, company_id: str, connection_id: str) -> str:
        blob = bytes(blob)
        if not blob.startswith(self.TAG) or len(blob) < 2 + 12 + 16:
            raise TokenDecryptionError("not a local blob")
        nonce, ct = blob[2:14], blob[14:]
        try:
            return self._aes.decrypt(nonce, ct, self._aad(company_id, connection_id)).decode()
        except Exception as exc:
            raise TokenDecryptionError("token failed authentication") from exc


@lru_cache(maxsize=1)
def _build(backend: str, key_id: str, local_key: str) -> TokenCipher:
    if backend == "kms":
        return KmsCipher(key_id)
    if backend == "local":
        if not settings.DEBUG and settings.ENVIRONMENT not in ("local", "test"):
            raise ImproperlyConfigured("The local token cipher is not allowed in this environment; use AWS KMS.")
        return LocalCipher(local_key)
    raise ImproperlyConfigured(f"Unknown TOKEN_ENCRYPTION_BACKEND {backend!r}")


def get_cipher() -> TokenCipher:
    return _build(settings.TOKEN_ENCRYPTION_BACKEND, settings.KMS_KEY_ID, settings.LOCAL_TOKEN_KEY)


def reset_cipher_cache() -> None:
    _build.cache_clear()
