# Voxxy voices for Open Notebook

`voxxy_open_notebook.py` makes Voxxy the podcast voice engine of an
[Open Notebook](https://github.com/lfnovo/open-notebook) instance (1.6 or later,
which has the credential API). It works with any Open Notebook that can reach a
Voxxy core serving the OpenAI-compatible speech API: `POST /v1/audio/speech` and
`GET /v1/audio/voices`.

```bash
python3 integrations/open-notebook/voxxy_open_notebook.py plan      # read-only: what install would change
python3 integrations/open-notebook/voxxy_open_notebook.py install   # apply it; safe to rerun; 2 = done but some items unresolved
python3 integrations/open-notebook/voxxy_open_notebook.py check     # 0 clean, 1 drift, 2 unresolved refs
python3 integrations/open-notebook/voxxy_open_notebook.py probe     # synthesize through Open Notebook's TTS test
```

`mise run integrate:open-notebook <action>` runs the same script. The instance and the Voxxy
deployment come from `open-notebook.json`. Point at another instance with
`--api http://host:5055/api`, or copy the source file and pass `--source`.

## What install does

1. Creates or keeps one `openai_compatible` credential, matched by name AND
   Voxxy base URL. The API key comes from `keyRef` (DeLoSecrets) at run time and
   is sent only to Voxxy and to Open Notebook, which stores it encrypted. The
   credential test has to pass before anything else is written.
2. Registers the TTS model `vox-local`. That model id makes Voxxy refuse its
   ElevenLabs fallback, so every clip comes from your own engine.
3. Sets the default text-to-speech slot, but only when it is unset or points at
   a model that no longer exists. Pass `--force-default` to take a live slot.
4. Repairs speaker profiles whose voice model is missing, by moving them onto
   Voxxy. Stock voice ids Voxxy does not serve (OpenAI `echo`/`nova`, Azure
   `en-US-AndrewNeural`, ...) are mapped by gender to the `voicePools` voices.
   Each speaker in a profile gets a different voice. A profile on another live
   TTS model is left alone. A profile with no voice model inherits the default TTS, so it
   is only re-voiced when that default is Voxxy. Per-speaker voice-model
   overrides that point at a deleted model are removed. Existing casts go
   through the same repair, so their text is kept.
5. Creates one speaker profile and one episode profile for each cast in the
   source. A cast's speakers are Voxxy voices that carry a persona. The speaker
   name, backstory and personality are built from the persona file
   (`plugins/voice-persona/personas/<persona>.md`: frontmatter, intro, speech
   tics, worldview), and the voice id is the Voxxy slug. The episode profile
   copies its LLMs from `episodeTemplate` and adds an in-character briefing.
   An existing cast is never rewritten unless you pass `--refresh-casts`, so
   edits made in the UI survive.

Open Notebook's podcast preflight rejects voice ids that are not in the TTS
model's voice list. Voxxy's `/v1/audio/voices` provides that list: every voice
that may speak (the consent gate applies), with gender and persona.

## Casts

The shipped source defines five casts: `voxxy_family_guy` (Peter, Brian and Meg),
`voxxy_rick_and_morty`, `voxxy_legends` (Carlin, Walken and Freeman),
`voxxy_kurzgesagt` (solo narrator) and `voxxy_wildcards` (Arnold, Dr. Steve Brule
and Marge). To add a cast, add an entry with 1-4 persona voices and run
`install`. Optional keys: `names` (`{"voice": "Speaker name"}`), `briefing` and
`numSegments`. A voice whose persona file is missing, or that Voxxy does not
serve, is reported under `unresolved` and nothing for that cast is created.

## Tests

```bash
python3 -m unittest integrations/open-notebook/test_voxxy_open_notebook.py
```
