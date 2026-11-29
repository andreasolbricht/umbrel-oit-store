import os
import tempfile
import threading
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

import requests
from fastmcp import FastMCP
from flask import Flask, jsonify, request
import confirm
from models import (
    ChatOut,
    MediaResult,
    MessageContextOut,
    MessageOut,
    PrepareResult,
    SendResult,
)
from whatsapp import (
    download_media as whatsapp_download_media,
)
from whatsapp import (
    get_chat as whatsapp_get_chat,
)
from whatsapp import (
    get_contact_chats as whatsapp_get_contact_chats,
)
from whatsapp import (
    get_direct_chat_by_contact as whatsapp_get_direct_chat_by_contact,
)
from whatsapp import (
    get_last_interaction as whatsapp_get_last_interaction,
)
from whatsapp import (
    get_message_context as whatsapp_get_message_context,
)
from whatsapp import (
    list_chats as whatsapp_list_chats,
)
from whatsapp import (
    list_messages as whatsapp_list_messages,
)
from whatsapp import (
    search_contacts as whatsapp_search_contacts,
)
from whatsapp import (
    send_audio_message as whatsapp_audio_voice_message,
)
from whatsapp import (
    send_file as whatsapp_send_file,
)
from whatsapp import (
    send_message as whatsapp_send_message,
)
from whatsapp import (
    fetch_media as whatsapp_fetch_media,
)

# Initialize FastMCP server
mcp = FastMCP("whatsapp")


def _send_result(result: dict) -> SendResult:
    return SendResult(
        success=bool(result.get("success")),
        message=str(result.get("message") or ""),
        id=result.get("id"),
        timestamp=result.get("timestamp") if isinstance(result.get("timestamp"), datetime) else None,
        send_status=result.get("send_status"),
    )

# Initialize Flask app for API endpoints
app = Flask(__name__)


@mcp.tool()
def search_contacts(query: str) -> List[Dict[str, Any]]:
    """Search WhatsApp contacts by name or phone number.

    Args:
        query: Search term to match against contact names or phone numbers
    """
    contacts = whatsapp_search_contacts(query)
    return [
        {"phone_number": item.phone_number, "name": item.name, "jid": item.jid}
        for item in contacts
    ]


@mcp.tool()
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
) -> list[MessageOut]:
    """Get WhatsApp messages matching specified criteria with optional context.

    Timestamps are RFC3339. content, chat_name, media_type and send_status are
    null when the bridge has no value. context_role is match, before, or after.

    Args:
        after: Optional ISO-8601 formatted string to only return messages after this date
        before: Optional ISO-8601 formatted string to only return messages before this date
        sender_phone_number: Optional phone number to filter messages by sender
        chat_jid: Optional chat JID to filter messages by chat
        query: Optional search term to filter messages by content
        limit: Maximum number of messages to return (default 20)
        page: Page number for pagination (default 0)
        include_context: Whether to include messages before and after matches (default True)
        context_before: Number of messages to include before each match (default 1)
        context_after: Number of messages to include after each match (default 1)
    """
    messages = whatsapp_list_messages(
        after=after,
        before=before,
        sender_phone_number=sender_phone_number,
        chat_jid=chat_jid,
        query=query,
        limit=limit,
        page=page,
        include_context=include_context,
        context_before=context_before,
        context_after=context_after,
    )
    return [MessageOut(**item) for item in messages]


@mcp.tool()
def list_chats(
    query: Optional[str] = None,
    limit: int = 20,
    page: int = 0,
    include_last_message: bool = True,
    sort_by: str = "last_active",
) -> list[ChatOut]:
    """Get WhatsApp chats matching specified criteria.

    Args:
        query: Optional search term to filter chats by name or JID
        limit: Maximum number of chats to return (default 20)
        page: Page number for pagination (default 0)
        include_last_message: Whether to include the last message in each chat (default True)
        sort_by: Field to sort results by, either "last_active" or "name" (default "last_active")
    """
    chats = whatsapp_list_chats(
        query=query,
        limit=limit,
        page=page,
        include_last_message=include_last_message,
        sort_by=sort_by,
    )
    return [ChatOut(**item) for item in chats]


@mcp.tool()
def get_chat(chat_jid: str, include_last_message: bool = True) -> ChatOut:
    """Get WhatsApp chat metadata by JID.

    Args:
        chat_jid: The JID of the chat to retrieve
        include_last_message: Whether to include the last message (default True)
    """
    chat = whatsapp_get_chat(chat_jid, include_last_message)
    if not chat:
        return ChatOut(jid=chat_jid, is_group=chat_jid.endswith("@g.us"))
    return ChatOut(**chat)


@mcp.tool()
def get_direct_chat_by_contact(sender_phone_number: str) -> ChatOut:
    """Get WhatsApp chat metadata by sender phone number.

    Args:
        sender_phone_number: The phone number to search for
    """
    chat = whatsapp_get_direct_chat_by_contact(sender_phone_number)
    if not chat:
        return ChatOut(jid=sender_phone_number, is_group=False)
    return ChatOut(**chat)


@mcp.tool()
def get_contact_chats(jid: str, limit: int = 20, page: int = 0) -> list[ChatOut]:
    """Get all WhatsApp chats involving the contact.

    Args:
        jid: The contact's JID to search for
        limit: Maximum number of chats to return (default 20)
        page: Page number for pagination (default 0)
    """
    chats = whatsapp_get_contact_chats(jid, limit, page)
    return [ChatOut(**item) for item in chats]


@mcp.tool()
def get_last_interaction(jid: str) -> str:
    """Get most recent WhatsApp message involving the contact.

    Args:
        jid: The JID of the contact to search for
    """
    message = whatsapp_get_last_interaction(jid)
    return message or ""


@mcp.tool()
def get_message_context(
    message_id: str, before: int = 5, after: int = 5
) -> MessageContextOut:
    """Get context around a specific WhatsApp message.

    Args:
        message_id: The ID of the message to get context for
        before: Number of messages to include before the target message (default 5)
        after: Number of messages to include after the target message (default 5)
    """
    context = whatsapp_get_message_context(message_id, before, after)
    return MessageContextOut(
        message=MessageOut(**context["message"]),
        before=[MessageOut(**item) for item in context["before"]],
        after=[MessageOut(**item) for item in context["after"]],
    )


@mcp.tool()
def prepare_send(
    recipient: str,
    kind: Literal["text", "file", "audio"] = "text",
    message: Optional[str] = None,
    media_path: Optional[str] = None,
) -> PrepareResult:
    """Prepare a WhatsApp send and return a one-time confirm_token.

    Nothing is sent. The token is bound to the recipient and a sha256 of the
    exact text, or of the file bytes for kind file or audio. It expires after
    10 minutes and can be used once by send_message, send_file, or
    send_audio_message. A send without this token does not leave this process.

    Args:
        recipient: Phone number with country code, or a WhatsApp JID
        kind: text, file, or audio
        message: Text body. Required when kind is text
        media_path: Absolute path of the file. Required when kind is file or audio
    """
    try:
        prepared = confirm.prepare(recipient, kind, message, media_path)
    except confirm.TokenError as exc:
        return PrepareResult(success=False, message=exc.message)
    expires = datetime.fromisoformat(prepared["expires_at"].replace("Z", "+00:00"))
    return PrepareResult(
        success=True,
        message=prepared["message"],
        confirm_token=prepared["confirm_token"],
        expires_at=expires,
        expires_in_seconds=prepared["expires_in_seconds"],
        preview=prepared["preview"],
    )


@mcp.tool()
def send_message(recipient: str, message: str, confirm_token: str) -> SendResult:
    """Send a WhatsApp text. Requires a confirm_token from prepare_send(kind=text).

    Without a valid token nothing is sent. The token must match this recipient
    and the exact message text, and it is consumed even if the bridge later fails.

    Args:
        recipient: Phone number with country code, or a WhatsApp JID
        message: Exact text passed to prepare_send
        confirm_token: Single-use token from prepare_send
    """
    if not recipient:
        return SendResult(success=False, message="Recipient must be provided")
    return _send_result(whatsapp_send_message(recipient, message, confirm_token))


@mcp.tool()
def send_file(recipient: str, media_path: str, confirm_token: str) -> SendResult:
    """Send a file. Requires a confirm_token from prepare_send(kind=file).

    Without a valid token nothing is sent.

    Args:
        recipient: Phone number with country code, or a WhatsApp JID
        media_path: Absolute path passed to prepare_send
        confirm_token: Single-use token from prepare_send
    """
    return _send_result(whatsapp_send_file(recipient, media_path, confirm_token))


@mcp.tool()
def send_audio_message(recipient: str, media_path: str, confirm_token: str) -> SendResult:
    """Send an audio message. Requires a confirm_token from prepare_send(kind=audio).

    Without a valid token nothing is sent. Non-ogg files are converted to Opus ogg
    after the token is checked against the original file.

    Args:
        recipient: Phone number with country code, or a WhatsApp JID
        media_path: Absolute path passed to prepare_send
        confirm_token: Single-use token from prepare_send
    """
    return _send_result(whatsapp_audio_voice_message(recipient, media_path, confirm_token))


@mcp.tool()
def download_media(message_id: str, chat_jid: str) -> Dict[str, Any]:
    """Download media from a WhatsApp message and get the local file path.

    Args:
        message_id: The ID of the message containing the media
        chat_jid: The JID of the chat containing the message

    Returns:
        A dictionary containing success status, a status message, and the file path if successful
    """
    file_path = whatsapp_download_media(message_id, chat_jid)

    if file_path:
        return {
            "success": True,
            "message": "Media downloaded successfully",
            "file_path": file_path,
        }
    else:
        return {"success": False, "message": "Failed to download media"}


@mcp.tool()
def get_voice_message(message_id: str, chat_jid: str) -> MediaResult:
    """Fetch a voice or audio message for playback. No transcription.

    The bridge downloads and decrypts the file (also for older history, on
    demand) and stores ogg/opus under the existing store directory. When ffmpeg
    is available it also writes an m4a. audio_base64 is the playable file.
    media_url is a path on gateway port 34523 and needs the same bearer token.

    Args:
        message_id: WhatsApp message id
        chat_jid: Chat JID that contains the message
    """
    return MediaResult(**whatsapp_fetch_media(message_id, chat_jid, audio_only=True))


@mcp.tool()
def get_media(message_id: str, chat_jid: str) -> MediaResult:
    """Fetch media for a message. Audio is returned for playback, not transcribed.

    Same storage and bearer-protected media_url as get_voice_message. Use this
    for voice notes and other downloaded media. History can be fetched on demand.

    Args:
        message_id: WhatsApp message id
        chat_jid: Chat JID that contains the message
    """
    return MediaResult(**whatsapp_fetch_media(message_id, chat_jid, audio_only=False))


# Flask API Endpoints
@app.route("/api/send-file", methods=["POST"])
def api_send_file():
    """API endpoint to send files via WhatsApp"""
    data = request.json
    phone_number = data.get("phone_number")
    file_path = data.get("file_path")

    if not phone_number or not file_path:
        return jsonify({"error": "phone_number and file_path are required"}), 400
    if not data.get("confirm_token"):
        return jsonify({"status": "error", "message": "confirm_token is required. Nothing was sent."}), 400

    # Check if the file_path is a URL
    if file_path.startswith("http://") or file_path.startswith("https://"):
        temp_file_path = None
        try:
            # Download the file from the URL to a temporary location
            response = requests.get(file_path, stream=True)
            response.raise_for_status()
            
            # Create a temporary file with the correct extension in the shared volume
            # Use /app/store instead of /tmp so both containers can access it
            temp_file_ext = os.path.splitext(file_path.split('?')[0])[1]
            with tempfile.NamedTemporaryFile(delete=False, suffix=temp_file_ext, dir='/app/store') as temp_file:
                for chunk in response.iter_content(chunk_size=8192):
                    temp_file.write(chunk)
                temp_file_path = temp_file.name
            
            # Send the temporary file
            sent = whatsapp_send_file(phone_number, temp_file_path, data.get("confirm_token"))
            success, status_message = sent["success"], sent["message"]
            
            if success:
                # Schedule cleanup of temp file after a delay to ensure WhatsApp service has processed it
                # The Go service needs time to read the file before we delete it
                def cleanup_temp_file():
                    import time
                    time.sleep(10)  # Wait 10 seconds to ensure the file has been read and processed
                    try:
                        if os.path.exists(temp_file_path):
                            os.remove(temp_file_path)
                            print(f"[Cleanup] Deleted temporary file: {temp_file_path}")
                    except Exception as e:
                        print(f"[Cleanup] Error deleting temporary file {temp_file_path}: {e}")
                
                threading.Thread(target=cleanup_temp_file, daemon=True).start()
                return jsonify({"status": "success", "message": f"File from URL sent to {phone_number}"})
            else:
                # Clean up immediately on failure since the file wasn't sent
                try:
                    if os.path.exists(temp_file_path):
                        os.remove(temp_file_path)
                except Exception as e:
                    print(f"[Cleanup] Error deleting failed temp file {temp_file_path}: {e}")
                return jsonify({"status": "error", "message": status_message}), 500
                
        except requests.exceptions.RequestException as e:
            # Clean up temp file if it was created
            if temp_file_path and os.path.exists(temp_file_path):
                try:
                    os.remove(temp_file_path)
                except Exception:
                    pass
            return jsonify({"status": "error", "message": f"Failed to download file from URL: {str(e)}"}), 500
        except Exception as e:
            # Clean up temp file if it was created
            if temp_file_path and os.path.exists(temp_file_path):
                try:
                    os.remove(temp_file_path)
                except Exception:
                    pass
            return jsonify({"status": "error", "message": str(e)}), 500
    # Handle local file paths
    elif os.path.exists(file_path):
        try:
            sent = whatsapp_send_file(phone_number, file_path, data.get("confirm_token"))
            success, status_message = sent["success"], sent["message"]
            if success:
                return jsonify({"status": "success", "message": f"Local file sent to {phone_number}"})
            else:
                return jsonify({"status": "error", "message": status_message}), 500
        except Exception as e:
            return jsonify({"status": "error", "message": str(e)}), 500
    else:
        return jsonify({
            "status": "error",
            "message": f"File not found: {file_path}",
            "current_directory": os.getcwd(),
            "files_in_directory": os.listdir(".")
        }), 404


@app.route("/api/send-message", methods=["POST"])
def api_send_message():
    """API endpoint to send text messages via WhatsApp"""
    data = request.json
    recipient = data.get("recipient")
    message = data.get("message")

    if not recipient or not message:
        return jsonify({"error": "recipient and message are required"}), 400
    if not data.get("confirm_token"):
        return jsonify({"status": "error", "message": "confirm_token is required. Nothing was sent."}), 400

    try:
        sent = whatsapp_send_message(recipient, message, data.get("confirm_token"))
        success, status_message = sent["success"], sent["message"]
        if success:
            return jsonify({"status": "success", "message": f"Message sent to {recipient}"})
        else:
            return jsonify({"status": "error", "message": status_message}), 500
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/send-audio", methods=["POST"])
def api_send_audio():
    """API endpoint to send audio files via WhatsApp"""
    data = request.json
    recipient = data.get("recipient")
    media_path = data.get("media_path")

    if not recipient or not media_path:
        return jsonify({"error": "recipient and media_path are required"}), 400
    if not data.get("confirm_token"):
        return jsonify({"status": "error", "message": "confirm_token is required. Nothing was sent."}), 400

    # Check if the media_path is a URL
    if media_path.startswith("http://") or media_path.startswith("https://"):
        try:
            # Download the file from the URL to a temporary location
            response = requests.get(media_path, stream=True)
            response.raise_for_status()
            
            # Create a temporary file with the correct extension
            temp_file_ext = os.path.splitext(media_path.split('?')[0])[1]
            with tempfile.NamedTemporaryFile(delete=False, suffix=temp_file_ext) as temp_file:
                for chunk in response.iter_content(chunk_size=8192):
                    temp_file.write(chunk)
                temp_file_path = temp_file.name
            
            # Send the temporary audio file
            sent = whatsapp_audio_voice_message(recipient, temp_file_path, data.get("confirm_token"))
            success, status_message = sent["success"], sent["message"]
            
            # Clean up the temporary file
            os.remove(temp_file_path)
            
            if success:
                return jsonify({"status": "success", "message": f"Audio from URL sent to {recipient}"})
            else:
                return jsonify({"status": "error", "message": status_message}), 500
                
        except requests.exceptions.RequestException as e:
            return jsonify({"status": "error", "message": f"Failed to download audio from URL: {str(e)}"}), 500
        except Exception as e:
            return jsonify({"status": "error", "message": str(e)}), 500
    # Handle local file paths
    elif os.path.exists(media_path):
        try:
            sent = whatsapp_audio_voice_message(recipient, media_path, data.get("confirm_token"))
            success, status_message = sent["success"], sent["message"]
            if success:
                return jsonify({"status": "success", "message": f"Local audio file sent to {recipient}"})
            else:
                return jsonify({"status": "error", "message": status_message}), 500
        except Exception as e:
            return jsonify({"status": "error", "message": str(e)}), 500
    else:
        return jsonify({
            "status": "error",
            "message": f"Audio file not found: {media_path}",
            "current_directory": os.getcwd(),
            "files_in_directory": os.listdir(".")
        }), 404


def run_flask_server():
    """Run Flask server in a separate thread"""
    app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False)


def run_mcp_server():
    """Run MCP server"""
    mcp.run(transport="streamable-http", host="0.0.0.0", port=8000)


if __name__ == "__main__":
    import sys
    
    # Check command line arguments to determine which server to run
    if len(sys.argv) > 1:
        mode = sys.argv[1]
        if mode == "api":
            print("Starting Flask API server on port 5000...")
            run_flask_server()
        elif mode == "mcp":
            print("Starting MCP server on port 8000...")
            run_mcp_server()
        elif mode == "both":
            print("Starting both servers...")
            # Start Flask server in a separate thread
            flask_thread = threading.Thread(target=run_flask_server, daemon=True)
            flask_thread.start()
            print("Flask API server started on port 5000")
            
            # Start MCP server in main thread
            print("Starting MCP server on port 8000...")
            run_mcp_server()
        else:
            print("Usage: python main.py [api|mcp|both]")
            print("  api  - Run only Flask API server on port 5000")
            print("  mcp  - Run only MCP server on port 8000")
            print("  both - Run both servers (API on 5000, MCP on 8000)")
            sys.exit(1)
    else:
        print("Usage: python main.py [api|mcp|both]")
        print("  api  - Run only Flask API server on port 5000")
        print("  mcp  - Run only MCP server on port 8000")
        print("  both - Run both servers (API on 5000, MCP on 8000)")
        sys.exit(1)
