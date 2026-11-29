package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"
)

// eventHub fans incoming messages out to SSE subscribers and an optional webhook.
// It does not touch the WhatsApp session store.
type eventHub struct {
	mu      sync.Mutex
	subs    map[chan []byte]struct{}
	webhook string
	client  *http.Client
}

func newEventHub(webhookURL string) (*eventHub, string) {
	hub := &eventHub{
		subs:   map[chan []byte]struct{}{},
		client: &http.Client{Timeout: 5 * time.Second},
	}
	webhookURL = strings.TrimSpace(webhookURL)
	if webhookURL == "" {
		return hub, ""
	}
	parsed, err := url.Parse(webhookURL)
	if err != nil || (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Host == "" {
		return hub, "WA_WEBHOOK_URL ignored: need an http(s) URL"
	}
	hub.webhook = webhookURL
	return hub, ""
}

func (h *eventHub) subscribe() chan []byte {
	ch := make(chan []byte, 8)
	h.mu.Lock()
	h.subs[ch] = struct{}{}
	h.mu.Unlock()
	return ch
}

func (h *eventHub) unsubscribe(ch chan []byte) {
	h.mu.Lock()
	delete(h.subs, ch)
	h.mu.Unlock()
}

func (h *eventHub) publish(event map[string]any) {
	if h == nil {
		return
	}
	body, err := json.Marshal(event)
	if err != nil {
		return
	}
	h.mu.Lock()
	subs := make([]chan []byte, 0, len(h.subs))
	for ch := range h.subs {
		subs = append(subs, ch)
	}
	webhook := h.webhook
	h.mu.Unlock()
	for _, ch := range subs {
		select {
		case ch <- body:
		default:
		}
	}
	if webhook != "" {
		go h.postWebhook(webhook, body)
	}
}

func (h *eventHub) postWebhook(target string, body []byte) {
	req, err := http.NewRequest(http.MethodPost, target, bytes.NewReader(body))
	if err != nil {
		fmt.Printf("webhook request was not built: %v\n", err)
		return
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-OIT-Event", "whatsapp")
	resp, err := h.client.Do(req)
	if err != nil {
		fmt.Printf("webhook delivery failed: %v\n", err)
		return
	}
	resp.Body.Close()
	if resp.StatusCode >= 300 {
		fmt.Printf("webhook returned HTTP %d\n", resp.StatusCode)
	}
}

func (h *eventHub) serveSSE(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
		return
	}
	flusher, ok := w.(http.Flusher)
	if !ok {
		http.Error(w, "streaming is not supported", http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-cache")
	w.Header().Set("Connection", "keep-alive")
	fmt.Fprintf(w, ": ok\n\n")
	flusher.Flush()

	ch := h.subscribe()
	defer h.unsubscribe(ch)
	tick := time.NewTicker(15 * time.Second)
	defer tick.Stop()
	for {
		select {
		case <-r.Context().Done():
			return
		case <-tick.C:
			fmt.Fprintf(w, ": ping\n\n")
			flusher.Flush()
		case body := <-ch:
			fmt.Fprintf(w, "data: %s\n\n", body)
			flusher.Flush()
		}
	}
}

func publishStoredMessage(hub *eventHub, id, chatJID, sender, content, mediaType, sendStatus string, ts time.Time, isFromMe bool) {
	if hub == nil {
		return
	}
	if ts.IsZero() {
		ts = time.Now().UTC()
	}
	hub.publish(map[string]any{
		"type":        "message",
		"id":          id,
		"chat_jid":    chatJID,
		"sender":      sender,
		"content":     emptyAsNil(content),
		"timestamp":   ts.UTC().Format(time.RFC3339),
		"is_from_me":  isFromMe,
		"media_type":  emptyAsNil(mediaType),
		"send_status": emptyAsNil(sendStatus),
	})
}

func emptyAsNil(value string) any {
	if value == "" {
		return nil
	}
	return value
}

func receiptStatus(kind string) string {
	switch kind {
	case "", "delivered", "sender":
		return "delivered"
	case "read", "read-self":
		return "read"
	case "played":
		return "played"
	default:
		if kind == "" {
			return "delivered"
		}
		return kind
	}
}
