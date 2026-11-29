package main

import (
	"database/sql"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestMigrationKeepsMessagesAndSessionFile(t *testing.T) {
	dir := t.TempDir()
	sentinel := []byte("session-keep")
	sessionPath := filepath.Join(dir, "whatsapp.db")
	if err := os.WriteFile(sessionPath, sentinel, 0600); err != nil {
		t.Fatal(err)
	}

	dbPath := filepath.Join(dir, "messages.db")
	db, err := sql.Open("sqlite3", "file:"+dbPath+"?_foreign_keys=on")
	if err != nil {
		t.Fatal(err)
	}
	_, err = db.Exec(`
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
	`)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := db.Exec(`INSERT INTO chats (jid, name, last_message_time) VALUES (?, ?, ?)`,
		"491700@s.whatsapp.net", "Ada", time.Now().UTC()); err != nil {
		t.Fatal(err)
	}
	if _, err := db.Exec(`INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me) VALUES (?, ?, ?, ?, ?, ?)`,
		"old", "491700@s.whatsapp.net", "491700", "hello", time.Now().UTC(), 0); err != nil {
		t.Fatal(err)
	}
	db.Close()

	store, err := NewMessageStoreAt(dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	var content string
	var status sql.NullString
	if err := store.db.QueryRow(`SELECT content, send_status FROM messages WHERE id = ?`, "old").Scan(&content, &status); err != nil {
		t.Fatal(err)
	}
	if content != "hello" {
		t.Fatalf("content = %q", content)
	}
	if status.Valid {
		t.Fatalf("existing row gained a send status: %q", status.String)
	}
	got, err := os.ReadFile(sessionPath)
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != string(sentinel) {
		t.Fatalf("session file changed: %q", got)
	}
}

func TestStoreOutgoingKeepsChatNameAndStatus(t *testing.T) {
	store, err := NewMessageStoreAt(filepath.Join(t.TempDir(), "messages.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	jid := "491700@s.whatsapp.net"
	when := time.Date(2026, 11, 29, 14, 0, 0, 0, time.UTC)
	if err := store.StoreChat(jid, "Ada", when); err != nil {
		t.Fatal(err)
	}
	if err := store.StoreOutgoing("ABC", jid, "491711", "hi", "", "", when.Add(time.Minute)); err != nil {
		t.Fatal(err)
	}

	var name, content, status string
	var fromMe bool
	if err := store.db.QueryRow(`SELECT name FROM chats WHERE jid = ?`, jid).Scan(&name); err != nil {
		t.Fatal(err)
	}
	if name != "Ada" {
		t.Fatalf("chat name wiped: %q", name)
	}
	if err := store.db.QueryRow(`SELECT content, is_from_me, IFNULL(send_status, '') FROM messages WHERE id = ?`, "ABC").Scan(&content, &fromMe, &status); err != nil {
		t.Fatal(err)
	}
	if content != "hi" || !fromMe || status != "sent" {
		t.Fatalf("stored outgoing = %q fromMe=%v status=%q", content, fromMe, status)
	}

	if err := store.StoreMessage("ABC", jid, "491711", "hi there", when.Add(time.Minute), true, "", "", "", nil, nil, nil, 0, "", ""); err != nil {
		t.Fatal(err)
	}
	if err := store.db.QueryRow(`SELECT content, IFNULL(send_status, '') FROM messages WHERE id = ?`, "ABC").Scan(&content, &status); err != nil {
		t.Fatal(err)
	}
	if content != "hi there" || status != "sent" {
		t.Fatalf("upsert lost status or content: %q %q", content, status)
	}

	if err := store.UpdateSendStatus("ABC", jid, "delivered"); err != nil {
		t.Fatal(err)
	}
	if err := store.UpdateSendStatus("ABC", jid, "sent"); err != nil {
		t.Fatal(err)
	}
	if err := store.db.QueryRow(`SELECT send_status FROM messages WHERE id = ?`, "ABC").Scan(&status); err != nil {
		t.Fatal(err)
	}
	if status != "delivered" {
		t.Fatalf("status downgraded to %q", status)
	}
}
