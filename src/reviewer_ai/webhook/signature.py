"""Verify GitHub webhook signatures over the original request bytes."""

from __future__ import annotations

import hashlib
import hmac
import re


def verify_signature(body: bytes, signature: str | None, secret: str) -> bool:
    if not signature or not re.fullmatch(r"sha256=[0-9a-fA-F]{64}", signature):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.lower())
