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
        # The MOST SPECIFIC matching route wins ("/videos/v1/content" over
        # "/videos/v1"), not the first registered - a download URL often
        # contains the poll URL as a prefix.
        matches = [r for r in self._routes if r[0] == method.upper() and r[1] in url]
        if not matches:
            raise AssertionError(f"Unscripted request: {method.upper()} {url}")
        route = max(matches, key=lambda r: len(r[1]))
        responses = route[2]
        response = responses.pop(0) if len(responses) > 1 else responses[0]
        if isinstance(response, Exception):
            raise response
        return copy.deepcopy(response)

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


# ============================================================= Stability audio

AUDIO_2_5 = "/v2beta/audio/stable-audio-2/text-to-audio"
AUDIO_3 = "/v2beta/audio/stable-audio/text-to-audio"


def test_stable_audio_2_5_is_one_multipart_call_returning_the_audio(net, adapter):
    net.on("POST", AUDIO_2_5, MP3)
    out = adapter("stability").music("stable-audio-2.5", "calm ambient pads", {"duration": 45})
    call = net.calls[0]
    assert call["url"] == "https://api.stability.ai" + AUDIO_2_5 and call["kind"] == "bytes"
    assert call["headers"] == {"Authorization": "Bearer test-key", "Accept": "audio/*"}
    assert call["data"] == {"prompt": "calm ambient pads", "model": "stable-audio-2.5",
                            "output_format": "mp3", "duration": "45"}
    assert call["files"] == {"none": ("", b"")}   # multipart is mandatory even with no file
    assert out.endswith(".mp3") and Path(out).read_bytes() == MP3


def test_stable_audio_3_submits_then_polls_until_the_audio_is_ready(net, adapter):
    net.on("POST", AUDIO_3, {"id": "job123"})
    net.on("GET", "/v2beta/audio/results/job123",
           {"id": "job123", "status": "in-progress"},
           {"audio": b64(MP3), "seed": 7, "finish_reason": "SUCCESS"})
    out = adapter("stability").music("stable-audio-3", "synthwave", {"duration": 120.0})
    submit, first_poll, second_poll = net.calls
    assert submit["url"].endswith(AUDIO_3) and submit["headers"]["Accept"] == "application/json"
    assert submit["data"]["model"] == "stable-audio-3" and submit["data"]["duration"] == "120"
    assert first_poll["headers"]["Accept"] == "application/json"
    assert first_poll["headers"]["Authorization"] == "Bearer test-key"
    assert out.endswith(".mp3") and Path(out).read_bytes() == MP3


def test_stable_audio_3_poll_survives_a_dropped_connection(net, adapter):
    net.on("POST", AUDIO_3, {"id": "job9"})
    net.on("GET", "/results/job9", NetworkError("blip"), {"audio": b64(MP3), "finish_reason": "SUCCESS"})
    out = adapter("stability").music("stable-audio-3", "p", {})
    assert Path(out).read_bytes() == MP3
    assert len(net.to("/results/job9")) == 2   # retried the poll, did not resubmit
    assert len(net.to(AUDIO_3)) == 1


def test_stable_audio_3_unusable_result_is_an_error(net, adapter):
    net.on("POST", AUDIO_3, {"id": "j"})
    net.on("GET", "/results/j", {"audio": b64(MP3), "finish_reason": "CONTENT_FILTERED"})
    with pytest.raises(ProviderError, match="CONTENT_FILTERED") as err:
        adapter("stability").music("stable-audio-3", "p", {})
    never_moderation(err.value)


def test_stable_audio_3_without_a_job_id_is_an_error(net, adapter):
    net.on("POST", AUDIO_3, {})
    with pytest.raises(ProviderError, match="job id"):
        adapter("stability").music("stable-audio-3", "p", {})


def test_stable_audio_sound_effect_uses_the_same_endpoint_with_the_text_as_prompt(net, adapter):
    net.on("POST", AUDIO_2_5, wav_bytes())
    out = adapter("stability").sound_effect("stable-audio-2.5", "door slam", {"duration": 3.5})
    assert net.calls[0]["data"]["prompt"] == "door slam" and net.calls[0]["data"]["duration"] == "3.5"
    assert out.endswith(".wav")   # the real container, not the mp3 we asked for


def test_stable_audio_sends_a_zero_seed_but_not_the_minus_one_sentinel(net, adapter):
    net.on("POST", AUDIO_2_5, MP3)
    adapter("stability").music("stable-audio-2.5", "p", {"seed": 0, "duration": -1})
    assert net.calls[0]["data"]["seed"] == "0" and "duration" not in net.calls[0]["data"]
    adapter("stability").music("stable-audio-2.5", "p", {"seed": -1})
    assert "seed" not in net.calls[1]["data"]


def test_stable_audio_unknown_model_is_a_clear_error(adapter):
    with pytest.raises(ProviderError, match="Unknown Stable Audio model"):
        adapter("stability").music("stable-audio-9", "p", {})


def test_stable_audio_catalog_entries_and_price(reg):
    for model_id, cap in (("stable-audio-3", 380), ("stable-audio-2.5", 190)):
        m = reg.by_key(f"stability::{model_id}")
        assert {"music", "sfx"} <= set(m.caps)
        names = {p["name"]: p for p in m.params}
        assert names["duration"]["max"] == cap and "lyrics" not in names   # no vocal control
        assert cost_estimator.estimate_cost(m, m.default_params()) == pytest.approx(0.08)


# ======================================================== ElevenLabs Scribe

def _words(*spec):
    out = []
    for text, start, end in spec:
        out.append({"text": text, "type": "word", "start": start, "end": end})
        out.append({"text": " ", "type": "spacing", "start": end, "end": end})
    return out


def _clip(tmp_path, name="clip.mp3"):
    p = tmp_path / name
    p.write_bytes(MP3)
    return p


def test_scribe_sends_one_multipart_request_and_groups_words_into_captions(net, adapter, tmp_path):
    net.on("POST", "/v1/speech-to-text", {
        "text": "Hello there. How are you?", "audio_duration_secs": 2.0,
        "words": _words(("Hello", 0.0, 0.4), ("there.", 0.5, 0.9), ("How", 1.0, 1.2),
                        ("are", 1.2, 1.4), ("you?", 1.4, 1.8))})
    segments = adapter("elevenlabs").transcribe_segments("scribe_v3", _clip(tmp_path))
    call = net.calls[0]
    assert call["url"] == "https://api.elevenlabs.io/v1/speech-to-text"
    assert call["headers"] == {"xi-api-key": "test-key"}   # no JSON Content-Type on a multipart upload
    assert call["data"] == {"model_id": "scribe_v3", "timestamps_granularity": "word",
                            "tag_audio_events": "false"}
    name, content, mime = call["files"]["file"]
    assert (name, content, mime) == ("clip.mp3", MP3, "audio/mpeg")
    assert call["timeout"] >= 600
    assert [(s.start, s.end, s.text) for s in segments] == [
        (0.0, 0.9, "Hello there."), (1.0, 1.8, "How are you?")]


def test_scribe_skips_audio_events_and_tolerates_null_times(net, adapter, tmp_path):
    words = _words(("Okay", 0.0, 0.3))
    words.append({"text": "(laughter)", "type": "audio_event", "start": None, "end": None})
    words += _words(("then.", None, None))
    net.on("POST", "/v1/speech-to-text", {"text": "Okay then.", "words": words})
    segments = adapter("elevenlabs").transcribe_segments("scribe_v2", _clip(tmp_path))
    assert [s.text for s in segments] == ["Okay then."]
    assert segments[0].end >= segments[0].start


def test_scribe_transcribe_returns_the_text(net, adapter, tmp_path):
    net.on("POST", "/v1/speech-to-text", {"text": "plain transcript", "words": []})
    assert adapter("elevenlabs").transcribe("scribe_v3", _clip(tmp_path)) == "plain transcript"


def test_scribe_without_word_timing_falls_back_to_one_caption_over_the_clip(net, adapter, tmp_path):
    net.on("POST", "/v1/speech-to-text", {"text": "  no timing here ", "audio_duration_secs": 4.5})
    segments = adapter("elevenlabs").transcribe_segments("scribe_v3", _clip(tmp_path))
    assert [(s.start, s.end, s.text) for s in segments] == [(0.0, 4.5, "no timing here")]


def test_scribe_multichannel_response_is_merged_in_time_order(net, adapter, tmp_path):
    # channel 0 speaks LATER than channel 1, so the merge has to sort to get this right
    net.on("POST", "/v1/speech-to-text", {"transcripts": [
        {"channel_index": 0, "text": "hi.", "words": _words(("hi.", 1.0, 1.4))},
        {"channel_index": 1, "text": "hello.", "words": _words(("hello.", 0.0, 0.5))}]})
    adapter_ = adapter("elevenlabs")
    assert [s.text for s in adapter_.transcribe_segments("scribe_v3", _clip(tmp_path))] == ["hello.", "hi."]
    assert adapter_.transcribe("scribe_v3", _clip(tmp_path)) == "hi. hello."   # plain text: channel order


def test_scribe_models_are_registered_for_captions(reg):
    keys = {m.key for m in reg.models_with("transcribe_segments")}
    assert {"elevenlabs::scribe_v3", "elevenlabs::scribe_v2"} <= keys
    for model_id in ("scribe_v3", "scribe_v2"):
        assert "transcribe" in reg.by_key(f"elevenlabs::{model_id}").caps


# ================================================================ fit_image

def _save_image(path, mode="RGB", size=(64, 48), color=(10, 120, 200)):
    from PIL import Image
    Image.new(mode, size, color).save(path)
    return path


def test_fit_image_returns_an_acceptable_small_file_untouched(tmp_path):
    from prismcut.core import media
    p = _save_image(tmp_path / "a.png")
    raw, mime = media.fit_image(p, max_bytes=1_000_000)
    assert raw == p.read_bytes() and mime == "image/png"


def test_fit_image_reencodes_a_format_the_provider_does_not_accept(tmp_path):
    import io
    from PIL import Image
    from prismcut.core import media
    p = _save_image(tmp_path / "a.gif", mode="P", color=1)
    raw, mime = media.fit_image(p, max_bytes=1_000_000)
    assert mime == "image/jpeg" and Image.open(io.BytesIO(raw)).format == "JPEG"


def test_fit_image_flattens_transparency_onto_white_instead_of_black(tmp_path):
    import io
    from PIL import Image
    from prismcut.core import media
    p = tmp_path / "t.png"
    Image.new("RGBA", (40, 40), (255, 0, 0, 0)).save(p)   # fully transparent
    raw, mime = media.fit_image(p, max_bytes=100_000, allowed=())   # allowed=() forces a re-encode
    r, g, b = Image.open(io.BytesIO(raw)).convert("RGB").getpixel((5, 5))
    assert mime == "image/jpeg" and min(r, g, b) > 240   # white, not the black a dropped alpha gives


def test_fit_image_shrinks_a_big_noisy_image_until_it_fits(tmp_path):
    import os
    from PIL import Image
    from prismcut.core import media
    p = tmp_path / "noise.png"
    Image.frombytes("RGB", (1600, 1600), os.urandom(1600 * 1600 * 3)).save(p)
    assert p.stat().st_size > 3_300_000
    raw, mime = media.fit_image(p, max_bytes=3_300_000)
    assert mime == "image/jpeg" and len(raw) <= 3_300_000


def test_fit_image_gives_up_with_a_clear_error_when_it_can_never_fit(tmp_path):
    from prismcut.core import media
    with pytest.raises(ValueError, match="after shrinking"):
        media.fit_image(_save_image(tmp_path / "a.png", size=(300, 300)), max_bytes=50, allowed=())


# ==================================================================== Runway

RUNWAY_RATIOS = {   # the 24-value `ratio` enum quoted from Runway's own API reference
    "992:432", "854:480", "752:560", "640:640", "560:752", "480:854", "1470:630", "1280:720",
    "1112:834", "960:960", "834:1112", "720:1280", "2206:946", "1920:1080", "1664:1248",
    "1440:1440", "1248:1664", "1080:1920", "3840:1646", "3840:2160", "3840:2880", "3840:3840",
    "2880:3840", "2160:3840"}


def runway_ok(net, status="SUCCEEDED", **extra):
    net.on("POST", "/v1/", {"id": "task-1", "estimatedCost": {"credits": 150}})
    net.on("GET", "/v1/tasks/task-1", {"id": "task-1", "status": status, **extra})
    net.on("GET", "cdn.example.com", MP4)


def test_runway_ratio_table_is_exactly_the_documented_enum():
    from prismcut.providers.runway import RATIOS
    flat = [v for row in RATIOS.values() for v in row]
    assert len(flat) == len(set(flat)) == 24 and set(flat) == RUNWAY_RATIOS


def test_runway_text_to_video_request(net, adapter):
    runway_ok(net, output=["https://cdn.example.com/out.mp4"])
    out = adapter("runway").generate_video(
        "seedance2_5", "a lighthouse at dusk",
        {"aspect_ratio": "9:16", "resolution": "720p", "duration": 8, "audio": False})
    call = net.calls[0]
    assert call["url"] == "https://api.dev.runwayml.com/v1/text_to_video"
    assert call["headers"] == {"Authorization": "Bearer test-key", "X-Runway-Version": "2024-11-06",
                               "Content-Type": "application/json"}
    assert call["json_body"] == {"model": "seedance2_5", "promptText": "a lighthouse at dusk",
                                 "ratio": "720:1280", "duration": 8, "audio": False}
    assert out.endswith(".mp4") and Path(out).read_bytes() == MP4


def test_runway_image_to_video_sends_the_start_image_as_a_data_uri(net, adapter, tmp_path):
    runway_ok(net, output=["https://cdn.example.com/out.mp4"])
    adapter("runway").generate_video("seedance2_5", "slow push in", {}, image=png(tmp_path))
    call = net.calls[0]
    assert call["url"].endswith("/v1/image_to_video")
    assert call["json_body"]["promptImage"] == f"data:image/png;base64,{b64(PNG)}"
    assert call["json_body"]["ratio"] == "1280:720"   # 16:9 at 720p by default


def test_runway_recompresses_a_start_image_over_the_data_uri_cap(net, adapter, tmp_path):
    import os
    from PIL import Image
    runway_ok(net, output=["https://cdn.example.com/out.mp4"])
    big = tmp_path / "big.png"
    Image.frombytes("RGB", (1600, 1600), os.urandom(1600 * 1600 * 3)).save(big)
    adapter("runway").generate_video("seedance2_5", "p", {}, image=big)
    uri = net.calls[0]["json_body"]["promptImage"]
    assert uri.startswith("data:image/jpeg;base64,")
    assert len(base64.b64decode(uri.split(",", 1)[1])) <= 3_300_000


def test_runway_polls_through_pending_throttled_and_running(net, adapter):
    net.on("POST", "/v1/", {"id": "task-1"})
    net.on("GET", "/v1/tasks/task-1", {"status": "PENDING"}, {"status": "THROTTLED"},
           {"status": "RUNNING"}, {"status": "SUCCEEDED", "output": ["https://cdn.example.com/o.mp4"]})
    net.on("GET", "cdn.example.com", MP4)
    out = adapter("runway").generate_video("seedance2_5", "p", {})
    assert len(net.to("/v1/tasks/task-1")) == 4 and Path(out).read_bytes() == MP4
    assert net.to("/v1/tasks/task-1")[0]["headers"]["X-Runway-Version"] == "2024-11-06"


def test_runway_downloads_the_signed_output_url_without_the_api_key(net, adapter):
    runway_ok(net, output=["https://cdn.example.com/o.mp4?_jwt=abc"])
    adapter("runway").generate_video("seedance2_5", "p", {})
    download = net.to("cdn.example.com")[0]
    assert download["kind"] == "download" and "headers" not in download


def test_runway_failure_surfaces_the_reason_and_code(net, adapter):
    runway_ok(net, status="FAILED", failure="Could not process the input image",
              failureCode="ASSET.INVALID")
    with pytest.raises(ProviderError, match=r"Could not process the input image \(ASSET.INVALID\)") as err:
        adapter("runway").generate_video("seedance2_5", "p", {})
    never_moderation(err.value)


def test_runway_genuine_content_failures_do_look_like_moderation_on_purpose(net, adapter):
    """SAFETY.* IS a content rejection, so the pipeline's one-shot rewrite-and-
    retry is exactly right for it (and only for it)."""
    runway_ok(net, status="FAILED", failure="Input text flagged", failureCode="SAFETY.INPUT.TEXT")
    with pytest.raises(ProviderError) as err:
        adapter("runway").generate_video("seedance2_5", "p", {})
    assert _is_moderation_failure(str(err.value))


def test_runway_cancelled_task_is_an_error(net, adapter):
    runway_ok(net, status="CANCELLED")
    with pytest.raises(ProviderError, match="cancelled"):
        adapter("runway").generate_video("seedance2_5", "p", {})


def test_runway_poll_survives_a_dropped_connection(net, adapter):
    net.on("POST", "/v1/", {"id": "task-1"})
    net.on("GET", "/v1/tasks/task-1", NetworkError("blip"),
           {"status": "SUCCEEDED", "output": ["https://cdn.example.com/o.mp4"]})
    net.on("GET", "cdn.example.com", MP4)
    adapter("runway").generate_video("seedance2_5", "p", {})
    assert len(net.to("/v1/text_to_video")) == 1   # the paid submit was NOT repeated


def test_runway_unsupported_frame_size_lists_the_choices(adapter):
    with pytest.raises(ProviderError, match="16:9, 9:16, 1:1, 4:3, 3:4, 21:9") as err:
        adapter("runway").generate_video("seedance2_5", "p", {"aspect_ratio": "adaptive"})
    never_moderation(err.value)
    with pytest.raises(ProviderError, match="480p, 720p, 1080p, 4k"):
        adapter("runway").generate_video("seedance2_5", "p", {"resolution": "8k"})


def test_runway_sends_only_the_fields_that_were_given(net, adapter):
    runway_ok(net, output=["https://cdn.example.com/o.mp4"])
    adapter("runway").generate_video("gen4.5", "p", {"ratio": "1280:720", "duration": None})
    assert net.calls[0]["json_body"] == {"model": "gen4.5", "promptText": "p", "ratio": "1280:720"}


def test_runway_missing_task_id_is_an_error(net, adapter):
    net.on("POST", "/v1/", {})
    with pytest.raises(ProviderError, match="task id"):
        adapter("runway").generate_video("seedance2_5", "p", {})


def test_runway_success_without_an_output_url_is_an_error(net, adapter):
    runway_ok(net, status="SUCCEEDED", output=[])
    with pytest.raises(ProviderError, match="output URL"):
        adapter("runway").generate_video("seedance2_5", "p", {})


def test_runway_unreadable_start_image_is_a_clear_error(adapter, tmp_path):
    junk = tmp_path / "junk.png"
    junk.write_bytes(b"not an image" * 400_000)   # over the cap, and not decodable
    with pytest.raises(ProviderError, match="can't use that start image"):
        adapter("runway").generate_video("seedance2_5", "p", {}, image=junk)


def test_runway_catalog_entry_and_default_price(reg):
    m = reg.by_key("runway::seedance2_5")
    assert {"video_generate", "image_to_video"} <= set(m.caps)
    params = {p["name"]: p for p in m.params}
    assert set(params) == {"aspect_ratio", "resolution", "duration", "audio"}
    assert (params["duration"]["min"], params["duration"]["max"]) == (4, 30)
    assert params["resolution"]["default"] == "720p"
    assert cost_estimator.estimate_cost(m, m.default_params()) == pytest.approx(1.50)   # 5 s at $0.30
    assert reg.provider("runway").key_env == "RUNWAYML_API_SECRET"


# ===================================================================== Vidu

VIDU_DONE = {"id": "t1", "state": "success", "err_code": "", "creations": [
    {"id": "c1", "url": "https://cdn.example.com/v.mp4", "cover_url": "https://cdn.example.com/c.jpg",
     "watermarked_url": "https://cdn.example.com/w.mp4"}]}


def vidu_ok(net, *poll):
    net.on("POST", "/ent/v2/", {"task_id": "t1", "state": "created", "credits": 12})
    net.on("GET", "/ent/v2/tasks/t1/creations", *(poll or [VIDU_DONE]))
    net.on("GET", "cdn.example.com", MP4)


def test_vidu_text_to_video_request_uses_the_token_scheme(net, adapter):
    vidu_ok(net)
    out = adapter("vidu").generate_video(
        "viduq3-pro", "a paper boat on a river",
        {"duration": 6, "resolution": "1080p", "audio": True, "aspect_ratio": "9:16"})
    call = net.calls[0]
    assert call["url"] == "https://api.vidu.com/ent/v2/text2video"
    assert call["headers"] == {"Authorization": "Token test-key", "Content-Type": "application/json"}
    assert call["json_body"] == {"model": "viduq3-pro", "prompt": "a paper boat on a river",
                                 "duration": 6, "resolution": "1080p", "audio": True,
                                 "aspect_ratio": "9:16"}
    assert out.endswith(".mp4") and Path(out).read_bytes() == MP4


def test_vidu_image_to_video_sends_one_image_and_no_aspect_ratio(net, adapter, tmp_path):
    vidu_ok(net)
    adapter("vidu").generate_video("viduq3-turbo", "she turns and smiles",
                                   {"duration": 5, "aspect_ratio": "9:16"}, image=png(tmp_path))
    call = net.calls[0]
    assert call["url"] == "https://api.vidu.com/ent/v2/img2video"
    assert call["json_body"]["images"] == [f"data:image/png;base64,{b64(PNG)}"]
    assert "aspect_ratio" not in call["json_body"]   # img2video has no such field


def test_vidu_image_only_model_without_an_image_is_a_clear_error(adapter):
    with pytest.raises(ProviderError, match="only makes video from a starting image") as err:
        adapter("vidu").generate_video("viduq3-pro-fast", "p", {})
    never_moderation(err.value)


def test_vidu_polls_through_queueing_and_processing(net, adapter):
    vidu_ok(net, {"state": "created"}, {"state": "queueing"}, {"state": "processing"}, VIDU_DONE)
    adapter("vidu").generate_video("viduq3-pro", "p", {})
    assert len(net.to("/creations")) == 4


def test_vidu_downloads_the_clean_video_not_the_watermarked_one(net, adapter):
    vidu_ok(net)
    adapter("vidu").generate_video("viduq3-pro", "p", {})
    dl = net.to("cdn.example.com")[0]
    assert dl["url"].endswith("/v.mp4") and "headers" not in dl


def test_vidu_failure_reports_the_error_code(net, adapter):
    vidu_ok(net, {"state": "failed", "err_code": "CreditInsufficient"})
    with pytest.raises(ProviderError, match="CreditInsufficient") as err:
        adapter("vidu").generate_video("viduq3-pro", "p", {})
    never_moderation(err.value)


def test_vidu_poll_survives_a_dropped_connection_without_resubmitting(net, adapter):
    vidu_ok(net, NetworkError("blip"), VIDU_DONE)
    adapter("vidu").generate_video("viduq3-pro", "p", {})
    assert len(net.to("/ent/v2/text2video")) == 1


def test_vidu_missing_task_id_is_an_error_and_nothing_is_polled(net, adapter):
    net.on("POST", "/ent/v2/", {})
    with pytest.raises(ProviderError, match="task id"):
        adapter("vidu").generate_video("viduq3-pro", "p", {})
    assert len(net.calls) == 1   # the submit only


def test_vidu_success_without_creations_is_an_error(net, adapter):
    vidu_ok(net, {"state": "success", "creations": []})
    with pytest.raises(ProviderError, match="video URL"):
        adapter("vidu").generate_video("viduq3-pro", "p", {})


def test_vidu_omits_fields_that_were_not_given(net, adapter):
    vidu_ok(net)
    adapter("vidu").generate_video("viduq3-pro", "p", {"duration": -1, "seed": -1})
    assert net.calls[0]["json_body"] == {"model": "viduq3-pro", "prompt": "p"}


def test_vidu_catalog_entries_have_no_invented_price(reg):
    assert reg.provider("vidu").key_env == "VIDU_API_KEY"
    for model_id in ("viduq3-pro", "viduq3-turbo", "viduq3-pro-fast"):
        m = reg.by_key(f"vidu::{model_id}")
        assert {"video_generate", "image_to_video"} <= set(m.caps)
        params = {p["name"]: p for p in m.params}
        assert (params["duration"]["min"], params["duration"]["max"]) == (1, 16)
        assert params["resolution"]["choices"] == ["540p", "720p", "1080p"]
        # Vidu bills RMB credits only, so there is deliberately no dollar estimate.
        assert cost_estimator.estimate_cost(m, m.default_params()) is None


# ===================================================================== Luma

LUMA_DONE = {"id": "g1", "state": "completed",
             "output": [{"url": "https://cdn.example.com/ray.mp4", "type": "video"}]}


def luma_ok(net, *poll):
    net.on("POST", "/v1/generations", {"id": "g1", "state": "queued"})
    net.on("GET", "/v1/generations/g1", *(poll or [LUMA_DONE]))
    net.on("GET", "cdn.example.com", MP4)


def test_luma_text_to_video_request(net, adapter):
    luma_ok(net)
    out = adapter("luma_agents").generate_video(
        "ray-3.2", "a heron at dawn", {"aspect_ratio": "21:9", "resolution": "1080p", "duration": "10"})
    call = net.calls[0]
    assert call["url"] == "https://agents.lumalabs.ai/v1/generations"
    assert call["headers"] == {"Authorization": "Bearer test-key", "Content-Type": "application/json"}
    assert call["json_body"] == {"model": "ray-3.2", "type": "video", "prompt": "a heron at dawn",
                                 "aspect_ratio": "21:9",
                                 "video": {"duration": "10s", "resolution": "1080p"}}
    assert out.endswith(".mp4") and Path(out).read_bytes() == MP4


def test_luma_image_to_video_sends_the_start_frame_inline(net, adapter, tmp_path):
    luma_ok(net)
    adapter("luma_agents").generate_video("ray-3.2", "p", {"duration": "5"}, image=png(tmp_path))
    video = net.calls[0]["json_body"]["video"]
    assert video["start_frame"] == {"data": b64(PNG), "media_type": "image/png"}
    assert video["duration"] == "5s"


def test_luma_shortens_a_ten_second_request_with_a_start_frame_instead_of_failing(net, adapter, tmp_path):
    """Luma rejects a start frame on a 10 s clip; the pipeline always sends the
    scene image and its Patient preset is 10 s - failing would fail every scene."""
    luma_ok(net)
    notes = []
    adapter("luma_agents").generate_video("ray-3.2", "p", {"duration": "10"}, image=png(tmp_path),
                                          progress=lambda pct, msg: notes.append(msg))
    assert net.calls[0]["json_body"]["video"]["duration"] == "5s"
    assert any("5 s" in n for n in notes)


def test_luma_keeps_ten_seconds_when_there_is_no_start_frame(net, adapter):
    luma_ok(net)
    adapter("luma_agents").generate_video("ray-3.2", "p", {"duration": "10"})
    assert net.calls[0]["json_body"]["video"]["duration"] == "10s"


def test_luma_polls_until_completed_and_downloads_without_the_key(net, adapter):
    luma_ok(net, {"state": "queued"}, {"state": "dreaming"}, LUMA_DONE)
    adapter("luma_agents").generate_video("ray-3.2", "p", {})
    assert len(net.to("/v1/generations/g1")) == 3
    assert "headers" not in net.to("cdn.example.com")[0]


def test_luma_failure_reports_reason_and_code(net, adapter):
    luma_ok(net, {"state": "failed", "failure_reason": "Generation did not finish",
                  "failure_code": "generation_failed"})
    with pytest.raises(ProviderError, match=r"did not finish \(generation_failed\)") as err:
        adapter("luma_agents").generate_video("ray-3.2", "p", {})
    never_moderation(err.value)


def test_luma_moderation_failure_is_recognised_so_the_pipeline_can_retry(net, adapter):
    luma_ok(net, {"state": "failed", "failure_reason": "Prompt not allowed",
                  "failure_code": "content_moderated"})
    with pytest.raises(ProviderError) as err:
        adapter("luma_agents").generate_video("ray-3.2", "p", {})
    assert _is_moderation_failure(str(err.value))


def test_luma_poll_survives_a_dropped_connection_without_resubmitting(net, adapter):
    luma_ok(net, NetworkError("blip"), LUMA_DONE)
    adapter("luma_agents").generate_video("ray-3.2", "p", {})
    assert len(net.to("/v1/generations")) == 3   # 1 submit + 2 polls


def test_luma_missing_id_or_video_url_is_an_error(net, adapter):
    net.on("POST", "/v1/generations", {})
    with pytest.raises(ProviderError, match="generation id"):
        adapter("luma_agents").generate_video("ray-3.2", "p", {})


def test_luma_completed_without_output_is_an_error(net, adapter):
    luma_ok(net, {"state": "completed", "output": []})
    with pytest.raises(ProviderError, match="video URL"):
        adapter("luma_agents").generate_video("ray-3.2", "p", {})


def test_luma_provider_id_avoids_the_legacy_luma_api_key_collision(monkeypatch):
    """Settings.get_key also tries {PROVIDER}_API_KEY. A provider named `luma`
    would silently pick up a legacy Dream Machine key and 401 every call."""
    import prismcut.core.settings as settings_mod
    monkeypatch.setattr(settings_mod, "_HAVE_KEYRING", False)   # never touch the real keyring
    monkeypatch.setenv("LUMA_API_KEY", "legacy-dream-machine-key")
    monkeypatch.delenv("LUMA_AGENTS_API_KEY", raising=False)
    s = settings_mod.Settings()
    assert s.get_key("luma", "LUMA_AGENTS_API_KEY") == "legacy-dream-machine-key"   # the hazard
    assert s.get_key("luma_agents", "LUMA_AGENTS_API_KEY") is None                   # what we ship


def test_luma_catalog_entry_uses_digit_string_durations_and_has_no_price(reg):
    assert reg.provider("luma_agents").key_env == "LUMA_AGENTS_API_KEY"
    assert reg.provider("luma") is None
    m = reg.by_key("luma_agents::ray-3.2")
    assert {"video_generate", "image_to_video"} <= set(m.caps)
    duration = next(p for p in m.params if p["name"] == "duration")
    assert duration["choices"] == ["5", "10"]   # "5s" would break NewPipelineDialog's float() parse
    assert cost_estimator.estimate_cost(m, m.default_params()) is None


# ============================================================== OpenRouter

OR_BASE = "https://openrouter.ai/api/v1"
OR_DONE = {"id": "v1", "status": "completed",
           "unsigned_urls": ["https://openrouter.ai/api/v1/videos/v1/content?index=0"],
           "urls": ["https://cdn.example.com/signed.mp4"]}


def or_ok(net, *poll):
    net.on("POST", "/videos", {"id": "v1", "polling_url": OR_BASE + "/videos/v1", "status": "pending"})
    net.on("GET", "/videos/v1", *(poll or [OR_DONE]))
    net.on("GET", "/videos/v1/content", MP4)
    net.on("GET", "cdn.example.com", MP4)


def test_openrouter_text_to_video_request(net, adapter):
    or_ok(net)
    adapter("openrouter").generate_video(
        "google/veo-3.1", "a kite over dunes",
        {"duration": 6, "resolution": "720p", "aspect_ratio": "16:9", "generate_audio": False})
    call = net.calls[0]
    assert call["url"] == OR_BASE + "/videos"
    assert call["headers"] == {"Authorization": "Bearer test-key", "Content-Type": "application/json"}
    assert call["json_body"] == {"model": "google/veo-3.1", "prompt": "a kite over dunes", "duration": 6,
                                 "resolution": "720p", "aspect_ratio": "16:9", "generate_audio": False}


def test_openrouter_image_to_video_sends_a_first_frame_image(net, adapter, tmp_path):
    or_ok(net)
    adapter("openrouter").generate_video("alibaba/wan-3.0", "p", {}, image=png(tmp_path))
    assert net.calls[0]["json_body"]["frame_images"] == [{
        "type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64(PNG)}"},
        "frame_type": "first_frame"}]


def test_openrouter_polls_then_downloads_the_permanent_url_with_the_key(net, adapter):
    or_ok(net, {"status": "pending"}, {"status": "in_progress"}, OR_DONE)
    net.on("GET", "/videos/v1/content", MP4)
    out = adapter("openrouter").generate_video("google/veo-3.1", "p", {})
    assert len(net.to("/videos/v1")) >= 3
    download = [c for c in net.calls if c["kind"] == "download"][0]
    assert download["url"].endswith("/videos/v1/content?index=0")
    assert download["headers"] == {"Authorization": "Bearer test-key"}   # our own host: the key is right
    assert Path(out).read_bytes() == MP4


def test_openrouter_signed_url_is_downloaded_without_the_key(net, adapter):
    or_ok(net, {"id": "v1", "status": "completed", "urls": ["https://cdn.example.com/signed.mp4"]})
    adapter("openrouter").generate_video("google/veo-3.1", "p", {})
    download = [c for c in net.calls if c["kind"] == "download"][0]
    assert download["url"] == "https://cdn.example.com/signed.mp4" and "headers" not in download


def test_openrouter_falls_back_to_the_content_endpoint(net, adapter):
    or_ok(net, {"id": "v1", "status": "completed"})
    net.on("GET", "/videos/v1/content", MP4)
    out = adapter("openrouter").generate_video("google/veo-3.1", "p", {})
    download = [c for c in net.calls if c["kind"] == "download"][0]
    assert download["url"] == OR_BASE + "/videos/v1/content" and download["params"] == {"index": 0}
    assert download["headers"] == {"Authorization": "Bearer test-key"}
    assert Path(out).read_bytes() == MP4


@pytest.mark.parametrize("status", ["failed", "cancelled", "expired"])
def test_openrouter_terminal_failures_carry_the_provider_message(net, adapter, status):
    or_ok(net, {"status": status, "error": "upstream renderer unavailable"})
    with pytest.raises(ProviderError, match=f"video {status}: upstream renderer unavailable") as err:
        adapter("openrouter").generate_video("google/veo-3.1", "p", {})
    never_moderation(err.value)


def test_openrouter_wrong_slug_gets_the_live_model_list_in_the_error(net, adapter):
    net.on("POST", "/videos", ProviderError("HTTP 404: Model not found", 404))
    net.on("GET", "/videos/models", {"data": [{"id": "google/veo-3.1"}, {"slug": "alibaba/wan-3.0"}]})
    with pytest.raises(ProviderError) as err:
        adapter("openrouter").generate_video("bytedance/seedance-2.0", "p", {})
    text = str(err.value)
    assert "'bytedance/seedance-2.0'" in text and "google/veo-3.1" in text and "alibaba/wan-3.0" in text
    never_moderation(err.value)


def test_openrouter_a_real_400_about_a_valid_model_is_not_replaced_by_the_slug_list(net, adapter):
    net.on("POST", "/videos", ProviderError("HTTP 400: duration 7 is not supported by this model", 400))
    net.on("GET", "/videos/models", {"data": [{"id": "google/veo-3.1"}]})
    with pytest.raises(ProviderError, match="duration 7 is not supported"):
        adapter("openrouter").generate_video("google/veo-3.1", "p", {"duration": 7})


def test_openrouter_keeps_the_original_error_when_the_model_list_is_unavailable(net, adapter):
    net.on("POST", "/videos", ProviderError("HTTP 404: Model not found", 404))
    net.on("GET", "/videos/models", ProviderError("HTTP 500: down", 500))
    with pytest.raises(ProviderError, match="Model not found"):
        adapter("openrouter").generate_video("x/y", "p", {})


def test_openrouter_poll_survives_a_dropped_connection_without_resubmitting(net, adapter):
    or_ok(net, NetworkError("blip"), OR_DONE)
    net.on("GET", "/videos/v1/content", MP4)
    adapter("openrouter").generate_video("google/veo-3.1", "p", {})
    assert len([c for c in net.calls if c["method"] == "POST"]) == 1


def test_openrouter_missing_video_id_is_an_error(net, adapter):
    net.on("POST", "/videos", {})
    with pytest.raises(ProviderError, match="video id"):
        adapter("openrouter").generate_video("google/veo-3.1", "p", {})


def test_openrouter_sends_only_declared_fields(net, adapter):
    or_ok(net)
    net.on("GET", "/videos/v1/content", MP4)
    adapter("openrouter").generate_video("minimax/hailuo-3", "p", {"duration": -1, "resolution": ""})
    assert net.calls[0]["json_body"] == {"model": "minimax/hailuo-3", "prompt": "p"}


def test_openrouter_catalog_entries(reg):
    assert reg.provider("openrouter").key_env == "OPENROUTER_API_KEY"
    for model_id in ("google/veo-3.1", "bytedance/seedance-2.0", "alibaba/wan-3.0", "minimax/hailuo-3"):
        m = reg.by_key(f"openrouter::{model_id}")
        assert {"video_generate", "image_to_video"} <= set(m.caps), model_id
        assert cost_estimator.estimate_cost(m, m.default_params()) is None   # per-job, no fixed rate
    veo = {p["name"]: p for p in reg.by_key("openrouter::google/veo-3.1").params}
    assert veo["duration"]["choices"] == ["4", "6", "8"]   # discrete, so 5 or 7 can never be sent


# =================================================================== Cartesia

SKYLAR = "db6b0ed5-d5d3-463d-ae85-518a07d3c2b4"


def test_cartesia_tts_request_and_saved_wav(net, adapter):
    wav = wav_bytes(rate=44100)
    net.on("POST", "/tts/bytes", wav)
    out = adapter("cartesia").tts("sonic-3.6", "Hello from the studio.", "voice-123")
    call = net.calls[0]
    assert call["url"] == "https://api.cartesia.ai/tts/bytes" and call["kind"] == "bytes"
    assert call["headers"] == {"Authorization": "Bearer test-key", "Cartesia-Version": "2026-08-14",
                               "Content-Type": "application/json"}
    assert call["json_body"] == {
        "model_id": "sonic-3.6", "transcript": "Hello from the studio.", "voice": {"id": "voice-123"},
        "output_format": {"container": "wav", "encoding": "pcm_s16le", "sample_rate": 44100}}
    assert out.endswith(".wav") and Path(out).read_bytes() == wav   # a WAV is kept, not re-wrapped


def test_cartesia_falls_back_to_the_default_voice_and_works_without_params(net, adapter):
    net.on("POST", "/tts/bytes", wav_bytes(rate=44100))
    adapter("cartesia").tts("sonic-3.5", "text", "")   # the Audio Lab passes no params at all
    assert net.calls[0]["json_body"]["voice"] == {"id": SKYLAR}
    assert "language" not in net.calls[0]["json_body"]


def test_cartesia_passes_a_language_only_when_given(net, adapter):
    net.on("POST", "/tts/bytes", wav_bytes(rate=44100))
    adapter("cartesia").tts("sonic-3.6", "hola", "v", {"language": "es"})
    assert net.calls[0]["json_body"]["language"] == "es"


def test_cartesia_refuses_headerless_audio_since_it_asked_for_a_wav_container(net, adapter):
    """Bare PCM can't legitimately come back, and treating it as PCM would also
    turn an error page into a valid-looking WAV of static."""
    net.on("POST", "/tts/bytes", b"\x00\x01" * 4410)
    with pytest.raises(ProviderError, match="unrecognised format"):
        adapter("cartesia").tts("sonic-3.6", "t", "v")


def test_cartesia_non_audio_response_is_an_error_not_a_corrupt_file(net, adapter):
    net.on("POST", "/tts/bytes", b'{"error": "quota"}')
    with pytest.raises(ProviderError, match="unrecognised format") as err:
        adapter("cartesia").tts("sonic-3.6", "t", "v")
    never_moderation(err.value)


def test_cartesia_catalog_entries(reg):
    assert reg.provider("cartesia").key_env == "CARTESIA_API_KEY"
    tts_keys = {m.key for m in reg.models_with("tts")}
    assert {"cartesia::sonic-3.6", "cartesia::sonic-3.5"} <= tts_keys
    voice = next(p for p in reg.by_key("cartesia::sonic-3.6").params if p["name"] == "voice")
    assert voice["default"] == SKYLAR
    assert cost_estimator.estimate_cost(reg.by_key("cartesia::sonic-3.6"), {}, text_len=1000) is None


# =================================================================== Deepgram

def listen_response(**results):
    alt = {"transcript": results.pop("transcript", ""), **{k: results.pop(k) for k in
           [k for k in ("words", "paragraphs") if k in results]}}
    return {"metadata": {"duration": results.pop("duration", 3.0)},
            "results": {"channels": [{"alternatives": [alt]}], **results}}


def test_deepgram_tts_puts_the_voice_in_the_model_query_param(net, adapter):
    wav = wav_bytes()
    net.on("POST", "/v1/speak", wav)
    out = adapter("deepgram").tts("aura-2-thalia-en", "Welcome back.", voice="ignored-voice")
    call = net.calls[0]
    assert call["url"] == "https://api.deepgram.com/v1/speak"
    assert call["headers"] == {"Authorization": "Token test-key", "Content-Type": "application/json"}
    assert call["params"] == {"model": "aura-2-thalia-en", "encoding": "linear16",
                              "container": "wav", "sample_rate": 24000}
    assert call["json_body"] == {"text": "Welcome back."}
    assert out.endswith(".wav") and Path(out).read_bytes() == wav


def test_deepgram_tts_refuses_a_non_audio_body(net, adapter):
    net.on("POST", "/v1/speak", b'{"err_code": "INVALID_AUTH"}')
    with pytest.raises(ProviderError, match="unrecognised format") as err:
        adapter("deepgram").tts("aura-2-thalia-en", "t")
    never_moderation(err.value)


def test_deepgram_stt_sends_the_raw_file_bytes_not_multipart_or_json(net, adapter, tmp_path):
    net.on("POST", "/v1/listen", listen_response(transcript="hello world"))
    clip = _clip(tmp_path)
    text = adapter("deepgram").transcribe("nova-3", clip)
    call = net.calls[0]
    assert call["url"] == "https://api.deepgram.com/v1/listen"
    assert call["data"] == MP3          # the file's bytes ARE the request body
    assert "files" not in call          # not multipart
    assert "json_body" not in call      # not JSON
    assert call["headers"] == {"Authorization": "Token test-key", "Content-Type": "audio/mpeg"}
    assert call["params"] == {"model": "nova-3", "smart_format": "true", "punctuate": "true",
                              "utterances": "true", "paragraphs": "true"}
    assert call["timeout"] >= 600 and text == "hello world"


def test_deepgram_segments_come_from_utterances_in_seconds(net, adapter, tmp_path):
    net.on("POST", "/v1/listen", listen_response(transcript="a b", utterances=[
        {"start": 0.1, "end": 1.4, "transcript": "Hello there.", "confidence": 0.99},
        {"start": 1.9, "end": 3.2, "transcript": "General Kenobi."}]))
    segments = adapter("deepgram").transcribe_segments("nova-3", _clip(tmp_path))
    assert [(s.start, s.end, s.text) for s in segments] == [(0.1, 1.4, "Hello there."),
                                                           (1.9, 3.2, "General Kenobi.")]


def test_deepgram_segments_fall_back_to_paragraph_sentences(net, adapter, tmp_path):
    net.on("POST", "/v1/listen", listen_response(transcript="x", paragraphs={"paragraphs": [
        {"sentences": [{"text": "First one.", "start": 0.0, "end": 1.0},
                       {"text": "Second one.", "start": 1.2, "end": 2.0}]}]}))
    segments = adapter("deepgram").transcribe_segments("nova-3", _clip(tmp_path))
    assert [s.text for s in segments] == ["First one.", "Second one."]


def test_deepgram_segments_fall_back_to_grouping_the_words(net, adapter, tmp_path):
    net.on("POST", "/v1/listen", listen_response(transcript="Hi there. Bye.", words=[
        {"word": "hi", "punctuated_word": "Hi", "start": 0.0, "end": 0.3},
        {"word": "there", "punctuated_word": "there.", "start": 0.35, "end": 0.8},
        {"word": "bye", "punctuated_word": "Bye.", "start": 1.0, "end": 1.4}]))
    segments = adapter("deepgram").transcribe_segments("nova-3", _clip(tmp_path))
    assert [s.text for s in segments] == ["Hi there.", "Bye."]


def test_deepgram_segments_last_resort_is_one_caption_over_the_clip(net, adapter, tmp_path):
    net.on("POST", "/v1/listen", listen_response(transcript="just text", duration=6.5))
    segments = adapter("deepgram").transcribe_segments("nova-3", _clip(tmp_path))
    assert [(s.start, s.end, s.text) for s in segments] == [(0.0, 6.5, "just text")]


def test_deepgram_silence_gives_an_empty_transcript_and_no_segments(net, adapter, tmp_path):
    net.on("POST", "/v1/listen", listen_response(transcript="", utterances=[]))
    assert adapter("deepgram").transcribe("nova-3", _clip(tmp_path)) == ""
    assert adapter("deepgram").transcribe_segments("nova-3", _clip(tmp_path)) == []


def test_deepgram_catalog_entries(reg):
    assert reg.provider("deepgram").key_env == "DEEPGRAM_API_KEY"
    tts = {m.key for m in reg.models_with("tts")}
    assert {"deepgram::aura-2-thalia-en", "deepgram::aura-2-apollo-en"} <= tts
    assert "voice" not in {p["name"] for p in reg.by_key("deepgram::aura-2-thalia-en").params}
    nova = reg.by_key("deepgram::nova-3")
    assert {"transcribe", "transcribe_segments"} <= set(nova.caps)


# ================================================================= AssemblyAI

def aai_ok(net, *poll, sentences=None):
    net.on("POST", "/v2/upload", {"upload_url": "https://cdn.assemblyai.com/upload/abc"})
    net.on("POST", "/v2/transcript", {"id": "tr1", "status": "queued"})
    net.on("GET", "/v2/transcript/tr1", *(poll or [{"status": "completed", "text": "hello world",
                                                    "audio_duration": 3.0}]))
    if sentences is not None:
        net.on("GET", "/v2/transcript/tr1/sentences", {"id": "tr1", "sentences": sentences})


def test_assemblyai_uploads_the_raw_file_then_submits_and_polls(net, adapter, tmp_path):
    aai_ok(net, {"status": "queued"}, {"status": "processing"},
           {"status": "completed", "text": "hello world", "audio_duration": 3.0})
    text = adapter("assemblyai").transcribe("assemblyai-stt-3-7", _clip(tmp_path))
    upload, submit = net.calls[0], net.calls[1]
    assert upload["url"] == "https://api.assemblyai.com/v2/upload"
    assert upload["data"] == MP3 and "files" not in upload and "json_body" not in upload
    # the bare key, lower-case header, NO "Bearer"
    assert upload["headers"] == {"authorization": "test-key", "Content-Type": "application/octet-stream"}
    assert submit["url"] == "https://api.assemblyai.com/v2/transcript"
    assert submit["json_body"] == {"audio_url": "https://cdn.assemblyai.com/upload/abc",
                                   "speech_models": ["assemblyai-stt-3-7"]}
    assert len(net.to("/v2/transcript/tr1")) == 3 and text == "hello world"


def test_assemblyai_segments_convert_milliseconds_to_seconds(net, adapter, tmp_path):
    aai_ok(net, sentences=[{"text": "Hello there.", "start": 240, "end": 1520, "confidence": 0.98},
                           {"text": "How are you?", "start": 1900, "end": 3300}])
    segments = adapter("assemblyai").transcribe_segments("universal-2", _clip(tmp_path))
    assert [(s.start, s.end, s.text) for s in segments] == [(0.24, 1.52, "Hello there."),
                                                           (1.9, 3.3, "How are you?")]
    assert net.to("/sentences")[0]["headers"]["authorization"] == "test-key"


def test_assemblyai_without_sentences_falls_back_to_one_caption_in_seconds(net, adapter, tmp_path):
    aai_ok(net, {"status": "completed", "text": "plain words", "audio_duration": 12.5}, sentences=[])
    segments = adapter("assemblyai").transcribe_segments("assemblyai-stt-3-7", _clip(tmp_path))
    assert [(s.start, s.end, s.text) for s in segments] == [(0.0, 12.5, "plain words")]   # NOT /1000


def test_assemblyai_error_status_carries_the_reason(net, adapter, tmp_path):
    aai_ok(net, {"status": "error", "error": "Audio file is empty"})
    with pytest.raises(ProviderError, match="Audio file is empty") as err:
        adapter("assemblyai").transcribe("assemblyai-stt-3-7", _clip(tmp_path))
    never_moderation(err.value)


def test_assemblyai_upload_without_a_url_or_a_transcript_id_is_an_error(net, adapter, tmp_path):
    net.on("POST", "/v2/upload", {})
    with pytest.raises(ProviderError, match="upload"):
        adapter("assemblyai").transcribe("universal-2", _clip(tmp_path))


def test_assemblyai_missing_transcript_id_is_an_error(net, adapter, tmp_path):
    net.on("POST", "/v2/upload", {"upload_url": "https://cdn.assemblyai.com/u"})
    net.on("POST", "/v2/transcript", {})
    with pytest.raises(ProviderError, match="transcript id"):
        adapter("assemblyai").transcribe("universal-2", _clip(tmp_path))


def test_assemblyai_poll_survives_a_dropped_connection_without_reuploading(net, adapter, tmp_path):
    aai_ok(net, NetworkError("blip"), {"status": "completed", "text": "ok", "audio_duration": 1.0})
    adapter("assemblyai").transcribe("assemblyai-stt-3-7", _clip(tmp_path))
    assert len(net.to("/v2/upload")) == 1 and len(net.to("/v2/transcript/tr1")) == 2


def test_assemblyai_catalog_entries(reg):
    assert reg.provider("assemblyai").key_env == "ASSEMBLYAI_API_KEY"
    for model_id in ("assemblyai-stt-3-7", "universal-2"):
        assert {"transcribe", "transcribe_segments"} <= set(reg.by_key(f"assemblyai::{model_id}").caps)
    keyed = {m.key for m in reg.models_with("transcribe_segments")}
    # Captions are no longer Whisper-only: several providers can feed them now.
    assert {"openai::whisper-1", "elevenlabs::scribe_v3", "deepgram::nova-3",
            "assemblyai::assemblyai-stt-3-7"} <= keyed


# ==================================================================== Inworld

def inworld_response(audio: bytes):
    return {"audioContent": b64(audio), "usage": {"processedCharactersCount": 12}}


def test_inworld_tts_request_uses_the_basic_credential_verbatim(net, adapter):
    wav = wav_bytes()
    net.on("POST", "/tts/v1/voice", inworld_response(wav))
    out = adapter("inworld").tts("inworld-tts-2", "Good evening.", "Dennis")
    call = net.calls[0]
    assert call["url"] == "https://api.inworld.ai/tts/v1/voice"
    assert call["headers"] == {"Authorization": "Basic test-key", "Content-Type": "application/json"}
    assert call["json_body"] == {
        "text": "Good evening.", "modelId": "inworld-tts-2", "voiceId": "Dennis",
        "audioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": 24000}}
    assert out.endswith(".wav") and Path(out).read_bytes() == wav   # WAV header kept, not re-wrapped


def test_inworld_does_not_double_a_basic_prefix_the_user_pasted(net):
    from prismcut.core.registry import ProviderSpec
    from prismcut.providers.inworld import Inworld

    class PastedKeys(Keys):
        def get_key(self, provider, env=""):
            return "Basic abc123=="

    net.on("POST", "/tts/v1/voice", inworld_response(wav_bytes()))
    spec = ProviderSpec(name="inworld", label="Inworld", base_url="https://api.inworld.ai")
    Inworld(PastedKeys(), spec).tts("inworld-tts-2", "t")
    assert net.calls[0]["headers"]["Authorization"] == "Basic abc123=="


def test_inworld_defaults_the_voice_when_none_is_chosen(net, adapter):
    net.on("POST", "/tts/v1/voice", inworld_response(wav_bytes()))
    adapter("inworld").tts("inworld-tts-2-flash", "t", "")
    assert net.calls[0]["json_body"]["voiceId"] == "Ashley"


def test_inworld_limit_is_counted_in_utf16_units_not_characters(net, adapter):
    net.on("POST", "/tts/v1/voice", inworld_response(wav_bytes()))
    adapter("inworld").tts("inworld-tts-2", "a" * 2000)         # exactly the limit: fine
    with pytest.raises(ProviderError, match="2,000 characters") as err:
        adapter("inworld").tts("inworld-tts-2", "a" * 2001)
    never_moderation(err.value)
    with pytest.raises(ProviderError, match="2,002"):            # 1,001 emoji = 2,002 units
        adapter("inworld").tts("inworld-tts-2", "\U0001F600" * 1001)
    assert len(net.calls) == 1   # the over-length ones never reached the network


def test_inworld_tolerates_line_wrapped_base64(net, adapter):
    wav = wav_bytes()
    wrapped = "\n".join(b64(wav)[i:i + 76] for i in range(0, len(b64(wav)), 76))
    net.on("POST", "/tts/v1/voice", {"audioContent": wrapped})
    assert Path(adapter("inworld").tts("inworld-tts-2", "t")).read_bytes() == wav


def test_inworld_missing_or_invalid_audio_is_a_clear_error(net, adapter):
    net.on("POST", "/tts/v1/voice", {"usage": {}})
    with pytest.raises(ProviderError, match="no audio"):
        adapter("inworld").tts("inworld-tts-2", "t")
    net.on("POST", "/tts/v1/voice", {"audioContent": "!!not base64!!"})
    with pytest.raises(ProviderError):
        adapter("inworld").tts("inworld-tts-2", "t")


def test_inworld_decoded_non_audio_is_refused(net, adapter):
    net.on("POST", "/tts/v1/voice", inworld_response(b"<html>oops</html>"))
    with pytest.raises(ProviderError, match="unrecognised format"):
        adapter("inworld").tts("inworld-tts-2", "t")


def test_inworld_catalog_entries(reg):
    assert reg.provider("inworld").key_env == "INWORLD_API_KEY"
    tts = {m.key for m in reg.models_with("tts")}
    assert {"inworld::inworld-tts-2", "inworld::inworld-tts-2-flash"} <= tts
    voice = next(p for p in reg.by_key("inworld::inworld-tts-2").params if p["name"] == "voice")
    assert voice["default"] == "Ashley"


# ===================================================== cross-cutting guarantees

NEW_ADAPTER_MODULES = ("runway", "vidu", "luma", "openrouter", "cartesia", "deepgram",
                       "assemblyai", "inworld")


def _error_literals(module_name: str):
    """Every string literal passed to a ProviderError/NotSupported call in a module."""
    import ast
    import importlib
    import inspect
    tree = ast.parse(inspect.getsource(importlib.import_module(f"prismcut.providers.{module_name}")))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in (
                "ProviderError", "NotSupported"):
            for part in ast.walk(node):
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    yield part.value


@pytest.mark.parametrize("module_name", NEW_ADAPTER_MODULES)
def test_no_adapter_error_text_can_be_mistaken_for_a_moderation_rejection(module_name):
    """pipeline_orchestrator._is_moderation_failure() substring-matches the error
    text; a hit makes the pipeline rewrite the prompt with an LLM and submit a
    SECOND paid job. An ordinary failure (bad key, oversize image, network) must
    never contain one of those words. The one deliberate exception is Luma's
    content_moderated code, which IS a content rejection."""
    from prismcut.core.pipeline_orchestrator import _MODERATION_HINTS
    for literal in _error_literals(module_name):
        for hint in _MODERATION_HINTS:
            if hint in literal.lower():
                assert (module_name, literal) == ("luma", "Luma stopped this generation: content moderation ("), \
                    f"{module_name}: {literal!r} contains {hint!r}"


def test_the_scan_really_sees_error_literals():
    """Guards the guard: an AST walk that silently finds nothing would pass forever."""
    assert any("task id" in s for s in _error_literals("runway"))
    assert any("content moderation" in s for s in _error_literals("luma"))


def test_every_new_provider_is_wired_end_to_end(reg):
    """models.json provider block + adapter class + at least one model + a key env var,
    and marked experimental so users are not told it is verified."""
    from prismcut.providers import adapter_class
    for name in ("runway", "vidu", "luma_agents", "openrouter", "cartesia", "deepgram",
                 "assemblyai", "inworld"):
        spec = reg.provider(name)
        assert spec is not None and spec.key_env and spec.base_url and spec.doc_url, name
        assert adapter_class(name).name == name
        assert any(m.provider == name for m in reg.models), name
        assert "not live-tested" in spec.notes, name
