"""Deterministic movie-pipeline orchestrator: script -> per-scene image ->
audio -> interim timeline insert -> video (+ optional lip-sync) -> final
swap. The AI is called as a writing service (script breakdown, implicitly
per-scene prompts via Scene.script) - this module decides what happens next
in a fixed order, never an autonomous loop.

Stage gating (user's decision, not re-litigated): script + audio run
ungated (audio starts automatically the moment narration text exists, right
after the script stage - it's cheap relative to image/video). Image
generation and video/lip-sync generation each need an explicit confirm from
the caller (the UI's two stage-action buttons) before this module's
run_image_batch()/run_video_batch() are even called - this module doesn't
own that confirmation itself, the same way GeneratePanel doesn't gate its
own jobs.submit() calls either.
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from PySide6.QtCore import QObject, Signal

from dataclasses import dataclass

from ..providers.base import ChatMessage
from . import http
from . import media as media_utils
from .pipeline import MoviePipeline, Scene, SceneHistory, StageAsset, new_scene


def retired_model_message(kind: str, key: str) -> str:
    """Providers retire models (Sora 2 and the Veo 3.1 previews both did),
    and a saved movie keeps pointing at the old key. The Inputs tab has no
    model re-pick, so say what actually works. Deliberately avoids the words
    _is_moderation_failure() looks for, or a retired model would trigger an
    LLM prompt rewrite and a second paid attempt."""
    return (f"The {kind} model {key!r} is no longer in the catalog - its provider may have "
            "retired it. Create a new movie, or choose a different model for the scene "
            "under Details.")


def unresolvable_models(registry, pipeline, scenes, stages=("image", "video")) -> list:
    """Model keys that a run over `scenes` would need but the catalog no
    longer has. Checked BEFORE spending anything: Fire generates the paid
    images first, so a missing video model would otherwise only surface
    after that money was already spent."""
    missing: list = []

    def check(key: str) -> None:
        if key and registry.by_key(key) is None and key not in missing:
            missing.append(key)

    for scene in scenes:
        if "image" in stages:
            check(scene.image_model or pipeline.image_model)
        if "video" in stages:
            check(scene.video_model or pipeline.video_model)
    if "video" in stages and scenes:
        check(pipeline.lipsync_model)   # resolve_video_plan() resolves it for every scene
    return missing


def retired_models_notice(keys: list) -> str:
    """Toast text for a failed preflight - says nothing was spent."""
    many = len(keys) > 1
    names = ", ".join(repr(k) for k in keys)
    return (f"Nothing was started or spent: {names} {'are' if many else 'is'} no longer in the "
            f"catalog - the provider may have retired {'them' if many else 'it'}. Create a new "
            "movie, or choose a different model for those scenes under Details.")


@dataclass
class VideoPlan:
    video_model: object            # ModelSpec
    lipsync_model: object = None   # ModelSpec | None
    native_audio: bool = False     # True once some video model both generates AND hard-syncs natively


def resolve_video_plan(registry, video_model_key: str, lipsync_model_key: str = "") -> VideoPlan:
    """Decides how a scene's video gets its lip-sync, driven entirely by
    registry capability flags - never a hardcoded model-id check, so a
    future model that natively supports 'lip_sync' lights up the
    native_audio branch automatically the day it's added to models.json,
    with zero orchestrator changes."""
    video_model = registry.by_key(video_model_key)
    if not video_model:
        raise ValueError(retired_model_message("video", video_model_key))
    if lipsync_model_key:
        lipsync_model = registry.by_key(lipsync_model_key)
        if not lipsync_model:
            raise ValueError(retired_model_message("lip-sync", lipsync_model_key))
        return VideoPlan(video_model, lipsync_model, native_audio=False)
    if "lip_sync" in video_model.caps:
        return VideoPlan(video_model, None, native_audio=True)
    return VideoPlan(video_model, None, native_audio=False)


# Substring hints checked case-insensitively against a generation failure's
# message - same shape as render.py's _NVENC_FAILURE_HINTS. Unlike that
# tuple (one stable local tool's vocabulary), this one spans N independent
# providers' own wording, so expect it to need broader coverage and more
# upkeep over time - a best-effort classifier, not an exhaustive one.
_MODERATION_HINTS = ("moderation", "safety", "policy", "blocked", "flagged", "rejected",
                    "content_policy", "prohibited")

_MODERATION_REWRITE_SYS_PROMPT = (
    "Rewrite the following AI image/video generation prompt so it is less likely to be "
    "rejected by automated content moderation - avoid graphic violence, sexual content, real "
    "trademarked/copyrighted characters, real public figures, or other commonly-restricted "
    "content - while preserving the same scene, setting, and action as closely as possible. "
    "Output ONLY the rewritten prompt, no commentary, no quotation marks.")


def _is_moderation_failure(msg) -> bool:
    low = str(msg).lower()
    return any(hint in low for hint in _MODERATION_HINTS)


def _segments_to_dicts(segments: list) -> list:
    """Plain {start,end,text} dicts for stashing into a MediaItem.meta -
    mirrors exactly how title styling already lives as plain values there
    (core/render.py has no coupling to core.pipeline/Segment and shouldn't
    gain any just for this)."""
    return [{"start": s.start, "end": s.end, "text": s.text} for s in segments]


def _append_lyric_guidance(prompt: str, scene: Scene) -> str:
    """Appends read-only timing/lyric guidance transcribed from a scene's
    own narration audio (Scene.caption_segments, only ever populated when
    MoviePipeline.auto_captions is on) to a video-generation prompt - a
    plain string append, not a judgment call by this module, consistent
    with pipeline_orchestrator staying a fixed sequence rather than
    deciding anything itself (same reasoning as _augment_prompt_for_model
    below). No-op when there's nothing to add, so every caller can call
    this unconditionally rather than checking auto_captions itself."""
    if not scene.caption_segments:
        return prompt
    lines = "; ".join(f'{seg.start:.1f}-{seg.end:.1f}s: "{seg.text}"'
                      for seg in scene.caption_segments)
    return (f"{prompt.rstrip()}\n\nTiming/lyric guidance transcribed from the actual narration "
           f"audio - match on-screen action and mouth movement to these beats: {lines}")


def _augment_prompt_for_model(base: str, model) -> str:
    """Deterministic, zero-extra-API-call prompt-safety hint for models
    whose provider enforces stricter copyright/IP moderation than the rest
    of the registry (ModelSpec.strict_ip_policy - as of this writing,
    Google's image models). A plain string append, not a judgment call by
    this module - consistent with pipeline_orchestrator staying a fixed
    sequence rather than deciding anything itself. Best-effort only, no
    guarantee the target provider actually honors it."""
    if getattr(model, "strict_ip_policy", False):
        return (base.rstrip() + ", using original non-copyrighted character designs, "
                "no real branded/trademarked characters")
    return base


class _BatchTracker:
    """Fan-in for 'N jobs queued, do X once every one of them has finished
    (success or fail)' - used for both the image batch and the video/
    lip-sync batch."""

    def __init__(self, total: int, on_all_done: Callable[[], None]):
        self.remaining = total
        self.on_all_done = on_all_done
        self.failures: list[str] = []

    def one_done(self, ok: bool, msg: str = "") -> None:
        # Idempotent past zero: the Jobs panel's "Retry" resubmits a failed
        # job with its ORIGINAL on_done/on_fail closures, which still close
        # over this same tracker - if the batch already finished (this was
        # the last one remaining, on_all_done() already fired), a later
        # manual retry of that one job must not drive remaining negative
        # and re-trigger batch-completion a second time.
        if self.remaining <= 0:
            return
        self.remaining -= 1
        if not ok:
            self.failures.append(msg)
        if self.remaining <= 0:
            self.on_all_done()


def _dispatch_window(queue: list, concurrency: int, start_one: Callable[[object, Callable[[], None]], None]) -> None:
    """Generic bounded-concurrency dispatcher: keeps up to `concurrency`
    items from `queue` in flight at once via a sliding window, not fixed-
    size batches. Pops items front-to-back; each item's own "I'm done"
    callback (the second argument `start_one` receives) immediately
    dispatches the next queued item, so the window stays continuously full
    rather than waiting for a whole sub-batch to finish together.

    `queue` is one shared list, mutated in place by identity - every
    dispatched item's completion closure pops from this SAME object,
    unlike a recursive "pass the narrowed remainder to the next call"
    chain. This is load-bearing, not just style: the Jobs panel's "Retry"
    resubmits a failed job with its ORIGINAL completion closure. With a
    shared queue, once it's drained, a stale retry's call to that closure
    is a no-op (queue already empty) - the retry still correctly finishes
    its own one item, it just can't cascade into re-dispatching everything
    that originally came after it, the way a narrowing-list-slice
    recursion would (each slice frozen at dispatch time, so a stale
    closure's "remainder" is never actually empty even long after the
    batch has otherwise finished).

    `start_one` owns success/failure entirely - this function has no
    concept of either, only "is there anything left to dispatch." A
    `start_one` that raises before calling its `on_settled` argument will
    stall that one slot forever, same as forgetting to call any other
    completion callback - callers are expected to catch their own
    exceptions and still call on_settled, the way _run_video_chain's
    start_one does."""
    def dispatch_next():
        if not queue:
            return
        item = queue.pop(0)
        start_one(item, dispatch_next)
    for _ in range(min(max(1, concurrency), len(queue))):
        dispatch_next()


class PipelineRun(QObject):
    logMessage = Signal(str)
    statusChanged = Signal(str)
    sceneChanged = Signal(str)   # scene_id - emitted whenever a scene's stage assets change

    def __init__(self, main_window, pipeline: MoviePipeline):
        super().__init__(main_window)
        self.win = main_window
        self.pipeline = pipeline
        self._images_done = False
        self._audio_done = False

    # ---------------------------------------------------------------- helpers
    def _set_status(self, status: str) -> None:
        self.pipeline.status = status
        self.pipeline.save()
        self.statusChanged.emit(status)

    def _adapter_for(self, model_key: str, kind: str = "pipeline"):
        model = self.win.registry.by_key(model_key)
        if not model:
            raise ValueError(retired_model_message(kind, model_key))
        return model, self.win.get_adapter(model.provider)

    def _ensure_tracks(self) -> None:
        if not self.pipeline.video_track_id or not self.win.project.track(self.pipeline.video_track_id):
            self.pipeline.video_track_id = self.win.add_track("video").id
        if not self.pipeline.audio_track_id or not self.win.project.track(self.pipeline.audio_track_id):
            self.pipeline.audio_track_id = self.win.add_track("audio").id

    def scene_current_clip_id(self, scene_id: str) -> Optional[str]:
        """Whichever clip_ids entry currently represents this scene's
        picture on the timeline (the finished video if one exists, else the
        interim image) - None if the scene hasn't been placed yet."""
        scene = self.pipeline.scene(scene_id)
        if not scene:
            return None
        return scene.clip_ids.get("video") or scene.clip_ids.get("image")

    def sync_caption_burn_in(self) -> None:
        """Retroactively pushes the CURRENT MoviePipeline.burn_in_captions
        decision onto every already-generated scene's video MediaItem.meta.
        Without this, toggling the setting after some scenes' video already
        finished - a common real order: generate everything, then decide
        about captions right before export - would only ever affect scenes
        generated AFTER the toggle flip, not the ones already sitting there.
        core.render has no concept of "the pipeline's current toggle
        state" (no coupling to core.pipeline at all) - it only ever reads
        whatever's already in a clip's own MediaItem.meta, so keeping that
        in sync here is the one place this decision needs to be applied."""
        for scene in self.pipeline.scenes:
            vid = scene.video.active
            item = self.win.project.media.get(vid.media_id) if vid else None
            if not item:
                continue
            if self.pipeline.burn_in_captions and scene.caption_segments:
                item.meta["caption_segments"] = _segments_to_dicts(scene.caption_segments)
            else:
                item.meta.pop("caption_segments", None)

    # ---------------------------------------------------------- stage 1: script
    def generate_breakdown(self, on_done: Optional[Callable] = None,
                           on_fail: Optional[Callable] = None) -> None:
        model, adapter = self._adapter_for(self.pipeline.script_model)
        brief = self.pipeline.brief
        sys_prompt = (
            "You break a movie/show brief into a numbered list of scenes for an AI "
            "generation pipeline. Respond with NOTHING but a JSON array - the very first "
            "character of your reply must be '[' and the very last must be ']'. No greeting, "
            "no explanation, no markdown code fence, no text before or after the array. Each "
            'array element is an object with "script" (a detailed on-screen visual/action '
            "description written as an image/video generation prompt - setting, character "
            'appearance and blocking, mood, lighting, camera framing) and "narration" (the '
            "full spoken content for that scene, written as it would actually be delivered - "
            "dialogue woven naturally into narration/voiceover, not just a single terse line "
            "- or an empty string for a silent, visual-only scene).")
        if self.pipeline.scene_count_hint > 0:
            sys_prompt += (
                f" Aim for roughly {self.pipeline.scene_count_hint} scene(s) total to match "
                "the requested movie length, but use your own judgment if the brief clearly "
                "calls for more or fewer - this is guidance, not a hard limit.")

        def work(job):
            job.progress(-1, "Writing scene breakdown")
            # Low temperature: this call needs a strictly-shaped, parseable
            # response, not creative variety - the per-scene prompts
            # themselves (Scene.script) are what actually needs creativity,
            # and those come from this same call's content, not its format.
            return adapter.chat(model.id, [ChatMessage("user", brief)], system=sys_prompt,
                                temperature=0.3)

        def done(result):
            text = str(result)
            scenes = _parse_breakdown(text)
            if not scenes:
                snippet = text.strip()[:200] or "(empty response)"
                self.logMessage.emit(
                    "The AI's scene breakdown couldn't be parsed as JSON - it may have "
                    f"declined the brief or used an unexpected format. Its response started: "
                    f"“{snippet}”")
                if on_fail:
                    on_fail(f"Could not parse scene breakdown. Response started: “{snippet}”")
                return
            video_model = self.win.registry.by_key(self.pipeline.video_model)
            _seed_scene_durations(scenes, self.pipeline.default_scene_duration, video_model)
            self.pipeline.scenes = scenes
            self._set_status("scenes_ready")
            self.logMessage.emit(f"Scripted {len(scenes)} scene(s).")
            if on_done:
                on_done(scenes)
            self.run_audio_batch()   # ungated - starts automatically once narration text exists

        def fail(msg):
            self.logMessage.emit(f"Script breakdown failed: {msg}")
            if on_fail:
                on_fail(msg)

        self.win.jobs.submit(f"Movie: script breakdown for “{self.pipeline.name}”",
                             work, kind="chat", on_done=done, on_fail=fail)

    # ------------------------------------------------------- stage 3: images (gate 1)
    def run_image_batch(self, on_all_done: Optional[Callable] = None,
                        limit: Optional[int] = None) -> None:
        """limit caps how many of the still-missing scenes get queued this
        call (lowest scene index first) instead of always doing every
        remaining one - lets the UI offer "just the next scene" or "next 5"
        as well as "all remaining". Calling this again later only ever
        targets scenes still missing an image, so it doubles as "continue
        where I left off" with no separate resume path needed."""
        targets = sorted((s for s in self.pipeline.scenes if s.image.active is None),
                         key=lambda s: s.index)
        if limit is not None:
            targets = targets[:limit]
        if not targets:
            self._images_done = True
            self._maybe_insert_all_interim()
            if on_all_done:
                on_all_done()
            return
        self._set_status("images_running")
        tracker = _BatchTracker(len(targets), lambda: self._images_batch_done(on_all_done))
        self._run_image_chain(targets, tracker)

    def _run_image_chain(self, remaining: list, tracker: _BatchTracker) -> None:
        """Generates scene images ONE AT A TIME, in scene order, instead of
        firing every scene's job in parallel - each scene after the first
        passes reference images from earlier scenes (see
        _image_context_refs) so the model has visual context to keep
        character/outfit/art-style appearance consistent across the whole
        movie, rather than every scene being generated in isolation with no
        knowledge of what came before. This necessarily makes the batch take
        longer wall-clock time than running everything in parallel would -
        an inherent tradeoff of the earlier-scenes-as-context requirement,
        not an oversight. The model is resolved fresh per scene (scene.
        image_model overrides the pipeline default) since two scenes in the
        same batch can now use different models."""
        if not remaining:
            return
        scene, rest = remaining[0], remaining[1:]

        def advance():
            self._run_image_chain(rest, tracker)

        # A retired model must fail THIS scene and move on, not raise out of
        # the UI slot: the batch status was already set to "images_running",
        # so an escaping exception would strand the pipeline there forever.
        try:
            model, adapter = self._adapter_for(scene.image_model or self.pipeline.image_model,
                                               "image")
        except ValueError as exc:
            self._fail_scene_image(scene, tracker, str(exc), advance)
            return
        refs = self._image_context_refs(scene)

        self._generate_scene_image(scene, model, adapter, tracker, extra_refs=refs,
                                   on_settled=advance)

    def _image_context_refs(self, scene: Scene) -> list:
        """Reference image paths for visual continuity: the pipeline's own
        user-uploaded "cast" (MoviePipeline.reference_images) FIRST, since
        that's the most authoritative reference for a character/style and
        (for providers that only accept a single reference image, e.g.
        MiniMax) the one that should win when refs get truncated - followed
        by the first EARLIER scene that has an image (an anchor, resisting
        gradual drift across a long chain of "feed the last output back
        in") plus the immediately preceding scene with an image (for local
        continuity), deduplicated when they're the same scene. Works
        whether an earlier scene's image came from generation or a user's
        draftboard override, since both just set scene.image.active the
        same way."""
        refs = [p for p in self.pipeline.reference_images if p]
        earlier = sorted((s for s in self.pipeline.scenes
                         if s.index < scene.index and s.image.active), key=lambda s: s.index)
        if not earlier:
            return refs
        picks = {earlier[0].id: earlier[0], earlier[-1].id: earlier[-1]}   # anchor + previous
        for s in sorted(picks.values(), key=lambda s: s.index):
            item = self.win.project.media.get(s.image.active.media_id)
            if item:
                refs.append(item.path)
        return refs

    def regenerate_scene_image(self, scene_id: str, prompt_override: str = "") -> None:
        """Single-scene regenerate, bypassing the batch/gate - used by the
        per-row Regenerate button, not the bulk action. Still passes the
        same earlier-scenes reference context as the batch chain, so a
        regenerated scene stays visually consistent with the rest of the
        movie too."""
        scene = self.pipeline.scene(scene_id)
        if not scene:
            return
        tracker = _BatchTracker(1, lambda: None)
        try:
            model, adapter = self._adapter_for(scene.image_model or self.pipeline.image_model,
                                               "image")
        except ValueError as exc:
            # Called straight from UI slots (scene row, timeline menu): report
            # on the scene row instead of raising where nothing can show it.
            self._fail_scene_image(scene, tracker, str(exc), None)
            return
        refs = self._image_context_refs(scene)
        self._generate_scene_image(scene, model, adapter, tracker, prompt_override, extra_refs=refs)

    def regenerate_scene_current_stage(self, scene_id: str) -> None:
        """Regenerates whichever stage this scene is CURRENTLY showing on
        the timeline - the finished video if one exists, else the image.
        The one action a user reaching for "fix this bad scene" wants,
        without needing to know which stage actually produced what they're
        looking at. Shared by the scene row's regenerate button and the
        timeline clip's right-click "Regenerate this scene" action."""
        scene = self.pipeline.scene(scene_id)
        if not scene:
            return
        if scene.video.active:
            self.regenerate_scene_video(scene_id)
        else:
            self.regenerate_scene_image(scene_id)

    def _generate_scene_image(self, scene: Scene, model, adapter, tracker: _BatchTracker,
                              prompt_override: str = "", extra_refs: Optional[list] = None,
                              on_settled: Optional[Callable] = None) -> None:
        base_prompt = prompt_override or scene.script or self.pipeline.brief
        prompt = _augment_prompt_for_model(base_prompt, model)
        params = {**model.default_params(), **scene.image_params}
        refs = list(extra_refs) if extra_refs else None

        def work(job):
            job.progress(-1, f"Scene {scene.index + 1}: image")
            return adapter.generate_image(model.id, prompt, params, refs)

        def done(result):
            self._finish_scene_image(scene, tracker, model, prompt, result or [], on_settled)

        def fail(msg):
            # A silent empty-result (no exception, "outs" just came back
            # empty) is handled in _finish_scene_image's else-branch, not
            # here - real moderation rejections from every adapter checked
            # actually raise, arriving here instead.
            if _is_moderation_failure(msg):
                self._retry_scene_image_after_moderation(scene, model, adapter, params, refs,
                                                          tracker, on_settled)
                return
            self._fail_scene_image(scene, tracker, msg, on_settled)

        self.win.jobs.submit(f"Movie scene {scene.index + 1}: image", work, kind="image",
                             on_done=done, on_fail=fail)

    def _finish_scene_image(self, scene: Scene, tracker: _BatchTracker, model, prompt: str,
                            outs: list, on_settled: Optional[Callable]) -> None:
        if outs:
            item = self.win.bin.add_generated(str(outs[0]), {
                "provider": model.provider, "model": model.id, "prompt": prompt, "mode": "image",
                "source": "pipeline", "pipeline_id": self.pipeline.id, "scene_id": scene.id})
            scene.image.push(StageAsset(media_id=item.id, prompt=prompt, provider=model.provider,
                                        model=model.id, source="generated", created=time.time()))
            scene.last_error = ""
            if "image" in scene.clip_ids and "video" not in scene.clip_ids:
                # A regenerate, not this scene's first-ever image - it's
                # already sitting on the timeline, so swap the stale one
                # for the fresh one at the same spot rather than leaving
                # the old image visible while the new one sits unused in
                # the bin. If the scene's video is already finalized,
                # leave the timeline alone - only scene.image.active (a
                # future video regenerate's input) changes.
                self._swap_scene_visual_clip(scene, item, "image", "update image")
        else:
            # The job itself didn't raise (so fail() never fires), but came
            # back with nothing to show for it - the shape a silent
            # moderation/content-policy rejection often takes. Surface it
            # the same as a hard failure rather than leaving the scene
            # looking merely "still pending".
            scene.last_error = "No image returned - possibly rejected by moderation or API constraints."
        self.sceneChanged.emit(scene.id)
        self.pipeline.save()
        tracker.one_done(bool(outs), "" if outs else "No image returned.")
        if on_settled:
            on_settled()

    def _fail_scene_image(self, scene: Scene, tracker: _BatchTracker, msg: str,
                          on_settled: Optional[Callable]) -> None:
        self.logMessage.emit(f"Scene {scene.index + 1} image failed: {msg}")
        scene.last_error = msg
        self.sceneChanged.emit(scene.id)
        self.pipeline.save()
        tracker.one_done(False, msg)
        if on_settled:
            on_settled()

    def _retry_scene_image_after_moderation(self, scene: Scene, model, adapter, params: dict,
                                            refs, tracker: _BatchTracker,
                                            on_settled: Optional[Callable]) -> None:
        """One bounded retry: ask the script model to rewrite the scene's
        prompt to dodge whatever tripped moderation, then re-attempt image
        generation ONCE more via fresh, non-retrying closures. The one-shot
        guarantee comes from retry_done/retry_fail below calling _finish_
        scene_image/_fail_scene_image directly - neither checks for
        moderation hints or ever re-enters this method - not from any
        tracked "already retried" state."""
        def on_rewritten(rewritten: str) -> None:
            retry_prompt = _augment_prompt_for_model(rewritten, model)

            def retry_work(job):
                job.progress(-1, f"Scene {scene.index + 1}: image (retry after moderation)")
                return adapter.generate_image(model.id, retry_prompt, params, refs)

            def retry_done(result):
                self._finish_scene_image(scene, tracker, model, retry_prompt, result or [], on_settled)

            def retry_fail(msg):
                self._fail_scene_image(
                    scene, tracker, f"Rejected again after an automatic prompt rewrite: {msg}",
                    on_settled)

            self.win.jobs.submit(f"Movie scene {scene.index + 1}: image (retry)", retry_work,
                                 kind="image", on_done=retry_done, on_fail=retry_fail)

        def on_rewrite_failed(reason: str) -> None:
            self._fail_scene_image(scene, tracker, f"Rejected by moderation, and {reason}.",
                                   on_settled)

        self._rewrite_prompt_for_moderation(scene, on_rewritten, on_rewrite_failed)

    def set_scene_image_override(self, scene_id: str, path: str) -> None:
        """Draftboard drop: register a user-supplied image as this scene's
        active image asset - same StageAsset shape a generated image would
        produce (source='user' instead of 'generated'), so run_image_batch's
        `s.image.active is None` target filter already skips it for free."""
        scene = self.pipeline.scene(scene_id)
        if not scene:
            return
        item = self.win.bin.add_generated(path, {
            "mode": "image", "source": "pipeline", "pipeline_id": self.pipeline.id,
            "scene_id": scene.id})
        scene.image.push(StageAsset(media_id=item.id, source="user", created=time.time()))
        if "image" in scene.clip_ids and "video" not in scene.clip_ids:
            self._swap_scene_visual_clip(scene, item, "image", "update image")
        self.sceneChanged.emit(scene.id)
        self.pipeline.save()
        self._maybe_insert_all_interim()

    def _images_batch_done(self, on_all_done: Optional[Callable]) -> None:
        self._images_done = True
        remaining = sum(1 for s in self.pipeline.scenes if s.image.active is None)
        if self.pipeline.status == "images_running":
            # Only claim the images stage is fully "ready" once every scene
            # actually has one - a limited/partial batch settling just
            # returns to "scenes_ready" (not busy, more images still queued
            # on the next Continue) rather than falsely reporting done.
            self._set_status("images_ready" if remaining == 0 else "scenes_ready")
        self.logMessage.emit("All scene images ready." if remaining == 0 else
                             f"{len(self.pipeline.scenes) - remaining} scene image(s) ready, "
                             f"{remaining} still to go.")
        self._maybe_insert_all_interim()
        if on_all_done:
            on_all_done()

    # --------------------------------------------------- stage 4: audio (ungated)
    def run_audio_batch(self, on_all_done: Optional[Callable] = None) -> None:
        # Voice/TTS is optional - a pipeline built without one (silent movie,
        # or narration added manually later) has audio_model == "", which
        # registry.by_key("") can't resolve - skip the stage entirely rather
        # than let _adapter_for() raise.
        if not self.pipeline.audio_model:
            self._audio_done = True
            self._maybe_insert_all_interim()
            if on_all_done:
                on_all_done()
            return
        model, adapter = self._adapter_for(self.pipeline.audio_model)
        targets = [s for s in self.pipeline.scenes if s.narration.strip() and s.audio.active is None]
        if not targets:
            self._audio_done = True
            self._maybe_insert_all_interim()
            if on_all_done:
                on_all_done()
            return
        tracker = _BatchTracker(len(targets), lambda: self._audio_batch_done(on_all_done))
        for scene in targets:
            self._generate_scene_audio(scene, model, adapter, tracker)

    def _generate_scene_audio(self, scene: Scene, model, adapter, tracker: _BatchTracker) -> None:
        text = scene.narration

        def work(job):
            job.progress(-1, f"Scene {scene.index + 1}: audio")
            params = model.default_params()
            # Every tts() adapter resolves voice from this positional arg,
            # not from params - hardcoding "" here silently ignored
            # whatever voice was actually configured for the model (Model
            # Manager default or per-model override) and fell back to each
            # provider's own hardcoded default (Kore/alloy/Wise_Woman/...)
            # for every single scene, matching generate_panel.py's already-
            # correct pattern instead.
            voice = str(params.get("voice", ""))
            return adapter.tts(model.id, text, voice, params)

        def done(result):
            item = self.win.bin.add_generated(str(result), {
                "provider": model.provider, "model": model.id, "prompt": text, "mode": "tts",
                "source": "pipeline", "pipeline_id": self.pipeline.id, "scene_id": scene.id})
            scene.audio.push(StageAsset(media_id=item.id, prompt=text, provider=model.provider,
                                        model=model.id, source="generated", created=time.time()))
            scene.last_error = ""
            self.sceneChanged.emit(scene.id)
            self.pipeline.save()
            if self.pipeline.auto_captions:
                self._chain_caption_transcription(scene, item, tracker)
            else:
                tracker.one_done(True)

        def fail(msg):
            self.logMessage.emit(f"Scene {scene.index + 1} audio failed: {msg}")
            scene.last_error = msg
            self.sceneChanged.emit(scene.id)
            self.pipeline.save()
            tracker.one_done(False, msg)

        self.win.jobs.submit(f"Movie scene {scene.index + 1}: audio", work, kind="tts",
                             on_done=done, on_fail=fail)

    def _chain_caption_transcription(self, scene: Scene, audio_item, tracker: _BatchTracker) -> None:
        """Mirrors _chain_lipsync's own 'stage N's on_done submits stage
        N+1' pattern: called from _generate_scene_audio's done() once the
        audio itself is saved, instead of finishing the audio stage
        immediately - only reachable when MoviePipeline.auto_captions is
        on. Model resolution mirrors main_window.py's own
        _generate_captions() exactly (capability-flag lookup, prefer a
        configured key) rather than hardcoding a provider - real
        transcribe_segments support exists only for openai::whisper-1 as
        of this writing, but nothing here assumes that won't change. Fails
        soft - a missing/failed transcript must not fail the audio stage
        itself, exactly like a failed lip-sync pass still keeps the plain
        video rather than losing the scene."""
        models = self.win.registry.models_with("transcribe_segments")
        model = next((m for m in models
                     if self.win.settings.has_key(m.provider,
                                                  (self.win.registry.provider(m.provider) or
                                                   type("s", (), {"key_env": ""})).key_env)),
                    models[0] if models else None)
        if model is None:
            tracker.one_done(True)
            return
        adapter = self.win.get_adapter(model.provider)

        def work(job):
            job.progress(-1, f"Scene {scene.index + 1}: transcribing for captions")
            return adapter.transcribe_segments(model.id, audio_item.path)

        def done(segments):
            scene.caption_segments = list(segments or [])
            self.pipeline.save()
            self.sceneChanged.emit(scene.id)
            tracker.one_done(True)

        def fail(msg):
            self.logMessage.emit(
                f"Scene {scene.index + 1}: caption transcription failed: {msg} (keeping the "
                "audio - captions/lyric guidance just won't be available for this scene).")
            tracker.one_done(True)

        self.win.jobs.submit(f"Movie scene {scene.index + 1}: captions", work,
                             on_done=done, on_fail=fail)

    def _audio_batch_done(self, on_all_done: Optional[Callable]) -> None:
        self._audio_done = True
        self.logMessage.emit("All scene audio ready.")
        self._maybe_insert_all_interim()
        if on_all_done:
            on_all_done()

    # ---------------------------------------------------- interim timeline insert
    def _maybe_insert_all_interim(self) -> None:
        """Waits for BOTH the image and audio batches to finish (whichever
        finishes second triggers this) rather than inserting per-scene as
        each stage completes out of order - jobs finish in whatever order
        the providers respond, but scenes need sequential placement, so
        waiting for both batches means every scene's real audio duration is
        known before any clip position is computed."""
        if not (self._images_done and self._audio_done):
            return
        self._ensure_tracks()
        cursor = 0.0
        self.win.undo_stack.beginMacro(f"Movie “{self.pipeline.name}”: lay out scenes")
        for scene in sorted(self.pipeline.scenes, key=lambda s: s.index):
            img = scene.image.active
            aud = scene.audio.active
            img_item = self.win.project.media.get(img.media_id) if img else None
            aud_item = self.win.project.media.get(aud.media_id) if aud else None
            duration = None
            if aud_item:
                duration = media_utils.resolved_duration(aud_item.path, aud_item.duration)
                if duration is not None:
                    aud_item.duration = duration   # self-heals the MediaItem too, not just this clip
            if duration is None:
                duration = 3.0
            if img_item and "image" not in scene.clip_ids and "video" not in scene.clip_ids:
                clip = self.win.timeline.add_media_at_playhead(
                    img_item.id, self.pipeline.video_track_id, cursor, duration,
                    label=f"Scene {scene.index + 1}")
                if clip:
                    scene.clip_ids["image"] = clip.id
            if aud_item and "audio" not in scene.clip_ids:
                clip = self.win.timeline.add_media_at_playhead(
                    aud_item.id, self.pipeline.audio_track_id, cursor, duration,
                    label=f"Scene {scene.index + 1} (audio)")
                if clip:
                    scene.clip_ids["audio"] = clip.id
            cursor += duration
        self.win.undo_stack.endMacro()
        self.pipeline.save()
        self.logMessage.emit("Scenes laid out on the timeline.")

    # ---------------------------------------------- stage 6: video + lip-sync (gate 2)
    def run_video_batch(self, on_all_done: Optional[Callable] = None,
                        limit: Optional[int] = None, concurrency: Optional[int] = None) -> None:
        """See run_image_batch's docstring - same limit/continue semantics,
        applied to the video (+ optional lip-sync) stage. `concurrency`
        (default: the pipeline's own MoviePipeline.video_concurrency, itself
        defaulting to 1 for exact-original-behavior on old saved pipelines)
        caps how many scenes' video generation run_video_chain keeps in
        flight at once via a sliding window. The image stage has no
        equivalent knob and never will - it stays unconditionally one-at-a-
        time because each scene's image passes EARLIER scenes' images as
        visual-continuity reference context (_image_context_refs), a real
        ordering dependency video generation doesn't have
        (generate_video() takes no reference-images list)."""
        targets = sorted((s for s in self.pipeline.scenes if s.video.active is None),
                         key=lambda s: s.index)
        if limit is not None:
            targets = targets[:limit]
        if not targets:
            if on_all_done:
                on_all_done()
            return
        self._set_status("video_running")
        tracker = _BatchTracker(len(targets), lambda: self._video_batch_done(on_all_done))
        n = concurrency if concurrency is not None else max(1, self.pipeline.video_concurrency)
        self._run_video_chain(targets, tracker, n)

    def _run_video_chain(self, remaining: list, tracker: _BatchTracker, concurrency: int = 1) -> None:
        """Resolves each scene's video plan/adapter (a bad per-scene model
        override must not silently strand that scene's tracker slot) and
        hands the rest off to _dispatch_window, the actual sliding-window
        logic - kept as a free function with no self.win/jobs dependency so
        it's directly unit-testable the same way _BatchTracker/
        resolve_video_plan already are in this module, without any Qt/
        MainWindow/job-queue scaffolding."""
        def start_one(scene: Scene, on_settled: Callable[[], None]) -> None:
            try:
                plan = resolve_video_plan(self.win.registry,
                                          scene.video_model or self.pipeline.video_model,
                                          self.pipeline.lipsync_model)
                video_adapter = self.win.get_adapter(plan.video_model.provider)
            except Exception as exc:  # noqa: BLE001 - see docstring above
                self._fail_scene_video(scene, tracker, str(exc), on_settled)
                return
            self._generate_scene_video(scene, plan, video_adapter, tracker, on_settled=on_settled)

        _dispatch_window(list(remaining), concurrency, start_one)

    def regenerate_scene_video(self, scene_id: str) -> None:
        """Single-scene video regenerate, bypassing the batch/gate - mirrors
        regenerate_scene_image. Reuses _generate_scene_video verbatim, so a
        regenerate goes through the exact same optional lip-sync chain and
        timeline swap (_swap_scene_visual_clip, via _swap_interim_for_final)
        as a batch-run scene - whether this scene's current timeline clip is
        still an interim image or an earlier finished video, either way it
        gets replaced in place at the same position."""
        scene = self.pipeline.scene(scene_id)
        if not scene:
            return
        tracker = _BatchTracker(1, lambda: None)
        try:
            plan = resolve_video_plan(self.win.registry,
                                      scene.video_model or self.pipeline.video_model,
                                      self.pipeline.lipsync_model)
            video_adapter = self.win.get_adapter(plan.video_model.provider)
        except Exception as exc:  # noqa: BLE001 - same reasoning as _run_video_chain
            self._fail_scene_video(scene, tracker, str(exc), None)
            return
        self._generate_scene_video(scene, plan, video_adapter, tracker)

    def _generate_scene_video(self, scene: Scene, plan: VideoPlan, video_adapter,
                              tracker: _BatchTracker, on_settled: Optional[Callable] = None) -> None:
        video_model = plan.video_model
        img = scene.image.active
        img_item = self.win.project.media.get(img.media_id) if img else None
        aud = scene.audio.active
        aud_item = self.win.project.media.get(aud.media_id) if aud else None
        prompt = _append_lyric_guidance(scene.script or self.pipeline.brief, scene)
        # Only hand the driving audio to the video call itself when the video
        # model natively hard-syncs to it (resolve_video_plan's native_audio
        # branch) AND this scene actually wants lip-sync - otherwise a silent
        # or lip-sync-declined scene shouldn't have sync forced on it.
        native_audio_path = (aud_item.path if plan.native_audio and scene.use_lipsync
                             and aud_item else None)
        params = {**video_model.default_params(), **scene.video_params}

        def work(job):
            job.progress(-1, f"Scene {scene.index + 1}: video")
            kwargs = {"image": img_item.path if img_item else None,
                     "progress": job.progress, "should_cancel": lambda: job.cancelled}
            if native_audio_path:
                # Most provider adapters don't accept audio= at all yet (only
                # the base class declares it) - only include the kwarg when
                # there's a real native-sync model to receive it, so every
                # other adapter's generate_video() keeps its current signature
                # and isn't handed an argument it would reject with a
                # TypeError.
                kwargs["audio"] = native_audio_path
            return video_adapter.generate_video(video_model.id, prompt, params, **kwargs)

        def done(video_path):
            self._finish_scene_video(scene, plan, tracker, prompt, video_path, on_settled)

        def fail(msg):
            if _is_moderation_failure(msg):
                self._retry_scene_video_after_moderation(scene, plan, video_adapter, img_item,
                                                          native_audio_path, params, tracker,
                                                          on_settled)
                return
            self._fail_scene_video(scene, tracker, msg, on_settled)

        self.win.jobs.submit(f"Movie scene {scene.index + 1}: video", work, kind="video",
                             on_done=done, on_fail=fail)

    def _finish_scene_video(self, scene: Scene, plan: VideoPlan, tracker: _BatchTracker,
                            prompt: str, video_path, on_settled: Optional[Callable]) -> None:
        video_model = plan.video_model
        meta = {"provider": video_model.provider, "model": video_model.id, "prompt": prompt,
               "mode": "video", "source": "pipeline", "pipeline_id": self.pipeline.id,
               "scene_id": scene.id}
        if self.pipeline.burn_in_captions and scene.caption_segments:
            meta["caption_segments"] = _segments_to_dicts(scene.caption_segments)
        item = self.win.bin.add_generated(str(video_path), meta)
        scene.video.push(StageAsset(media_id=item.id, prompt=prompt, provider=video_model.provider,
                                    model=video_model.id, source="generated", created=time.time()))
        scene.last_error = ""
        if plan.lipsync_model and scene.use_lipsync:
            self._chain_lipsync(scene, item, plan.lipsync_model, tracker, on_settled=on_settled)
        else:
            self._swap_interim_for_final(scene, item)
            self.sceneChanged.emit(scene.id)
            tracker.one_done(True)
            if on_settled:
                on_settled()

    def _fail_scene_video(self, scene: Scene, tracker: _BatchTracker, msg: str,
                          on_settled: Optional[Callable]) -> None:
        self.logMessage.emit(f"Scene {scene.index + 1} video failed: {msg}")
        scene.last_error = msg
        self.pipeline.save()
        self.sceneChanged.emit(scene.id)
        tracker.one_done(False, msg)
        if on_settled:
            on_settled()

    def _retry_scene_video_after_moderation(self, scene: Scene, plan: VideoPlan, video_adapter,
                                            img_item, native_audio_path, params: dict,
                                            tracker: _BatchTracker,
                                            on_settled: Optional[Callable]) -> None:
        """Video's version of _retry_scene_image_after_moderation - same
        one-shot rewrite-and-retry shape via the shared _rewrite_prompt_
        for_moderation helper, no copyright-suffix step since strict_ip_
        policy is scoped to image models only."""
        video_model = plan.video_model

        def on_rewritten(rewritten: str) -> None:
            # Matches _retry_scene_image_after_moderation's own precedent:
            # the STORED prompt is the fully-augmented one actually sent to
            # the model, not the pre-augmentation text.
            retry_prompt = _append_lyric_guidance(rewritten, scene)

            def retry_work(job):
                job.progress(-1, f"Scene {scene.index + 1}: video (retry after moderation)")
                kwargs = {"image": img_item.path if img_item else None,
                         "progress": job.progress, "should_cancel": lambda: job.cancelled}
                if native_audio_path:
                    kwargs["audio"] = native_audio_path
                return video_adapter.generate_video(video_model.id, retry_prompt, params, **kwargs)

            def retry_done(video_path):
                self._finish_scene_video(scene, plan, tracker, retry_prompt, video_path, on_settled)

            def retry_fail(msg):
                self._fail_scene_video(
                    scene, tracker, f"Rejected again after an automatic prompt rewrite: {msg}",
                    on_settled)

            self.win.jobs.submit(f"Movie scene {scene.index + 1}: video (retry)", retry_work,
                                 kind="video", on_done=retry_done, on_fail=retry_fail)

        def on_rewrite_failed(reason: str) -> None:
            self._fail_scene_video(scene, tracker, f"Rejected by moderation, and {reason}.",
                                   on_settled)

        self._rewrite_prompt_for_moderation(scene, on_rewritten, on_rewrite_failed)

    def _rewrite_prompt_for_moderation(self, scene: Scene, on_done: Callable[[str], None],
                                       on_fail: Callable[[str], None]) -> None:
        """Shared by the image/video moderation-retry paths: asks the
        pipeline's own script model to rewrite the scene's prompt to avoid
        commonly-moderated content, persists the rewrite to scene.script
        (so the user sees what changed and future regenerates start from
        it), then hands the rewritten text to on_done. on_fail covers both
        "no script model configured" and the rewrite call itself failing -
        either way the caller falls back to normal failure handling, never
        a second retry."""
        rewrite_model = self.win.registry.by_key(self.pipeline.script_model)
        if not rewrite_model:
            on_fail("no script model is available to rewrite the prompt")
            return
        rewrite_adapter = self.win.get_adapter(rewrite_model.provider)
        original_prompt = scene.script or self.pipeline.brief

        def work(job):
            job.progress(-1, f"Scene {scene.index + 1}: rewriting prompt after moderation rejection")
            return rewrite_adapter.chat(rewrite_model.id, [ChatMessage("user", original_prompt)],
                                        system=_MODERATION_REWRITE_SYS_PROMPT, temperature=0.5)

        def done(result):
            rewritten = str(result).strip()
            if not rewritten:
                on_fail("the automatic rewrite came back empty")
                return
            scene.script = rewritten
            self.pipeline.save()
            on_done(rewritten)

        def fail(msg):
            on_fail(f"the automatic rewrite failed: {msg}")

        self.win.jobs.submit(f"Movie scene {scene.index + 1}: rewriting prompt", work,
                             kind="chat", on_done=done, on_fail=fail)

    def _chain_lipsync(self, scene: Scene, video_item, lipsync_model, tracker: _BatchTracker,
                       on_settled: Optional[Callable] = None) -> None:
        """The concrete first-of-its-kind 'stage N's on_done submits stage
        N+1' chain: the video job's on_done, above, calls this, which
        submits a SECOND job rather than finishing the scene immediately."""
        # scene.video.push() in _finish_scene_video just ran, so .current
        # points at the video entry this lip-sync pass is chaining from -
        # capture it now (not inside done() below) in case anything else
        # changes scene.video.current before this async job settles.
        video_index = scene.video.current
        lipsync_adapter = self.win.get_adapter(lipsync_model.provider)
        aud = scene.audio.active
        aud_item = self.win.project.media.get(aud.media_id) if aud else None
        if not aud_item:
            self.logMessage.emit(f"Scene {scene.index + 1}: no audio to lip-sync to - keeping plain video.")
            self._swap_interim_for_final(scene, video_item)
            self.sceneChanged.emit(scene.id)
            tracker.one_done(True)
            if on_settled:
                on_settled()
            return
        params = dict(lipsync_model.default_params())
        params["video_url"] = http.data_uri(video_item.path)
        params["audio_url"] = http.data_uri(aud_item.path)

        def work(job):
            job.progress(-1, f"Scene {scene.index + 1}: lip-sync")
            return lipsync_adapter.generate_video(lipsync_model.id, "", params)

        def done(synced_path):
            item = self.win.bin.add_generated(str(synced_path), {
                "provider": lipsync_model.provider, "model": lipsync_model.id, "mode": "lip_sync",
                "source": "pipeline", "pipeline_id": self.pipeline.id, "scene_id": scene.id})
            scene.lipsync.push(StageAsset(media_id=item.id, provider=lipsync_model.provider,
                                          model=lipsync_model.id, source="generated", created=time.time(),
                                          video_index=video_index))
            self._swap_interim_for_final(scene, item)
            self.sceneChanged.emit(scene.id)
            tracker.one_done(True)
            if on_settled:
                on_settled()

        def fail(msg):
            # A failed lip-sync pass still leaves a perfectly good plain
            # video - fall back to it rather than losing the scene entirely.
            self.logMessage.emit(f"Scene {scene.index + 1} lip-sync failed: {msg} (keeping plain video)")
            self._swap_interim_for_final(scene, video_item)
            self.sceneChanged.emit(scene.id)
            tracker.one_done(True)
            if on_settled:
                on_settled()

        self.win.jobs.submit(f"Movie scene {scene.index + 1}: lip-sync", work, kind="lip_sync",
                             on_done=done, on_fail=fail)

    def _swap_scene_visual_clip(self, scene: Scene, item, clip_key: str, macro_label: str) -> None:
        """Replaces whatever currently occupies this scene's video-track
        slot (an interim image OR a previously-finalized video) with `item`,
        at the same start/track/duration, atomically (one undo step).
        clip_key is which scene.clip_ids entry the NEW clip is recorded
        under ('image' or 'video') - the old entry is always cleared first
        so a scene never simultaneously claims both an image and a video
        slot on the timeline."""
        old_clip_id = scene.clip_ids.get("video") or scene.clip_ids.get("image")
        old_clip = self.win.project.clips.get(old_clip_id) if old_clip_id else None
        old_audio_clip_id = scene.clip_ids.get("video_audio")
        self.win.undo_stack.beginMacro(f"Movie scene {scene.index + 1}: {macro_label}")
        if old_clip:
            start, track_id, duration = old_clip.start, old_clip.track_id, old_clip.duration
            self.win.timeline.delete_clip(old_clip.id)
        else:
            start, track_id, duration = self._scene_fallback_start(scene), self.pipeline.video_track_id, 3.0
        if old_audio_clip_id:
            # add_media_at_playhead auto-splits a video's embedded audio
            # onto a companion clip (project.split_video_audio) whenever
            # the video item has_audio - delete_clip(old_clip.id) above
            # knows nothing about that companion, so without this, every
            # swap of a scene whose video carries embedded audio (take-
            # switching makes this routine, not rare) leaks one orphaned
            # audio clip.
            self.win.timeline.delete_clip(old_audio_clip_id)
        # A finished video's own real (already-probed) length is the actual
        # authoritative answer to "how long is this scene" once one exists -
        # the duration inherited above is just the interim image+audio
        # placeholder's length (driven by narration audio). Without this, a
        # scene's requested video_params["duration"] had no visible effect:
        # the AI could honor a 10s request and the timeline clip would still
        # only ever be however long the placeholder happened to be.
        if clip_key == "video" and item.duration and item.duration > 0:
            duration = item.duration
        new_clip = self.win.timeline.add_media_at_playhead(
            item.id, track_id, start, duration, label=f"Scene {scene.index + 1}")
        self.win.undo_stack.endMacro()
        if new_clip:
            scene.clip_ids.pop("image", None)
            scene.clip_ids.pop("video", None)
            scene.clip_ids.pop("video_audio", None)
            scene.clip_ids[clip_key] = new_clip.id
            companion = next(
                (c for c in self.win.project.clips.values()
                 if c.id != new_clip.id and c.start == new_clip.start
                 and getattr(self.win.project.media.get(c.media_id), "meta", {})
                     .get("video_media_id") == item.id),
                None)
            if companion:
                scene.clip_ids["video_audio"] = companion.id
        self.pipeline.save()

    def set_active_take(self, scene_id: str, stage: str, index: int) -> None:
        """Moves a scene's image/video SceneHistory.current pointer to an
        older (or newer) take without regenerating anything - the "pick
        your favorite" half of history tracking (SceneHistory already
        retains every take via .push(); only picking an older one back up
        was missing). Scoped to image and video - the two stages that
        matter for visual "keep hits, reroll misses" browsing - audio/
        lipsync share the identical SceneHistory shape and could get the
        same treatment later without any new plumbing."""
        if stage not in ("image", "video"):
            raise ValueError(f"set_active_take only supports 'image'/'video', got {stage!r}")
        scene = self.pipeline.scene(scene_id)
        if not scene:
            return
        history: SceneHistory = getattr(scene, stage)
        if not (0 <= index < len(history.entries)):
            return
        history.current = index
        asset = history.active
        if stage == "image":
            # Mirrors _finish_scene_image's own rule exactly: once a scene
            # has a finished video, the timeline is showing that video, not
            # this scene's image slot at all - switching older image takes
            # must only touch the timeline while the image is STILL what's
            # showing, or clicking a thumbnail on a "done" scene would
            # delete its finished video and regress the timeline to a
            # static image.
            if "image" in scene.clip_ids and "video" not in scene.clip_ids:
                item = self.win.project.media.get(asset.media_id) if asset else None
                if item:
                    self._swap_scene_visual_clip(scene, item, "image", "switch image take")
        else:
            # Video-stage switching needs no such guard - once a video
            # exists it's always what's showing, so switching it is always
            # safe. But the plain video and any lip-synced take chained
            # from it are two independent histories - if this video index
            # has a linked lipsync entry, THAT media is what's actually
            # meant to be showing, not the plain pre-lip-sync video.
            media_id = asset.media_id if asset else None
            lip = next((e for e in scene.lipsync.entries if e.video_index == index), None)
            if lip:
                media_id = lip.media_id
            item = self.win.project.media.get(media_id) if media_id else None
            if item:
                self._swap_scene_visual_clip(scene, item, "video", "switch video take")
        self.sceneChanged.emit(scene.id)
        self.pipeline.save()

    def _swap_interim_for_final(self, scene: Scene, video_item) -> None:
        """Replaces the scene's interim image (or an earlier video, on a
        regenerate) with the finished video clip - see
        _swap_scene_visual_clip."""
        self._swap_scene_visual_clip(scene, video_item, "video", "finalize video")

    def _scene_fallback_start(self, scene: Scene) -> float:
        aud_item = (self.win.project.media.get(scene.audio.active.media_id)
                   if scene.audio.active else None)
        total = 0.0
        for s in sorted(self.pipeline.scenes, key=lambda x: x.index):
            if s.index >= scene.index:
                break
            a = self.win.project.media.get(s.audio.active.media_id) if s.audio.active else None
            a_duration = None
            if a:
                a_duration = media_utils.resolved_duration(a.path, a.duration)
                if a_duration is not None:
                    a.duration = a_duration
            total += a_duration if a_duration is not None else 3.0
        return total

    def _video_batch_done(self, on_all_done: Optional[Callable]) -> None:
        remaining = sum(1 for s in self.pipeline.scenes if s.video.active is None)
        if remaining == 0:
            self._set_status("done")
            self.logMessage.emit("Movie complete.")
        else:
            self._set_status("images_ready")   # not busy; video stage still has scenes left
            self.logMessage.emit(f"{len(self.pipeline.scenes) - remaining} scene video(s) ready, "
                                 f"{remaining} still to go.")
        if on_all_done:
            on_all_done()


def _extract_json_array(text: str) -> Optional[list]:
    """Real chat models routinely ignore "output ONLY JSON" and wrap the
    array in commentary ("Sure! Here's the breakdown:\n\n```json\n[...]\n```
    \nLet me know if..."), even at low temperature - requiring the entire
    trimmed response to be exactly clean JSON (the old behavior) made that
    the single most common cause of scenes never populating. Tries
    increasingly permissive strategies rather than giving up after the
    first one fails."""
    import json
    import re

    text = text.strip()
    try:
        val = json.loads(text)
        if isinstance(val, list):
            return val
    except json.JSONDecodeError:
        pass
    fence = re.search(r"```(?:json)?\s*(\[[\s\S]*?\])\s*```", text)
    if fence:
        try:
            val = json.loads(fence.group(1))
            if isinstance(val, list):
                return val
        except json.JSONDecodeError:
            pass
    # Bare array with no fence, possibly with prose before/after - scan every
    # '[' as a candidate start and track bracket depth to find its true
    # matching ']' (not just the first/last bracket in the text, which would
    # break if the model's commentary itself contains a stray bracket).
    for start in (m.start() for m in re.finditer(r"\[", text)):
        depth = 0
        for end in range(start, len(text)):
            if text[end] == "[":
                depth += 1
            elif text[end] == "]":
                depth -= 1
                if depth == 0:
                    try:
                        val = json.loads(text[start:end + 1])
                    except json.JSONDecodeError:
                        break
                    if isinstance(val, list):
                        return val
                    break
    return None


def _parse_breakdown(text: str) -> list[Scene]:
    raw = _extract_json_array(text)
    if raw is None:
        return []
    scenes = []
    for i, item in enumerate(raw):
        s = new_scene(i)
        if isinstance(item, dict):
            s.script = str(item.get("script", "")).strip()
            s.narration = str(item.get("narration", "")).strip()
        else:
            s.script = str(item).strip()
        scenes.append(s)
    return scenes


def _seed_scene_durations(scenes: list, seconds: float, video_model) -> None:
    """Mutates each scene's video_params["duration"] in place from the
    pipeline's chosen default scene length (MoviePipeline.
    default_scene_duration), clamped to whatever the video model itself
    actually supports - an int/float range, or the closest value of a
    fixed choice list - so a pipeline-wide default never silently asks
    for a duration the model would reject. No-op when seconds<=0 (no
    default set, every video model already has its own bare registry
    default) or the model has no duration param at all."""
    if seconds <= 0 or video_model is None:
        return
    spec = next((p for p in video_model.params if p.get("name") == "duration"), None)
    if not spec:
        return
    if spec.get("type") == "choice":
        try:
            ranked = sorted((abs(float(c) - seconds), c) for c in (spec.get("choices") or []))
        except (TypeError, ValueError):
            return
        if not ranked:
            return
        value = ranked[0][1]
    else:
        value = seconds
        if spec.get("min") is not None:
            value = max(float(spec["min"]), value)
        if spec.get("max") is not None:
            value = min(float(spec["max"]), value)
        if spec.get("type") == "int":
            value = int(round(value))
    for scene in scenes:
        scene.video_params["duration"] = value
