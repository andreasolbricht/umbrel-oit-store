import base64
import os
import re
import sqlite3
from datetime import datetime, timezone
from dataclasses import dataclass
from typing import Optional, List
import os.path
import requests
import json
import audio
import confirm

MESSAGES_DB_PATH = os.environ.get(
    "MESSAGES_DB_PATH",
    os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "..",
        "whatsapp-bridge",
        "store",
        "messages.db",
    ),
)
WHATSAPP_API_BASE_URL = os.environ.get(
    "WHATSAPP_API_BASE_URL", "http://localhost:8080/api"
)
MAX_INLINE_BYTES = 8 * 1024 * 1024
_MEDIA_URL = re.compile(r"^/media/[A-Za-z0-9._-]+$")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(MESSAGES_DB_PATH)
    _ensure_schema(conn)
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """Add columns that 0.2.0 needs. Never drops rows or touches whatsapp.db."""
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='messages'"
    ).fetchone()
    if not row:
        return
    cols = {info[1] for info in conn.execute("PRAGMA table_info(messages)")}
    changed = False
    for column in ("send_status", "direct_path"):
        if column not in cols:
            conn.execute(f"ALTER TABLE messages ADD COLUMN {column} TEXT")
            changed = True
    if changed:
        conn.commit()


def parse_timestamp(value) -> datetime:
    """Normalize bridge timestamps to aware UTC datetimes."""
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "t", "yes"}


def as_optional_bool(value) -> Optional[bool]:
    if value is None:
        return None
    return as_bool(value)


def message_dict(
    timestamp,
    sender,
    chat_name,
    content,
    is_from_me,
    chat_jid,
    msg_id,
    media_type,
    send_status,
    context_role: str = "match",
) -> dict:
    return {
        "id": "" if msg_id is None else str(msg_id),
        "chat_jid": "" if chat_jid is None else str(chat_jid),
        "sender": "" if sender is None else str(sender),
        "content": None if content is None else str(content),
        "timestamp": parse_timestamp(timestamp),
        "is_from_me": as_bool(is_from_me),
        "chat_name": None if not chat_name else str(chat_name),
        "media_type": None if not media_type else str(media_type),
        "send_status": None if not send_status else str(send_status),
        "context_role": context_role,
    }


def chat_dict(jid, name, last_message_time, last_message, last_sender, last_is_from_me) -> dict:
    parsed_time = None
    if last_message_time:
        try:
            parsed_time = parse_timestamp(last_message_time)
        except ValueError:
            parsed_time = None
    jid_text = "" if jid is None else str(jid)
    return {
        "jid": jid_text,
        "name": None if not name else str(name),
        "last_message_time": parsed_time,
        "last_message": None if last_message is None else str(last_message),
        "last_sender": None if last_sender is None else str(last_sender),
        "last_is_from_me": as_optional_bool(last_is_from_me),
        "is_group": jid_text.endswith("@g.us"),
    }


def _store_dir() -> str:
    return os.path.realpath(os.path.dirname(os.path.abspath(MESSAGES_DB_PATH)))


def _read_store_file(path: str) -> bytes:
    store_dir = _store_dir()
    real = os.path.realpath(path)
    if real != store_dir and not real.startswith(store_dir + os.sep):
        raise ValueError("media path is outside the store directory")
    with open(real, "rb") as handle:
        return handle.read()


def _safe_media_url(url: Optional[str]) -> Optional[str]:
    if not url or not _MEDIA_URL.match(url):
        return None
    return url


def _failure(message: str, **extra) -> dict:
    result = {"success": False, "message": message}
    result.update(extra)
    return result


@dataclass
class Message:
    timestamp: datetime
    sender: str
    content: str
    is_from_me: bool
    chat_jid: str
    id: str
    chat_name: Optional[str] = None
    media_type: Optional[str] = None


@dataclass
class Chat:
    jid: str
    name: Optional[str]
    last_message_time: Optional[datetime]
    last_message: Optional[str] = None
    last_sender: Optional[str] = None
    last_is_from_me: Optional[bool] = None

    @property
    def is_group(self) -> bool:
        """Determine if chat is a group based on JID pattern."""
        return self.jid.endswith("@g.us")


@dataclass
class Contact:
    phone_number: str
    name: Optional[str]
    jid: str


@dataclass
class MessageContext:
    message: Message
    before: List[Message]
    after: List[Message]


def get_sender_name(sender_jid: str) -> str:
    try:
        conn = _connect()
        cursor = conn.cursor()

        # First try matching by exact JID
        cursor.execute(
            """
            SELECT name
            FROM chats
            WHERE jid = ?
            LIMIT 1
        """,
            (sender_jid,),
        )

        result = cursor.fetchone()

        # If no result, try looking for the number within JIDs
        if not result:
            # Extract the phone number part if it's a JID
            if "@" in sender_jid:
                phone_part = sender_jid.split("@")[0]
            else:
                phone_part = sender_jid

            cursor.execute(
                """
                SELECT name
                FROM chats
                WHERE jid LIKE ?
                LIMIT 1
            """,
                (f"%{phone_part}%",),
            )

            result = cursor.fetchone()

        if result and result[0]:
            return result[0]
        else:
            return sender_jid

    except sqlite3.Error as e:
        print(f"Database error while getting sender name: {e}")
        return sender_jid
    finally:
        if "conn" in locals():
            conn.close()


def format_message(message: Message, show_chat_info: bool = True) -> None:
    """Print a single message with consistent formatting."""
    output = ""

    if show_chat_info and message.chat_name:
        output += f"[{message.timestamp:%Y-%m-%d %H:%M:%S}] Chat: {message.chat_name} "
    else:
        output += f"[{message.timestamp:%Y-%m-%d %H:%M:%S}] "

    content_prefix = ""
    if hasattr(message, "media_type") and message.media_type:
        content_prefix = f"[{message.media_type} - Message ID: {message.id} - Chat JID: {message.chat_jid}] "

    try:
        sender_name = (
            get_sender_name(message.sender) if not message.is_from_me else "Me"
        )
        output += f"From: {sender_name}: {content_prefix}{message.content or ''}\n"
    except Exception as e:
        print(f"Error formatting message: {e}")
    return output


def format_messages_list(messages: List[Message], show_chat_info: bool = True) -> None:
    output = ""
    if not messages:
        output += "No messages to display."
        return output

    for message in messages:
        output += format_message(message, show_chat_info)
    return output


_MESSAGE_SELECT = """
    messages.timestamp, messages.sender, chats.name, messages.content,
    messages.is_from_me, chats.jid, messages.id, messages.media_type,
    messages.send_status
"""


def _row_message(row, context_role: str = "match") -> dict:
    return message_dict(
        row[0],
        row[1],
        row[2],
        row[3],
        row[4],
        row[5],
        row[6],
        row[7],
        row[8],
        context_role,
    )


def list_messages(
    after: Optional[str] = None,
    before: Optional[str] = None,
    sender_phone_number: Optional[str] = None,
    chat_jid: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 20,
    page: int = 0,
    include_context: bool = True,
    context_before: int = 1,
    context_after: int = 1,
) -> list:
    """Return JSON-safe message dicts. Null content stays null. Times are UTC datetimes."""
    try:
        conn = _connect()
        cursor = conn.cursor()

        query_parts = [
            f"SELECT {_MESSAGE_SELECT} FROM messages",
            "JOIN chats ON messages.chat_jid = chats.jid",
        ]
        where_clauses = []
        params = []

        if after:
            try:
                after_dt = parse_timestamp(after)
            except ValueError:
                raise ValueError(
                    f"Invalid date format for 'after': {after}. Please use ISO-8601 format."
                )
            where_clauses.append("messages.timestamp > ?")
            params.append(after_dt.isoformat(" "))

        if before:
            try:
                before_dt = parse_timestamp(before)
            except ValueError:
                raise ValueError(
                    f"Invalid date format for 'before': {before}. Please use ISO-8601 format."
                )
            where_clauses.append("messages.timestamp < ?")
            params.append(before_dt.isoformat(" "))

        if sender_phone_number:
            where_clauses.append("messages.sender = ?")
            params.append(sender_phone_number)

        if chat_jid:
            where_clauses.append("messages.chat_jid = ?")
            params.append(chat_jid)

        if query:
            where_clauses.append("LOWER(messages.content) LIKE LOWER(?)")
            params.append(f"%{query}%")

        if where_clauses:
            query_parts.append("WHERE " + " AND ".join(where_clauses))

        offset = page * limit
        query_parts.append("ORDER BY messages.timestamp DESC")
        query_parts.append("LIMIT ? OFFSET ?")
        params.extend([limit, offset])

        cursor.execute(" ".join(query_parts), tuple(params))
        result = [_row_message(msg) for msg in cursor.fetchall()]

        if include_context and result:
            flat = []
            for msg in result:
                context = get_message_context(msg["id"], context_before, context_after)
                for item in context["before"]:
                    item["context_role"] = "before"
                    flat.append(item)
                context["message"]["context_role"] = "match"
                flat.append(context["message"])
                for item in context["after"]:
                    item["context_role"] = "after"
                    flat.append(item)
            return flat

        return result

    except sqlite3.Error as e:
        print(f"Database error: {e}")
        return []
    finally:
        if "conn" in locals():
            conn.close()


def get_message_context(message_id: str, before: int = 5, after: int = 5) -> dict:
    """Get context around a specific message as JSON-safe dicts."""
    try:
        conn = _connect()
        cursor = conn.cursor()

        cursor.execute(
            f"""
            SELECT {_MESSAGE_SELECT}, messages.chat_jid
            FROM messages
            JOIN chats ON messages.chat_jid = chats.jid
            WHERE messages.id = ?
        """,
            (message_id,),
        )
        msg_data = cursor.fetchone()

        if not msg_data:
            raise ValueError(f"Message with ID {message_id} not found")

        target = _row_message(msg_data)
        chat_key = msg_data[9]
        stamp = msg_data[0]

        cursor.execute(
            f"""
            SELECT {_MESSAGE_SELECT}
            FROM messages
            JOIN chats ON messages.chat_jid = chats.jid
            WHERE messages.chat_jid = ? AND messages.timestamp < ?
            ORDER BY messages.timestamp DESC
            LIMIT ?
        """,
            (chat_key, stamp, before),
        )
        before_messages = list(reversed([_row_message(msg, "before") for msg in cursor.fetchall()]))

        cursor.execute(
            f"""
            SELECT {_MESSAGE_SELECT}
            FROM messages
            JOIN chats ON messages.chat_jid = chats.jid
            WHERE messages.chat_jid = ? AND messages.timestamp > ?
            ORDER BY messages.timestamp ASC
            LIMIT ?
        """,
            (chat_key, stamp, after),
        )
        after_messages = [_row_message(msg, "after") for msg in cursor.fetchall()]
        target["context_role"] = "match"
        return {"message": target, "before": before_messages, "after": after_messages}

    except sqlite3.Error as e:
        print(f"Database error: {e}")
        raise
    finally:
        if "conn" in locals():
            conn.close()


def list_chats(
    query: Optional[str] = None,
    limit: int = 20,
    page: int = 0,
    include_last_message: bool = True,
    sort_by: str = "last_active",
) -> List[Chat]:
    """Get chats matching the specified criteria."""
    try:
        conn = _connect()
        cursor = conn.cursor()

        # When the last message is not requested, do not reference the messages
        # table. The previous query selected messages.* without a join and SQLite
        # then failed, which the caller turned into an empty list.
        if include_last_message:
            query_parts = [
                """
                SELECT
                    chats.jid,
                    chats.name,
                    chats.last_message_time,
                    messages.content as last_message,
                    messages.sender as last_sender,
                    messages.is_from_me as last_is_from_me
                FROM chats
                LEFT JOIN messages ON messages.rowid = (
                    SELECT m2.rowid FROM messages m2
                    WHERE m2.chat_jid = chats.jid
                      AND m2.timestamp = chats.last_message_time
                    ORDER BY m2.rowid DESC
                    LIMIT 1
                )
                """
            ]
        else:
            query_parts = [
                """
                SELECT
                    chats.jid,
                    chats.name,
                    chats.last_message_time,
                    NULL as last_message,
                    NULL as last_sender,
                    NULL as last_is_from_me
                FROM chats
                """
            ]

        where_clauses = []
        params = []

        if query:
            where_clauses.append(
                "(LOWER(chats.name) LIKE LOWER(?) OR chats.jid LIKE ?)"
            )
            params.extend([f"%{query}%", f"%{query}%"])

        if where_clauses:
            query_parts.append("WHERE " + " AND ".join(where_clauses))

        # Add sorting
        order_by = (
            "chats.last_message_time DESC" if sort_by == "last_active" else "chats.name"
        )
        query_parts.append(f"ORDER BY {order_by}")

        # Add pagination
        offset = (page) * limit
        query_parts.append("LIMIT ? OFFSET ?")
        params.extend([limit, offset])

        cursor.execute(" ".join(query_parts), tuple(params))
        chats = cursor.fetchall()

        return [chat_dict(*chat_data) for chat_data in chats]

    except sqlite3.Error as e:
        print(f"Database error: {e}")
        return []
    finally:
        if "conn" in locals():
            conn.close()


def search_contacts(query: str) -> List[Contact]:
    """Search contacts by name or phone number."""
    try:
        conn = _connect()
        cursor = conn.cursor()

        # Split query into characters to support partial matching
        search_pattern = "%" + query + "%"

        cursor.execute(
            """
            SELECT DISTINCT 
                jid,
                name
            FROM chats
            WHERE 
                (LOWER(name) LIKE LOWER(?) OR LOWER(jid) LIKE LOWER(?))
                AND jid NOT LIKE '%@g.us'
            ORDER BY name, jid
            LIMIT 50
        """,
            (search_pattern, search_pattern),
        )

        contacts = cursor.fetchall()

        result = []
        for contact_data in contacts:
            contact = Contact(
                phone_number=contact_data[0].split("@")[0],
                name=contact_data[1],
                jid=contact_data[0],
            )
            result.append(contact)

        return result

    except sqlite3.Error as e:
        print(f"Database error: {e}")
        return []
    finally:
        if "conn" in locals():
            conn.close()


def get_contact_chats(jid: str, limit: int = 20, page: int = 0) -> List[Chat]:
    """Get all chats involving the contact.

    Args:
        jid: The contact's JID to search for
        limit: Maximum number of chats to return (default 20)
        page: Page number for pagination (default 0)
    """
    try:
        conn = _connect()
        cursor = conn.cursor()

        cursor.execute(
            """
            SELECT DISTINCT
                c.jid,
                c.name,
                c.last_message_time,
                m.content as last_message,
                m.sender as last_sender,
                m.is_from_me as last_is_from_me
            FROM chats c
            JOIN messages m ON c.jid = m.chat_jid
            WHERE m.sender = ? OR c.jid = ?
            ORDER BY c.last_message_time DESC
            LIMIT ? OFFSET ?
        """,
            (jid, jid, limit, page * limit),
        )

        chats = cursor.fetchall()

        return [chat_dict(*chat_data) for chat_data in chats]

    except sqlite3.Error as e:
        print(f"Database error: {e}")
        return []
    finally:
        if "conn" in locals():
            conn.close()


def get_last_interaction(jid: str) -> str:
    """Get most recent message involving the contact."""
    try:
        conn = _connect()
        cursor = conn.cursor()

        cursor.execute(
            """
            SELECT 
                m.timestamp,
                m.sender,
                c.name,
                m.content,
                m.is_from_me,
                c.jid,
                m.id,
                m.media_type
            FROM messages m
            JOIN chats c ON m.chat_jid = c.jid
            WHERE m.sender = ? OR c.jid = ?
            ORDER BY m.timestamp DESC
            LIMIT 1
        """,
            (jid, jid),
        )

        msg_data = cursor.fetchone()

        if not msg_data:
            return None

        message = Message(
            timestamp=parse_timestamp(msg_data[0]),
            sender=msg_data[1],
            chat_name=msg_data[2],
            content=msg_data[3],
            is_from_me=msg_data[4],
            chat_jid=msg_data[5],
            id=msg_data[6],
            media_type=msg_data[7],
        )

        return format_message(message)

    except sqlite3.Error as e:
        print(f"Database error: {e}")
        return None
    finally:
        if "conn" in locals():
            conn.close()


def get_chat(chat_jid: str, include_last_message: bool = True) -> Optional[Chat]:
    """Get chat metadata by JID."""
    try:
        conn = _connect()
        cursor = conn.cursor()

        if include_last_message:
            query = """
                SELECT
                    c.jid,
                    c.name,
                    c.last_message_time,
                    m.content as last_message,
                    m.sender as last_sender,
                    m.is_from_me as last_is_from_me
                FROM chats c
                LEFT JOIN messages m ON m.rowid = (
                    SELECT m2.rowid FROM messages m2
                    WHERE m2.chat_jid = c.jid
                      AND m2.timestamp = c.last_message_time
                    ORDER BY m2.rowid DESC
                    LIMIT 1
                )
                WHERE c.jid = ?
            """
        else:
            query = """
                SELECT
                    c.jid,
                    c.name,
                    c.last_message_time,
                    NULL as last_message,
                    NULL as last_sender,
                    NULL as last_is_from_me
                FROM chats c
                WHERE c.jid = ?
            """

        cursor.execute(query, (chat_jid,))
        chat_data = cursor.fetchone()

        if not chat_data:
            return None

        return chat_dict(*chat_data)

    except sqlite3.Error as e:
        print(f"Database error: {e}")
        return None
    finally:
        if "conn" in locals():
            conn.close()


def get_direct_chat_by_contact(sender_phone_number: str) -> Optional[Chat]:
    """Get chat metadata by sender phone number."""
    try:
        conn = _connect()
        cursor = conn.cursor()

        cursor.execute(
            """
            SELECT 
                c.jid,
                c.name,
                c.last_message_time,
                m.content as last_message,
                m.sender as last_sender,
                m.is_from_me as last_is_from_me
            FROM chats c
            LEFT JOIN messages m ON c.jid = m.chat_jid 
                AND c.last_message_time = m.timestamp
            WHERE c.jid LIKE ? AND c.jid NOT LIKE '%@g.us'
            LIMIT 1
        """,
            (f"%{sender_phone_number}%",),
        )

        chat_data = cursor.fetchone()

        if not chat_data:
            return None

        return chat_dict(*chat_data)

    except sqlite3.Error as e:
        print(f"Database error: {e}")
        return None
    finally:
        if "conn" in locals():
            conn.close()


def _send_payload(payload: dict) -> dict:
    url = f"{WHATSAPP_API_BASE_URL}/send"
    try:
        response = requests.post(url, json=payload, timeout=60)
    except requests.RequestException as e:
        return _failure(f"Request error: {e}")
    try:
        body = response.json()
    except json.JSONDecodeError:
        return _failure(f"Error parsing response: {response.text}")
    if response.status_code != 200:
        return _failure(f"Error: HTTP {response.status_code} - {response.text}")
    sent_at = body.get("timestamp") or None
    parsed_time = None
    if sent_at:
        try:
            parsed_time = parse_timestamp(sent_at)
        except ValueError:
            parsed_time = None
    return {
        "success": bool(body.get("success", False)),
        "message": body.get("message", "Unknown response"),
        "id": body.get("id") or None,
        "timestamp": parsed_time,
        "send_status": body.get("send_status") or None,
    }


def send_message(recipient: str, message: str, confirm_token: Optional[str] = None) -> dict:
    if not recipient:
        return _failure("Recipient must be provided")
    if not message:
        return _failure("Message must be provided")
    try:
        confirm.consume("text", confirm_token, recipient, message=message)
    except confirm.TokenError as exc:
        return _failure(exc.message)
    return _send_payload({"recipient": recipient, "message": message})


def send_file(recipient: str, media_path: str, confirm_token: Optional[str] = None) -> dict:
    if not recipient:
        return _failure("Recipient must be provided")
    if not media_path:
        return _failure("Media path must be provided")
    if not os.path.isfile(media_path):
        return _failure(f"Media file not found: {media_path}")
    try:
        confirm.consume("file", confirm_token, recipient, media_path=media_path)
    except confirm.TokenError as exc:
        return _failure(exc.message)
    return _send_payload({"recipient": recipient, "media_path": media_path})


def send_audio_message(
    recipient: str, media_path: str, confirm_token: Optional[str] = None
) -> dict:
    if not recipient:
        return _failure("Recipient must be provided")
    if not media_path:
        return _failure("Media path must be provided")
    if not os.path.isfile(media_path):
        return _failure(f"Media file not found: {media_path}")

    original_path = media_path
    converted = None
    if not media_path.endswith(".ogg"):
        try:
            converted = audio.convert_to_opus_ogg_temp(media_path)
            media_path = converted
        except Exception as e:
            return _failure(
                f"Error converting file to opus ogg. You likely need to install ffmpeg: {e}"
            )
    try:
        confirm.consume("audio", confirm_token, recipient, media_path=original_path)
    except confirm.TokenError as exc:
        if converted and os.path.exists(converted):
            os.remove(converted)
        return _failure(exc.message)
    return _send_payload({"recipient": recipient, "media_path": media_path})


def _media_from_bridge(message_id: str, chat_jid: str) -> dict:
    url = f"{WHATSAPP_API_BASE_URL}/download"
    payload = {"message_id": message_id, "chat_jid": chat_jid}
    try:
        response = requests.post(url, json=payload, timeout=120)
    except requests.RequestException as e:
        return _failure(f"Request error: {e}", message_id=message_id, chat_jid=chat_jid)
    try:
        body = response.json()
    except json.JSONDecodeError:
        return _failure(
            f"Error parsing response: {response.text}",
            message_id=message_id,
            chat_jid=chat_jid,
        )
    if response.status_code != 200 or not body.get("success"):
        return _failure(
            body.get("message") or f"HTTP {response.status_code}",
            message_id=message_id,
            chat_jid=chat_jid,
        )
    return body


def fetch_media(message_id: str, chat_jid: str, audio_only: bool = False) -> dict:
    """Download media on demand and return playable bytes. No transcription."""
    body = _media_from_bridge(message_id, chat_jid)
    if not body.get("success", True) and "path" not in body and "playback_path" not in body:
        return body
    if body.get("success") is False:
        return body

    media_type = body.get("media_type") or None
    if audio_only and media_type not in (None, "audio"):
        return _failure(
            "Message is not an audio or voice message",
            message_id=message_id,
            chat_jid=chat_jid,
            media_type=media_type,
        )

    path = body.get("playback_path") or body.get("path")
    if not path:
        return _failure(
            "Bridge did not return a file path",
            message_id=message_id,
            chat_jid=chat_jid,
            media_type=media_type,
        )
    try:
        data = _read_store_file(path)
    except (OSError, ValueError) as exc:
        return _failure(str(exc), message_id=message_id, chat_jid=chat_jid, media_type=media_type)

    inline = None
    note = body.get("message") or "Media ready"
    if len(data) <= MAX_INLINE_BYTES:
        inline = base64.b64encode(data).decode("ascii")
    else:
        note = "File is large; use media_url with the bearer token"

    return {
        "success": True,
        "message": note,
        "message_id": message_id,
        "chat_jid": chat_jid,
        "media_type": media_type or ("audio" if audio_only else None),
        "mime_type": body.get("playback_mime") or body.get("mime_type") or None,
        "filename": body.get("filename") or os.path.basename(path),
        "audio_base64": inline,
        "media_url": _safe_media_url(body.get("media_url")),
    }


def download_media(message_id: str, chat_jid: str) -> Optional[str]:
    """Download media from a message and return the local file path.

    Args:
        message_id: The ID of the message containing the media
        chat_jid: The JID of the chat containing the message

    Returns:
        The local file path if download was successful, None otherwise
    """
    try:
        url = f"{WHATSAPP_API_BASE_URL}/download"
        payload = {"message_id": message_id, "chat_jid": chat_jid}

        response = requests.post(url, json=payload)

        if response.status_code == 200:
            result = response.json()
            if result.get("success", False):
                path = result.get("path")
                print(f"Media downloaded successfully: {path}")
                return path
            else:
                print(f"Download failed: {result.get('message', 'Unknown error')}")
                return None
        else:
            print(f"Error: HTTP {response.status_code} - {response.text}")
            return None

    except requests.RequestException as e:
        print(f"Request error: {str(e)}")
        return None
    except json.JSONDecodeError:
        print(f"Error parsing response: {response.text}")
        return None
    except Exception as e:
        print(f"Unexpected error: {str(e)}")
        return None
