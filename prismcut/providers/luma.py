"""Luma Agents API: Ray 3.2 text-to-video and image-to-video.

Docs: https://docs.agents.lumalabs.ai/ . This is Luma's NEWER API (base
https://agents.lumalabs.ai, one POST /v1/generations with a `type`); the older
Dream Machine API (docs.lumalabs.ai, ray-2, image URLs only) is not
implemented. The provider id is `luma_agents`, not `luma`, on purpose:
Settings.get_key also tries {PROVIDER}_API_KEY, so a plain `luma` id would
silently pick up a legacy LUMA_API_KEY and answer every call with a 401.
Built from the docs; never run against the live service.

Flow: POST /v1/generations -> {id} -> poll GET /v1/generations/{id} until
state == "completed" -> download output[0].url (presigned, valid one hour).
"""
from __future__ import annotations

import base64
from typing import Optional

from ..core import http, media
from ..core.http import ProviderError
from .base import Adapter, CancelFn, ProgressFn

MAX_IMAGE_BYTES = 10_000_000   # the docs say to keep inline base64 for small files


class Luma(Adapter):
    name = "luma_agents"
    label = "Luma Agents"

    def _headers(self, json_body: bool = True) -> dict:
        h = {"Authorization": f"Bearer {self.key()}"}
        if json_body:
            h["Content-Type"] = "application/json"
        return h

    def _start_frame(self, image) -> dict:
        try:
            raw, mime = media.fit_image(image, MAX_IMAGE_BYTES)
        except (ValueError, OSError) as exc:
            raise ProviderError(f"Luma can't use that start image: {exc}.") from exc
        return {"data": base64.b64encode(raw).decode("ascii"), "media_type": mime}

    def generate_video(self, model: str, prompt: str, params: Optional[dict] = None,
                       image=None, progress: Optional[ProgressFn] = None,
                       should_cancel: Optional[CancelFn] = None) -> str:
        params = params or {}
        seconds = 5
        if params.get("duration") not in (None, "", 0, -1):
            seconds = int(float(params["duration"]))
        if image is not None and seconds == 10:
            # Luma refuses a start/end frame on a 10 s clip. The pipeline always
            # sends the scene image and its "Patient" preset is 10 s, so failing
            # here would fail every scene; shorten it and say so instead.
            seconds = 5
            if progress:
                progress(-1, "Luma can't animate a start frame for 10 s - making it 5 s")
        video: dict = {"duration": f"{seconds}s"}
        if params.get("resolution"):
            video["resolution"] = params["resolution"]
        if image is not None:
            video["start_frame"] = self._start_frame(image)
        body: dict = {"model": model, "type": "video", "prompt": prompt, "video": video}
        if params.get("aspect_ratio"):
            body["aspect_ratio"] = params["aspect_ratio"]
        job = http.request_json("POST", self.base_url() + "/v1/generations",
                                headers=self._headers(), json_body=body, timeout=120)
        job_id = job.get("id")
        if not job_id:
            raise ProviderError(f"Luma did not return a generation id: {str(job)[:300]}")

        def fetch():
            st = http.request_json("GET", f"{self.base_url()}/v1/generations/{job_id}",
                                   headers=self._headers(False))
            state = str(st.get("state") or "").lower()
            if state == "completed":
                return st
            if state == "failed":
                code = st.get("failure_code")
                reason = st.get("failure_reason") or "no reason given"
                if code == "content_moderated":
                    # A real content rejection: say "moderation" so the pipeline's
                    # one-shot prompt rewrite applies (Luma refunds these).
                    raise ProviderError(f"Luma stopped this generation: content moderation ({reason})")
                raise ProviderError(f"Luma generation failed: {reason}" + (f" ({code})" if code else ""))
            return None   # queued, or any in-progress state the docs don't name

        st = self._poll(fetch, interval=6, timeout=1800, progress=progress,
                        should_cancel=should_cancel, label="Luma rendering")
        output = st.get("output") or []
        url = output[0].get("url") if output else None
        if not url:
            raise ProviderError(f"Luma finished without a video URL: {str(st)[:300]}")
        out = self._out("ray", ".mp4")
        http.download(str(url), out)   # presigned: no API key
        return str(out)
