# Regional accent voices

For anyone who wants their own regional accent cloned. First tested on Bahamian English, 2026-12-28.

1. Send the speaker the kit in `docs/own-voice-kit/index.html` (publish it with `publish.py --share`).
2. Cut a 10-15 s clip with its exact transcript (`voxxy voice candidates FILE`). Prefer the unscripted part.
3. For a demo, send the clip per request (`reference_audio_b64`, `prompt_text`, `require_reference: true`,
   `engines: ["voxcpm"]`). Nothing gets registered. Check that `X-Vox-Engine` is `voxcpm`.
4. Have someone with that accent listen. No machine score settles whether an accent is right.

## Bahamian test, 2026-12-28

Two openly licensed speakers, four lines each, voxcpm 2.0.3, seed 7. Similarity is ECAPA cosine against
60 s of the same speaker that was not in the clip. The real reference clips scored 0.89 and 0.90.

| Speaker | With transcript | Without transcript |
|---|---|---|
| Man, audiobook (archive.org `tings03junkanoo`, drew Roberts, CC BY-SA 4.0) | 0.760 | 0.754 |
| Woman, interview (YouTube `XOPlRToBnRQ`, ITU, CC BY) | 0.748 | 0.757 |

- Words were correct on every line apart from spelling. Broad phrasing was not always kept: "you good to go"
  was usually transcribed as "you're good to go".
- The transcript made no measurable difference here (0.03 is noise).
- `Jzuluaga/accent-id-commonaccent_ecapa` as an accent check: its Caribbean class (`bermuda`) ranked 2nd or 3rd
  on all the woman's real speech, and 2nd on three of her four clones with a transcript, but the US score was
  higher in her clones. It missed the man's real accent completely, so it proves nothing about his clones.
- Asking Voice Design for "a natural Bahamian accent" ranked `bermuda` 4th to 16th of 16. Use a real clip.
- An open audio license is not the speaker's consent to a voice clone. Keep these tests internal.

## If a short clip is not enough

VoxCPM2 supports LoRA fine-tuning. The docs suggest 5-50 clips of 3-30 s for one speaker and about 20 GB of
VRAM at the default batch size. `engines/voxcpm/engine/synth.py` loads only the base model, so per-voice
LoRA loading would have to be built first.
