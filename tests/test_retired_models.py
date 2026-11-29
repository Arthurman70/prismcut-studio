"""Providers retire models; the app must stop offering them and must fail a
saved movie that still points at one cleanly, before spending anything."""
import pytest

from prismcut.core import pricing
from prismcut.core.http import NotSupported
from prismcut.core.pipeline import MoviePipeline, new_scene
from prismcut.core.pipeline_orchestrator import (
    _is_moderation_failure, resolve_video_plan, retired_model_message,
    retired_models_notice, unresolvable_models)
from prismcut.core.registry import Registry
from prismcut.providers import make_adapter

RETIRED = [("openai", "sora-2"), ("openai", "sora-2-pro"),
           ("google", "veo-3.1-generate-preview"), ("google", "veo-3.1-fast-generate-preview"),
           ("google", "veo-3.1-lite-generate-preview"), ("openai", "gpt-image-1")]


class Keys:
    def get_key(self, provider, env=''):
        return 'test-key'

    def get(self, key, default=None):
        return default


@pytest.fixture()
def registry(tmp_path):
    return Registry(user_path=tmp_path / "user.json")


def _pipeline(**kw):
    base = dict(name="t", image_model="google::gemini-3.1-flash-image",
                video_model="xai::grok-imagine-video-1.5")
    base.update(kw)
    p = MoviePipeline(**base)
    p.scenes = [new_scene(0), new_scene(1)]
    return p


def test_retired_models_are_gone_from_the_catalog_and_pricing(registry):
    prices = pricing.load_bundled()["prices"]
    for provider, model_id in RETIRED:
        assert registry.find(provider, model_id) is None, (provider, model_id)
        assert f"{provider}::{model_id}" not in prices


def test_openai_adapter_no_longer_claims_video(registry):
    """The Videos API was shut down with no replacement; a dead code path that
    looks supported is worse than a clear NotSupported."""
    with pytest.raises(NotSupported):
        make_adapter("openai", Keys(), registry).generate_video("anything", "prompt")


def test_unresolvable_models_is_empty_for_a_healthy_movie(registry):
    p = _pipeline()
    assert unresolvable_models(registry, p, p.scenes) == []


def test_unresolvable_models_flags_a_retired_default_video_model(registry):
    p = _pipeline(video_model="openai::sora-2")
    assert unresolvable_models(registry, p, p.scenes, ("video",)) == ["openai::sora-2"]
    assert unresolvable_models(registry, p, p.scenes, ("image",)) == []


def test_unresolvable_models_only_checks_the_scenes_being_run(registry):
    p = _pipeline()
    p.scenes[1].video_model = "google::veo-3.1-generate-preview"   # retired override on scene 2
    assert unresolvable_models(registry, p, [p.scenes[0]], ("video",)) == []
    assert unresolvable_models(registry, p, [p.scenes[1]], ("video",)) == \
        ["google::veo-3.1-generate-preview"]


def test_unresolvable_models_deduplicates_and_checks_lipsync(registry):
    p = _pipeline(video_model="openai::sora-2", lipsync_model="nobody::gone")
    assert unresolvable_models(registry, p, p.scenes, ("video",)) == \
        ["openai::sora-2", "nobody::gone"]


def test_a_scene_override_replaces_a_retired_default(registry):
    p = _pipeline(video_model="openai::sora-2")
    for s in p.scenes:
        s.video_model = "xai::grok-imagine-video-1.5"
    assert unresolvable_models(registry, p, p.scenes, ("video",)) == []


def test_resolve_video_plan_error_names_the_model_and_says_what_to_do(registry):
    with pytest.raises(ValueError) as exc:
        resolve_video_plan(registry, "openai::sora-2")
    text = str(exc.value)
    assert "openai::sora-2" in text and "no longer in the catalog" in text
    assert "Details" in text   # the only place a scene's model can still be changed


def test_retired_model_messages_do_not_look_like_a_moderation_rejection():
    """_is_moderation_failure() triggers an LLM prompt rewrite and a SECOND
    paid attempt; a retired model must never be mistaken for one."""
    assert not _is_moderation_failure(retired_model_message("video", "openai::sora-2"))
    assert not _is_moderation_failure(retired_models_notice(["a::b"]))
    assert not _is_moderation_failure(retired_models_notice(["a::b", "c::d"]))


def test_retired_models_notice_says_nothing_was_spent():
    one = retired_models_notice(["openai::sora-2"])
    assert "Nothing was started or spent" in one and "is no longer" in one
    many = retired_models_notice(["a::b", "c::d"])
    assert "are no longer" in many and "a::b" in many and "c::d" in many
