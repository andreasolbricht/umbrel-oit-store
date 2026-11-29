package main

import (
	"context"
	"errors"
	"fmt"
	"net/url"
	"strings"
	"sync"
	"time"

	"go.mau.fi/whatsmeow"
	waProto "go.mau.fi/whatsmeow/binary/proto"
	"go.mau.fi/whatsmeow/proto/waMmsRetry"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	waLog "go.mau.fi/whatsmeow/util/log"
)

// mediaRetryHub matches a SendMediaRetryReceipt with the phone's events.MediaRetry.
type mediaRetryHub struct {
	mu      sync.Mutex
	waiters map[types.MessageID]chan *events.MediaRetry
}

func newMediaRetryHub() *mediaRetryHub {
	return &mediaRetryHub{waiters: map[types.MessageID]chan *events.MediaRetry{}}
}

var mediaRetries = newMediaRetryHub()

func (h *mediaRetryHub) deliver(evt *events.MediaRetry) {
	if h == nil || evt == nil {
		return
	}
	h.mu.Lock()
	ch := h.waiters[evt.MessageID]
	h.mu.Unlock()
	if ch == nil {
		return
	}
	select {
	case ch <- evt:
	default:
	}
}

func (h *mediaRetryHub) begin(id types.MessageID) (<-chan *events.MediaRetry, error) {
	ch := make(chan *events.MediaRetry, 1)
	h.mu.Lock()
	defer h.mu.Unlock()
	if _, exists := h.waiters[id]; exists {
		return nil, fmt.Errorf("media retry already in progress for %s", id)
	}
	h.waiters[id] = ch
	return ch, nil
}

func (h *mediaRetryHub) end(id types.MessageID) {
	h.mu.Lock()
	delete(h.waiters, id)
	h.mu.Unlock()
}

// directPathFromURL keeps the query string. WhatsApp appends &hash= to this path,
// so stripping '?' makes the CDN answer HTTP 403.
func directPathFromURL(raw string) string {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return ""
	}
	if strings.HasPrefix(raw, "/") {
		return raw
	}
	parsed, err := url.Parse(raw)
	if err != nil || parsed.Path == "" {
		return ""
	}
	if !strings.HasPrefix(parsed.Path, "/") {
		return ""
	}
	if parsed.RawQuery != "" {
		return parsed.Path + "?" + parsed.RawQuery
	}
	return parsed.Path
}

func isExpiredMedia(err error) bool {
	return errors.Is(err, whatsmeow.ErrMediaDownloadFailedWith403) ||
		errors.Is(err, whatsmeow.ErrMediaDownloadFailedWith404) ||
		errors.Is(err, whatsmeow.ErrMediaDownloadFailedWith410)
}

func mediaHTTPStatus(err error) int {
	var httpErr whatsmeow.DownloadHTTPError
	if errors.As(err, &httpErr) {
		return httpErr.StatusCode
	}
	return 0
}

func mediaKeysMissing(mediaKey, fileSHA256, fileEncSHA256 []byte) bool {
	return len(mediaKey) == 0 || len(fileSHA256) == 0 || len(fileEncSHA256) == 0
}

func missingMediaKeyError() error {
	return fmt.Errorf("Sprachnachricht kann nicht entschlüsselt werden: media_key, file_sha256 oder file_enc_sha256 fehlen in der lokalen Datenbank")
}

func downloadWithRetry(
	ctx context.Context,
	client *whatsmeow.Client,
	info *types.MessageInfo,
	mediaKey, fileSHA256, fileEncSHA256 []byte,
	messageStore *MessageStore,
	messageID, chatJID string,
	firstErr error,
) ([]byte, error) {
	if info == nil {
		return nil, fmt.Errorf("WhatsApp-Download HTTP %d, aber ohne Nachrichtenadresse ist kein Media-Retry möglich", mediaHTTPStatus(firstErr))
	}
	if len(mediaKey) == 0 {
		return nil, fmt.Errorf("WhatsApp-Download HTTP %d. Media-Retry braucht den media_key, der ist nicht gespeichert", mediaHTTPStatus(firstErr))
	}
	updates, err := mediaRetries.begin(info.ID)
	if err != nil {
		return nil, fmt.Errorf("WhatsApp-Download HTTP %d. %w", mediaHTTPStatus(firstErr), err)
	}
	defer mediaRetries.end(info.ID)
	if err := client.SendMediaRetryReceipt(ctx, info, mediaKey); err != nil {
		return nil, fmt.Errorf("WhatsApp-Download HTTP %d. Media-Retry konnte nicht angefragt werden: %w", mediaHTTPStatus(firstErr), err)
	}
	timer := time.NewTimer(45 * time.Second)
	defer timer.Stop()
	var evt *events.MediaRetry
	select {
	case evt = <-updates:
	case <-timer.C:
		return nil, fmt.Errorf("WhatsApp-Download HTTP %d. Media-Retry blieb ohne Antwort. Die Sprachnachricht liegt möglicherweise nicht mehr auf dem Telefon", mediaHTTPStatus(firstErr))
	case <-ctx.Done():
		return nil, fmt.Errorf("WhatsApp-Download HTTP %d. Media-Retry abgebrochen: %w", mediaHTTPStatus(firstErr), ctx.Err())
	}
	notif, err := whatsmeow.DecryptMediaRetryNotification(evt, mediaKey)
	if err != nil {
		return nil, fmt.Errorf("WhatsApp-Download HTTP %d. Media-Retry konnte nicht gelesen werden: %w", mediaHTTPStatus(firstErr), err)
	}
	if notif.GetResult() != waMmsRetry.MediaRetryNotification_SUCCESS || notif.GetDirectPath() == "" {
		return nil, fmt.Errorf("WhatsApp-Download HTTP %d. Media-Retry ohne neue Datei (Ergebnis %s). Die Sprachnachricht ist auf dem Telefon nicht mehr verfügbar", mediaHTTPStatus(firstErr), notif.GetResult().String())
	}
	newPath := notif.GetDirectPath()
	if messageStore != nil && messageID != "" && chatJID != "" {
		_ = messageStore.UpdateDirectPath(messageID, chatJID, newPath)
	}
	data, err := client.DownloadMediaWithPath(ctx, newPath, fileEncSHA256, fileSHA256, mediaKey, whatsmeow.MediaAudio, "audio", false)
	if err != nil {
		return nil, fmt.Errorf("WhatsApp-Download nach Media-Retry fehlgeschlagen (neue direct_path übernommen): %w", err)
	}
	return data, nil
}

func downloadLiveAudio(ctx context.Context, client *whatsmeow.Client, info *types.MessageInfo, audio *waProto.AudioMessage, messageStore *MessageStore, messageID, chatJID string) ([]byte, error) {
	if audio == nil {
		return nil, fmt.Errorf("Nachricht enthält kein Audio")
	}
	if mediaKeysMissing(audio.GetMediaKey(), audio.GetFileSHA256(), audio.GetFileEncSHA256()) {
		return nil, missingMediaKeyError()
	}
	if audio.GetDirectPath() == "" && directPathFromURL(audio.GetURL()) == "" {
		return nil, fmt.Errorf("Sprachnachricht ohne direct_path und ohne Medien-URL, Download nicht möglich")
	}
	data, err := client.Download(ctx, audio)
	if err == nil {
		return data, nil
	}
	if !isExpiredMedia(err) {
		return nil, fmt.Errorf("WhatsApp-Download fehlgeschlagen: %w", err)
	}
	return downloadWithRetry(ctx, client, info, audio.GetMediaKey(), audio.GetFileSHA256(), audio.GetFileEncSHA256(), messageStore, messageID, chatJID, err)
}

func downloadStoredAudio(ctx context.Context, client *whatsmeow.Client, messageStore *MessageStore, messageID, chatJID string) ([]byte, error) {
	stored, err := messageStore.LoadStoredMedia(messageID, chatJID)
	if err != nil {
		return nil, fmt.Errorf("Nachricht nicht in der lokalen Datenbank: %w", err)
	}
	if stored.MediaType != "audio" {
		return nil, fmt.Errorf("Nachricht ist kein Audio (media_type=%q)", stored.MediaType)
	}
	if mediaKeysMissing(stored.MediaKey, stored.FileSHA256, stored.FileEncSHA256) {
		return nil, missingMediaKeyError()
	}
	direct := stored.DirectPath
	if direct == "" {
		direct = directPathFromURL(stored.URL)
	}
	if !strings.HasPrefix(direct, "/") {
		return nil, fmt.Errorf("direct_path fehlt und die gespeicherte Medien-URL enthält keinen nutzbaren Pfad")
	}
	data, err := client.DownloadMediaWithPath(ctx, direct, stored.FileEncSHA256, stored.FileSHA256, stored.MediaKey, whatsmeow.MediaAudio, "audio", false)
	if err == nil {
		return data, nil
	}
	if !isExpiredMedia(err) {
		return nil, fmt.Errorf("WhatsApp-Download fehlgeschlagen: %w", err)
	}
	info, infoErr := messageInfoForRetry(messageID, chatJID, stored.Sender, stored.IsFromMe)
	if infoErr != nil {
		return nil, fmt.Errorf("WhatsApp-Download HTTP %d. Media-Retry nicht möglich: %w", mediaHTTPStatus(err), infoErr)
	}
	return downloadWithRetry(ctx, client, info, stored.MediaKey, stored.FileSHA256, stored.FileEncSHA256, messageStore, messageID, chatJID, err)
}

func messageInfoForRetry(id, chatJID, senderUser string, isFromMe bool) (*types.MessageInfo, error) {
	chat, err := types.ParseJID(chatJID)
	if err != nil {
		return nil, fmt.Errorf("ungültige Chat-JID %q: %w", chatJID, err)
	}
	info := &types.MessageInfo{
		MessageSource: types.MessageSource{
			Chat:     chat,
			IsFromMe: isFromMe,
			IsGroup:  chat.Server == types.GroupServer,
		},
		ID: types.MessageID(id),
	}
	switch {
	case info.IsGroup:
		if senderUser == "" {
			return nil, fmt.Errorf("Gruppennachricht ohne Absender")
		}
		if strings.Contains(senderUser, "@") {
			sender, err := types.ParseJID(senderUser)
			if err != nil {
				return nil, err
			}
			info.Sender = sender
		} else {
			info.Sender = types.NewJID(senderUser, types.DefaultUserServer)
		}
	case !isFromMe:
		info.Sender = chat
	}
	return info, nil
}

func saveIncomingAudio(client *whatsmeow.Client, messageStore *MessageStore, msg *events.Message, hub *eventHub, logger waLog.Logger) {
	if msg == nil || msg.Message == nil || msg.Message.GetAudioMessage() == nil {
		return
	}
	audio := msg.Message.GetAudioMessage()
	if mediaKeysMissing(audio.GetMediaKey(), audio.GetFileSHA256(), audio.GetFileEncSHA256()) || audio.GetDirectPath() == "" {
		logger.Warnf("voice note %s has incomplete media fields (direct_path set=%t, media_key=%d bytes, file_sha256=%d, file_enc_sha256=%d, file_length=%d)",
			msg.Info.ID, audio.GetDirectPath() != "", len(audio.GetMediaKey()), len(audio.GetFileSHA256()), len(audio.GetFileEncSHA256()), audio.GetFileLength())
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()
	data, err := downloadLiveAudio(ctx, client, &msg.Info, audio, messageStore, msg.Info.ID, msg.Info.Chat.String())
	if err != nil {
		logger.Errorf("Voice note %s: %v", msg.Info.ID, err)
		return
	}
	playPath, playMime, mediaURL, err := writeAudioPlayback(msg.Info.ID, data)
	if err != nil {
		logger.Errorf("Voice note %s saved from WhatsApp but not written locally: %v", msg.Info.ID, err)
		return
	}
	logger.Infof("Voice note %s stored at %s (%s)", msg.Info.ID, playPath, playMime)
	if hub != nil && mediaURL != "" {
		hub.publish(map[string]any{
			"type":       "media_ready",
			"id":         msg.Info.ID,
			"chat_jid":   msg.Info.Chat.String(),
			"media_url":  mediaURL,
			"mime_type":  playMime,
			"timestamp":  time.Now().UTC().Format(time.RFC3339),
			"is_from_me": msg.Info.IsFromMe,
		})
	}
}
