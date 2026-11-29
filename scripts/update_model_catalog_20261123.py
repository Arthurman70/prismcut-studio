"""Reproducible catalog update for the November 2026 provider round.

Idempotent: adds or replaces entries and removes retired ones, so re-running it
on an already-updated catalog changes nothing. Every added id records the vendor
documentation page it was built from in docs/model-update-20261123.json.
Pricing is hand-edited in pricing.json (vendor-stated USD only), not generated.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
path = ROOT / 'prismcut/assets/models.json'
data = json.loads(path.read_text(encoding='utf-8'))
audit = []
removed = []


def choice(name, values, default=None, label=None):
    return dict(name=name, label=label or name.replace('_', ' ').title(), type='choice',
                choices=values, default=values[0] if default is None else default)


def integer(name, lo, hi, default, label=None):
    return dict(name=name, label=label or name.replace('_', ' ').title(), type='int',
                min=lo, max=hi, default=default)


def number(name, lo, hi, default, step=0.5, label=None):
    return dict(name=name, label=label or name.replace('_', ' ').title(), type='float',
                min=lo, max=hi, step=step, default=default)


def boolean(name, default=True, label=None):
    return dict(name=name, label=label or name.replace('_', ' ').title(), type='bool', default=default)


def text(name, default='', label=None):
    return dict(name=name, label=label or name.replace('_', ' ').title(), type='text', default=default)


def add(provider, mid, label, caps, source, params=None, notes='', unverified='', **extra):
    model = dict(id=mid, provider=provider, label=label, caps=caps, params=params or [], notes=notes, **extra)
    existing = next((i for i, m in enumerate(data['models']) if (m['provider'], m['id']) == (provider, mid)), None)
    if existing is None:
        data['models'].append(model)
    else:
        data['models'][existing] = model
    audit.append(dict(provider=provider, id=mid, source=source, verified='2026-11-23',
                      **({'unverified': unverified} if unverified else {})))


def provider(name, **spec):
    data['providers'][name] = spec


def remove(prov, mid, reason):
    data['models'] = [m for m in data['models'] if (m['provider'], m['id']) != (prov, mid)]
    removed.append(dict(provider=prov, id=mid, reason=reason))   # recorded even on a re-run


# --- Retired by their providers -------------------------------------------------------------
SORA = 'OpenAI shut the Sora 2 models and the Videos API down on 2026-09-24 (no replacement): ' \
       'https://developers.openai.com/api/docs/deprecations'
VEO = 'Google shut the Veo 3.1 preview ids down on 2026-10-22; replacement is gemini-omni-1.2-flash ' \
      'via the Interactions API: https://aistudio.google.com/docs/deprecations'
remove('openai', 'sora-2', SORA)
remove('openai', 'sora-2-pro', SORA)
for mid in ('veo-3.1-generate-preview', 'veo-3.1-fast-generate-preview', 'veo-3.1-lite-generate-preview'):
    remove('google', mid, VEO)
remove('openai', 'gpt-image-1', 'Retired 2026-10-23 (per the sunset note already recorded in pricing.json).')

# --- Google: Gemini Omni video + Lyria music (existing key) ------------------------------------
data['providers']['google']['notes'] = (
    'One key covers Gemini chat, Nano Banana image gen/edit, Gemini Omni video, Lyria music, '
    'TTS and transcription.')
add('google', 'gemini-omni-1.2-flash', 'Gemini Omni 1.2 Flash (video)', ['video_generate', 'image_to_video'],
    'https://aistudio.google.com/docs/omni',
    params=[choice('aspect_ratio', ['16:9', '9:16']),
            choice('resolution', ['360p', '720p', '1080p', '4k'], '720p'),
            integer('duration', 3, 15, 10, label='Duration (s)')],
    notes='Synchronous render - one request can take a few minutes. Google\'s replacement for the Veo 3.1 '
          'preview ids it shut down on 2026-10-22. Takes one starting image for image-to-video.',
    unverified='Response nesting is inferred from the docs examples (a tolerant walker is used); the '
               'Api-Revision header is documented on the Lyria page only.')
for mid, label, extra in (('lyria-3.5', 'Lyria 3.5 (music)', 'Full songs of about two minutes.'),
                          ('lyria-3-clip-preview', 'Lyria 3 Clip (30 s music)', 'Fixed 30 second clips.')):
    add('google', mid, label, ['music'], 'https://aistudio.google.com/docs/music-generation',
        params=[text('lyrics', label='Lyrics (blank = Lyria writes its own)')],
        notes=extra + ' Vocals and lyrics supported. For no singing, write "instrumental only, no vocals" '
              'in the style prompt. Output is SynthID-watermarked.',
        unverified='Response nesting inferred from docs; no price published on the docs page read.')

# --- Stability: Stable Audio (existing key) -----------------------------------------------------
data['providers']['stability']['notes'] = (
    'Stable Image generation, inpainting, background removal and upscaling, plus Stable Audio '
    '(instrumental music and sound effects - no lyrics or vocal control).')
for mid, label, cap_s, note in (
        ('stable-audio-3', 'Stable Audio 3', 380, 'Up to six minutes, 44.1 kHz stereo. Asynchronous: submit, then poll.'),
        ('stable-audio-2.5', 'Stable Audio 2.5', 190, 'Up to three minutes. Returns the audio in the response.')):
    add('stability', mid, label, ['music', 'sfx'],
        'https://docs.stability.ai/api-reference/stable-audio/text-to-audio',
        params=[number('duration', 1, cap_s, 30, label='Duration (s)')],
        notes=note + ' Steered by the prompt alone - no lyrics or vocals are documented. 8 credits '
                     '($0.08) per successful generation; failed ones are free.')

# --- ElevenLabs: Scribe speech-to-text (existing key) ------------------------------------------
data['providers']['elevenlabs']['notes'] = (
    'Text-to-speech, sound effects, Eleven Music and Scribe speech-to-text with word timestamps '
    '(usable for captions).')
for mid, label, note in (('scribe_v3', 'Scribe v3 (speech-to-text)', 'The most accurate Scribe model per ElevenLabs.'),
                         ('scribe_v2', 'Scribe v2 (speech-to-text)', 'The model id used in ElevenLabs\' own API examples.')):
    add('elevenlabs', mid, label, ['transcribe', 'transcribe_segments'],
        'https://elevenlabs.io/docs/api-reference/speech-to-text/convert',
        notes=note + ' Returns word-level timestamps; PrismCut groups them into caption segments. '
              'Accepts audio or video files directly (up to 5 GB).',
        unverified='scribe_v3 is taken from the models overview page (the convert page examples use '
                   'scribe_v2); no speech-to-text price was read.')

# --- Runway (new provider) -----------------------------------------------------------------------
provider('runway', label='Runway', key_env='RUNWAYML_API_SECRET', key_url='https://dev.runwayml.com/',
         base_url='https://api.dev.runwayml.com', doc_url='https://docs.dev.runwayml.com/',
         notes='Experimental - not live-tested. Seedance 2.5 video through Runway\'s developer API. '
               'API credits are bought separately from a Runway plan (minimum $10).')
add('runway', 'seedance2_5', 'Seedance 2.5 (via Runway)', ['video_generate', 'image_to_video'],
    'https://docs.dev.runwayml.com/api.md',
    params=[choice('aspect_ratio', ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9']),
            choice('resolution', ['480p', '720p', '1080p', '4k'], '720p'),
            integer('duration', 4, 30, 5, label='Duration (s)'), boolean('audio', True, 'Generate audio')],
    notes='4-30 s, native audio. 480p-4K, six aspect ratios. Priced $0.20/s (480p), $0.30/s (720p), '
          '$0.68/s (1080p), $1.10/s (4K) with an 80-credit ($0.80) minimum per generation. Other Runway '
          'models can be added in Model Manager if they take the same fields.',
    unverified='The create-call response is read for `id` only; the reference page did not state the '
               'ratio enum per resolution tier (the tier mapping is inferred from the short side).')

# --- Vidu (new provider) -------------------------------------------------------------------------
provider('vidu', label='Vidu', key_env='VIDU_API_KEY', key_url='https://platform.vidu.com/',
         base_url='https://api.vidu.com', doc_url='https://platform.vidu.com/docs',
         notes='Experimental - not live-tested. Vidu Q3 text- and image-to-video with synchronised audio. '
               'Billed in credits (RMB); failed generations cost nothing; up to 5 concurrent tasks.')
VIDU_UNVERIFIED = ('The VIDU_API_KEY variable name is assumed (the docs show only the Token header). '
                   'No USD price: Vidu bills RMB credits only.')
for mid, label, caps, note in (
        ('viduq3-pro', 'Vidu Q3 Pro', ['video_generate', 'image_to_video'],
         'Best quality; audio-video synchronisation and storyboarding.'),
        ('viduq3-turbo', 'Vidu Q3 Turbo', ['video_generate', 'image_to_video'], 'Faster than Q3 Pro.'),
        ('viduq3-pro-fast', 'Vidu Q3 Pro Fast (image-to-video)', ['video_generate', 'image_to_video'],
         'Image-to-video only - needs a starting image.')):
    add('vidu', mid, label, caps, 'https://platform.vidu.com/docs/api-reference/video-models/vidu-q3/text-to-video',
        params=[integer('duration', 1, 16, 5, label='Duration (s)'),
                choice('resolution', ['540p', '720p', '1080p'], '720p'),
                boolean('audio', True, 'Generate audio'),
                choice('aspect_ratio', ['16:9', '9:16', '3:4', '4:3', '1:1'])],
        notes=note + ' Image-to-video follows the image\'s own frame size, so aspect ratio only applies '
                     'to text-to-video.',
        unverified=VIDU_UNVERIFIED)

# --- Luma Agents API (new provider; id is luma_agents, NOT luma - see providers/luma.py) --------
provider('luma_agents', label='Luma Agents (Ray)', key_env='LUMA_AGENTS_API_KEY',
         key_url='https://docs.agents.lumalabs.ai/', base_url='https://agents.lumalabs.ai',
         doc_url='https://docs.agents.lumalabs.ai/',
         notes='Experimental - not live-tested. Luma\'s newer Agents API (Ray 3.2), separate from the older '
               'Dream Machine API - a key for one does not work on the other. Billed in credits.')
add('luma_agents', 'ray-3.2', 'Ray 3.2 (via Luma Agents)', ['video_generate', 'image_to_video'],
    'https://docs.agents.lumalabs.ai/guides/videos/generation/',
    params=[choice('aspect_ratio', ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9']),
            choice('resolution', ['360p', '540p', '720p', '1080p'], '720p'),
            choice('duration', ['5', '10'], '5', label='Duration (s)')],
    notes='5 or 10 s clips. A starting image can only animate a 5 s clip, so a 10 s request with an '
          'image is shortened to 5 s. No dollar price: Luma bills credits whose value depends on your plan.',
    unverified='Where to create an Agents API key was not on the pages read; only "queued", "completed" '
               'and "failed" states are documented (anything else is treated as still running).')

# --- OpenRouter video (new provider; chat stays available through Custom) ------------------------
provider('openrouter', label='OpenRouter (video)', key_env='OPENROUTER_API_KEY',
         key_url='https://openrouter.ai/settings/keys', base_url='https://openrouter.ai/api/v1',
         doc_url='https://openrouter.ai/docs/guides/overview/multimodal/video-generation',
         notes='Experimental - not live-tested. One key for several hosted video models. Video only - for '
               'OpenRouter chat models use the Custom provider. Prices are per model and change; your '
               'OpenRouter dashboard shows each job\'s cost.')
OR_UNVERIFIED = ('Slug and limits come from OpenRouter\'s docs examples, which disagree with each other; '
                 'GET /videos/models is authoritative (a wrong slug gets that list in its error). Whether '
                 'a start image sent as a data URI is accepted is not documented - only https URLs are shown.')
for mid, label, params in (
        ('google/veo-3.1', 'Veo 3.1 (via OpenRouter)',
         [choice('duration', ['4', '6', '8'], '6', label='Duration (s)'),
          choice('resolution', ['720p', '1080p'], '720p'), choice('aspect_ratio', ['16:9', '9:16']),
          boolean('generate_audio', True, 'Generate audio')]),
        ('bytedance/seedance-2.0', 'Seedance 2.0 (via OpenRouter)',
         [integer('duration', 4, 15, 5, label='Duration (s)'),
          choice('resolution', ['480p', '720p', '1080p'], '720p'),
          choice('aspect_ratio', ['16:9', '9:16', '1:1', '4:3', '21:9']),
          boolean('generate_audio', True, 'Generate audio')]),
        ('alibaba/wan-3.0', 'Wan 3.0 (via OpenRouter)',
         [integer('duration', 5, 30, 5, label='Duration (s)'),
          choice('resolution', ['480p', '720p', '1080p'], '720p'),
          choice('aspect_ratio', ['16:9', '9:16', '4:3', '1:1', '3:4']),
          boolean('generate_audio', True, 'Generate audio')]),
        ('minimax/hailuo-3', 'Hailuo 3 (via OpenRouter)',
         [integer('duration', 4, 15, 6, label='Duration (s)'),
          choice('aspect_ratio', ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9'])])):
    add('openrouter', mid, label, ['video_generate', 'image_to_video'],
        'https://openrouter.ai/docs/guides/overview/multimodal/video-generation', params=params,
        notes='Text- and image-to-video through OpenRouter. No fixed price: cost varies by model and is '
              'reported per job.', unverified=OR_UNVERIFIED)

# --- Cartesia TTS (new provider) -------------------------------------------------------------------
provider('cartesia', label='Cartesia', key_env='CARTESIA_API_KEY', key_url='https://play.cartesia.ai/keys',
         base_url='https://api.cartesia.ai', doc_url='https://docs.cartesia.ai/',
         notes='Experimental - not live-tested. Sonic text-to-speech. Priced in Cartesia credits '
               '(about one per character).')
for mid, label, note in (('sonic-3.6', 'Cartesia Sonic 3.6', 'The current recommended model.'),
                         ('sonic-3.5', 'Cartesia Sonic 3.5', 'The previous stable model.')):
    add('cartesia', mid, label, ['tts'], 'https://docs.cartesia.ai/api-reference/tts/bytes',
        params=[text('voice', 'db6b0ed5-d5d3-463d-ae85-518a07d3c2b4', 'Voice id (Skylar - paste any id from your library)')],
        notes=note + ' Voice is an id: Skylar db6b0ed5-d5d3-463d-ae85-518a07d3c2b4 and Daniel '
                     '47c38ca4-5f35-497b-b1a3-415245fb35e1 are the model page\'s suggestions.',
        unverified='The docs do not say those two voices are available on every plan; no dollar price '
                   '(Cartesia bills credits).')

# --- Deepgram TTS + STT (new provider) -------------------------------------------------------------
provider('deepgram', label='Deepgram', key_env='DEEPGRAM_API_KEY', key_url='https://console.deepgram.com/',
         base_url='https://api.deepgram.com', doc_url='https://developers.deepgram.com/',
         notes='Experimental - not live-tested. Aura-2 text-to-speech and Nova-3 speech-to-text with '
               'timestamps (usable for captions).')
for voice, label in (('thalia', 'Thalia'), ('apollo', 'Apollo'), ('andromeda', 'Andromeda'),
                     ('helena', 'Helena'), ('arcas', 'Arcas')):
    add('deepgram', f'aura-2-{voice}-en', f'Deepgram Aura-2 {label} (English)', ['tts'],
        'https://developers.deepgram.com/docs/tts-models',
        notes='With Aura-2 the model IS the voice, so there is no separate voice setting. English. '
              'The Flux TTS models use a different endpoint and are not supported yet.',
        unverified='No price was read from the docs.')
add('deepgram', 'nova-3', 'Deepgram Nova-3 (speech-to-text)', ['transcribe', 'transcribe_segments'],
    'https://developers.deepgram.com/reference/speech-to-text/listen-pre-recorded',
    notes='Word-level timestamps; captions use Deepgram\'s own utterance grouping. Sends the file as the '
          'raw request body.',
    unverified='No price was read from the docs.')

# --- AssemblyAI STT (new provider) -----------------------------------------------------------------
provider('assemblyai', label='AssemblyAI', key_env='ASSEMBLYAI_API_KEY',
         key_url='https://www.assemblyai.com/dashboard/signup', base_url='https://api.assemblyai.com',
         doc_url='https://www.assemblyai.com/docs',
         notes='Experimental - not live-tested. Speech-to-text with sentence timestamps (usable for '
               'captions). Billed per second of audio; new accounts get free credit.')
for mid, label, note in (('assemblyai-stt-3-7', 'AssemblyAI STT 3.7', 'The default model for new accounts.'),
                         ('universal-2', 'AssemblyAI Universal-2', 'The earlier general model.')):
    add('assemblyai', mid, label, ['transcribe', 'transcribe_segments'],
        'https://www.assemblyai.com/docs/pre-recorded-audio/select-the-speech-model',
        notes=note + ' Uploads the file, then waits for the transcript; captions use its sentence '
                     'timestamps. Up to 2.2 GB / 10 hours per file.',
        unverified='Per-hour rates were not read, so there is no cost estimate.')

# --- Inworld TTS (new provider) ----------------------------------------------------------------------
provider('inworld', label='Inworld', key_env='INWORLD_API_KEY', key_url='https://platform.inworld.ai/',
         base_url='https://api.inworld.ai', doc_url='https://docs.inworld.ai/',
         notes='Experimental - not live-tested. Text-to-speech. Paste the Base64 credential from the '
               'Inworld Portal as the key (it is sent as "Basic <credential>"). Billed per character.')
for mid, label, note in (('inworld-tts-2', 'Inworld TTS-2', 'The flagship model.'),
                         ('inworld-tts-2-flash', 'Inworld TTS-2 Flash', 'The fastest model.')):
    add('inworld', mid, label, ['tts'], 'https://docs.inworld.ai/api-reference/ttsAPI/texttospeech/synthesize-speech',
        params=[text('voice', 'Ashley', 'Voice id (Ashley)')],
        notes=note + ' Up to 2,000 characters per request.',
        unverified='Ashley and Dennis are the docs\' example voices and are not confirmed on a fresh key; '
                   'the per-million-character price was not read.')

data['version'] = 5
data['updated'] = '2026-11-29'
path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
(ROOT / 'docs/model-update-20261123.json').write_text(
    json.dumps(dict(verified='2026-11-23', models=audit, removed=removed), indent=2) + '\n', encoding='utf-8')
print(f'{len(audit)} additions, {len(removed)} removals; {len(data["models"])} models total')
