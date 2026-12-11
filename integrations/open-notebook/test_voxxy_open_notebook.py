"""Unit tests for the Open Notebook installer (no network: an in-memory instance)."""
from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("von", HERE / "voxxy_open_notebook.py")
von = importlib.util.module_from_spec(spec)
spec.loader.exec_module(von)

BASE = "https://vox.example/v1"
CONFIG = {
    "credentialName": "Voxxy", "baseUrl": BASE, "keyRef": "op://V/x/credential", "apiBase": "http://on/api",
    "model": "vox-local", "voicePools": {"male": ["house-m1", "house-m2"], "female": ["house-f1", "house-f2"]},
    "episodeTemplate": "tech_discussion",
    "casts": [{"name": "voxxy_rm", "description": "Rick and Morty", "voices": ["rick", "morty"], "numSegments": 3}],
}
CATALOG = {v: {"id": v, "persona": p} for v, p in [
    ("house-m1", None), ("house-m2", None), ("house-f1", None), ("house-f2", None),
    ("rick", "rick-sanchez"), ("morty", "morty-smith"), ("bluey", None)]}
PERSONA = """---
name: {name}
voices: [{voice}]
description: {name} - a test persona.
---

# {name}

{name} is a character used in tests. Second sentence of the intro.

## Voice and speech tics

- Says "{voice}" a lot,
  across two lines.
- Second tic.

## Worldview

Everything is a test.
"""
PERSONAS = {slug: von.parse_persona(PERSONA.format(name=name, voice=voice))
            for slug, name, voice in [("rick-sanchez", "Rick Sanchez", "rick"), ("morty-smith", "Morty Smith", "morty")]}


def instance():
    return {
        "credentials": [{"id": "credential:gw", "name": "AutomaticAI", "provider": "openai_compatible",
                         "base_url": "https://api.example/v1"}],
        "models": [{"id": "model:llm", "name": "terra", "type": "language", "credential": "credential:gw"}],
        "defaults": {"default_text_to_speech_model": "model:gone"},
        "episode_profiles": [{"id": "episode_profile:t", "name": "tech_discussion", "speaker_config": "speaker_profile:t",
                              "outline_llm": "model:llm", "transcript_llm": "model:llm", "language": "en-US",
                              "default_briefing": "Template briefing.", "num_segments": 5, "max_tokens": 8192}],
        "speaker_profiles": [{"id": "speaker_profile:t", "name": "tech_experts", "description": "two experts",
                              "voice_model": "model:gone", "speakers": [
                                  {"name": "A", "voice_id": "en-US-AndrewNeural", "backstory": "b", "personality": "p"},
                                  {"name": "B", "voice_id": "en-US-BrianNeural", "backstory": "b", "personality": "p"}]},
                             {"id": "speaker_profile:s", "name": "solo", "voice_model": "model:gone", "speakers": [
                                 {"name": "S", "voice_id": "nova", "backstory": "b", "personality": "p"}]}],
    }


class FakeApi:
    """Just enough of the Open Notebook API for install()."""

    def __init__(self, state):
        self.state = state
        self.calls = []
        self.counter = 0

    def quoted(self, record_id):
        return record_id

    def new_id(self, table):
        self.counter += 1
        return f"{table}:n{self.counter}"

    def get(self, path):
        return self.call("GET", path)

    def call(self, method, path, body=None, timeout=120):
        self.calls.append((method, path))
        s = self.state
        table = {"/credentials": "credentials", "/models": "models", "/episode-profiles": "episode_profiles",
                 "/speaker-profiles": "speaker_profiles"}
        if method == "GET":
            return copy.deepcopy(s["defaults"] if path == "/models/defaults" else s[table[path]])
        if method == "POST" and path == "/credentials":
            record = {"id": self.new_id("credential"), "name": body["name"], "provider": body["provider"],
                      "base_url": body["base_url"]}
            s["credentials"].append(record)
            return record
        if method == "POST" and path.endswith("/test"):
            return {"success": True}
        if method == "POST" and path.endswith("/register-models"):
            credential = path.split("/")[2]
            for m in body["models"]:
                s["models"].append({"id": self.new_id("model"), "name": m["name"], "type": m["model_type"],
                                    "credential": credential})
            return {"created": len(body["models"]), "existing": 0}
        if method == "PUT" and path == "/models/defaults":
            s["defaults"].update(body)
            return s["defaults"]
        if method == "POST" and path in ("/speaker-profiles", "/episode-profiles"):
            record = {"id": self.new_id(table[path][:-1]), **body}
            s[table[path]].append(record)
            return record
        if method == "PUT" and path.startswith("/speaker-profiles/"):
            record = next(p for p in s["speaker_profiles"] if p["id"] == path.split("/", 2)[2])
            record.update(body)
            return record
        raise AssertionError(f"unexpected {method} {path}")


class PersonaTests(unittest.TestCase):
    def test_parse_reads_frontmatter_intro_and_wrapped_tics(self):
        persona = PERSONAS["rick-sanchez"]
        self.assertEqual(persona["name"], "Rick Sanchez")
        self.assertIn("character used in tests", persona["intro"])
        self.assertEqual(persona["tics"][0], 'Says "rick" a lot, across two lines.')
        self.assertEqual(persona["worldview"], "Everything is a test.")

    def test_cast_speaker_uses_persona_and_override_name(self):
        speaker = von.cast_speaker("rick", CATALOG["rick"], PERSONAS, None)
        self.assertEqual((speaker["name"], speaker["voice_id"]), ("Rick Sanchez", "rick"))
        self.assertIn("Second tic", speaker["personality"])
        self.assertEqual(von.cast_speaker("rick", CATALOG["rick"], PERSONAS, "Rick C-137")["name"], "Rick C-137")

    def test_voice_without_persona_is_refused(self):
        with self.assertRaises(von.InstallError):
            von.cast_speaker("bluey", CATALOG["bluey"], PERSONAS, None)

    def test_clip_ends_on_a_sentence(self):
        self.assertEqual(von.clip("Alpha beta gamma. Delta epsilon zeta eta.", 30), "Alpha beta gamma.")
        self.assertEqual(von.clip("One two. Three four five six seven.", 20), "One two. Three four…")


class NumberedPersonaTests(unittest.TestCase):
    def test_numbered_speech_rules_and_core_joke(self):
        text = """---
name: Dr. Test
voices: [t]
description: A test.
---

# Dr. Test

Intro line.

## The core joke

He is **confident** and wrong.

## Speech rules (apply these hard)

1. **Inject r's**, into
   words.
2. Catchphrases: "Check it out!"
"""
        persona = von.parse_persona(text)
        self.assertEqual(persona["tics"], ["Inject r's, into words.", 'Catchphrases: "Check it out!"'])
        self.assertEqual(persona["worldview"], "He is confident and wrong.")

    def test_every_shipped_persona_yields_speech_rules(self):
        for slug, persona in von.load_personas(von.REPO / "plugins/voice-persona/personas").items():
            with self.subTest(slug):
                self.assertTrue(persona["tics"] and persona["intro"] and persona["name"])


class VoiceMappingTests(unittest.TestCase):
    def test_stock_genders(self):
        self.assertEqual(von.stock_gender("echo"), "male")
        self.assertEqual(von.stock_gender("en-US-AvaMultilingualNeural"), "female")
        self.assertEqual(von.stock_gender("en-US-BrianNeural"), "male")
        self.assertIsNone(von.stock_gender("alloy"))

    def test_distinct_voices_borrow_the_other_pool(self):
        speakers = [{"name": n, "voice_id": v} for n, v in [("a", "echo"), ("b", "ash"), ("c", "onyx")]]
        mapping = von.map_voices(speakers, CATALOG, CONFIG["voicePools"])
        self.assertEqual(mapping, {0: "house-m1", 1: "house-m2", 2: "house-f1"})

    def test_served_voices_and_per_speaker_models_are_kept(self):
        speakers = [{"name": "a", "voice_id": "house-m1"}, {"name": "b", "voice_id": "echo", "voice_model": "model:x"},
                    {"name": "c", "voice_id": "echo"}]
        self.assertEqual(von.map_voices(speakers, CATALOG, CONFIG["voicePools"]), {2: "house-m2"})

    def test_speaker_overriding_to_voxxy_is_mapped_on_a_foreign_profile(self):
        speakers = [{"name": "a", "voice_id": "echo"}, {"name": "b", "voice_id": "echo", "voice_model": "model:vox"}]
        self.assertEqual(von.map_voices(speakers, CATALOG, CONFIG["voicePools"], False, "model:vox"), {1: "house-m1"})


class PlanTests(unittest.TestCase):
    def plan(self, state=None, **kw):
        return von.plan_state(state or instance(), CONFIG, CATALOG, PERSONAS, **kw)

    def test_fresh_instance_plan(self):
        plan = self.plan()
        self.assertTrue(plan["create_credential"] and plan["register_model"])
        self.assertIn("default_text_to_speech_model", plan["defaults"])
        tech = next(p for p in plan["speaker_profiles"] if p["name"] == "tech_experts")
        self.assertEqual([(v["speaker"], v["voice"]) for v in tech["voices"]], [("A", "house-m1"), ("B", "house-m2")])
        self.assertEqual(plan["casts"][0]["speaker_profile"], "create")
        self.assertEqual(plan["casts"][0]["episode_profile"], "create")
        self.assertEqual(plan["unresolved"], [])

    def test_live_operator_choices_are_kept(self):
        state = instance()
        state["models"].append({"id": "model:eleven", "name": "eleven", "type": "text_to_speech", "credential": "c:x"})
        state["defaults"]["default_text_to_speech_model"] = "model:eleven"
        state["speaker_profiles"][0]["voice_model"] = "model:eleven"
        plan = self.plan(state)
        self.assertEqual(plan["defaults"], {})
        self.assertNotIn("tech_experts", [p["name"] for p in plan["speaker_profiles"]])
        self.assertIn("default_text_to_speech_model", self.plan(state, force_default=True)["defaults"])

    def test_unset_profile_model_inheriting_a_live_default_is_kept(self):
        state = instance()
        state["models"].append({"id": "model:eleven", "name": "eleven", "type": "text_to_speech", "credential": "c:x"})
        state["defaults"]["default_text_to_speech_model"] = "model:eleven"
        state["speaker_profiles"][0]["voice_model"] = None
        self.assertNotIn("tech_experts", [p["name"] for p in self.plan(state)["speaker_profiles"]])
        state["defaults"]["default_text_to_speech_model"] = "model:gone"  # inherits a dead default -> Voxxy
        tech = next(p for p in self.plan(state)["speaker_profiles"] if p["name"] == "tech_experts")
        self.assertNotIn("voice_model", tech)  # still inherits; only the voices change
        self.assertEqual(len(tech["voices"]), 2)

    def test_stale_speaker_override_is_cleared_and_mapped(self):
        state = instance()
        state["speaker_profiles"][0]["speakers"][0]["voice_model"] = "model:deleted"
        tech = next(p for p in self.plan(state)["speaker_profiles"] if p["name"] == "tech_experts")
        self.assertEqual([c["index"] for c in tech["clear_overrides"]], [0])
        self.assertEqual([v["index"] for v in tech["voices"]], [0, 1])

    def test_foreign_named_voxxy_credential_fails_closed(self):
        state = instance()
        state["credentials"].append({"id": "credential:v", "name": "Other", "provider": "openai_compatible",
                                     "base_url": BASE + "/"})
        with self.assertRaises(von.InstallError):
            self.plan(state)

    def test_cast_with_unserved_voice_is_unresolved(self):
        catalog = {k: v for k, v in CATALOG.items() if k != "morty"}
        plan = von.plan_state(instance(), CONFIG, catalog, PERSONAS)
        self.assertEqual(plan["casts"], [])
        self.assertIn("morty", plan["unresolved"][0])

    def test_template_with_dead_llm_creates_speaker_profile_only(self):
        state = instance()
        state["episode_profiles"][0]["outline_llm"] = "model:gone"
        plan = self.plan(state)
        self.assertEqual((plan["casts"][0]["speaker_profile"], plan["casts"][0]["episode_profile"]), ("create", None))
        self.assertTrue(any("missing LLMs" in u for u in plan["unresolved"]))


class InstallTests(unittest.TestCase):
    def test_install_converges_and_is_idempotent(self):
        api = FakeApi(instance())
        done = von.install(api, CONFIG, CATALOG, PERSONAS, "key", False, False, False)
        model = done["model"]
        state = api.state
        self.assertEqual(state["defaults"]["default_text_to_speech_model"], model)
        tech = next(p for p in state["speaker_profiles"] if p["name"] == "tech_experts")
        self.assertEqual((tech["voice_model"], [s["voice_id"] for s in tech["speakers"]]),
                         (model, ["house-m1", "house-m2"]))
        self.assertEqual(tech["speakers"][0]["backstory"], "b")  # only voice ids change
        cast = next(p for p in state["speaker_profiles"] if p["name"] == "voxxy_rm")
        self.assertEqual([s["voice_id"] for s in cast["speakers"]], ["rick", "morty"])
        episode = next(p for p in state["episode_profiles"] if p["name"] == "voxxy_rm")
        self.assertEqual((episode["speaker_config"], episode["num_segments"], episode["outline_llm"]),
                         (cast["id"], 3, "model:llm"))
        self.assertIn("Template briefing.", episode["default_briefing"])
        self.assertTrue(von.clean(von.plan_state(state, CONFIG, CATALOG, PERSONAS)))
        writes = len([c for c in api.calls if c[0] != "GET"])
        again = von.install(api, CONFIG, CATALOG, PERSONAS, "key", False, False, False)
        self.assertTrue(again["credential"].startswith("kept"))
        writes_after = [c for c in api.calls if c[0] != "GET"][writes:]
        self.assertEqual([c for c in writes_after if not c[1].endswith("/test")], [])

    def test_duplicate_speaker_names_get_distinct_voices(self):
        state = instance()
        for speaker in state["speaker_profiles"][0]["speakers"]:
            speaker["name"] = "A"
        api = FakeApi(state)
        von.install(api, CONFIG, CATALOG, PERSONAS, "key", False, False, False)
        tech = next(p for p in api.state["speaker_profiles"] if p["name"] == "tech_experts")
        self.assertEqual([s["voice_id"] for s in tech["speakers"]], ["house-m1", "house-m2"])

    def test_stale_override_is_removed_on_install(self):
        state = instance()
        state["speaker_profiles"][0]["speakers"][1]["voice_model"] = "model:deleted"
        api = FakeApi(state)
        von.install(api, CONFIG, CATALOG, PERSONAS, "key", False, False, False)
        tech = next(p for p in api.state["speaker_profiles"] if p["name"] == "tech_experts")
        self.assertNotIn("voice_model", tech["speakers"][1])

    def test_broken_existing_cast_is_repaired_without_rewriting_its_text(self):
        api = FakeApi(instance())
        von.install(api, CONFIG, CATALOG, PERSONAS, "key", False, False, False)
        cast = next(p for p in api.state["speaker_profiles"] if p["name"] == "voxxy_rm")
        cast["voice_model"] = "model:deleted"
        cast["speakers"][0].update(voice_id="echo", personality="operator edit")
        plan = von.plan_state(api.state, CONFIG, CATALOG, PERSONAS)
        self.assertFalse(von.clean(plan))
        von.install(api, CONFIG, CATALOG, PERSONAS, "key", False, False, False)
        self.assertEqual(cast["speakers"][0]["personality"], "operator edit")
        self.assertIn(cast["speakers"][0]["voice_id"], CATALOG)
        self.assertNotEqual(cast["voice_model"], "model:deleted")

    def test_edited_cast_is_kept_until_refresh(self):
        api = FakeApi(instance())
        von.install(api, CONFIG, CATALOG, PERSONAS, "key", False, False, False)
        cast = next(p for p in api.state["speaker_profiles"] if p["name"] == "voxxy_rm")
        cast["speakers"][0]["personality"] = "operator edit"
        self.assertEqual(von.plan_state(api.state, CONFIG, CATALOG, PERSONAS)["casts"], [])
        plan = von.plan_state(api.state, CONFIG, CATALOG, PERSONAS, refresh_casts=True)
        self.assertEqual(plan["casts"][0]["speaker_profile"], "update")
        von.install(api, CONFIG, CATALOG, PERSONAS, "key", False, True, False)
        self.assertNotEqual(cast["speakers"][0]["personality"], "operator edit")


class SourceTests(unittest.TestCase):
    def test_shipped_source_is_valid(self):
        config = von.source_config(HERE / "open-notebook.json")
        self.assertTrue(config["keyRef"].startswith("op://"))

    def test_shipped_casts_resolve_against_repo_personas(self):
        config = von.source_config(HERE / "open-notebook.json")
        personas = von.load_personas(von.REPO / config["personas"])
        for cast in config["casts"]:
            for voice in cast["voices"]:
                owners = [slug for slug, p in personas.items() if voice in p["voices"]]
                self.assertEqual(len(owners), 1, f"{cast['name']}: {voice} -> {owners}")


if __name__ == "__main__":
    unittest.main()
