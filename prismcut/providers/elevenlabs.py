"""ElevenLabs: TTS voices, sound effects, Eleven Music and Scribe speech-to-text.

Docs: https://elevenlabs.io/docs - key: https://elevenlabs.io/app/settings/api-keys
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from ..core import http
from ..core.captions import Segment, group_words_into_segments
from ..core.http import ProviderError
from .base import Adapter, CancelFn, ProgressFn

DEFAULT_VOICE = "21m00Tcm4TlvDq8ikWAM"  # "Rachel"


class ElevenLabs(Adapter):
    name = "elevenlabs"
    label = "ElevenLabs"

    def _headers(self, json_ct: bool = True) -> dict:
        h = {"xi-api-key": self.key()}
        if json_ct:
            h["Content-Type"] = "application/json"
        return h

    def voices(self) -> list[tuple[str, str]]:
        try:
            data = http.request_json("GET", self.base_url() + "/v1/voices",
                                     headers=self._headers(False), timeout=30)
            return [(v.get("name", "?"), v.get("voice_id", "")) for v in data.get("voices", [])]
        except ProviderError:
            return []

    def tts(self, model: str, text: str, voice: str = "", params: Optional[dict] = None) -> str:
        voice_id = voice or DEFAULT_VOICE
        body = {"text": text, "model_id": model}
        data = http.request_bytes(
            "POST", f"{self.base_url()}/v1/text-to-speech/{voice_id}",
            headers=self._headers(), json_body=body,
            params={"output_format": "mp3_44100_128"}, timeout=300)
        return self._save_bytes(data, "tts", ".mp3")

    def sound_effect(self, model: str, text: str, params: Optional[dict] = None) -> str:
        params = params or {}
        body: dict = {"text": text}
        if params.get("duration"):
            body["duration_seconds"] = float(params["duration"])
        if params.get("prompt_influence") is not None:
            body["prompt_influence"] = float(params["prompt_influence"])
        data = http.request_bytes("POST", self.base_url() + "/v1/sound-generation",
                                  headers=self._headers(), json_body=body, timeout=300)
        return self._save_bytes(data, "sfx", ".mp3")

    def music(self, model: str, prompt: str, params: Optional[dict] = None,
              progress: Optional[ProgressFn] = None,
              should_cancel: Optional[CancelFn] = None) -> str:
        params = params or {}
        body: dict = {"prompt": prompt}
        if params.get("duration"):
            body["music_length_ms"] = int(float(params["duration"]) * 1000)
        data = http.request_bytes("POST", self.base_url() + "/v1/music",
                                  headers=self._headers(), json_body=body, timeout=600)
        return self._save_bytes(data, "music", ".mp3")

    # ----------------------------------------------------- speech to text
    def _scribe(self, model: str, audio) -> dict:
        """One synchronous multipart call. Audio OR video files are accepted
        directly (up to 5 GB), so nothing is extracted first. Audio-event tags
        are switched off so a transcript doesn't contain "(laughter)"."""
        path = Path(audio)
        files = {"file": (path.name, path.read_bytes(), http.guess_mime(path))}
        form = {"model_id": model, "timestamps_granularity": "word", "tag_audio_events": "false"}
        return http.request_json("POST", self.base_url() + "/v1/speech-to-text",
                                 headers=self._headers(False), data=form, files=files, timeout=900)

    @staticmethod
    def _scribe_words(payload: dict) -> list[dict]:
        """Single-channel responses carry `words`; a multichannel one carries
        `transcripts[].words` instead - merge those back into time order."""
        words = list(payload.get("words") or [])
        for channel in payload.get("transcripts") or []:
            words.extend(channel.get("words") or [])
        return sorted(words, key=lambda w: w.get("start") or 0.0) if payload.get("transcripts") else words

    def transcribe(self, model: str, audio) -> str:
        payload = self._scribe(model, audio)
        if payload.get("text") is not None:
            return str(payload["text"])
        return " ".join(str(c.get("text", "")) for c in payload.get("transcripts") or []).strip()

    def transcribe_segments(self, model: str, audio) -> list[Segment]:
        """Scribe returns words, not sentences, so group them into caption-sized
        segments (core.captions.group_words_into_segments)."""
        payload = self._scribe(model, audio)
        segments = group_words_into_segments(self._scribe_words(payload))
        if not segments and str(payload.get("text") or "").strip():
            # Text but no usable word timing: one caption spanning the clip beats none.
            segments = [Segment(0.0, float(payload.get("audio_duration_secs") or 0.0),
                                str(payload["text"]).strip())]
        return segments

    def test_key(self) -> tuple[bool, str]:
        try:
            http.request_json("GET", self.base_url() + "/v1/user",
                              headers=self._headers(False), timeout=20)
            return True, "Key OK"
        except ProviderError as e:
            return False, str(e)
