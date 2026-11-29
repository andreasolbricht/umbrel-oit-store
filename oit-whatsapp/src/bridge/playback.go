package main

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"go.mau.fi/whatsmeow"
)

// localMedia is a downloaded WhatsApp file plus an optional playable copy.
// Playback files live under store/media and are the only media path the gateway publishes.
type localMedia struct {
	OK           bool
	MediaType    string
	Filename     string
	Path         string
	PlaybackPath string
	PlaybackMime string
	MediaURL     string
	Err          error
}

func safeMediaID(messageID string) string {
	var b strings.Builder
	for _, r := range messageID {
		switch {
		case r >= 'a' && r <= 'z', r >= 'A' && r <= 'Z', r >= '0' && r <= '9', r == '-', r == '_':
			b.WriteRune(r)
		default:
			b.WriteByte('_')
		}
	}
	if b.Len() == 0 {
		return "media"
	}
	return b.String()
}

func mediaKindFromPath(mediaPath string) (string, string) {
	if mediaPath == "" {
		return "", ""
	}
	filename := filepath.Base(mediaPath)
	switch strings.ToLower(filepath.Ext(mediaPath)) {
	case ".jpg", ".jpeg", ".png", ".gif", ".webp":
		return "image", filename
	case ".ogg", ".opus", ".mp3", ".m4a", ".wav":
		return "audio", filename
	case ".mp4", ".avi", ".mov":
		return "video", filename
	default:
		return "document", filename
	}
}

// writeAudioPlayback stores the decrypted ogg/opus bytes and, when ffmpeg is
// available, an m4a copy for players that do not handle opus. It never transcribes.
func writeAudioPlayback(messageID string, data []byte) (playPath, playMime, mediaURL string, err error) {
	if err = os.MkdirAll(filepath.Join("store", "media"), 0755); err != nil {
		return "", "", "", err
	}
	id := safeMediaID(messageID)
	oggPath := filepath.Join("store", "media", id+".ogg")
	if err = os.WriteFile(oggPath, data, 0644); err != nil {
		return "", "", "", err
	}
	absOgg, err := filepath.Abs(oggPath)
	if err != nil {
		return "", "", "", err
	}
	mp3Path := filepath.Join("store", "media", id+".mp3")
	if convErr := convertOggToMP3(oggPath, mp3Path); convErr == nil {
		if absMP3, absErr := filepath.Abs(mp3Path); absErr == nil {
			return absMP3, "audio/mpeg", "/media/" + id + ".mp3", nil
		}
	}
	m4aPath := filepath.Join("store", "media", id+".m4a")
	if convErr := convertOggToM4A(oggPath, m4aPath); convErr != nil {
		return absOgg, "audio/ogg", "/media/" + id + ".ogg", nil
	}
	absM4A, err := filepath.Abs(m4aPath)
	if err != nil {
		return absOgg, "audio/ogg", "/media/" + id + ".ogg", nil
	}
	return absM4A, "audio/mp4", "/media/" + id + ".m4a", nil
}

func convertOggToMP3(inPath, outPath string) error {
	if _, err := exec.LookPath("ffmpeg"); err != nil {
		return err
	}
	cmd := exec.Command("ffmpeg", "-y", "-i", inPath, "-vn", "-c:a", "libmp3lame", "-q:a", "5", outPath)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	if err := cmd.Run(); err != nil {
		_ = os.Remove(outPath)
		return fmt.Errorf("ffmpeg: %w", err)
	}
	return nil
}

func existingPlayback(messageID string) (path, mime, mediaURL string, ok bool) {
	id := safeMediaID(messageID)
	candidates := []struct {
		ext  string
		mime string
	}{
		{".mp3", "audio/mpeg"},
		{".m4a", "audio/mp4"},
		{".ogg", "audio/ogg"},
	}
	for _, candidate := range candidates {
		local := filepath.Join("store", "media", id+candidate.ext)
		info, err := os.Stat(local)
		if err != nil || info.Size() == 0 {
			continue
		}
		abs, err := filepath.Abs(local)
		if err != nil {
			continue
		}
		return abs, candidate.mime, "/media/" + id + candidate.ext, true
	}
	return "", "", "", false
}

func convertOggToM4A(inPath, outPath string) error {
	if _, err := exec.LookPath("ffmpeg"); err != nil {
		return err
	}
	cmd := exec.Command("ffmpeg", "-y", "-i", inPath, "-vn", "-c:a", "aac", "-b:a", "64k", outPath)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	if err := cmd.Run(); err != nil {
		_ = os.Remove(outPath)
		return fmt.Errorf("ffmpeg: %w", err)
	}
	return nil
}

func downloadMediaForClient(client *whatsmeow.Client, messageStore *MessageStore, messageID, chatJID string) localMedia {
	if path, mime, mediaURL, found := existingPlayback(messageID); found {
		return localMedia{
			OK:           true,
			MediaType:    "audio",
			Filename:     filepath.Base(path),
			Path:         path,
			PlaybackPath: path,
			PlaybackMime: mime,
			MediaURL:     mediaURL,
		}
	}
	ok, mediaType, filename, path, err := downloadMedia(client, messageStore, messageID, chatJID)
	result := localMedia{
		OK:        ok,
		MediaType: mediaType,
		Filename:  filename,
		Path:      path,
		Err:       err,
	}
	if !ok || err != nil || mediaType != "audio" {
		return result
	}
	data, readErr := os.ReadFile(path)
	if readErr != nil {
		result.OK = false
		result.Err = readErr
		return result
	}
	playPath, playMime, mediaURL, playErr := writeAudioPlayback(messageID, data)
	if playErr != nil {
		result.PlaybackPath = path
		result.PlaybackMime = "audio/ogg"
		return result
	}
	result.PlaybackPath = playPath
	result.PlaybackMime = playMime
	result.MediaURL = mediaURL
	return result
}
