"""Stability AI: Stable Image services (generate, inpaint, background removal,
upscale - the "maximum-control" image provider with seed / cfg / style presets)
and Stable Audio (music and sound effects).

Docs: https://docs.stability.ai/api-reference - key: https://platform.stability.ai/account/keys
"""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Optional

from ..core import http
from ..core.http import ProviderError
from .base import Adapter, CancelFn, ProgressFn

# Stable Audio 3 is the only async one; 2.5 returns the audio in the response.
_AUDIO_ASYNC = {"stable-audio-3": "/v2beta/audio/stable-audio/text-to-audio"}
_AUDIO_SYNC = {"stable-audio-2.5": "/v2beta/audio/stable-audio-2/text-to-audio"}


class Stability(Adapter):
    name = "stability"
    label = "Stability AI"

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.key()}", "Accept": "image/*"}

    # ----------------------------------------------------------------- audio
    def _text_to_audio(self, model: str, prompt: str, params: Optional[dict], stem: str,
                       progress: Optional[ProgressFn] = None,
                       should_cancel: Optional[CancelFn] = None) -> str:
        params = params or {}
        fields = {"prompt": prompt, "model": model, "output_format": "mp3"}
        duration = params.get("duration")
        if duration not in (None, "", 0, -1):
            fields["duration"] = f"{float(duration):g}"
        if params.get("seed") not in (None, "", -1):
            fields["seed"] = int(params["seed"])
        form = {k: str(v) for k, v in fields.items()}
        dummy = {"none": ("", b"")}   # the endpoints are multipart even with no file
        auth = {"Authorization": f"Bearer {self.key()}"}

        if model in _AUDIO_ASYNC:
            job = http.request_json("POST", self.base_url() + _AUDIO_ASYNC[model],
                                    headers={**auth, "Accept": "application/json"},
                                    data=form, files=dummy, timeout=120)
            job_id = job.get("id")
            if not job_id:
                raise ProviderError(f"Stable Audio did not return a job id: {str(job)[:300]}")

            def fetch():
                # Same endpoint answers 202 {"status": "in-progress"} until the
                # 200 {"audio": base64}; the helper hides the status code, so
                # tell them apart by the body.
                st = http.request_json("GET", f"{self.base_url()}/v2beta/audio/results/{job_id}",
                                       headers={**auth, "Accept": "application/json"}, timeout=120)
                if st.get("audio"):
                    return st
                if st.get("status") in (None, "in-progress"):
                    return None
                raise ProviderError(f"Stable Audio stopped with status {st.get('status')!r}.")

            done = self._poll(fetch, interval=4, timeout=900, progress=progress,
                              should_cancel=should_cancel, label="Stable Audio")
            reason = str(done.get("finish_reason") or "SUCCESS")
            if reason != "SUCCESS":
                raise ProviderError(f"Stable Audio finished without usable audio ({reason}).")
            return self._save_audio_bytes(base64.b64decode(done["audio"]), stem)

        path = _AUDIO_SYNC.get(model)
        if path is None:
            raise ProviderError(f"Unknown Stable Audio model {model!r}.")
        if progress:
            progress(-1, "Stable Audio generating")
        data = http.request_bytes("POST", self.base_url() + path,
                                  headers={**auth, "Accept": "audio/*"},
                                  data=form, files=dummy, timeout=600)
        return self._save_audio_bytes(data, stem)

    def music(self, model: str, prompt: str, params: Optional[dict] = None,
              progress: Optional[ProgressFn] = None,
              should_cancel: Optional[CancelFn] = None) -> str:
        # No lyrics/vocal control is documented for Stable Audio - steer with the prompt.
        return self._text_to_audio(model, prompt, params, "music", progress, should_cancel)

    def sound_effect(self, model: str, text: str, params: Optional[dict] = None) -> str:
        return self._text_to_audio(model, text, params, "sfx")

    def _post_image(self, path: str, fields: dict, files: Optional[dict] = None) -> str:
        files = files or {"none": ("", b"")}
        data = http.request_bytes("POST", self.base_url() + path,
                                  headers=self._headers(),
                                  data={k: str(v) for k, v in fields.items() if v not in (None, "")},
                                  files=files, timeout=300)
        return self._save_bytes(data, path.strip("/").split("/")[-1], ".png")

    def generate_image(self, model: str, prompt: str, params: Optional[dict] = None,
                       refs: Optional[list] = None) -> list[str]:
        params = params or {}
        endpoint = {"stable-image-ultra": "/v2beta/stable-image/generate/ultra",
                    "stable-image-core": "/v2beta/stable-image/generate/core",
                    "sd3.5-large": "/v2beta/stable-image/generate/sd3",
                    "sd3.5-medium": "/v2beta/stable-image/generate/sd3"}.get(
            model, "/v2beta/stable-image/generate/core")
        fields = {"prompt": prompt,
                  "negative_prompt": params.get("negative_prompt", ""),
                  "aspect_ratio": params.get("aspect_ratio", "1:1"),
                  "style_preset": params.get("style_preset", "")}
        if params.get("seed") not in (None, -1, ""):
            fields["seed"] = int(params["seed"])
        if endpoint.endswith("/sd3"):
            fields["model"] = model
            if params.get("cfg_scale"):
                fields["cfg_scale"] = params["cfg_scale"]
        files = {"none": ("", b"")}
        if refs:
            files = {"image": (Path(refs[0]).name, Path(refs[0]).read_bytes(),
                               http.guess_mime(refs[0]))}
            fields["strength"] = params.get("strength", 0.6)
            fields["mode"] = "image-to-image"
        return [self._post_image(endpoint, fields, files)]

    def edit_image(self, model: str, prompt: str, image, mask=None,
                   params: Optional[dict] = None) -> list[str]:
        params = params or {}
        img = Path(image)
        files = {"image": (img.name, img.read_bytes(), http.guess_mime(img))}
        if model == "remove-background":
            return [self._post_image("/v2beta/stable-image/edit/remove-background", {}, files)]
        if model == "upscale-fast":
            return [self._post_image("/v2beta/stable-image/upscale/fast", {}, files)]
        if model == "search-and-replace":
            fields = {"prompt": prompt, "search_prompt": params.get("search_prompt", "background")}
            return [self._post_image("/v2beta/stable-image/edit/search-and-replace", fields, files)]
        # default: inpaint (mask optional -> whole-image restyle)
        fields = {"prompt": prompt, "negative_prompt": params.get("negative_prompt", "")}
        if params.get("seed") not in (None, -1, ""):
            fields["seed"] = int(params["seed"])
        if mask is not None:
            files["mask"] = (Path(mask).name, Path(mask).read_bytes(), "image/png")
        return [self._post_image("/v2beta/stable-image/edit/inpaint", fields, files)]

    def test_key(self) -> tuple[bool, str]:
        try:
            http.request_json("GET", self.base_url() + "/v1/user/account",
                              headers={"Authorization": f"Bearer {self.key()}"}, timeout=20)
            return True, "Key OK"
        except ProviderError as e:
            return False, str(e)
