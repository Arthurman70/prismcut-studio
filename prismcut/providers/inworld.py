"""Inworld text-to-speech.

Docs: https://docs.inworld.ai/ - key: https://platform.inworld.ai/ (API keys; copy the
Base64 credential). Built from those docs; never run against the live service.

POST /tts/v1/voice answers with JSON {"audioContent": <base64>}. Auth is
`Authorization: Basic <credential>`, where the credential is the Base64 string
the Inworld Portal shows - it is used verbatim, not re-encoded.
"""
from __future__ import annotations

import base64
import binascii
from typing import Optional

from ..core import http
from ..core.http import ProviderError
from .base import Adapter

SAMPLE_RATE = 24000
MAX_UNITS = 2000   # the limit is in UTF-16 code units, not characters

# "Ashley" and "Dennis" are the voices the docs' examples use; neither is
# guaranteed on a fresh key, so any voice id can be typed in instead.
DEFAULT_VOICE = "Ashley"


class Inworld(Adapter):
    name = "inworld"
    label = "Inworld"

    def _headers(self) -> dict:
        key = (self.key() or "").strip()
        value = key if key.lower().startswith("basic ") else f"Basic {key}"
        return {"Authorization": value, "Content-Type": "application/json"}

    def tts(self, model: str, text: str, voice: str = "", params: Optional[dict] = None) -> str:
        units = len(text.encode("utf-16-le")) // 2
        if units > MAX_UNITS:
            raise ProviderError(f"Inworld takes up to {MAX_UNITS:,} characters per request and this "
                                f"text is {units:,}. Split it into shorter pieces.")
        body = {"text": text, "modelId": model, "voiceId": voice or DEFAULT_VOICE,
                "audioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": SAMPLE_RATE}}
        data = http.request_json("POST", self.base_url() + "/tts/v1/voice", headers=self._headers(),
                                 json_body=body, timeout=300)
        encoded = data.get("audioContent")
        if not encoded:
            raise ProviderError(f"Inworld returned no audio: {str(data)[:300]}")
        try:
            raw = base64.b64decode("".join(str(encoded).split()), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ProviderError("Inworld returned audio that is not valid base64.") from exc
        # LINEAR16 comes back with a WAV header, so a RIFF check is enough; do not
        # offer to wrap bare PCM (it would turn an error body into static).
        return self._save_audio_bytes(raw, "tts")
