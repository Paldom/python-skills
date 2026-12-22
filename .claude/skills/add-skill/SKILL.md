---
name: add-skill
description: Authors or improves one Agent Skill via the eval-first workflow - scope a single purpose, write trigger evals, draft SKILL.md, validate, iterate. Use when the user asks to create, add, write, refine, or fix a skill ("add a skill for X", "improve triggering of Y"). Not for infrastructure work - hooks, CI, the validator, or docs.
argument-hint: <skill-name or idea>
# Side-effecting maintainer tool that writes a whole skill folder, invoked as
# /add-skill - exactly like its sibling publish-repo. Nothing routes it, so its
# trigger evals are waived (docs/evals.md).
disable-model-invocation: true
metadata:
  internal: true
---

# add-skill

Builds one production-quality skill in `skills/<name>/`, eval-first. Read
`docs/skill-authoring.md` and `docs/evals.md` once per session before starting;
they are the rulebook this workflow enforces. If invoked as `/add-skill <args>`,
treat `$ARGUMENTS` as the skill name or idea to scope in step 1.

## When NOT to use

- Creating a new skills *repository* → that happens outside this repo.
- Infrastructure work (hooks, CI, validator, docs) → plain editing, PR-level scrutiny.
- A "skill" that restates what a one-line request already gets → don't build it.
  A skill fixes something you observed: the agent getting the task wrong, or
  getting it right only from a long brief someone has to type out every time.

## Workflow

1. **Scope, and pick the invocation mode.** State in one sentence what the skill
   does and the concrete failure it fixes — one you can point at: a task the agent
   got wrong, or one it gets right only from a long brief the owner keeps
   retyping (then the skill carries that brief; `docs/skill-authoring.md`). Typed
   as the one-line request, that task becomes quality case #1. If the sentence needs
   "and", split into multiple skills and do them one at a time. When the pieces
   are the steps of one job, each feeding the next, build the steps and then one
   **entry skill** that runs them in order ("One flow, one entry skill" in
   `docs/skill-authoring.md`); alternatives get no router. Check `skills/` and the README catalog
   for overlap — near-neighbor descriptions steal each other's triggers; adjust scope
   or plan disjoint wording. Then decide *who invokes it*, because it changes the
   name, the description, and the eval set: **model-invoked** (default) or
   **user-invoked** (`disable-model-invocation: true` — the user types `/name`;
   correct for side-effecting skills and memorable commands). See the mode table and
   the alias-over-engine split in `docs/skill-authoring.md`.
2. **Gather.** Read `.local/` recursively — every subfolder and file is source
   material. If it holds `BRAIN.md`, the project has a private brain: use the
   exact commands in that note (they read as the public does, on purpose), and
   if they return nothing, ask the owner to open research — never drop the
   ceiling. Then research beyond it: web-search
   the topic for current facts, official docs, and prior art; verify anything
   load-bearing against primary sources, and cross-validate contested or
   high-stakes facts (external APIs, schemas, security claims) with /cross when
   available. Verified facts a skill depends on go into `skills/<name>/references/`
   as cleaned, tracked files with their public source URL — never cite a
   `.local/` or brain path from a skill, never copy private notes into one.
3. **Evals first.** Create `skills/<name>/evals/evals.json` per `docs/evals.md`:
   ≥8 `should_trigger` (vary formality, typos, terseness), ≥8 `should_not_trigger`
   (near-misses sharing keywords), 3–5 `quality` cases with plain-language
   `expected_behavior` assertions **and deterministic `checks`** on a
   task-specific result — never on a phrase the skill itself prints; add `files`
   when the task needs input. **Write each quality prompt as the one line a user
   would type**: what the skill supplies (conventions, steps, format, where the
   result goes) belongs in `checks`, never in the prompt — a prompt that spells
   it out gives it to the no-skill run too, and the skill measures as "no
   effect". A case without `checks` cannot be measured. If you
   can't write these, the scope is unclear — go back to step 1. For a **user-invoked** skill both trigger counts are waived —
   no router weighs its description — so write the `quality` cases only.
4. **Draft SKILL.md.** Frontmatter: `name` == folder name; `description` on a
   **single line**, third person. Model-invoked: `[what] + [use when …] + [not for
   …]`, 150–400 chars, trigger keywords in the first ~120. User-invoked: one
   verb-first line that reads well in a `/` menu. Body per the structure in
   `docs/skill-authoring.md`: purpose → when/when-not → numbered workflow → output
   spec → gotchas → pointers. Under 500 lines; deterministic steps as `scripts/`
   (non-zero exit on failure); long material as `references/` with a TOC.
5. **Validate.** `make check` must exit 0 — it runs the validator, then
   `scripts/run_evals.py`, which scores every trigger prompt against every sibling
   description and fails on no-overlap prompts, a sibling outranking the skill, or a
   near-duplicate description. The write-time hook already validated the file; fix
   every error and triage every warning. Fix the description it points at, never the
   evals.
6. **Measure against a real agent** — the step that decides whether the skill
   ships. One-pass skills that were never measured scored *below* no skill at all.
   It drives a logged-in `claude` CLI and spends quota — say so first:
   ```bash
   python3 scripts/live_evals.py holdout --skill <name>   # sealed routing set; never open it
   python3 scripts/live_evals.py route --skill <name>     # is it loaded when it should be?
   python3 scripts/live_evals.py lift --skill <name>      # does it beat no skill? (--allow-exec if it runs scripts)
   ```
   Skip `holdout` and `route` for a user-invoked skill. Act on the verdicts as
   `docs/evals.md` says: a `route FAIL` gets **one** description rewrite from what
   was missed or falsely triggered, then a re-measure; `lift HURTS` means fix the
   body or delete it; `NO_MEASURED_EFFECT` means: first check that the case
   prompts do not spell out what the skill supplies (then it was never tested —
   add the one-line request as a case); otherwise more trials, sharper checks, or
   the honest conclusion that the model did not need this skill. Results append to
   `skills/<name>/evals/evidence.jsonl` — leave it in the working tree.
7. **Register.** Add/update the skill's row in the README catalog table, add a
   `CHANGELOG.md` entry, and put the skill in exactly one `skills.sh.json`
   grouping (engaging one-sentence group descriptions — that file is the repo's
   skills.sh listing copy). The schema shape is `"groupings": [{"title": ...,
   "description": ..., "skills": [...]}]` — the schema rejects other keys
   (`groups`/`name`) and skills.sh silently ignores a non-conforming file;
   `make check` validates it. Re-check descriptions of sibling skills for new
   overlap. Do **not** commit or push — leave all changes for the owner to review.

## Improving an existing skill

Do not rewrite a working skill on a hunch — unguided rewrites lose the expert
detail that was the point. Add the prompt that went wrong to `evals.json`, make
**one** kind of edit (description *or* body), run
`python3 scripts/live_evals.py compare --skill <name>`, and keep the edit only on
`ACCEPT`; on `REJECT` undo the edit and keep the new case. The acceptance rule is
in `docs/evals.md`. The gate never commits, and neither do you.

## Output spec (Definition of Done)

- `skills/<name>/` with SKILL.md + evals/evals.json (+ scripts/references as needed)
- `make check` → 0 errors; README catalog + CHANGELOG updated
- Measured: a `route` and a `lift` record in `evals/evidence.jsonl` for this exact
  content — or a plain statement of which is missing and why
- A 3-line summary: purpose, trigger phrase examples, known limitations

## Gotchas

- Keep `description` on ONE physical line — multi-line values have failed to load
  in some runtimes and the validator blocks them; never work around the validator.
- Don't paste failed eval prompts verbatim into the description (overfitting);
  generalize the missing verb/noun instead.
- Over-triggering fix = add targeted "Not for …" noun phrases from the actual
  false-positive overlap; don't delete positive triggers.
- Evidence expires: it stops counting when the skill or its cases change, and
  after 30 days. `make release-check` is what `/publish-repo` runs.
