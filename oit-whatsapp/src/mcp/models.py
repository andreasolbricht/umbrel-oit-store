"""JSON shapes for MCP tools.

Timestamps are timezone-aware datetimes so FastMCP serializes them as
RFC3339 date-time strings. Optional fields stay null instead of being omitted
or coerced to an empty string, which is what the output schema allows.
"""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class MessageOut(BaseModel):
    id: str
    chat_jid: str
    sender: str
    content: Optional[str] = None
    timestamp: datetime
    is_from_me: bool
    chat_name: Optional[str] = None
    media_type: Optional[str] = None
    send_status: Optional[str] = None
    context_role: str = "match"


class ChatOut(BaseModel):
    jid: str
    name: Optional[str] = None
    last_message_time: Optional[datetime] = None
    last_message: Optional[str] = None
    last_sender: Optional[str] = None
    last_is_from_me: Optional[bool] = None
    is_group: bool = False


class MessageContextOut(BaseModel):
    message: MessageOut
    before: list[MessageOut]
    after: list[MessageOut]


class SendResult(BaseModel):
    success: bool
    message: str
    id: Optional[str] = None
    timestamp: Optional[datetime] = None
    send_status: Optional[str] = None


class PreparePreview(BaseModel):
    kind: str
    recipient: str
    message: Optional[str] = None
    media_path: Optional[str] = None
    text_sha256: str


class PrepareResult(BaseModel):
    success: bool
    message: str
    confirm_token: Optional[str] = None
    expires_at: Optional[datetime] = None
    expires_in_seconds: Optional[int] = None
    preview: Optional[PreparePreview] = None


class MediaResult(BaseModel):
    success: bool
    message: str
    message_id: Optional[str] = None
    chat_jid: Optional[str] = None
    media_type: Optional[str] = None
    mime_type: Optional[str] = None
    filename: Optional[str] = None
    audio_base64: Optional[str] = None
    media_url: Optional[str] = Field(
        default=None,
        description="Path on the gateway (port 34523). Requires the same bearer token. No transcription.",
    )
