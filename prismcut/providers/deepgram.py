"""Deepgram: Aura-2 text-to-speech and Nova-3 speech-to-text with timestamps.

Docs: https://developers.deepgram.com/ - key: https://console.deepgram.com/
Built from those docs; never run against the live service.

Auth is `Authorization: Token <key>`. TTS: POST /v1/speak?model=<voice>... with
{"text"} answers with the audio itself. STT: POST /v1/listen with the file's raw
bytes as the body (not multipart, not JSON).
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from ..core import http
from ..core.captions import Segment, group_words_into_segments
from .base import Adapter

TTS_RATE = 24000


class Deepgram(Adapter):
    name = "deepgram"
    label = "Deepgram"

    def _headers(self, content_type: str = "application/json") -> dict:
        return {"Authorization": f"Token {self.key()}", "Content-Type": content_type}

    # ------------------------------------------------------------------ TTS
    def tts(self, model: str, text: str, voice: str = "", params: Optional[dict] = None) -> str:
        """With Aura-2 the MODEL ID is the voice (aura-2-thalia-en), so the
        voice argument has nothing to select and is ignored."""
        query = {"model": model, "encoding": "linear16", "container": "wav", "sample_rate": TTS_RATE}
        data = http.request_bytes("POST", self.base_url() + "/v1/speak", headers=self._headers(),
                                  json_body={"text": text}, params=query, timeout=300)
        # A WAV container was requested, so a real answer has a RIFF header; do
        # not offer to wrap bare PCM or an error body would become static.
        return self._save_audio_bytes(data, "tts")

    # ------------------------------------------------------------------ STT
    def _listen(self, model: str, audio) -> dict:
        path = Path(audio)
        query = {"model": model, "smart_format": "true", "punctuate": "true",
                 "utterances": "true", "paragraphs": "true"}
        return http.request_json("POST", self.base_url() + "/v1/listen",
                                 headers=self._headers(http.guess_mime(path)),
                                 data=path.read_bytes(), params=query, timeout=900)

    @staticmethod
    def _alternative(payload: dict) -> dict:
        channels = (payload.get("results") or {}).get("channels") or [{}]
        return (channels[0].get("alternatives") or [{}])[0]

    def transcribe(self, model: str, audio) -> str:
        return str(self._alternative(self._listen(model, audio)).get("transcript") or "")

    def transcribe_segments(self, model: str, audio) -> list[Segment]:
        """Utterances first (Deepgram's own speech-pause grouping, in seconds),
        then paragraph sentences, then the word list, then the bare transcript -
        each only if the one before it produced nothing."""
        payload = self._listen(model, audio)
        alt = self._alternative(payload)
        segments = [Segment(float(u.get("start") or 0.0), float(u.get("end") or 0.0),
                            str(u.get("transcript") or "").strip())
                    for u in (payload.get("results") or {}).get("utterances") or []
                    if str(u.get("transcript") or "").strip()]
        if not segments:
            for para in (alt.get("paragraphs") or {}).get("paragraphs") or []:
                for sentence in para.get("sentences") or []:
                    text = str(sentence.get("text") or "").strip()
                    if text:
                        segments.append(Segment(float(sentence.get("start") or 0.0),
                                                float(sentence.get("end") or 0.0), text))
        if not segments and alt.get("words"):
            segments = group_words_into_segments([
                {"text": w.get("punctuated_word") or w.get("word"), "type": "word",
                 "start": w.get("start"), "end": w.get("end")} for w in alt["words"]])
        transcript = str(alt.get("transcript") or "").strip()
        if not segments and transcript:
            segments = [Segment(0.0, float((payload.get("metadata") or {}).get("duration") or 0.0),
                                transcript)]
        return segments
