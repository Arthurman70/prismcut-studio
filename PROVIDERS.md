# Provider guide

Every adapter lives in `prismcut/providers/` and speaks the provider's native
API. Keys go in **AI ▸ API Keys…**; model IDs live in the registry
(**AI ▸ Model Manager…**) so they can be updated without code.

| Provider | Key page | Env var | Notes |
|---|---|---|---|
| Google AI (Gemini) | https://aistudio.google.com/apikey | `GEMINI_API_KEY` | One key = Gemini chat, **Nano Banana 2 / Pro** image gen+edit, **Gemini Omni** video, **Lyria** music, TTS, transcription. The project's namesake and the default for Nano Tools. Google shut the Veo 3.1 preview ids down on 2026-10-22; Omni replaces them. |
| OpenAI | https://platform.openai.com/api-keys | `OPENAI_API_KEY` | GPT-5.6 chat, gpt-image-2 gen/edit (mask inpainting), TTS, Whisper. The Sora 2 models and Videos API were shut down on 2026-09-24 with no replacement. |
| Anthropic | https://console.anthropic.com/settings/keys | `ANTHROPIC_API_KEY` | Claude chat (vision attachments supported). |
| Meta (Muse) | https://dev.meta.ai/ | `MODEL_API_KEY` | Muse Spark / Wonder chat, Muse Image generation and prompt edits, Muse Voice file transcription and turn-level captions. Standard API models; separate API access required. |
| xAI | https://console.x.ai | `XAI_API_KEY` | Grok chat, Grok Imagine image + **Grok Imagine Video 1.5** (`/v1/videos/generations`). |
| DeepSeek | https://platform.deepseek.com/api_keys | `DEEPSEEK_API_KEY` | deepseek-chat / deepseek-reasoner (text-only chat, great for prompt enhancement). |
| MiniMax | https://platform.minimax.io | `MINIMAX_API_KEY` | **MiniMax-H3 = "Hailuo 03" (the 'HD 3')**: 4–15 s, native 2K + stereo audio. Also Hailuo 02, Music 1.5, Speech-02-HD. Mainland base URL override: `https://api.minimaxi.com`. |
| Seedance (BytePlus Ark) | https://console.byteplus.com/ark | `ARK_API_KEY` | **Seedance 2.0** (`dreamina-seedance-2-0-260128`) + 1.0 Pro. Region base URL configurable in API Keys ▸ advanced. Also reachable via fal.ai / Replicate. |
| Stability AI | https://platform.stability.ai/account/keys | `STABILITY_API_KEY` | Max-control image gen (seed/CFG/style presets), true masked inpainting, background removal, 4× upscale, and **Stable Audio 3 / 2.5** music + sound effects (instrumental — no lyrics or vocal control). |
| Black Forest Labs | https://dashboard.bfl.ai | `BFL_API_KEY` | FLUX 2 Pro gen, FLUX Kontext Pro/Max in-context editing. |
| fal.ai | https://fal.ai/dashboard/keys | `FAL_KEY` | Aggregator: hundreds of models (Seedance, Kling, Hailuo, WAN, LTX, FLUX…). Add **any** fal model id via Model Manager — the adapter is generic. |
| Replicate | https://replicate.com/account/api-tokens | `REPLICATE_API_TOKEN` | Same idea: run any `owner/model`. |
| ElevenLabs | https://elevenlabs.io/app/settings/api-keys | `ELEVENLABS_API_KEY` | TTS (voice ids from your voice library), Eleven Music, sound effects, and **Scribe** speech-to-text with word timestamps (usable for captions). |
| Suno | via gateway, e.g. https://sunoapi.org | `SUNO_API_KEY` | ⚠️ Suno has no self-serve official API (mid-2026). The adapter speaks the common community-gateway protocol; set your gateway's base URL in API Keys ▸ advanced. Prefer ElevenLabs/MiniMax music for a fully supported path. |
| Runway | https://dev.runwayml.com/ | `RUNWAYML_API_SECRET` | ⚠️ New, not live-tested. **Seedance 2.5** text/image-to-video (4–30 s, native audio) through Runway's developer API. Credits are bought separately from a Runway plan ($10 minimum). |
| Vidu | https://platform.vidu.com/ | `VIDU_API_KEY` | ⚠️ New, not live-tested (the variable name is assumed). **Vidu Q3** Pro / Turbo / Pro Fast video with synchronised audio. Billed in RMB credits; failed generations are free. |
| Luma Agents | https://docs.agents.lumalabs.ai/ | `LUMA_AGENTS_API_KEY` | ⚠️ New, not live-tested. **Ray 3.2** video through Luma's newer Agents API. This is **not** the older Dream Machine API — a key for one does not work on the other. A start image only animates a 5 s clip. |
| OpenRouter (video) | https://openrouter.ai/settings/keys | `OPENROUTER_API_KEY` | ⚠️ New, not live-tested. One key for Veo 3.1, Seedance 2.0, Wan 3.0 and Hailuo 3 video. Video only — for OpenRouter *chat* use Custom below. Whether a start image sent as a data URI is accepted is undocumented. |
| Cartesia | https://play.cartesia.ai/keys | `CARTESIA_API_KEY` | ⚠️ New, not live-tested. **Sonic 3.6 / 3.5** text-to-speech. Voice is an id; paste any from your library. |
| Deepgram | https://console.deepgram.com/ | `DEEPGRAM_API_KEY` | ⚠️ New, not live-tested. **Aura-2** text-to-speech (the model *is* the voice) and **Nova-3** transcription with utterance timestamps (usable for captions). |
| AssemblyAI | https://www.assemblyai.com/dashboard/signup | `ASSEMBLYAI_API_KEY` | ⚠️ New, not live-tested. Speech-to-text with sentence timestamps (usable for captions). |
| Inworld | https://platform.inworld.ai/ | `INWORLD_API_KEY` | ⚠️ New, not live-tested. **TTS-2 / TTS-2 Flash** text-to-speech. Paste the Base64 credential from the Portal as the key. |
| Custom | — | `CUSTOM_OPENAI_API_KEY` | Any OpenAI-compatible chat endpoint: OpenRouter, Groq, Together, Ollama (`http://localhost:11434`), LM Studio, vLLM, corporate gateways. |

## Name-mapping cheat sheet

The [October 2026 model update](docs/model-update-20261022.md) supplements the
existing models below. Search **AI ▸ Model Manager** to find the new entries.

- **Muse** → Meta Model API, not a Muse Code subscription. Add your Meta key in
  **AI ▸ API Keys ▸ Meta (Muse)**. The default origin is `https://api.meta.ai`;
  overrides with `/v1` also work. Spark handles chat and supported media;
  Muse Image handles generation and reference edits; Muse Voice handles
  transcription. Voice is not a speech-synthesis model.
- **Muse Glimmer / Muse Spark Open** → self-hosted or third-party deployments.
  Configure the actual server URL, served model ID and key under Custom if
  that deployment exposes OpenAI-compatible chat. They are not automatically
  routed to Meta's hosted API.
- **GPT-6 Astra / GPT-6.1 Sol / GPT-6 Luna** → Responses API, including native
  tool calls with reasoning preserved. Older OpenAI models keep their current
  transport. Medium reasoning is selected; temperature is omitted.
- **Seedance 2.5 / Wan 3.0 / LTX 2.5 / Kling 3.0** → the new presets use fal.ai
  and need a `FAL_KEY`. A BytePlus or MiniMax key does not authenticate fal.ai.

The [November 2026 provider update](docs/model-update-20261123.md) adds the
providers marked "New" above and retires the models their vendors shut down.

- **Gemini Omni** → the video model `gemini-omni-1.2-flash` (not the "Omni Flash"
  chat tier below). It renders in one long request through Google's Interactions
  API, and replaces the retired Veo 3.1 preview ids.
- **Luma** → `luma_agents`, deliberately not `luma`: the key lookup also tries
  `{PROVIDER}_API_KEY`, and a plain `luma` id would pick up a legacy
  `LUMA_API_KEY` and fail every call with a 401.
- **Captions** → any model with the transcribe-with-timestamps capability can feed
  them: Whisper, ElevenLabs Scribe, Deepgram Nova-3 or AssemblyAI. The pipeline
  uses whichever one you have a key for.

- **"Nano Banana"** → `gemini-3.1-flash-image` (Nano Banana 2); **Pro** → `gemini-3-pro-image`.
- **"MiniMax HD 3" / "Hailuo 3"** → model id `MiniMax-H3` on the MiniMax video API.
- **"Omni Flash"** → the fast multimodal tier: Gemini Flash family (`gemini-3.6-flash`) and OpenAI's omni-class models; both are registered.
- **Seedance** → BytePlus Ark id `dreamina-seedance-2-0-260128` (or via fal.ai id `fal-ai/bytedance/seedance/...`).

## When a provider ships a new model

Open **AI ▸ Model Manager ▸ Add model**, paste the model id from the
provider's docs, tick its capabilities, optionally add a params schema
(the JSON snippet format is shown in the dialog), save. It immediately shows
up in the chat/generate/nano selectors. Models must use an API contract the
provider adapter supports; a new transport cannot be enabled by an ID alone.

## How files reach the APIs

| Direction | Mechanism |
|---|---|
| Images/audio/video → Gemini | `inline_data` base64 parts (chat, edit, transcribe) |
| Images → OpenAI edits, audio → Whisper | multipart uploads |
| First-frame → MiniMax / fal / xAI / Seedance / Runway / Vidu / OpenRouter | data-URI or `image_url` (images are shrunk to fit each provider's size cap) |
| First-frame → Gemini Omni / Luma | inline base64 in the request body |
| Audio → Scribe | multipart upload; → Deepgram / AssemblyAI: the file's raw bytes as the request body |
| Results ← Gemini Omni / FLUX / fal / Replicate / MiniMax / Runway / Vidu / Luma / OpenRouter | polled jobs (Omni returns in one long request), then signed-URL / bytes download into the app's `generated` folder and the Project Bin |
