"""Unit tests for message listing, the send lock, and media payload shape."""

import asyncio
import base64
import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import jsonschema

import confirm
import main
import whatsapp


SCHEMA = """
CREATE TABLE chats (
    jid TEXT PRIMARY KEY,
    name TEXT,
    last_message_time TIMESTAMP
);
CREATE TABLE messages (
    id TEXT,
    chat_jid TEXT,
    sender TEXT,
    content TEXT,
    timestamp TIMESTAMP,
    is_from_me BOOLEAN,
    media_type TEXT,
    filename TEXT,
    url TEXT,
    media_key BLOB,
    file_sha256 BLOB,
    file_enc_sha256 BLOB,
    file_length INTEGER,
    PRIMARY KEY (id, chat_jid),
    FOREIGN KEY (chat_jid) REFERENCES chats(jid)
);
"""


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "messages.db")
        self.session = os.path.join(self.tmp.name, "whatsapp.db")
        with open(self.session, "wb") as handle:
            handle.write(b"session-keep")
        conn = sqlite3.connect(self.db_path)
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT INTO chats (jid, name, last_message_time) VALUES (?, ?, ?)",
            ("491700@s.whatsapp.net", "Ada", "2026-11-29 14:40:00+00:00"),
        )
        conn.execute(
            """
            INSERT INTO messages
            (id, chat_jid, sender, content, timestamp, is_from_me, media_type)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "m-null",
                "491700@s.whatsapp.net",
                "491700",
                None,
                "2026-11-29 14:39:00.123456789+00:00",
                0,
                "audio",
            ),
        )
        conn.execute(
            """
            INSERT INTO messages
            (id, chat_jid, sender, content, timestamp, is_from_me, media_type)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "m-text",
                "491700@s.whatsapp.net",
                "491700",
                "hello",
                "2026-11-29 14:40:00+00:00",
                1,
                None,
            ),
        )
        conn.commit()
        conn.close()
        self.previous = whatsapp.MESSAGES_DB_PATH
        whatsapp.MESSAGES_DB_PATH = self.db_path

    def tearDown(self):
        whatsapp.MESSAGES_DB_PATH = self.previous
        with open(self.session, "rb") as handle:
            self.assertEqual(handle.read(), b"session-keep")
        self.tmp.cleanup()

    def test_list_messages_keeps_nulls_and_utc_timestamps(self):
        rows = whatsapp.list_messages(include_context=False, limit=10)
        self.assertIsInstance(rows, list)
        self.assertGreaterEqual(len(rows), 2)
        audio = next(row for row in rows if row["id"] == "m-null")
        self.assertIsNone(audio["content"])
        self.assertEqual(audio["media_type"], "audio")
        self.assertIs(audio["is_from_me"], False)
        self.assertTrue(audio["timestamp"].tzinfo is not None)
        self.assertTrue(audio["timestamp"].strftime("%Y-%m-%dT%H:%M:%S").startswith("2026-11-29T14:39:00"))
        context = whatsapp.get_message_context("m-text", before=5, after=5)
        self.assertEqual(context["message"]["content"], "hello")
        self.assertEqual([item["id"] for item in context["before"]], ["m-null"])
        self.assertEqual(context["before"][0]["content"], None)

    def test_list_chats_without_last_message_is_not_empty(self):
        chats = whatsapp.list_chats(include_last_message=False, limit=10)
        self.assertEqual(len(chats), 1)
        self.assertEqual(chats[0]["jid"], "491700@s.whatsapp.net")
        self.assertIsNone(chats[0]["last_message"])
        self.assertIsNone(chats[0]["last_sender"])
        self.assertIsNone(chats[0]["last_is_from_me"])
        self.assertIsNotNone(chats[0]["last_message_time"])

    def test_list_chats_with_last_message(self):
        chats = whatsapp.list_chats(include_last_message=True, limit=10)
        self.assertEqual(len(chats), 1)
        self.assertEqual(chats[0]["last_message"], "hello")
        self.assertIs(chats[0]["last_is_from_me"], True)

    def test_send_status_column_is_added_without_dropping_rows(self):
        rows = whatsapp.list_messages(include_context=False, limit=10)
        self.assertEqual({row["id"] for row in rows}, {"m-null", "m-text"})
        conn = sqlite3.connect(self.db_path)
        cols = {info[1] for info in conn.execute("PRAGMA table_info(messages)")}
        conn.close()
        self.assertIn("send_status", cols)

    def test_fastmcp_output_matches_schema(self):
        async def run():
            messages_tool = await main.mcp.get_tool("list_messages")
            listed = await messages_tool.run({"include_context": False, "limit": 10})
            jsonschema.validate(listed.structured_content, messages_tool.output_schema)
            payload = json.loads(json.dumps(listed.structured_content))
            audio = next(item for item in payload["result"] if item["id"] == "m-null")
            self.assertIsNone(audio["content"])
            self.assertTrue(audio["timestamp"].startswith("2026-11-29T14:39:00"))
            self.assertTrue(audio["timestamp"].endswith("Z"))
            self.assertIs(audio["is_from_me"], False)

            chats_tool = await main.mcp.get_tool("list_chats")
            chats = await chats_tool.run({"include_last_message": False, "limit": 10})
            jsonschema.validate(chats.structured_content, chats_tool.output_schema)
            self.assertEqual(len(chats.structured_content["result"]), 1)
            self.assertIsNone(chats.structured_content["result"][0]["last_message"])

        asyncio.run(run())


class ConfirmTests(unittest.TestCase):
    def test_missing_token_does_not_post(self):
        with mock.patch("whatsapp.requests.post") as post:
            result = whatsapp.send_message("491700", "hi", None)
        post.assert_not_called()
        self.assertFalse(result["success"])
        self.assertIn("confirm_token", result["message"])

    def test_token_is_single_use_and_bound_to_text(self):
        prepared = confirm.prepare("491700", "text", message="hi")
        token = prepared["confirm_token"]
        self.assertEqual(len(prepared["preview"]["text_sha256"]), 64)
        with mock.patch("whatsapp.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {
                "success": True,
                "message": "sent",
                "id": "abc",
                "timestamp": "2026-11-29T14:00:00Z",
                "send_status": "sent",
            }
            ok = whatsapp.send_message("491700", "hi", token)
            wrong = whatsapp.send_message("491700", "hi", token)
            mismatched = confirm.prepare("491700", "text", message="other")
            blocked = whatsapp.send_message("491700", "nope", mismatched["confirm_token"])
        self.assertTrue(ok["success"])
        self.assertEqual(ok["id"], "abc")
        self.assertFalse(wrong["success"])
        self.assertFalse(blocked["success"])
        self.assertEqual(post.call_count, 1)

    def test_expired_token_does_not_post(self):
        prepared = confirm.prepare("491700", "text", message="later")
        token = prepared["confirm_token"]
        with confirm._lock:
            confirm._tokens[token]["expires"] = 0
        with mock.patch("whatsapp.requests.post") as post:
            result = whatsapp.send_message("491700", "later", token)
        post.assert_not_called()
        self.assertFalse(result["success"])

    def test_file_token_hashes_bytes(self):
        with tempfile.NamedTemporaryFile(delete=False) as handle:
            handle.write(b"voice-bytes")
            path = handle.name
        self.addCleanup(lambda: os.remove(path) if os.path.exists(path) else None)
        prepared = confirm.prepare("491700", "audio", media_path=path)
        with open(path, "ab") as handle:
            handle.write(b"-changed")
        with mock.patch("whatsapp.requests.post") as post:
            result = whatsapp.send_audio_message("491700", path, prepared["confirm_token"])
        post.assert_not_called()
        self.assertFalse(result["success"])


class MediaTests(unittest.TestCase):
    def test_fetch_returns_base64_and_safe_url(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db_path = os.path.join(tmp.name, "messages.db")
        audio_path = os.path.join(tmp.name, "note.ogg")
        with open(audio_path, "wb") as handle:
            handle.write(b"OggS-test")
        previous = whatsapp.MESSAGES_DB_PATH
        whatsapp.MESSAGES_DB_PATH = db_path
        self.addCleanup(lambda: setattr(whatsapp, "MESSAGES_DB_PATH", previous))

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = {
            "success": True,
            "message": "ok",
            "filename": "note.ogg",
            "path": audio_path,
            "playback_path": audio_path,
            "media_type": "audio",
            "playback_mime": "audio/ogg",
            "media_url": "/media/note.ogg",
        }
        with mock.patch("whatsapp.requests.post", return_value=response):
            result = whatsapp.fetch_media("m1", "491700@s.whatsapp.net", audio_only=True)
        self.assertTrue(result["success"])
        self.assertEqual(base64.b64decode(result["audio_base64"]), b"OggS-test")
        self.assertEqual(result["media_url"], "/media/note.ogg")
        self.assertNotIn("transcript", json.dumps(result).lower())

    def test_rejects_path_outside_store_and_unsafe_url(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        outside = tempfile.NamedTemporaryFile(delete=False)
        outside.write(b"secret")
        outside.close()
        self.addCleanup(lambda: os.remove(outside.name))
        previous = whatsapp.MESSAGES_DB_PATH
        whatsapp.MESSAGES_DB_PATH = os.path.join(tmp.name, "messages.db")
        self.addCleanup(lambda: setattr(whatsapp, "MESSAGES_DB_PATH", previous))
        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = {
            "success": True,
            "path": outside.name,
            "media_type": "audio",
            "media_url": "/media/../../whatsapp.db",
        }
        with mock.patch("whatsapp.requests.post", return_value=response):
            result = whatsapp.fetch_media("m1", "a@s.whatsapp.net", audio_only=True)
        self.assertFalse(result["success"])
        self.assertIsNone(result.get("audio_base64"))


if __name__ == "__main__":
    unittest.main()
