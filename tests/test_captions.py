"""core/captions.py - Qt-free, no network or ffmpeg involved."""
from prismcut.core.captions import (Segment, format_srt, group_words_into_segments, read_srt,
                                    write_srt)


def test_format_srt_produces_standard_blocks():
    segments = [
        Segment(0.0, 1.5, "Hello there"),
        Segment(1.5, 63.25, "General Kenobi"),
    ]

    text = format_srt(segments)

    assert text.startswith("1\n00:00:00,000 --> 00:00:01,500\nHello there\n")
    assert "2\n00:00:01,500 --> 00:01:03,250\nGeneral Kenobi\n" in text


def test_format_srt_skips_blank_segments():
    segments = [Segment(0.0, 1.0, "  "), Segment(1.0, 2.0, "Real line")]

    text = format_srt(segments)

    assert "Real line" in text
    assert text.count("-->") == 1


def test_format_srt_clamps_negative_start():
    segments = [Segment(-5.0, 1.0, "Clamped")]

    text = format_srt(segments)

    assert "00:00:00,000 --> 00:00:01,000" in text


def test_write_srt_writes_utf8_file(tmp_path):
    path = tmp_path / "out.srt"
    write_srt([Segment(0.0, 2.0, "Café")], path)

    assert path.read_text(encoding="utf-8") == format_srt([Segment(0.0, 2.0, "Café")])


def test_read_srt_round_trips_write_srt(tmp_path):
    segments = [
        Segment(0.0, 1.5, "Hello there"),
        Segment(1.5, 63.25, "General Kenobi"),
        Segment(63.25, 65.0, "You are a bold one"),
    ]
    path = tmp_path / "out.srt"
    write_srt(segments, path)

    parsed = read_srt(path)

    assert len(parsed) == 3
    for original, back in zip(segments, parsed):
        assert abs(original.start - back.start) < 1e-3
        assert abs(original.end - back.end) < 1e-3
        assert original.text == back.text


def test_read_srt_handles_multiline_captions(tmp_path):
    path = tmp_path / "multi.srt"
    path.write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nLine one\nLine two\n\n"
        "2\n00:00:02,000 --> 00:00:04,000\nSecond caption\n",
        encoding="utf-8",
    )

    segments = read_srt(path)

    assert len(segments) == 2
    assert segments[0].text == "Line one\nLine two"
    assert segments[1].text == "Second caption"


def test_read_srt_empty_file_returns_no_segments(tmp_path):
    path = tmp_path / "empty.srt"
    path.write_text("", encoding="utf-8")

    assert read_srt(path) == []


# ---------------------------------------------- group_words_into_segments

def _tokens(*spec):
    """("Hello", 0.0, 0.4) -> a word token followed by a spacing token, like Scribe sends."""
    out = []
    for text, start, end in spec:
        out.append({"text": text, "type": "word", "start": start, "end": end})
        out.append({"text": " ", "type": "spacing", "start": end, "end": end})
    return out


def test_group_words_splits_on_sentence_punctuation():
    segs = group_words_into_segments(_tokens(
        ("Hello", 0.0, 0.4), ("there.", 0.5, 0.9), ("How", 1.0, 1.2), ("are", 1.2, 1.4), ("you?", 1.4, 1.8)))
    assert [s.text for s in segs] == ["Hello there.", "How are you?"]
    assert (segs[0].start, segs[0].end) == (0.0, 0.9)
    assert (segs[1].start, segs[1].end) == (1.0, 1.8)


def test_group_words_splits_on_a_long_silence():
    segs = group_words_into_segments(_tokens(("one", 0.0, 0.3), ("two", 0.4, 0.7), ("three", 3.0, 3.3)))
    assert [s.text for s in segs] == ["one two", "three"]


def test_group_words_splits_when_a_caption_would_get_too_long_or_too_slow():
    words = [(f"word{i}", i * 0.5, i * 0.5 + 0.4) for i in range(30)]   # 15 s of continuous speech
    segs = group_words_into_segments(_tokens(*words), max_seconds=7.0)
    assert len(segs) >= 3
    assert all(s.end - s.start <= 7.0 for s in segs)
    by_chars = group_words_into_segments(_tokens(*words), max_chars=30, max_seconds=999)
    assert all(len(s.text) <= 30 for s in by_chars)


def test_group_words_splits_when_the_speaker_changes():
    toks = _tokens(("Hi", 0.0, 0.2), ("yes", 0.3, 0.5))
    toks[0]["speaker_id"] = "speaker_0"
    toks[2]["speaker_id"] = "speaker_1"
    assert [s.text for s in group_words_into_segments(toks)] == ["Hi", "yes"]


def test_group_words_drops_audio_events_and_unknown_token_types():
    toks = _tokens(("Okay", 0.0, 0.3))
    toks.append({"text": "(laughter)", "type": "audio_event", "start": 0.35, "end": 0.6})
    toks.append({"text": "???", "type": "mystery", "start": 0.6, "end": 0.7})
    toks += _tokens(("then", 0.8, 1.1))
    assert [s.text for s in group_words_into_segments(toks)] == ["Okay then"]


def test_group_words_fills_missing_times_from_the_neighbouring_word():
    toks = _tokens(("a", 1.0, 1.2), ("b", None, None), ("c.", 1.5, 1.9))
    seg = group_words_into_segments(toks)[0]
    assert seg.text == "a b c." and seg.start == 1.0 and seg.end == 1.9


def test_group_words_never_produces_a_negative_length_caption():
    seg = group_words_into_segments(_tokens(("late", 5.0, 4.0)))[0]
    assert seg.end >= seg.start


def test_group_words_keeps_the_providers_own_spacing_for_unspaced_scripts():
    """When the provider DOES send spacing tokens, an absent one between two
    words means there is no space there (Japanese, Chinese) - don't invent one."""
    toks = [{"text": "こんにちは", "type": "word", "start": 0.0, "end": 0.5},
            {"text": "世界。", "type": "word", "start": 0.5, "end": 1.0},
            {"text": " ", "type": "spacing", "start": 1.0, "end": 1.0}]
    assert group_words_into_segments(toks)[0].text == "こんにちは世界。"


def test_group_words_without_any_spacing_tokens_still_separates_words():
    toks = [{"text": "Hello", "type": "word", "start": 0.0, "end": 0.4},
            {"text": "world.", "type": "word", "start": 0.5, "end": 0.9}]
    assert group_words_into_segments(toks)[0].text == "Hello world."


def test_group_words_empty_and_blank_input():
    assert group_words_into_segments([]) == []
    assert group_words_into_segments([{"text": "   ", "type": "word", "start": 0, "end": 1}]) == []
    assert group_words_into_segments([{"text": " ", "type": "spacing", "start": 0, "end": 0}]) == []
