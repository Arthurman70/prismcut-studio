"""OpenRouter video generation: one key, many hosted video models.

Docs: https://openrouter.ai/docs/guides/overview/multimodal/video-generation
Key: https://openrouter.ai/settings/keys . Video only - OpenRouter chat already
works through the Custom (OpenAI-compatible) provider. Built from the docs;
never run against the live service.

Flow: POST /api/v1/videos -> 202 {id, polling_url} -> poll GET /api/v1/videos/{id}
until "completed" -> download the result. The signed `urls[0]` needs no key and
expires; `unsigned_urls[0]` is the permanent content endpoint and needs the key.
"""
from __future__ import annotations

import base64
from typing import Optional

from ..core import http, media
from ..core.http import ProviderError
from .base import Adapter, CancelFn, ProgressFn

MAX_IMAGE_BYTES = 3_500_000   # the docs give no inline-image limit; stay well under common gateway caps


class OpenRouter(Adapter):
    name = "openrouter"
    label = "OpenRouter"

    def _headers(self, json_body: bool = True) -> dict:
        h = {"Authorization": f"Bearer {self.key()}"}
        if json_body:
            h["Content-Type"] = "application/json"
        return h

    def _listed_models(self) -> list[str]:
        """Slugs OpenRouter currently lists for video, best-effort. The docs'
        own examples disagree on slugs (bytedance-seed/seedance-2 vs
        bytedance/seedance-2.0), so this is how a wrong one gets explained
        instead of just failing. Never raises."""
        try:
            data = http.request_json("GET", self.base_url() + "/videos/models",
                                     headers=self._headers(False), timeout=30)
        except ProviderError:
            return []
        items = data.get("data") if isinstance(data, dict) else data
        slugs: list[str] = []
        for item in items or []:
            if isinstance(item, dict):
                slug = item.get("id") or item.get("slug") or item.get("canonical_slug")
                if slug:
                    slugs.append(str(slug))
        return slugs

    def _frame_image(self, image) -> dict:
        try:
            raw, mime = media.fit_image(image, MAX_IMAGE_BYTES)
        except (ValueError, OSError) as exc:
            raise ProviderError(f"OpenRouter can't use that start image: {exc}.") from exc
        uri = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
        return {"type": "image_url", "image_url": {"url": uri}, "frame_type": "first_frame"}

    def generate_video(self, model: str, prompt: str, params: Optional[dict] = None,
                       image=None, progress: Optional[ProgressFn] = None,
                       should_cancel: Optional[CancelFn] = None) -> str:
        params = params or {}
        body: dict = {"model": model, "prompt": prompt}
        if params.get("duration") not in (None, "", 0, -1):
            body["duration"] = int(float(params["duration"]))
        for key in ("resolution", "aspect_ratio"):
            if params.get(key):
                body[key] = params[key]
        if "generate_audio" in params:
            body["generate_audio"] = bool(params["generate_audio"])
        if image is not None:
            body["frame_images"] = [self._frame_image(image)]
        try:
            job = http.request_json("POST", self.base_url() + "/videos", headers=self._headers(),
                                    json_body=body, timeout=120)
        except ProviderError as exc:
            if exc.status in (400, 404, 422) and "model" in str(exc).lower():
                slugs = self._listed_models()
                if slugs and model not in slugs:
                    raise ProviderError(f"OpenRouter does not offer the video model {model!r}. "
                                        f"It currently lists: {', '.join(slugs[:25])}.") from exc
            raise
        job_id = job.get("id")
        if not job_id:
            raise ProviderError(f"OpenRouter did not return a video id: {str(job)[:300]}")

        def fetch():
            st = http.request_json("GET", f"{self.base_url()}/videos/{job_id}",
                                   headers=self._headers(False))
            status = str(st.get("status") or "").lower()
            if status == "completed":
                return st
            if status in ("failed", "cancelled", "expired"):
                raise ProviderError(f"OpenRouter video {status}: {st.get('error') or 'no reason given'}")
            return None   # pending / in_progress

        st = self._poll(fetch, interval=10, timeout=1800, progress=progress,
                        should_cancel=should_cancel, label="OpenRouter rendering")
        out = self._out("video", ".mp4")
        unsigned = st.get("unsigned_urls") or []
        signed = st.get("urls") or []
        if unsigned:
            http.download(str(unsigned[0]), out, headers=self._headers(False))
        elif signed:
            http.download(str(signed[0]), out)   # signed CDN link: never send the API key to it
        else:
            http.download(f"{self.base_url()}/videos/{job_id}/content", out,
                          headers=self._headers(False), params={"index": 0})
        return str(out)
