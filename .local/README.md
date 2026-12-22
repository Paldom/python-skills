# .local/ — private working area (gitignored)

Everything here stays on your machine: it is never part of the published repo.

- `PROMPT.md` — the paste-ready `/goal` command that drives an agent session in
  this repo. Created by the scaffolder and personal to you — there is no
  committed copy, so keep it (or your edits to it) safe on this machine.
- `notes.md`, drafts, anything half-baked or with licensing doubts.

## Where research goes

- **With a brain** (`BRAIN.md` in this folder is the sign: the project was
  scaffolded with brainkit, or skillskit's `attach_brain.py` gave it one): into
  the brainkit workspace, not here — `brainkit --workspace <name> ingest <run>`,
  `researchkit "<topic>" --brain <name>`, or copy notes, transcripts and PDFs
  into the workspace's `drop/` folder (`~/brains/<name>/drop/` by default).
  Everything in a brain is private until you open it; the workspace's
  `README.md` says how, and `BRAIN.md` tells a session how to ask.
- **Without one**: into `sources/` here — research dumps, reference
  implementations, API docs, transcripts.

Either way, if a fact becomes load-bearing for a skill, move a cleaned version
into the skill's `references/` (committed), with its public source — skills must
work for people who have neither your brain nor your `.local/`.
