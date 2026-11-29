"""Check packaged resources and boot a disposable offscreen app, without API calls."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
exe = ROOT / 'dist/PrismCut/PrismCut.exe'
archive = CArchiveReader(str(exe))
pyz_name = next(name for name in archive.toc if name.endswith('.pyz'))
modules = archive.open_embedded_archive(pyz_name)
for name in ('prismcut.providers.openai_responses', 'prismcut.ui.dialogs.model_manager'):
    assert name in modules.toc, name
# Every adapter module in the source tree must be in the bundle. They are
# imported lazily inside providers._load(), which is exactly the kind of thing
# a packaging change can silently drop - and a missing one only shows up when
# a user first picks that provider.
expected = {f'prismcut.providers.{p.stem}' for p in (ROOT / 'prismcut/providers').glob('*.py')
            if p.stem != '__init__'}
missing = sorted(name for name in expected if name not in modules.toc)
assert not missing, f'provider modules missing from the package: {missing}'
source_version = re.search(r"__version__\s*=\s*['\"]([^'\"]+)",
                           (ROOT / 'prismcut/__init__.py').read_text(encoding='utf-8')).group(1)
# Do NOT exec() the packaged module: its bytecode was compiled by the Python that
# built the app (CI uses 3.12), and running it under a different interpreter
# version crashes this process with an access violation instead of raising. The
# version is a plain string constant, so look for it in the constants instead.
packaged_strings = [c for c in modules.extract('prismcut').co_consts if isinstance(c, str)]
assert source_version in packaged_strings, (source_version, [s for s in packaged_strings if s[:1].isdigit()])
catalog = json.loads((exe.parent / '_internal/prismcut/assets/models.json').read_text(encoding='utf-8'))
source_catalog = json.loads((ROOT / 'prismcut/assets/models.json').read_text(encoding='utf-8'))
assert len(catalog['models']) == len(source_catalog['models'])
assert set(catalog['providers']) == set(source_catalog['providers'])
NEW_PROVIDERS = {'runway', 'vidu', 'luma_agents', 'openrouter', 'cartesia', 'deepgram',
                 'assemblyai', 'inworld'}
assert NEW_PROVIDERS <= set(catalog['providers']), NEW_PROVIDERS - set(catalog['providers'])
assert not [m for m in catalog['models'] if m['id'] in ('sora-2', 'sora-2-pro')], 'retired model shipped'
assert len([m for m in catalog['models'] if m['provider'] == 'meta']) == 6

with tempfile.TemporaryDirectory(prefix='packaged-smoke-', dir=ROOT) as folder:
    env = {**os.environ, 'PRISMCUT_DATA_DIR': folder, 'QT_QPA_PLATFORM': 'offscreen'}
    log = ROOT / 'packaged-smoke.log'
    with log.open('wb') as output:
        process = subprocess.Popen([str(exe)], env=env, stdout=output, stderr=output,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            # MainWindow.__init__ creates the autosave folder as its last build step, so
            # its appearance means the window was fully constructed. Poll for it rather
            # than sleeping a fixed time: a cold first launch of a freshly extracted
            # onedir build (antivirus scanning every file) took ~37 s on a dev box,
            # against ~2 s warm, and a fixed 8 s wait failed a healthy build.
            deadline = time.time() + 120
            while time.time() < deadline:
                assert process.poll() is None, f'Packaged app exited: {process.returncode}'
                if (Path(folder) / 'autosave').exists():
                    break
                time.sleep(0.5)
            else:
                raise AssertionError('Main window did not finish initialization within 120 s; see packaged-smoke.log')
            time.sleep(3)   # catch a crash or traceback right after the first paint
            assert process.poll() is None, f'Packaged app exited: {process.returncode}'
        finally:
            # Only stop this disposable process, never another PrismCut session.
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
    text = log.read_text(encoding='utf-8', errors='replace')
    assert 'Traceback' not in text and 'Failed to execute script' not in text, text[-3000:]
print(f"Packaged {source_version} boot passed: {len(expected)} provider modules, "
      f"{len(catalog['models'])} models across {len(catalog['providers'])} providers, "
      "no startup traceback.")
