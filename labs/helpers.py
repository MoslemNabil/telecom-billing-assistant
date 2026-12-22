# labs/helpers.py
"""Shared settings for the verification scripts."""
import uuid

API = "http://127.0.0.1:8000"


def new_key() -> str:
    """A fresh idempotency key for one callback attempt."""
    return str(uuid.uuid4())
