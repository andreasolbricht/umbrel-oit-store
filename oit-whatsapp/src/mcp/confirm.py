"""Single-use send confirmation tokens.

prepare_send binds a token to the recipient and a hash of the exact text or
file bytes. send tools consume that token once. Tokens expire after 10 minutes
and live only in this process. Nothing is sent until consume succeeds.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Optional

TTL_SECONDS = 600

_lock = threading.Lock()
_tokens: dict[str, dict] = {}


class TokenError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _purge_locked(now: float) -> None:
    dead = [key for key, row in _tokens.items() if row["expires"] <= now or row["used"]]
    for key in dead:
        if _tokens[key]["expires"] <= now:
            del _tokens[key]


def content_sha256(
    kind: str, message: Optional[str], media_path: Optional[str]
) -> str:
    if kind == "text":
        if message is None:
            raise TokenError("message is required for a text send")
        digest = hashlib.sha256(message.encode("utf-8")).hexdigest()
        return digest
    if kind not in ("file", "audio"):
        raise TokenError("kind must be text, file, or audio")
    if not media_path or not os.path.isfile(media_path):
        raise TokenError("media file not found")
    hasher = hashlib.sha256()
    with open(media_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def prepare(
    recipient: str,
    kind: str = "text",
    message: Optional[str] = None,
    media_path: Optional[str] = None,
) -> dict:
    recipient = (recipient or "").strip()
    if not recipient:
        raise TokenError("Recipient must be provided")
    if kind not in ("text", "file", "audio"):
        raise TokenError("kind must be text, file, or audio")
    if kind == "text" and not message:
        raise TokenError("message is required for a text send")
    digest = content_sha256(kind, message, media_path)
    now = time.time()
    token = secrets.token_urlsafe(32)
    expires = now + TTL_SECONDS
    with _lock:
        _purge_locked(now)
        _tokens[token] = {
            "recipient": recipient,
            "kind": kind,
            "digest": digest,
            "expires": expires,
            "used": False,
        }
    expires_at = datetime.fromtimestamp(expires, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    return {
        "success": True,
        "message": "Confirmation required before anything is sent",
        "confirm_token": token,
        "expires_at": expires_at,
        "expires_in_seconds": TTL_SECONDS,
        "preview": {
            "kind": kind,
            "recipient": recipient,
            "message": message if kind == "text" else None,
            "media_path": media_path if kind != "text" else None,
            "text_sha256": digest,
        },
    }


def consume(
    kind: str,
    token: Optional[str],
    recipient: str,
    message: Optional[str] = None,
    media_path: Optional[str] = None,
) -> None:
    """Mark a token used, or raise TokenError without sending."""
    if not token or not str(token).strip():
        raise TokenError(
            "confirm_token is required. Call prepare_send first. Nothing was sent."
        )
    recipient = (recipient or "").strip()
    digest = content_sha256(kind, message, media_path)
    now = time.time()
    with _lock:
        _purge_locked(now)
        row = _tokens.get(token)
        if row is None:
            raise TokenError(
                "confirm_token is unknown or expired. Nothing was sent."
            )
        if row["used"] or row["expires"] <= now:
            _tokens.pop(token, None)
            raise TokenError(
                "confirm_token was already used or has expired. Nothing was sent."
            )
        if row["kind"] != kind or row["recipient"] != recipient or row["digest"] != digest:
            raise TokenError(
                "confirm_token does not match this recipient and content. Nothing was sent."
            )
        row["used"] = True
        del _tokens[token]
