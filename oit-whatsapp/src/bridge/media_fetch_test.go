package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
)

func TestDirectPathKeepsCDNQuery(t *testing.T) {
	raw := "https://mmg.whatsapp.net/v/t62.7118-24/abc.enc?ccb=11-4&oh=xyz"
	got := directPathFromURL(raw)
	if got != "/v/t62.7118-24/abc.enc?ccb=11-4&oh=xyz" {
		t.Fatalf("path = %q", got)
	}
	if !strings.Contains(got, "?") {
		t.Fatal("query string was stripped; that makes WhatsApp answer HTTP 403")
	}
	if directPathFromURL(got) != got {
		t.Fatalf("absolute path was rewritten: %q", directPathFromURL(got))
	}
	if directPathFromURL("") != "" {
		t.Fatal("empty path")
	}
}

func TestMediaKeysRoundTripDoesNotTouchSession(t *testing.T) {
	dir := t.TempDir()
	sentinel := []byte("session-keep")
	if err := os.WriteFile(filepath.Join(dir, "whatsapp.db"), sentinel, 0600); err != nil {
		t.Fatal(err)
	}
	store, err := NewMessageStoreAt(filepath.Join(dir, "messages.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	jid := "491700@s.whatsapp.net"
	when := time.Date(2026, 11, 29, 15, 34, 0, 0, time.UTC)
	if err := store.StoreChat(jid, "Ada", when); err != nil {
		t.Fatal(err)
	}
	key := []byte{1, 2, 3, 4}
	sha := bytes.Repeat([]byte{9}, 32)
	enc := bytes.Repeat([]byte{8}, 32)
	direct := "/v/t62.7118-24/voice.enc?ccb=11-4&oh=abc"
	if err := store.StoreMessage("voice1", jid, "491700", "", when, false, "audio", "a.ogg", "https://mmg.whatsapp.net"+direct, key, sha, enc, 1200, "", direct); err != nil {
		t.Fatal(err)
	}
	loaded, err := store.LoadStoredMedia("voice1", jid)
	if err != nil {
		t.Fatal(err)
	}
	if loaded.MediaType != "audio" || loaded.DirectPath != direct || loaded.FileLength != 1200 || loaded.IsFromMe {
		t.Fatalf("loaded = %+v", loaded)
	}
	if !bytes.Equal(loaded.MediaKey, key) || !bytes.Equal(loaded.FileSHA256, sha) || !bytes.Equal(loaded.FileEncSHA256, enc) {
		t.Fatal("media key material was not stored")
	}
	got, err := os.ReadFile(filepath.Join(dir, "whatsapp.db"))
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(got, sentinel) {
		t.Fatal("session file changed")
	}
}

func TestRetryHubDeliversMatchingEvent(t *testing.T) {
	hub := newMediaRetryHub()
	ch, err := hub.begin("msg-1")
	if err != nil {
		t.Fatal(err)
	}
	hub.deliver(&events.MediaRetry{MessageID: "msg-1", Ciphertext: []byte("cipher")})
	select {
	case evt := <-ch:
		if string(evt.Ciphertext) != "cipher" {
			t.Fatalf("event = %#v", evt)
		}
	case <-time.After(time.Second):
		t.Fatal("retry event was not delivered")
	}
	hub.end("msg-1")
}

func TestMessageInfoForRetry(t *testing.T) {
	info, err := messageInfoForRetry("id", "491700@s.whatsapp.net", "491700", false)
	if err != nil {
		t.Fatal(err)
	}
	if info.Chat.User != "491700" || info.Sender.User != "491700" || info.IsGroup {
		t.Fatalf("info = %+v", info)
	}
	group, err := messageInfoForRetry("id", "120363@g.us", "491711", false)
	if err != nil {
		t.Fatal(err)
	}
	if !group.IsGroup || group.Sender.Server != types.DefaultUserServer {
		t.Fatalf("group = %+v", group)
	}
}
