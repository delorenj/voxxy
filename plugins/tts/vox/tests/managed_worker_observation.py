"""Fresh-process observation of Hermes managed-worker frozen TTS config (not an AC).

Run directly with the worktree venv's Python and an isolated home argument.
The bound policy cannot be reset in-process, so this must not run in pytest's
own process. No network synthesis or delivery is used.
"""
import importlib.util
import json
import os
import sys
from pathlib import Path

home = Path(sys.argv[1])
home.mkdir(parents=True, exist_ok=True)
os.environ["HERMES_HOME"] = str(home)
os.environ["HERMES_MANAGED_DIR"] = str(home / "no-managed")
os.environ["HERMES_BUNDLED_PLUGINS"] = str(home / "no-bundled")
os.environ["HERMES_DISABLE_LAZY_INSTALLS"] = "1"
for key in ("VOX_VOICE", "VOX_URL", "VOX_API_KEY", "VOX_API_KEY_REF"):
    os.environ.pop(key, None)

frozen = {"tts": {"provider": "vox", "voice": "carlin", "output_format": "ogg",
                  "vox": {"base_url": "https://vox.example", "voice": "house-m1"}},
          "plugins": {"enabled": []}}
from agent.safe_worker_policy import _bind_worker_config
_bind_worker_config(frozen)

import httpx
import yaml
from agent import tts_registry
from hermes_cli import config, plugins
from tools import tts_tool
from tools.delegate_tool_routes import _refuse_under_worker_snapshot

source = Path(__file__).resolve().parents[1] / "__init__.py"
spec = importlib.util.spec_from_file_location("managed_candidate", source)
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
seen = []


def handle(request):
    if request.url.path == "/synthesize-url":
        seen.append(json.loads(request.content)["voice"])
        return httpx.Response(200, json={"audio_url": "/audio/mock.ogg", "engine": "voxcpm"})
    assert request.url.path == "/audio/mock.ogg"
    return httpx.Response(200, content=b"OggS" + b"\0" * 24 + b"OpusHead" + b"\0" * 32)


tts_registry._reset_for_tests()
tts_registry.register_provider(module.VoxTTSProvider(transport=httpx.MockTransport(handle)))
plugins._ensure_plugins_discovered = lambda force=False: None
tts_tool._session_platform = lambda: ("telegram", True)
tts_tool._repair_ogg_container = lambda path: path
tts_tool._build_audio_delivery_files = lambda paths, *args, **kwargs: (paths, False)
results = []
for label, voice in (("initial", "carlin"), ("changed", "brule"), ("cleared", None)):
    rendered = json.loads(json.dumps(frozen))
    if voice is None:
        rendered["tts"].pop("voice", None)
    else:
        rendered["tts"]["voice"] = voice
    (home / "config.yaml").write_text(yaml.safe_dump(rendered))
    result = json.loads(tts_tool.text_to_speech_tool(
        "A short reply.", str(home / f"{label}.ogg"), transform_text=False))
    assert result["success"], result
    results.append({"rendered": voice, "loaded": config.load_config()["tts"].get("voice"), "sent": seen[-1]})
try:
    _refuse_under_worker_snapshot(home / "other-profile")
except Exception as exc:
    refused = type(exc).__name__
else:
    refused = None
print(json.dumps({"probe": "managed_worker_snapshot", "results": results, "child_route_refusal": refused}))
assert seen == ["carlin", "carlin", "carlin"]
assert refused == "DelegationRouteError"
