#!/usr/bin/env python3
"""Give an Open Notebook instance Voxxy voices and personas for podcast TTS.

Works against any Open Notebook (>= 1.6, credential API) and any Voxxy core that
serves the OpenAI-compatible speech API (`/v1/audio/speech`, `/v1/audio/voices`).

install:
  * one `openai_compatible` credential (name + Voxxy base URL) holds the Voxxy
    API key and is tested before anything else is written;
  * the Voxxy TTS model (`vox-local`: never falls back to ElevenLabs) is registered;
  * the default text-to-speech slot is set when it is unset or points at a missing model;
  * speaker profiles whose voice model is missing are moved onto Voxxy, and their
    stock voice ids (OpenAI `echo`, Azure `en-US-AndrewNeural`, ...) are mapped to
    distinct Voxxy voices by gender;
  * each cast in the source becomes a speaker profile whose speakers are Voxxy
    persona voices (name, backstory and personality come from the persona file),
    plus an episode profile that uses it.

Choices the operator already made are kept: a slot or profile on a live model is
left alone, and an existing cast is never rewritten without --refresh-casts.

The API key is read from DeLoSecrets at run time and sent only to Voxxy (voice
catalog) and to the Open Notebook API, which stores it encrypted.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
PROVIDER = "openai_compatible"
UA = "Voxxy-OpenNotebook-Installer/1.0"
TTS = "text_to_speech"
LANGUAGE = "language"

# Gender of the stock voices Open Notebook ships profiles with (OpenAI + Azure neural).
STOCK_GENDER = {
    "echo": "male", "ash": "male", "onyx": "male", "fable": "male", "ballad": "male", "verse": "male",
    "nova": "female", "shimmer": "female", "coral": "female", "sage": "female",
}
AZURE_MALE = {"andrew", "brian", "guy", "davis", "tony", "jason", "christopher", "eric", "roger",
              "steffan", "ryan", "thomas", "william", "liam", "dustin"}
AZURE_FEMALE = {"aria", "jenny", "emma", "ava", "michelle", "sara", "nancy", "jane", "ana", "amber",
                "ashley", "cora", "elizabeth", "monica", "libby", "sonia", "natasha"}


class InstallError(Exception):
    pass


# ---------------------------------------------------------------- source

def source_config(path: Path) -> dict:
    try:
        config = json.loads(path.read_text())
    except (OSError, ValueError):
        raise InstallError(f"cannot read source: {path}") from None
    if config.get("provider", PROVIDER) != PROVIDER:
        raise InstallError("source provider must be openai_compatible")
    for key in ("credentialName", "baseUrl", "keyRef", "apiBase", "model"):
        if not config.get(key):
            raise InstallError(f"source needs {key}")
    if not str(config["keyRef"]).startswith("op://"):
        raise InstallError("keyRef must be an op:// reference")
    config["baseUrl"] = config["baseUrl"].rstrip("/")
    names = [c.get("name") for c in config.get("casts", [])]
    if len(names) != len(set(names)) or not all(names):
        raise InstallError("every cast needs a unique name")
    for cast in config.get("casts", []):
        if not 1 <= len(cast.get("voices", [])) <= 4:
            raise InstallError(f"cast {cast['name']} needs 1-4 voices")
    return config


def read_secret(ref: str) -> str:
    try:
        out = subprocess.run(["op", "read", ref], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise InstallError(f"op read failed: {type(error).__name__}") from None
    if out.returncode != 0 or not out.stdout.strip():
        raise InstallError(f"op read {ref} failed")
    return out.stdout.strip()


# ---------------------------------------------------------------- HTTP

def http_json(method: str, url: str, body=None, headers: dict | None = None, timeout: int = 120):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Content-Type": "application/json", "User-Agent": UA, **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = response.read()
            return json.loads(text) if text else None
    except urllib.error.HTTPError as error:
        detail = error.read(400).decode(errors="replace")
        raise InstallError(f"{method} {url} -> HTTP {error.code}: {detail}") from None
    except (OSError, ValueError) as error:
        raise InstallError(f"{method} {url} failed: {type(error).__name__}") from None


class Api:
    def __init__(self, base: str, password: str | None = None):
        self.base = base.rstrip("/")
        self.headers = {"Authorization": "Bearer " + password} if password else {}

    def call(self, method: str, path: str, body=None, timeout: int = 120):
        return http_json(method, self.base + path, body, self.headers, timeout)

    def get(self, path):
        return self.call("GET", path)

    @staticmethod
    def quoted(record_id: str) -> str:
        return urllib.parse.quote(record_id, safe="")


def fetch_catalog(config: dict, key: str) -> dict[str, dict]:
    """Voxxy voices that may speak, keyed by slug (the consent gate already applied)."""
    data = http_json("GET", config["baseUrl"] + "/audio/voices", headers={"Authorization": "Bearer " + key})
    voices = {v["id"]: v for v in (data or {}).get("voices", []) if v.get("id")}
    if not voices:
        raise InstallError(f"{config['baseUrl']}/audio/voices lists no voices (Voxxy too old, or none consented)")
    return voices


# ---------------------------------------------------------------- personas

def parse_persona(text: str) -> dict:
    """Frontmatter name/description/voices, the intro paragraph, the speech rules and the worldview.

    Persona files differ: most keep bullets under "Voice and speech tics" and a "Worldview" section,
    some number their rules under "Speech rules" and explain themselves under "The core joke"."""
    meta, body = {}, text
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if match:
        for line in match.group(1).splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                meta[key.strip()] = value.strip()
        body = match.group(2)
    sections, current = {"": []}, ""
    for line in body.splitlines():
        if line.startswith("## "):
            current = line[3:].strip().lower()
            sections[current] = []
        elif not line.startswith("# "):
            sections[current].append(line)
    intro = " ".join(" ".join(sections[""]).split())
    def section(*prefixes):
        return next((v for k, v in sections.items() if k and k.startswith(prefixes)), [])

    tics = []
    for line in section("voice", "speech"):
        item = re.match(r"^(?:- |\d+\. )(.*)$", line)
        if item:
            tics.append(item.group(1).strip())
        elif tics and line.strip():
            tics[-1] += " " + line.strip()
    tics = [t.replace("**", "") for t in tics]
    worldview = " ".join(" ".join(section("worldview") or section("the core joke")).split()).replace("**", "")
    voices = [v.strip() for v in meta.get("voices", "").strip("[]").split(",") if v.strip()]
    return {"name": meta.get("name", ""), "description": meta.get("description", ""), "voices": voices,
            "intro": intro, "tics": tics, "worldview": worldview}


def clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(". ", 1)[0]
    if len(cut) > limit // 2:
        return cut.rstrip(".") + "."
    return text[:limit].rsplit(" ", 1)[0] + "…"


def load_personas(directory: Path) -> dict[str, dict]:
    return {p.stem: parse_persona(p.read_text()) for p in sorted(directory.glob("*.md"))}


def cast_speaker(slug: str, voice: dict, personas: dict[str, dict], name_override: str | None) -> dict:
    persona = personas.get(voice.get("persona") or "")
    if not persona:
        raise InstallError(f"voice {slug} has no persona file")
    tics = " ".join(f"- {t}" for t in persona["tics"][:4])
    return {
        "name": name_override or persona["name"],
        "voice_id": slug,
        "backstory": clip(persona["intro"] or persona["description"], 700),
        "personality": clip(f"{persona['description']} Stays fully in character. Speech: {tics} "
                            f"Worldview: {persona['worldview']}", 1400),
    }


# ---------------------------------------------------------------- planning

def find_credential(credentials: list[dict], config: dict) -> dict | None:
    """The Voxxy credential this source owns: base URL AND name. A Voxxy credential
    under another name is someone else's; adopting it fails closed."""
    matches = [c for c in credentials if c.get("provider") == PROVIDER
               and (c.get("base_url") or "").rstrip("/") == config["baseUrl"]]
    named = [c for c in matches if c.get("name") == config["credentialName"]]
    if len(named) > 1:
        raise InstallError(f"{len(named)} credentials are named {config['credentialName']!r}; remove the extra one")
    if not named and matches:
        raise InstallError("a Voxxy credential exists under another name ("
                           + ", ".join(repr(c.get("name")) for c in matches)
                           + f"); rename it to {config['credentialName']!r} or set credentialName")
    return named[0] if named else None


def vox_model(models: list[dict], credential_id: str | None, name: str) -> dict | None:
    if not credential_id:
        return None
    return next((m for m in models if m.get("credential") == credential_id and m.get("name") == name
                 and m.get("type") == TTS), None)


def stock_gender(voice_id: str) -> str | None:
    voice = (voice_id or "").lower()
    if voice in STOCK_GENDER:
        return STOCK_GENDER[voice]
    match = re.match(r"^[a-z]{2}-[a-z]{2}-([a-z]+?)(multilingual)?neural$", voice)
    if match:
        first = match.group(1)
        return "male" if first in AZURE_MALE else "female" if first in AZURE_FEMALE else None
    return None


def map_voices(speakers: list[dict], catalog: dict, pools: dict, on_vox: bool = True,
               vox_id: str | None = None) -> dict[int, str]:
    """index -> Voxxy voice for each Voxxy-spoken speaker whose voice id Voxxy does not serve.

    A speaker is Voxxy-spoken when it has no voice_model override and the profile speaks through
    Voxxy (on_vox), or when its override is the Voxxy model. Speakers keep distinct voices; a gender
    pool that runs dry borrows the other one."""
    used = {s.get("voice_id") for s in speakers if s.get("voice_id") in catalog}
    male = [v for v in pools.get("male", []) if v in catalog]
    female = [v for v in pools.get("female", []) if v in catalog]
    spare = [v for v, meta in catalog.items() if not meta.get("persona") and v not in male + female]
    mapping = {}
    for index, speaker in enumerate(speakers):
        override = speaker.get("voice_model")
        spoken_by_vox = (on_vox and not override) or (vox_id is not None and override == vox_id)
        if not spoken_by_vox or speaker.get("voice_id") in catalog:
            continue
        gender = stock_gender(speaker.get("voice_id", ""))
        order = {"male": male + female, "female": female + male}.get(gender, female + male if index % 2 else male + female)
        pick = next((v for v in order + spare if v not in used), None)
        if pick is None:
            raise InstallError(f"not enough distinct Voxxy voices for {len(speakers)} speakers")
        used.add(pick)
        mapping[index] = pick
    return mapping


def plan_state(state: dict, config: dict, catalog: dict, personas: dict, force_default: bool = False,
               refresh_casts: bool = False) -> dict:
    """Pure: given instance state and the Voxxy catalog, return what install would change."""
    models = state["models"]
    by_id = {m["id"]: m for m in models}
    credential = find_credential(state["credentials"], config)
    model = vox_model(models, credential and credential["id"], config["model"])
    vox = {"vox": True}  # placeholder target: the Voxxy model id once registered
    unresolved = []

    def live(record_id, kind):
        found = by_id.get(record_id or "")
        return bool(found) and found.get("type") == kind

    defaults = {}
    current = state["defaults"].get("default_text_to_speech_model")
    if not live(current, TTS) or (force_default and (not model or current != model["id"])):
        defaults["default_text_to_speech_model"] = vox

    profiles_by_name = {p["name"]: p for p in state["speaker_profiles"]}
    episodes_by_name = {p["name"]: p for p in state["episode_profiles"]}
    template = episodes_by_name.get(config.get("episodeTemplate", ""))
    casts = []
    for cast in config.get("casts", []):
        missing = [v for v in cast["voices"] if v not in catalog]
        if missing:
            unresolved.append(f"cast {cast['name']}: Voxxy does not serve {', '.join(missing)}")
            continue
        try:
            speakers = [cast_speaker(v, catalog[v], personas, cast.get("names", {}).get(v)) for v in cast["voices"]]
        except InstallError as error:
            unresolved.append(f"cast {cast['name']}: {error}")
            continue
        existing = profiles_by_name.get(cast["name"])
        action = None
        if not existing:
            action = "create"
        elif refresh_casts and ([(s.get("name"), s.get("voice_id"), s.get("backstory"), s.get("personality"))
                                 for s in existing.get("speakers", [])]
                                != [(s["name"], s["voice_id"], s["backstory"], s["personality"]) for s in speakers]
                                or existing.get("voice_model") != (model and model["id"])):
            action = "update"
        episode = None
        if cast["name"] not in episodes_by_name:
            if not template:
                unresolved.append(f"cast {cast['name']}: episode template "
                                  f"{config.get('episodeTemplate')!r} not found; speaker profile only")
            elif not (live(template.get("outline_llm"), LANGUAGE) and live(template.get("transcript_llm"), LANGUAGE)):
                unresolved.append(f"cast {cast['name']}: episode template has missing LLMs; speaker profile only")
            else:
                episode = "create"
        if action or episode:
            casts.append({"name": cast["name"], "speaker_profile": action, "episode_profile": episode,
                          "speakers": speakers})

    # Every other profile (an existing cast included) keeps its text; only broken model references
    # and voice ids Voxxy cannot speak are repaired. A profile with no voice_model inherits the default.
    rewriting = {c["name"] for c in casts if c["speaker_profile"]}
    default_is_vox = bool(defaults) or bool(model and current == model["id"])
    speakers_plan = []
    for profile in state["speaker_profiles"]:
        if profile["name"] in rewriting:
            continue
        change = {}
        voice_model = profile.get("voice_model")
        if voice_model and not live(voice_model, TTS):
            change["voice_model"] = vox
            on_vox = True
        elif voice_model:
            on_vox = bool(model and voice_model == model["id"])
        else:
            on_vox = default_is_vox
        speakers = profile.get("speakers", [])
        stale = [i for i, s in enumerate(speakers) if s.get("voice_model") and not live(s["voice_model"], TTS)]
        if stale:
            change["clear_overrides"] = [{"index": i, "speaker": speakers[i].get("name"),
                                          "voice_model": speakers[i]["voice_model"]} for i in stale]
        view = [dict(s, voice_model=None) if i in stale else s for i, s in enumerate(speakers)]
        try:
            mapping = map_voices(view, catalog, config.get("voicePools", {}), on_vox, model and model["id"])
        except InstallError as error:
            unresolved.append(f"speaker_profile {profile['name']}: {error}")
            continue
        if mapping:
            change["voices"] = [{"index": i, "speaker": speakers[i].get("name"), "from": speakers[i].get("voice_id"),
                                 "voice": v} for i, v in sorted(mapping.items())]
        if change:
            speakers_plan.append({"id": profile["id"], "name": profile["name"], **change})

    return {
        "credential": credential and {"id": credential["id"], "name": credential.get("name")},
        "create_credential": credential is None,
        "register_model": model is None,
        "defaults": defaults,
        "speaker_profiles": speakers_plan,
        "casts": casts,
        "unresolved": unresolved,
    }


def printable(plan: dict) -> dict:
    """Plan with placeholders spelled out and cast speaker text shortened."""
    def show(value):
        if value == {"vox": True}:
            return "<voxxy model>"
        if isinstance(value, dict):
            return {k: show(v) for k, v in value.items()}
        if isinstance(value, list):
            return [show(v) for v in value]
        return value
    out = show(plan)
    for cast in out["casts"]:
        cast["speakers"] = [f"{s['name']} ({s['voice_id']})" for s in cast["speakers"]]
    return out


# ---------------------------------------------------------------- instance I/O

def read_state(api: Api) -> dict:
    return {
        "credentials": api.get("/credentials"),
        "models": api.get("/models"),
        "defaults": api.get("/models/defaults"),
        "episode_profiles": api.get("/episode-profiles"),
        "speaker_profiles": api.get("/speaker-profiles"),
    }


def cast_briefing(cast: dict, template: dict) -> str:
    return cast.get("briefing") or (
        "Create an entertaining, in-character conversation about the provided content. Every speaker "
        "stays fully in character, with their own voice, catchphrases and worldview, and they react to "
        "each other. The facts, names and numbers from the content stay accurate; the jokes are in how "
        "they say it, never in what is true. "
        + (template.get("default_briefing") or ""))


def install(api: Api, config: dict, catalog: dict, personas: dict, key: str, force_default: bool,
            refresh_casts: bool, rotate: bool) -> dict:
    state = read_state(api)
    plan = plan_state(state, config, catalog, personas, force_default, refresh_casts)
    done = {"credential": None, "model": None, "defaults": {}, "speaker_profiles": [], "casts": [],
            "unresolved": plan["unresolved"]}
    if plan["create_credential"]:
        created = api.call("POST", "/credentials", {
            "name": config["credentialName"], "provider": PROVIDER, "modalities": [TTS],
            "api_key": key, "base_url": config["baseUrl"]})
        credential_id = created["id"]
        done["credential"] = "created " + credential_id
    else:
        credential_id = plan["credential"]["id"]
        if rotate:
            api.call("PUT", f"/credentials/{api.quoted(credential_id)}", {"api_key": key})
            done["credential"] = "rotated " + credential_id
        else:
            done["credential"] = "kept " + credential_id
    test = api.call("POST", f"/credentials/{api.quoted(credential_id)}/test")
    if not (isinstance(test, dict) and test.get("success")):
        raise InstallError(f"credential test failed: {str((test or {}).get('message', test))[:200]}"
                           + ("" if rotate else "; rerun with --rotate if the key changed"))
    if plan["register_model"]:
        api.call("POST", f"/credentials/{api.quoted(credential_id)}/register-models", {
            "models": [{"name": config["model"], "provider": PROVIDER, "model_type": TTS}]})
    models = api.get("/models")
    model = vox_model(models, credential_id, config["model"])
    if not model:  # register_models dedupes per provider, not per credential
        raise InstallError(f"{config['model']} is registered under another {PROVIDER} credential")
    done["model"] = model["id"]

    if plan["defaults"]:
        api.call("PUT", "/models/defaults", {"default_text_to_speech_model": model["id"]})
        done["defaults"] = {"default_text_to_speech_model": model["id"]}

    for change in plan["speaker_profiles"]:
        current = next(p for p in state["speaker_profiles"] if p["id"] == change["id"])
        speakers = [dict(s) for s in current["speakers"]]
        for item in change.get("clear_overrides", []):
            speakers[item["index"]].pop("voice_model", None)
        for item in change.get("voices", []):
            speakers[item["index"]]["voice_id"] = item["voice"]
        body = {"name": current["name"], "description": current.get("description") or "",
                "voice_model": model["id"] if "voice_model" in change else current.get("voice_model"),
                "speakers": speakers}
        api.call("PUT", f"/speaker-profiles/{api.quoted(change['id'])}", body)
        done["speaker_profiles"].append({"name": current["name"], "voice_model": body["voice_model"],
                                         "voices": change.get("voices", []),
                                         "cleared_overrides": change.get("clear_overrides", [])})

    template = next((p for p in state["episode_profiles"] if p["name"] == config.get("episodeTemplate")), None)
    for cast_plan in plan["casts"]:
        cast = next(c for c in config["casts"] if c["name"] == cast_plan["name"])
        body = {"name": cast["name"], "description": cast.get("description", ""), "voice_model": model["id"],
                "speakers": cast_plan["speakers"]}
        profile_id = next((p["id"] for p in state["speaker_profiles"] if p["name"] == cast["name"]), None)
        if cast_plan["speaker_profile"] == "create":
            profile_id = api.call("POST", "/speaker-profiles", body)["id"]
        elif cast_plan["speaker_profile"] == "update":
            api.call("PUT", f"/speaker-profiles/{api.quoted(profile_id)}", body)
        if cast_plan["episode_profile"] == "create":
            api.call("POST", "/episode-profiles", {
                "name": cast["name"], "description": cast.get("description", ""), "speaker_config": profile_id,
                "outline_llm": template["outline_llm"], "transcript_llm": template["transcript_llm"],
                "language": template.get("language") or "en-US",
                "default_briefing": cast_briefing(cast, template),
                "num_segments": cast.get("numSegments", template.get("num_segments") or 4),
                "max_tokens": template.get("max_tokens") or 8192})
        done["casts"].append({"name": cast["name"], "speaker_profile": cast_plan["speaker_profile"] or "kept",
                              "episode_profile": cast_plan["episode_profile"] or "kept"})

    after = plan_state(read_state(api), config, catalog, personas)
    if after["create_credential"] or after["register_model"] or after["defaults"] \
            or after["speaker_profiles"] or after["casts"]:
        raise InstallError("install did not converge; run check for details")
    return done


def clean(plan: dict) -> bool:
    return not (plan["create_credential"] or plan["register_model"] or plan["defaults"]
                or plan["speaker_profiles"] or plan["casts"])


def probe(api: Api, config: dict) -> dict:
    """Synthesize through Open Notebook's own TTS test (credential, base URL and model end to end)."""
    state = read_state(api)
    credential = find_credential(state["credentials"], config)
    model = vox_model(state["models"], credential and credential["id"], config["model"])
    if not model:
        return {"tts": "FAIL Voxxy model is not registered; run install"}
    result = api.call("POST", f"/models/{api.quoted(model['id'])}/test", timeout=300)
    return {"tts": "ok" if result.get("success") else "FAIL " + str(result.get("message"))[:200]}


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("plan", "install", "check", "probe"))
    parser.add_argument("--source", type=Path, default=HERE / "open-notebook.json")
    parser.add_argument("--api", help="Open Notebook API base (default: the source's apiBase)")
    parser.add_argument("--personas", type=Path, help="persona directory (default: the source's, repo-relative)")
    parser.add_argument("--force-default", action="store_true", help="make Voxxy the default TTS even over a live one")
    parser.add_argument("--refresh-casts", action="store_true", help="rewrite cast profiles that drifted from personas")
    parser.add_argument("--rotate", action="store_true", help="push the current API key into the credential")
    args = parser.parse_args(argv)
    try:
        config = source_config(args.source)
        if args.api:
            config["apiBase"] = args.api
        personas = load_personas(args.personas or REPO / config.get("personas", "plugins/voice-persona/personas"))
        password = read_secret(config["apiPasswordRef"]) if config.get("apiPasswordRef") else None
        api = Api(config["apiBase"], password)
        if args.action == "probe":
            results = probe(api, config)
            print(json.dumps(results, indent=1))
            return 0 if all(v == "ok" for v in results.values()) else 1
        key = read_secret(config["keyRef"])
        catalog = fetch_catalog(config, key)
        if args.action == "plan":
            plan = plan_state(read_state(api), config, catalog, personas, args.force_default, args.refresh_casts)
            print(json.dumps(printable(plan), indent=1))
            return 0
        if args.action == "check":
            plan = plan_state(read_state(api), config, catalog, personas)
            ok = clean(plan)
            print(json.dumps({"clean": ok, **printable(plan)}, indent=1))
            return 1 if not ok else 2 if plan["unresolved"] else 0
        done = install(api, config, catalog, personas, key, args.force_default, args.refresh_casts, args.rotate)
        print(json.dumps(done, indent=1))
        if done["unresolved"]:
            print("voxxy-open-notebook: installed, but some items are unresolved (see above)", file=sys.stderr)
            return 2
        return 0
    except InstallError as error:
        print(f"voxxy-open-notebook: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
