package main

import (
	"bufio"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"
)

func TestWebhookReceivesMessageAndFileURLIsIgnored(t *testing.T) {
	hub, warn := newEventHub("file:///tmp/nope")
	if warn == "" || hub.webhook != "" {
		t.Fatalf("file URL should be ignored, warn=%q webhook=%q", warn, hub.webhook)
	}

	body := make(chan map[string]any, 1)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-OIT-Event") != "whatsapp" {
			t.Errorf("missing event header")
		}
		var payload map[string]any
		if err := json.NewDecoder(r.Body).Decode(&payload); err != nil {
			t.Error(err)
		}
		body <- payload
		w.WriteHeader(http.StatusNoContent)
	}))
	defer server.Close()

	hub, warn = newEventHub(server.URL)
	if warn != "" {
		t.Fatal(warn)
	}
	publishStoredMessage(hub, "m1", "491700@s.whatsapp.net", "491700", "hi", "", "", time.Date(2026, 11, 29, 14, 0, 0, 0, time.UTC), false)

	select {
	case payload := <-body:
		if payload["type"] != "message" || payload["id"] != "m1" || payload["content"] != "hi" {
			t.Fatalf("payload = %#v", payload)
		}
		if payload["is_from_me"] != false {
			t.Fatalf("is_from_me = %#v", payload["is_from_me"])
		}
	case <-time.After(2 * time.Second):
		t.Fatal("webhook was not called")
	}
}

func TestSSEStreamsPublishedEvent(t *testing.T) {
	hub, _ := newEventHub("")
	server := httptest.NewServer(http.HandlerFunc(hub.serveSSE))
	defer server.Close()

	req, err := http.NewRequest(http.MethodGet, server.URL, nil)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	reader := bufio.NewReader(resp.Body)

	go func() {
		time.Sleep(50 * time.Millisecond)
		hub.publish(map[string]any{"type": "message", "id": "sse-1"})
	}()

	deadline := time.Now().Add(2 * time.Second)
	var data string
	for time.Now().Before(deadline) && !strings.Contains(data, "sse-1") {
		line, err := reader.ReadString('\n')
		if err != nil {
			t.Fatal(err)
		}
		data += line
	}
	if !strings.Contains(data, "data: ") || !strings.Contains(data, "sse-1") {
		t.Fatalf("sse body = %q", data)
	}
}

func TestNilHubDoesNotPanic(t *testing.T) {
	publishStoredMessage(nil, "x", "y", "z", "c", "", "", time.Now(), false)
}

func TestPlaybackIDCannotEscapeStore(t *testing.T) {
	dir := t.TempDir()
	t.Chdir(dir)
	id := safeMediaID("../whatsapp.db")
	if strings.ContainsAny(id, "/.\\") || strings.Contains(id, "..") {
		t.Fatalf("unsafe id %q", id)
	}
	path, mime, mediaURL, err := writeAudioPlayback("../whatsapp.db", []byte("not-an-ogg"))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(mediaURL, "..") || !strings.HasPrefix(mediaURL, "/media/") {
		t.Fatalf("url %q", mediaURL)
	}
	if mime == "" || path == "" {
		t.Fatalf("path %q mime %q", path, mime)
	}
	if _, err := os.Stat(path); err != nil {
		t.Fatal(err)
	}
}
