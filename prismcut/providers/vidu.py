"""Vidu (Shengshu) platform API: Q3 text-to-video and image-to-video.

Docs: https://platform.vidu.com/docs - key: https://platform.vidu.com/
Built from those docs; never run against the live service.

Flow: POST /ent/v2/text2video | /ent/v2/img2video -> {task_id} -> poll
GET /ent/v2/tasks/{id}/creations until state == "success" -> download
creations[0].url. Auth is `Authorization: Token <key>` (not Bearer).
"""
from __future__ import annotations

import base64
from typing import Optional

from ..core import http, media
from ..core.http import ProviderError
from .base import Adapter, CancelFn, ProgressFn

# Decoded start image must stay under 10 MB.
MAX_IMAGE_BYTES = 9_500_000

# Models that only exist as image-to-video (no /text2video entry in the docs).
IMAGE_ONLY = {"viduq3-pro-fast"}


class Vidu(Adapter):
    name = "vidu"
    label = "Vidu"

    def _headers(self, json_body: bool = True) -> dict:
        h = {"Authorization": f"Token {self.key()}"}
        if json_body:
            h["Content-Type"] = "application/json"
        return h

    def _start_image(self, image) -> str:
        try:
            raw, mime = media.fit_image(image, MAX_IMAGE_BYTES)
        except (ValueError, OSError) as exc:
            raise ProviderError(f"Vidu can't use that start image: {exc}.") from exc
        return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"

    def generate_video(self, model: str, prompt: str, params: Optional[dict] = None,
                       image=None, progress: Optional[ProgressFn] = None,
                       should_cancel: Optional[CancelFn] = None) -> str:
        params = params or {}
        if image is None and model in IMAGE_ONLY:
            raise ProviderError(f"{model} only makes video from a starting image - add one, "
                                "or pick a text-to-video model.")
        body: dict = {"model": model, "prompt": prompt}
        if params.get("duration") not in (None, "", 0, -1):
            body["duration"] = int(float(params["duration"]))
        if params.get("resolution"):
            body["resolution"] = params["resolution"]
        if "audio" in params:
            body["audio"] = bool(params["audio"])
        if params.get("seed") not in (None, "", -1):
            body["seed"] = int(params["seed"])
        if image is not None:
            # Image-to-video takes its frame size from the image: it has no
            # aspect_ratio field, so the pipeline's aspect pick is not sent.
            body["images"] = [self._start_image(image)]
            path = "/ent/v2/img2video"
        else:
            if params.get("aspect_ratio"):
                body["aspect_ratio"] = params["aspect_ratio"]
            path = "/ent/v2/text2video"
        task = http.request_json("POST", self.base_url() + path, headers=self._headers(),
                                 json_body=body, timeout=120)
        task_id = task.get("task_id")
        if not task_id:
            raise ProviderError(f"Vidu did not return a task id: {str(task)[:300]}")

        def fetch():
            st = http.request_json("GET", f"{self.base_url()}/ent/v2/tasks/{task_id}/creations",
                                   headers=self._headers(False))
            state = str(st.get("state") or "").lower()
            if state == "success":
                return st
            if state == "failed":
                raise ProviderError(f"Vidu task failed: {st.get('err_code') or 'no error code given'}")
            return None   # created / queueing / processing

        st = self._poll(fetch, interval=6, timeout=1800, progress=progress,
                        should_cancel=should_cancel, label="Vidu rendering")
        creations = st.get("creations") or []
        url = (creations[0].get("url") if creations else None)
        if not url:
            raise ProviderError(f"Vidu finished without a video URL: {str(st)[:300]}")
        out = self._out("vidu", ".mp4")
        http.download(str(url), out)   # signed URL: no API key
        return str(out)
