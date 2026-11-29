# PrismCut Studio 1.10.0 — provider update

Research and vendor-documentation review: November 23, 2026. This release also
ships the October 22 catalog work (Meta Muse and 36 other entries — see
[model-update-20261022.md](model-update-20261022.md)), which had been committed
as 1.9.0 but never published.

**Read this first:** every new adapter below was written from the vendor's own
documentation and is covered by mocked-HTTP tests. **None has been run against a
live account** — no keys were used and nothing was spent. Each new provider is
marked "Experimental — not live-tested" in the API Keys dialog. The section
[What could not be verified](#what-could-not-be-verified) lists the specific
details that remain assumptions.

## Models removed (shut down by their providers)

| Model | Shut down | Source |
|---|---|---|
| OpenAI `sora-2`, `sora-2-pro` (and the Videos API) | 2026-09-24, no replacement | [OpenAI deprecations](https://developers.openai.com/api/docs/deprecations) |
| Google `veo-3.1-generate-preview`, `veo-3.1-fast-generate-preview`, `veo-3.1-lite-generate-preview` | 2026-10-22; replaced by `gemini-omni-1.2-flash` | [Gemini API deprecations](https://aistudio.google.com/docs/deprecations) |
| OpenAI `gpt-image-1` | 2026-10-23 | the sunset already recorded in `pricing.json` |

They were still in the catalog, and the model picker defaults to the first model
with a configured key — so a Google-only user was handed a dead Veo model. A saved
movie that still names a removed model now stops with a plain message **before**
anything is spent (previously Fire generated the paid images first and failed
afterwards), and per-scene Regenerate reports on the scene instead of failing
silently. `replicate::google/veo-3` is a different host and is unchanged.

## Added

On keys you may already have:

| Provider | Added | Notes |
|---|---|---|
| Google | Gemini Omni 1.2 Flash (video, text- and image-to-video); Lyria 3.5 and Lyria 3 Clip (music) | Google's Interactions API. Omni renders in one long request. Lyria takes lyrics inside the prompt. |
| Stability | Stable Audio 3, Stable Audio 2.5 (music and sound effects) | Instrumental only — no lyric or vocal control is documented. 3 is asynchronous. |
| ElevenLabs | Scribe v3, Scribe v2 (transcription with word timestamps) | Words are grouped into caption segments by PrismCut. |

New providers (each needs its own key):

| Provider | Added | Env var |
|---|---|---|
| Runway | Seedance 2.5 (video) | `RUNWAYML_API_SECRET` |
| Vidu | Q3 Pro, Q3 Turbo, Q3 Pro Fast (video) | `VIDU_API_KEY` |
| Luma Agents API | Ray 3.2 (video) | `LUMA_AGENTS_API_KEY` |
| OpenRouter | Veo 3.1, Seedance 2.0, Wan 3.0, Hailuo 3 (video only) | `OPENROUTER_API_KEY` |
| Cartesia | Sonic 3.6, Sonic 3.5 (text-to-speech) | `CARTESIA_API_KEY` |
| Deepgram | Aura-2 voices (text-to-speech); Nova-3 (transcription) | `DEEPGRAM_API_KEY` |
| AssemblyAI | STT 3.7, Universal-2 (transcription) | `ASSEMBLYAI_API_KEY` |
| Inworld | TTS-2, TTS-2 Flash (text-to-speech) | `INWORLD_API_KEY` |

Captions no longer require OpenAI: Whisper, Scribe, Deepgram and AssemblyAI can
all feed them, and the pipeline uses whichever you have a key for.

Prices are shown only where the vendor states one in US dollars: Gemini Omni
(about $0.07/s at 720p), Runway ($0.30/s at 720p) and Stable Audio ($0.08 per
generation). Vidu, Luma and Cartesia bill credits, and OpenRouter prices per
model and per job, so those show no estimate rather than an invented one.

## Other fixes in this release

- **Network failures** surface as a clear error naming only the host (never the
  URL, which can carry a key in its query string), and waiting on a paid job
  rides out up to three consecutive dropped connections or 429/5xx responses
  instead of abandoning a job that is already running. Only polls are retried —
  never the paid submit.
- **Audio Lab**: the voice list, Lyrics box and Duration range now follow the
  selected *model* (before, only the kind). Switching from Gemini to another TTS
  provider no longer sends "Kore" as a voice id; models with no lyrics input
  disable the Lyrics box instead of silently dropping what you typed.
- Vendor error messages keep their detail (a nested `detail.message`, or an
  `issues` list saying which field was wrong).
- An audio file saved from raw bytes gets its real extension, and a JSON or HTML
  error body is never saved as audio.

## What could not be verified

These are the specific assumptions behind the "not live-tested" label.

- **Runway** — the create response is read for `id` only; the ratio-per-resolution
  tier mapping is inferred from the short side (the 24 `ratio` values themselves
  are quoted from the reference). Other Runway models can be added but their
  parameters were not read.
- **Vidu** — the `VIDU_API_KEY` variable name is assumed. No dollar price.
- **Luma** — where to create an Agents API key was not on the pages read; only the
  `queued`, `completed` and `failed` states are documented (anything else is
  treated as still running). A 10 s request with a start image is shortened to
  5 s because Luma rejects that combination.
- **OpenRouter** — the docs' own slugs disagree (`bytedance-seed/seedance-2` vs
  `bytedance/seedance-2.0`); a wrong one gets the live model list in its error.
  Whether a start image sent as a **data URI** is accepted is not documented (only
  https URLs are shown).
- **Gemini Omni / Lyria** — the response nesting is described only by example
  (the adapter searches for the audio/video block rather than assuming a path),
  and the `Api-Revision` header appears on the Lyria page but not the Omni page.
- **Cartesia** — the two suggested voices are not confirmed available on every plan.
- **Inworld** — "Ashley" and "Dennis" are the docs' example voices.
- **ElevenLabs Scribe** — `scribe_v3` comes from the models overview; the
  convert page's examples use `scribe_v2`. No transcription price was read.
- **Deepgram, AssemblyAI** — no prices were read.

## Not added

| Provider | Why |
|---|---|
| PixVerse | Its documentation pages render but expose no parameter schemas (model ids, durations, qualities), so an adapter would be guesswork. |
| Mureka | Its documentation is client-rendered and could not be read. |
| Hume | One source reports its text-to-speech API ended on 2026-11-13. |
| Udio | No public API. |
| Kling (direct) | Already available through fal.ai (Kling 3.0). |
| Luma Dream Machine API (ray-2) | Luma's own pages point to the Agents API; the old one only accepted image URLs. |
| Deepgram Flux TTS | Served on `/v2/speak`; its REST shape was not read. |

## Primary sources

- Runway: [API reference](https://docs.dev.runwayml.com/api.md), [models and pricing](https://docs.dev.runwayml.com/guides/pricing)
- Vidu: [Q3 text-to-video](https://platform.vidu.com/docs/api-reference/video-models/vidu-q3/text-to-video), [image-to-video](https://platform.vidu.com/docs/api-reference/video-models/vidu-q3/image-to-video), [pricing](https://platform.vidu.com/docs/overview/pricing)
- Luma: [generation guide](https://docs.agents.lumalabs.ai/guides/videos/generation/), [pricing](https://docs.agents.lumalabs.ai/guides/pricing/)
- OpenRouter: [video generation guide](https://openrouter.ai/docs/guides/overview/multimodal/video-generation), [API reference](https://openrouter.ai/docs/api/api-reference/videos)
- Google: [Gemini Omni](https://aistudio.google.com/docs/omni), [music generation](https://aistudio.google.com/docs/music-generation), [pricing](https://aistudio.google.com/docs/pricing)
- Stability: [Stable Audio API](https://docs.stability.ai/api-reference/stable-audio/text-to-audio), [pricing](https://docs.stability.ai/pricing.md)
- ElevenLabs: [speech-to-text](https://elevenlabs.io/docs/api-reference/speech-to-text/convert)
- Cartesia: [TTS bytes](https://docs.cartesia.ai/api-reference/tts/bytes)
- Deepgram: [speak](https://developers.deepgram.com/reference/text-to-speech/speak-request), [listen](https://developers.deepgram.com/reference/speech-to-text/listen-pre-recorded)
- AssemblyAI: [transcribe an audio file](https://www.assemblyai.com/docs/pre-recorded-audio/getting-started/transcribe-an-audio-file)
- Inworld: [synthesize speech](https://docs.inworld.ai/api-reference/ttsAPI/texttospeech/synthesize-speech)

The machine-readable audit with a source per added id is
[model-update-20261123.json](model-update-20261123.json); the catalog is built by
`scripts/update_model_catalog_20261123.py`, which is idempotent.
