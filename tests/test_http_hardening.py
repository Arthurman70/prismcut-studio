"""Shared transport/adapter plumbing that every paid long-running job leans on."""
import wave

import pytest
import requests

from prismcut.core import http
from prismcut.core.http import NetworkError, ProviderError
from prismcut.core.registry import ProviderSpec
from prismcut.providers.base import Adapter


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.text = str(body)
        self.content = b"x"

    def json(self):
        return self._body


class Keys:
    def get_key(self, provider, env=""):
        return "test-key"

    def get(self, key, default=None):
        return default


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISMCUT_DATA_DIR", str(tmp_path / "app"))
    return Adapter(Keys(), ProviderSpec(name="t", label="Test provider"))


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr("prismcut.providers.base.time.sleep", lambda s: None)


# ------------------------------------------------------------ network errors

@pytest.mark.parametrize("exc", [requests.ConnectionError("boom"), requests.ReadTimeout("slow")])
def test_request_json_wraps_network_failures_and_names_only_the_host(monkeypatch, exc):
    def fail(*a, **k):
        raise exc

    monkeypatch.setattr(http.requests, "request", fail)
    with pytest.raises(NetworkError) as err:
        http.request_json("GET", "https://api.example.com/v1/secret/path?key=SUPERSECRET")
    assert "api.example.com" in str(err.value)
    assert "SUPERSECRET" not in str(err.value) and "/secret/path" not in str(err.value)
    assert err.value.transient


def test_request_bytes_and_download_wrap_network_failures(monkeypatch, tmp_path):
    def fail(*a, **k):
        raise requests.ConnectionError("boom")

    monkeypatch.setattr(http.requests, "request", fail)
    monkeypatch.setattr(http.requests, "get", fail)
    with pytest.raises(NetworkError):
        http.request_bytes("GET", "https://api.example.com/x")
    with pytest.raises(NetworkError):
        http.download("https://cdn.example.com/x.mp4", tmp_path / "x.mp4")


def test_a_refused_request_is_not_a_network_error(monkeypatch):
    monkeypatch.setattr(http.requests, "request", lambda *a, **k: FakeResponse(401, {"error": "bad key"}))
    with pytest.raises(ProviderError) as err:
        http.request_json("GET", "https://api.example.com/x")
    assert not isinstance(err.value, NetworkError) and err.value.status == 401


def test_error_message_keeps_a_vendor_issues_array(monkeypatch):
    body = {"error": "Validation of body failed",
            "issues": [{"path": ["ratio"], "message": "Invalid enum value"}]}
    monkeypatch.setattr(http.requests, "request", lambda *a, **k: FakeResponse(400, body))
    with pytest.raises(ProviderError) as err:
        http.request_json("POST", "https://api.example.com/x", json_body={})
    assert "Validation of body failed" in str(err.value) and "ratio" in str(err.value)


# ---------------------------------------------------------------- transient

@pytest.mark.parametrize("status,expected", [(429, True), (500, True), (502, True), (503, True),
                                              (504, True), (400, False), (401, False),
                                              (404, False), (None, False)])
def test_provider_error_transient_is_decided_by_http_status(status, expected):
    assert ProviderError("x", status).transient is expected


# -------------------------------------------------------------------- _poll

def _flaky(sequence):
    """fetch() that replays a script: an Exception is raised, anything else returned."""
    items = list(sequence)

    def fetch():
        v = items.pop(0)
        if isinstance(v, Exception):
            raise v
        return v

    return fetch


def test_poll_waits_out_transient_errors_then_returns(no_sleep):
    fetch = _flaky([NetworkError("blip"), ProviderError("busy", 503), None, "done"])
    assert Adapter._poll(fetch, interval=0) == "done"


def test_poll_gives_up_after_max_consecutive_transient_errors(no_sleep):
    fetch = _flaky([NetworkError("1"), NetworkError("2"), NetworkError("3"), NetworkError("4")])
    with pytest.raises(NetworkError):
        Adapter._poll(fetch, interval=0, max_transient=3)


def test_poll_counts_only_consecutive_errors(no_sleep):
    # 5 blips in total, but never more than 3 in a row, with successes between
    fetch = _flaky([NetworkError("a"), NetworkError("b"), None, NetworkError("c"),
                    NetworkError("d"), NetworkError("e"), "done"])
    assert Adapter._poll(fetch, interval=0, max_transient=3) == "done"


def test_poll_does_not_retry_a_job_the_provider_reported_as_failed(no_sleep):
    calls = []

    def fetch():
        calls.append(1)
        raise ProviderError("Runway FAILED: ASSET.INVALID")   # no HTTP status

    with pytest.raises(ProviderError, match="ASSET.INVALID"):
        Adapter._poll(fetch, interval=0)
    assert len(calls) == 1


def test_poll_does_not_retry_a_refused_request(no_sleep):
    calls = []

    def fetch():
        calls.append(1)
        raise ProviderError("HTTP 401: bad key", 401)

    with pytest.raises(ProviderError):
        Adapter._poll(fetch, interval=0)
    assert len(calls) == 1


def test_poll_reports_the_hiccup_to_the_progress_callback(no_sleep):
    notes = []
    fetch = _flaky([NetworkError("blip"), "done"])
    Adapter._poll(fetch, interval=0, progress=lambda pct, msg: notes.append(msg), label="Runway")
    assert any("hiccup" in n and "1/3" in n for n in notes)


def test_poll_still_honours_cancellation(no_sleep):
    with pytest.raises(ProviderError, match="Cancelled"):
        Adapter._poll(lambda: None, interval=0, should_cancel=lambda: True)


# --------------------------------------------------------- _save_audio_bytes

def _wav_bytes(tmp_path, rate=24000):
    p = tmp_path / "src.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * rate)
    return p.read_bytes()


def test_save_audio_bytes_keeps_a_wav_container_untouched(adapter, tmp_path):
    data = _wav_bytes(tmp_path)
    out = adapter._save_audio_bytes(data, "tts", pcm_rate=24000)
    assert out.endswith(".wav")
    assert open(out, "rb").read() == data   # NOT wrapped in a second header


@pytest.mark.parametrize("head,ext", [(b"ID3\x04\x00\x00\x00\x00\x00\x00", ".mp3"),
                                       (b"OggS\x00\x02\x00\x00\x00\x00\x00\x00", ".ogg"),
                                       (b"fLaC\x00\x00\x00\x22\x00\x00\x00\x00", ".flac")])
def test_save_audio_bytes_detects_the_container_from_the_bytes(adapter, head, ext):
    assert adapter._save_audio_bytes(head + b"\x00" * 64, "x").endswith(ext)


def test_save_audio_bytes_detects_a_bare_mp3_frame_when_not_told_it_is_pcm(adapter):
    assert adapter._save_audio_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 64, "x").endswith(".mp3")


def test_save_audio_bytes_wraps_raw_pcm_even_when_it_starts_with_ff_ex(adapter):
    """PCM16 whose first sample is a small negative number starts FF FF, which
    looks like an MP3 frame header; the caller saying it is PCM must win."""
    pcm = b"\xff\xff" * 2400
    out = adapter._save_audio_bytes(pcm, "tts", pcm_rate=24000)
    assert out.endswith(".wav")
    with wave.open(out, "rb") as w:
        assert w.getframerate() == 24000 and w.getnframes() == 2400


def test_save_audio_bytes_refuses_unrecognised_audio_instead_of_saving_a_corrupt_file(adapter):
    with pytest.raises(ProviderError, match="unrecognised format"):
        adapter._save_audio_bytes(b"<html>quota exceeded</html>", "x")


def test_error_message_is_read_from_a_fastapi_style_detail_object(monkeypatch):
    """ElevenLabs (and Replicate) nest it: {"detail": {"status", "message"}}."""
    body = {"detail": {"status": "invalid_api_key", "message": "Invalid API key"}}
    monkeypatch.setattr(http.requests, "request", lambda *a, **k: FakeResponse(401, body))
    with pytest.raises(ProviderError, match="Invalid API key"):
        http.request_json("POST", "https://api.example.com/x")


def test_error_message_is_read_from_a_plain_string_detail(monkeypatch):
    monkeypatch.setattr(http.requests, "request",
                        lambda *a, **k: FakeResponse(422, {"detail": "Input validation failed"}))
    with pytest.raises(ProviderError, match="Input validation failed"):
        http.request_json("POST", "https://api.example.com/x")
