"""Offline API-contract tests for the November 2026 provider round.

Every adapter here was written from the vendor's own documentation and has
never talked to the real service (no keys, no spend), so these tests pin the
exact request each one sends and how each parses the documented response.
A real HTTP request raises; nothing here can spend money.
"""
import base64
import copy
from pathlib import Path

import pytest

from prismcut.core import cost_estimator, http
from prismcut.core.http import NetworkError, NotSupported, ProviderError
from prismcut.core.pipeline_orchestrator import _is_moderation_failure
from prismcut.core.registry import Registry
from prismcut.providers import make_adapter


class Keys:
    def get_key(self, provider, env=""):
        return "test-key"

    def get(self, key, default=None):
        return default


class FakeNet:
    """Scripted HTTP. Replaces the three transport helpers adapters use and
    records every call. Responses for a route are consumed in order and the
    last one repeats, so a poll loop can be scripted as running -> done."""

    def __init__(self, monkeypatch):
        self.calls = []
        self._routes = []
        monkeypatch.setattr(http, "request_json", self._json)
        monkeypatch.setattr(http, "request_bytes", self._bytes)
        monkeypatch.setattr(http, "download", self._download)

    def on(self, method, url_part, *responses):
        self._routes.append([method.upper(), url_part, list(responses)])
        return self

    def to(self, url_part):
        return [c for c in self.calls if url_part in c["url"]]

    def _respond(self, kind, method, url, kw):
        record = dict(kind=kind, method=method.upper(), url=url)
        for key, value in kw.items():
            try:
                record[key] = copy.deepcopy(value)
            except Exception:
                record[key] = value
        self.calls.append(record)
        for route in self._routes:
            if route[0] == method.upper() and route[1] in url:
                responses = route[2]
                response = responses.pop(0) if len(responses) > 1 else responses[0]
                if isinstance(response, Exception):
                    raise response
                return copy.deepcopy(response)
        raise AssertionError(f"Unscripted request: {method.upper()} {url}")

    def _json(self, method, url, **kw):
        return self._respond("json", method, url, kw)

    def _bytes(self, method, url, **kw):
        return self._respond("bytes", method, url, kw)

    def _download(self, url, dest, **kw):
        data = self._respond("download", "GET", url, kw)
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return dest


@pytest.fixture(autouse=True)
def _offline(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISMCUT_DATA_DIR", str(tmp_path / "app"))

    def forbidden(*a, **k):
        raise AssertionError("A test attempted a real HTTP request")

    monkeypatch.setattr(http.requests, "request", forbidden)
    monkeypatch.setattr(http.requests, "get", forbidden)
    monkeypatch.setattr("prismcut.providers.base.time.sleep", lambda s: None)


@pytest.fixture
def reg(tmp_path):
    return Registry(user_path=tmp_path / "models.json")


@pytest.fixture
def net(monkeypatch):
    return FakeNet(monkeypatch)


@pytest.fixture
def adapter(reg):
    return lambda provider: make_adapter(provider, Keys(), reg)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32
MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24


def png(tmp_path, name="start.png"):
    p = tmp_path / name
    p.write_bytes(PNG)
    return p


def wav_bytes(rate=24000, frames=240):
    import io
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * frames)
    return buf.getvalue()


def never_moderation(error: Exception) -> None:
    """_is_moderation_failure() makes the pipeline rewrite the prompt with an
    LLM and submit a SECOND paid job, so an ordinary failure must not match."""
    assert not _is_moderation_failure(str(error)), str(error)


# ================================================================= Google

def omni_response(**block):
    return {"steps": [{"type": "model_output", "content": [{"type": "video", **block}]}]}


def test_omni_text_to_video_request_and_saved_file(net, adapter):
    net.on("POST", "/v1beta/interactions", omni_response(mime_type="video/mp4", data=b64(MP4)))
    out = adapter("google").generate_video(
        "gemini-omni-1.2-flash", "a fox in snow",
        {"aspect_ratio": "9:16", "resolution": "720p", "duration": 8})
    call = net.calls[0]
    assert call["url"] == "https://generativelanguage.googleapis.com/v1beta/interactions"
    assert call["headers"]["x-goog-api-key"] == "test-key"
    assert call["headers"]["Api-Revision"] == "2026-05-20"
    assert call["json_body"] == {
        "model": "gemini-omni-1.2-flash", "input": "a fox in snow",
        "response_format": {"type": "video", "aspect_ratio": "9:16", "resolution": "720p",
                            "duration": "8s"}}
    assert call["timeout"] >= 900   # one synchronous request holds the connection for the render
    assert out.endswith(".mp4") and Path(out).read_bytes() == MP4


def test_omni_image_to_video_sends_the_image_then_the_text(net, adapter, tmp_path):
    net.on("POST", "/interactions", omni_response(data=b64(MP4)))
    adapter("google").generate_video("gemini-omni-1.2-flash", "slow zoom", {"duration": 5.0},
                                     image=png(tmp_path))
    body = net.calls[0]["json_body"]
    assert body["input"] == [{"type": "image", "data": b64(PNG), "mime_type": "image/png"},
                             {"type": "text", "text": "slow zoom"}]
    assert body["response_format"]["duration"] == "5s"   # a float 5.0 must not become "5.0s"


def test_omni_omits_unset_format_fields(net, adapter):
    net.on("POST", "/interactions", omni_response(data=b64(MP4)))
    adapter("google").generate_video("gemini-omni-1.2-flash", "p", {"duration": -1, "resolution": ""})
    assert net.calls[0]["json_body"]["response_format"] == {"type": "video"}


def test_omni_uri_result_is_downloaded_with_the_key(net, adapter):
    uri = "https://generativelanguage.googleapis.com/v1beta/files/abc123:download?alt=media"
    net.on("POST", "/interactions", omni_response(uri=uri))
    net.on("GET", "files/abc123", MP4)
    out = adapter("google").generate_video("gemini-omni-1.2-flash", "p", {})
    dl = net.to("files/abc123")[0]
    assert dl["kind"] == "download" and dl["headers"] == {"x-goog-api-key": "test-key"}
    assert Path(out).read_bytes() == MP4


def test_omni_without_a_video_block_is_an_error_not_an_empty_file(net, adapter):
    net.on("POST", "/interactions", {"steps": [{"type": "model_output",
                                                  "content": [{"type": "text", "text": "sorry"}]}]})
    with pytest.raises(ProviderError, match="no video") as err:
        adapter("google").generate_video("gemini-omni-1.2-flash", "p", {})
    never_moderation(err.value)


def test_find_blob_accepts_the_sdk_style_output_property_too(adapter):
    blob = adapter("google")._find_blob({"output_video": {"data": b64(MP4)}}, "video")
    assert blob == {"data": b64(MP4)}


def test_a_non_omni_google_video_id_still_uses_the_veo_long_running_path(net, adapter):
    """User-added GA/Vertex Veo ids keep working; only gemini-omni* is rerouted."""
    net.on("POST", "predictLongRunning", {"name": "operations/op1"})
    net.on("GET", "operations/op1", {"done": True, "response": {"generateVideoResponse": {
        "generatedSamples": [{"video": {"uri": "https://example.com/v.mp4"}}]}}})
    net.on("GET", "v.mp4", MP4)
    adapter("google").generate_video("veo-3.1-generate-001", "p", {})
    assert net.calls[0]["url"].endswith("models/veo-3.1-generate-001:predictLongRunning")
    assert not net.to("/interactions")


def test_lyria_sends_only_the_style_prompt_when_there_are_no_lyrics(net, adapter):
    net.on("POST", "/interactions", {"steps": [{"content": [{"type": "audio", "data": b64(MP3)}]}]})
    out = adapter("google").music("lyria-3.5", "lofi hip hop, rainy night", {"lyrics": ""})
    call = net.calls[0]
    assert call["json_body"] == {"model": "lyria-3.5", "input": "lofi hip hop, rainy night"}
    assert call["headers"]["Api-Revision"] == "2026-05-20"
    assert out.endswith(".mp3") and Path(out).read_bytes() == MP3


def test_lyria_folds_the_lyrics_box_into_the_prompt(net, adapter):
    net.on("POST", "/interactions", {"steps": [{"content": [{"type": "audio", "data": b64(MP3)}]}]})
    adapter("google").music("lyria-3.5", "indie folk", {"lyrics": "[Verse]\nMorning light"})
    assert net.calls[0]["json_body"]["input"] == "indie folk\n\nLyrics:\n[Verse]\nMorning light"


def test_lyria_wav_output_keeps_its_real_extension(net, adapter):
    wav = wav_bytes()
    net.on("POST", "/interactions", {"steps": [{"content": [{"type": "audio", "data": b64(wav)}]}]})
    out = adapter("google").music("lyria-3-clip-preview", "chime", {})
    assert out.endswith(".wav") and Path(out).read_bytes() == wav


def test_lyria_without_audio_is_an_error(net, adapter):
    net.on("POST", "/interactions", {"steps": []})
    with pytest.raises(ProviderError, match="no audio") as err:
        adapter("google").music("lyria-3.5", "p", {})
    never_moderation(err.value)


def test_google_omni_and_lyria_are_in_the_catalog_with_the_documented_params(reg):
    omni = reg.by_key("google::gemini-omni-1.2-flash")
    assert {"video_generate", "image_to_video"} <= set(omni.caps)
    params = {p["name"]: p for p in omni.params}
    assert (params["duration"]["min"], params["duration"]["max"]) == (3, 15)
    assert params["resolution"]["default"] == "720p"   # the priced tier
    assert params["aspect_ratio"]["choices"] == ["16:9", "9:16"]
    for model_id in ("lyria-3.5", "lyria-3-clip-preview"):
        lyria = reg.by_key(f"google::{model_id}")
        assert "music" in lyria.caps and any(p["name"] == "lyrics" for p in lyria.params)


def test_omni_default_cost_estimate_uses_the_documented_720p_rate(reg):
    omni = reg.by_key("google::gemini-omni-1.2-flash")
    assert cost_estimator.estimate_cost(omni, omni.default_params()) == pytest.approx(0.70)
