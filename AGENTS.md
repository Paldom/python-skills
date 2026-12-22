# AGENTS.md

Canonical agent instructions for this repository — `CLAUDE.md` simply imports this
file, so every agent (Claude Code, Copilot, Cursor, Codex, …) reads the same rules.

Agent Skills repository — skills live in `skills/<name>/` (one purpose per skill),
distributed via the plugin manifest in `.claude-plugin/`.

## Commands

- Validate everything (the only gate): `make check` — validator (frontmatter,
  evals, security rules, manifests), `make lint` (ruff), `make evals` (trigger
  scoring), then the self-checks
- Install the commit-time hooks once per clone: `make hooks`
- Validate one file: `python3 scripts/validate_skills.py --file skills/<name>/SKILL.md`
- Measure against a real agent (local only — needs a logged-in `claude`, spends
  quota, never runs in CI): `make live LIFT_ARGS=--allow-exec` (the outcome cases run commands,
  unsandboxed: read them first); what is measured and still current:
  `python3 scripts/live_evals.py status`; the publish gate: `make release-check`

## Non-negotiable conventions

- **Eval-first**: write `skills/<name>/evals/evals.json` before the SKILL.md body.
- **Measured, not assumed**: a skill is done when `scripts/live_evals.py` has
  recorded that it is loaded when it should be (`route`) and that it beats no skill
  (`lift`). An existing skill changes only through `compare` — reproduce the
  failure as a case, one kind of edit, keep it on `ACCEPT`. Never open the sealed
  holdout, never delete an eval case or an `evidence.jsonl` line to get a better
  verdict, never rerun a gate hoping for one.
- Frontmatter `description` is a **single line** (multi-line silently disables the
  skill), third person. Model-invoked skills add trigger phrasings and a "Not for …"
  exclusion; user-invoked ones (`disable-model-invocation: true`) are never routed,
  so they get one verb-first line and no trigger cases.
- `name` equals the folder name, kebab-case.
- Shipped Python is **stdlib-only**; ruff and pre-commit are dev tooling pinned in
  `requirements-dev.txt`. Fix a ruff finding at the line with a reason, never by
  dropping the rule. Never suppress a security finding to get green.
- SKILL.md bodies target 25–150 lines (< 500 is the hard ceiling); long material goes
  to `references/` (linked one level deep); deterministic steps go to `scripts/` with
  non-zero exit on failure.
- Skills that are the steps of one job get an **entry skill** over them
  (`docs/skill-authoring.md`, "One flow, one entry skill"): declared with
  `"orchestrates"` in its `evals.json`, steps never manual-only, measured
  against the steps without it. No router over skills that are alternatives.
- Every added/changed skill updates the README catalog table, `CHANGELOG.md`, and
  its `skills.sh.json` grouping.
- Publication to skills.sh happens ONLY via the bundled `/publish-repo` skill
  (slash-invoked, needs the owner's go-ahead) — never flip repo visibility ad hoc.
  Deployment model: docs/deploying.md.
- **Never run `git commit` or `git push`.** Leave every change in the working
  tree for the owner to review and commit. (The bash-guard hook enforces this
  for the agent's Bash tool; the server-side `main` ruleset is the real gate.)
- **Private context never enters this repo.** `.local/` is the gitignored
  personal area (only its README is committed) — read ALL of it recursively. If
  it holds `BRAIN.md`, the maintainer keeps the project's research in a private
  brain: that note has the only commands to read it with, and they read as the
  public does. Never query the brain any other way, and when it returns nothing,
  ask the maintainer — do not widen the query. Never commit private material,
  never cite its paths or note ids, never copy a note; a fact that matters goes
  into a skill's `references/` as cleaned text with its public source.

## Where things are

- Authoring rules: `docs/skill-authoring.md` · Eval methodology: `docs/evals.md`
- Live harness: `scripts/live_evals.py` (real agent; evidence in each skill's
  `evals/evidence.jsonl`, raw transcripts in the gitignored `.live-evals/`)
- Session goal prompt: `.local/PROMPT.md` — personal, created at scaffold time,
  never committed; if it is missing, ask the maintainer for their goal prompt.
- Hooks: `.claude/hooks/` (SKILL.md write-time validation, ruff on written
  Python, owner-only git guard, a Stop gate that runs `make check`) — wired in
  `.claude/settings.json`; changes to them get PR-level scrutiny.
- The `add-skill` skill (`.claude/skills/add-skill/`) walks the authoring
  workflow — prefer it over ad-hoc skill writing. The `publish-repo` skill
  (`.claude/skills/publish-repo/`) walks skills.sh deployment.
