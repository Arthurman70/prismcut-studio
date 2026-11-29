"""Cartesia text-to-speech (Sonic).

Docs: https://docs.cartesia.ai/api-reference/tts/bytes - key: https://play.cartesia.ai/keys
Built from those docs; never run against the live service.

POST /tts/bytes answers with the audio itself (not JSON). The
`Cartesia-Version` header is mandatory and the docs list a single allowed
value.
"""
from __future__ import annotations

from typing import Optional

from ..core import http
from .base import Adapter

API_VERSION = "2026-08-14"
SAMPLE_RATE = 44100

# One of the two voices the model page lists to "try" (Skylar); Daniel is
# 47c38ca4-5f35-497b-b1a3-415245fb35e1. Whether either works on every plan is
# not stated, so a user can paste any voice id from their own library instead.
DEFAULT_VOICE = "db6b0ed5-d5d3-463d-ae85-518a07d3c2b4"


class Cartesia(Adapter):
    name = "cartesia"
    label = "Cartesia"

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.key()}", "Cartesia-Version": API_VERSION,
                "Content-Type": "application/json"}

    def tts(self, model: str, text: str, voice: str = "", params: Optional[dict] = None) -> str:
        body = {
            "model_id": model,
            "transcript": text,
            "voice": {"id": voice or DEFAULT_VOICE},
            "output_format": {"container": "wav", "encoding": "pcm_s16le", "sample_rate": SAMPLE_RATE},
        }
        language = (params or {}).get("language")
        if language:
            body["language"] = language
        data = http.request_bytes("POST", self.base_url() + "/tts/bytes", headers=self._headers(),
                                  json_body=body, timeout=300)
        # We asked for a WAV container, so a real answer always has a RIFF
        # header. Deliberately NOT told it may be bare PCM: that would turn a
        # JSON/HTML error body into a valid-looking WAV of static.
        return self._save_audio_bytes(data, "tts")
