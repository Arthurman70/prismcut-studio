"""Runway developer API: text-to-video and image-to-video.

Docs: https://docs.dev.runwayml.com/ - key: https://dev.runwayml.com/ (create a
project, then an API key; credits are bought separately from a Runway plan).
Built from those docs; never run against the live service.

Flow: POST /v1/text_to_video | /v1/image_to_video -> {id} -> poll
GET /v1/tasks/{id} until SUCCEEDED -> download output[0] (a signed URL that
expires in 24-48 h, so it is saved immediately).
"""
from __future__ import annotations

import base64
from typing import Optional

from ..core import http, media
from ..core.http import ProviderError
from .base import Adapter, CancelFn, ProgressFn

# Mandatory on every request per the API reference.
API_VERSION = "2024-11-06"

# The 5 MB cap is on the base64 TEXT of a data URI, which is ~1.37x the file.
MAX_IMAGE_BYTES = 3_300_000

# Seedance 2.5's 24-value `ratio` enum, grouped as aspect -> (480p, 720p, 1080p, 4k).
# The docs list the values flat; the tier is the short side, as in the docs'
# own examples (854:480 is "480p", 3840:2160 is "4K").
RATIOS = {
    "16:9": ("854:480", "1280:720", "1920:1080", "3840:2160"),
    "9:16": ("480:854", "720:1280", "1080:1920", "2160:3840"),
    "1:1": ("640:640", "960:960", "1440:1440", "3840:3840"),
    "4:3": ("752:560", "1112:834", "1664:1248", "3840:2880"),
    "3:4": ("560:752", "834:1112", "1248:1664", "2880:3840"),
    "21:9": ("992:432", "1470:630", "2206:946", "3840:1646"),
}
TIERS = ("480p", "720p", "1080p", "4k")


class Runway(Adapter):
    name = "runway"
    label = "Runway"

    def _headers(self, json_body: bool = True) -> dict:
        h = {"Authorization": f"Bearer {self.key()}", "X-Runway-Version": API_VERSION}
        if json_body:
            h["Content-Type"] = "application/json"
        return h

    @staticmethod
    def _ratio(params: dict) -> str:
        if params.get("ratio"):   # a model added in Model Manager that declares `ratio` itself
            return str(params["ratio"])
        aspect = str(params.get("aspect_ratio") or "16:9")
        tier = str(params.get("resolution") or "720p").lower()
        row = RATIOS.get(aspect)
        if row is None:
            raise ProviderError(f"Runway has no {aspect} frame size. Choose one of: "
                                f"{', '.join(RATIOS)}.")
        if tier not in TIERS:
            raise ProviderError(f"Runway resolution must be one of: {', '.join(TIERS)}.")
        return row[TIERS.index(tier)]

    def _prompt_image(self, image) -> str:
        try:
            raw, mime = media.fit_image(image, MAX_IMAGE_BYTES)
        except (ValueError, OSError) as exc:
            raise ProviderError(f"Runway can't use that start image: {exc}.") from exc
        return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"

    def generate_video(self, model: str, prompt: str, params: Optional[dict] = None,
                       image=None, progress: Optional[ProgressFn] = None,
                       should_cancel: Optional[CancelFn] = None) -> str:
        params = params or {}
        body: dict = {"model": model, "promptText": prompt, "ratio": self._ratio(params)}
        if params.get("duration") not in (None, "", 0, -1):
            body["duration"] = int(float(params["duration"]))
        if "audio" in params:
            body["audio"] = bool(params["audio"])
        if image is not None:
            body["promptImage"] = self._prompt_image(image)
            path = "/v1/image_to_video"
        else:
            path = "/v1/text_to_video"
        task = http.request_json("POST", self.base_url() + path, headers=self._headers(),
                                 json_body=body, timeout=120)
        task_id = task.get("id")
        if not task_id:
            raise ProviderError(f"Runway did not return a task id: {str(task)[:300]}")

        def fetch():
            st = http.request_json("GET", f"{self.base_url()}/v1/tasks/{task_id}",
                                   headers=self._headers(False))
            status = str(st.get("status") or "").upper()
            if status == "SUCCEEDED":
                return st
            if status in ("FAILED", "CANCELLED"):
                reason = st.get("failure") or "no reason given"
                code = st.get("failureCode")
                raise ProviderError(f"Runway {status.lower()}: {reason}" + (f" ({code})" if code else ""))
            return None   # PENDING / THROTTLED / RUNNING, or a status we don't know yet

        st = self._poll(fetch, interval=6, timeout=1800, progress=progress,
                        should_cancel=should_cancel, label="Runway rendering")
        urls = st.get("output") or []
        if not urls:
            raise ProviderError(f"Runway finished without an output URL: {str(st)[:300]}")
        out = self._out("runway", ".mp4")
        http.download(str(urls[0]), out)   # signed URL: sending the API key to it would be wrong
        return str(out)
