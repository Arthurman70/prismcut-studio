"""AssemblyAI speech-to-text with sentence timestamps.

Docs: https://www.assemblyai.com/docs - key: https://www.assemblyai.com/dashboard/signup
Built from those docs; never run against the live service.

Flow for a local file: POST /v2/upload (the raw bytes) -> {upload_url} ->
POST /v2/transcript {audio_url, speech_models} -> {id} -> poll
GET /v2/transcript/{id} (queued | processing | completed | error) -> for
captions GET /v2/transcript/{id}/sentences. The `authorization` header carries
the bare key - no "Bearer" prefix. Timestamps are MILLISECONDS.
"""
from __future__ import annotations

from pathlib import Path

from ..core import http
from ..core.captions import Segment
from ..core.http import ProviderError
from .base import Adapter


class AssemblyAI(Adapter):
    name = "assemblyai"
    label = "AssemblyAI"

    def _headers(self, content_type: str = "application/json") -> dict:
        return {"authorization": self.key(), "Content-Type": content_type}

    def _run(self, model: str, audio) -> dict:
        """Upload, submit and wait; returns the completed transcript JSON."""
        upload = http.request_json("POST", self.base_url() + "/v2/upload",
                                   headers=self._headers("application/octet-stream"),
                                   data=Path(audio).read_bytes(), timeout=900)
        audio_url = upload.get("upload_url")
        if not audio_url:
            raise ProviderError(f"AssemblyAI did not accept the upload: {str(upload)[:300]}")
        job = http.request_json("POST", self.base_url() + "/v2/transcript", headers=self._headers(),
                                json_body={"audio_url": audio_url, "speech_models": [model]},
                                timeout=120)
        transcript_id = job.get("id")
        if not transcript_id:
            raise ProviderError(f"AssemblyAI did not return a transcript id: {str(job)[:300]}")

        def fetch():
            st = http.request_json("GET", f"{self.base_url()}/v2/transcript/{transcript_id}",
                                   headers=self._headers())
            status = str(st.get("status") or "").lower()
            if status == "completed":
                return st
            if status == "error":
                raise ProviderError(f"AssemblyAI could not transcribe this file: "
                                    f"{st.get('error') or 'no reason given'}")
            return None   # queued / processing (the API allows 60 polls a minute; we do ~20)

        st = self._poll(fetch, interval=3, timeout=3600, label="AssemblyAI transcribing")
        st["id"] = transcript_id
        return st

    def transcribe(self, model: str, audio) -> str:
        return str(self._run(model, audio).get("text") or "")

    def transcribe_segments(self, model: str, audio) -> list[Segment]:
        st = self._run(model, audio)
        data = http.request_json("GET", f"{self.base_url()}/v2/transcript/{st['id']}/sentences",
                                 headers=self._headers())
        segments = [Segment(float(s.get("start") or 0) / 1000.0, float(s.get("end") or 0) / 1000.0,
                            str(s.get("text") or "").strip())
                    for s in data.get("sentences") or [] if str(s.get("text") or "").strip()]
        text = str(st.get("text") or "").strip()
        if not segments and text:
            # audio_duration is in SECONDS, unlike every other time in this API
            segments = [Segment(0.0, float(st.get("audio_duration") or 0.0), text)]
        return segments
