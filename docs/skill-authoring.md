# Skill Authoring Guide

How to write skills that trigger reliably and actually change agent behavior.
Distilled from Anthropic's official guidance, the Agent Skills specification and
published measurements (late 2026). Rules here are starting points; what a skill
actually does is settled by measuring it — see `evals.md`.

**Contents:** [What earns a skill its place](#what-earns-a-skill-its-place) ·
[Anatomy](#anatomy) · [Frontmatter](#frontmatter) ·
[The description](#the-description-is-the-activation-api) ·
[Body structure](#body-structure) ·
[One flow, one entry skill](#one-flow-one-entry-skill) ·
[Progressive disclosure](#progressive-disclosure) ·
[Scripts vs prose](#scripts-vs-prose) · [Gotchas](#gotchas-silent-failure-modes) ·
[Anti-patterns](#anti-patterns)

## What earns a skill its place

Type the request the way you would want to type it — one line — and look at what
comes back. A skill is worth building when that falls short, for either reason:

- **The agent does not know how.** It gets the task wrong, or does it worse than
  someone who knows the subject. The skill carries the method.
- **The agent does not know your way.** It gets the task right, but only once you
  spell everything out: your conventions, the steps, the format, where the
  result goes. The skill carries that brief, so the one line gets what the long
  prompt got. The model is no smarter for it; the request is shorter and the
  rules are applied every time, by everyone. That is a result worth shipping.

It is not worth building when the one-line request already gets the result —
that is restating defaults (see [Anti-patterns](#anti-patterns)).

The same test decides how the skill is measured: its quality cases are written
as that one line, never as the brief (`evals.md`).

## Anatomy

A skill is a **folder**, not a markdown file:

```
skills/<name>/
├── SKILL.md          # required — frontmatter + instructions, < 500 lines
├── evals/evals.json  # required here — trigger/quality cases, written FIRST
│   └── evidence.jsonl  # what was measured against a real agent, and on which content
├── scripts/          # deterministic helpers; code never enters context, only output
├── references/       # long docs loaded on demand — link ONE level deep only
└── assets/           # output templates
```

## Frontmatter

Only `name` and `description` are required. Rules the validator enforces:

| Field | Rule | Why |
| --- | --- | --- |
| `name` | kebab-case `^[a-z0-9]+(-[a-z0-9]+)*$`, ≤ 64 chars, **equals folder name**, no "claude"/"anthropic" | drives discovery and the `/slash-command` |
| `description` | **one physical line**, ≤ 1024 chars, third person | multi-line block scalars (`|`, `>`) have failed to load in some runtimes/versions, break naive frontmatter parsers, and bloat the catalog — this repo requires one line |

Useful optional fields: `argument-hint` (slash-command placeholder),
`disable-model-invocation: true` (side-effect skills: deploy, release — slash-only),
`user-invocable: false` (background knowledge, hidden from the `/` menu),
`allowed-tools` / `disallowed-tools` (least privilege; best-effort, not a security
boundary), `context: fork` + `agent` (+ `background: false` to wait for the result;
forked skills run in the background by default since 2.1.218), `model` / `effort`
(route mechanical skills cheaper), `hooks` (registered on invocation and kept for
the rest of the session). The portable spec is only `name`, `description`,
`license`, `compatibility`, `metadata`, `allowed-tools` — everything else is
Claude Code-specific and ignored elsewhere. Keep frontmatter under ~20 lines; nest extras under
`metadata:`. Portability is uneven: an unquoted `: ` in a value is rejected by one
runtime and silently dropped by another, and `allowed-tools` is honoured by few —
which is why the validator enforces a strict subset rather than "valid YAML". Reference bundled scripts/files via `${CLAUDE_SKILL_DIR}` (e.g.
`python3 "${CLAUDE_SKILL_DIR}/scripts/check.py"`) so paths resolve regardless of
the working directory or install location; `${CLAUDE_PROJECT_DIR}` for repo files.

## The description is the activation API

**First decide who invokes the skill — it changes every rule below.**

| Mode | Frontmatter | Who reaches it | What the description is for |
| --- | --- | --- | --- |
| **Model-invoked** (default) | *(nothing)* | the router, from the user's words | a router API: triggers, phrasings, exclusions |
| **User-invoked** | `disable-model-invocation: true` | the user typing `/name` | one line in a slash menu |

For a **user-invoked** skill nothing is ever routed, so trigger phrasings, negative
triggers and the 150–400 char floor are dead weight — write one verb-first line that
reads well in a `/` menu and stop. The most-installed community skill in the
ecosystem is exactly this: `grill-me` is *"A relentless interview to sharpen a plan
or design."*, 51 characters, and its whole body is one line delegating to an engine
skill. `make check` applies the router rules only to model-invoked skills, and
`make evals` skips user-invoked ones entirely (no router weighs them, so their
trigger cases have nothing to prove — their `quality` cases still do).

Everything from here to the end of this section is the **model-invoked** rule.

At session start the model sees **only** `name` + `description` (~30–100 tokens).
If the description doesn't match the user's words, the body might as well not exist.
Write it for an LM router, not a human. Formula:

> **[What it does] + [When to use it — realistic trigger phrasings] + [What it is NOT for]**

```yaml
description: Generates unit and integration tests for the current file. Use when the user asks to "write tests", "add test coverage", or "create a test file". Not for reviewing existing tests or fixing failing ones.
```

Rules of thumb (community-measured, directional):

- **150–400 chars** is the sweet spot; front-load trigger keywords in the first
  ~120 chars — Claude Code truncates the combined `description` + `when_to_use`
  listing text at 1,536 characters (code.claude.com/docs/en/skills).
- 3–5 intent-verb synonyms (write/draft/create/generate) and the concrete **output
  type** — the single highest-leverage word against false positives.
- Quote terse real phrasings users actually type: "fix the build", "tests failing".
- **How pushy?** The guidance conflicts: Anthropic's own advice is to lean pushy
  because models under-trigger; others find pushy descriptions turn greedy and
  fire on tasks the skill cannot do. Do not pick a side — measure missed and false
  triggers separately (`evals.md`), fix what the numbers show, and stop after one
  good rewrite: further rounds have measured inside the noise.
- State *when to use it*, never *how it works*. A description that summarizes the
  steps gets followed as if it were the skill, and the body is skipped.
- Add a negative trigger (`Not for …`) with 2–3 short noun phrases when a sibling
  skill shares keywords. Needing more than ~5 exclusions means the scope is too
  broad — split the skill.
- Skills that duplicate Claude's native competence (git commits, generic "code
  review") fail to trigger ~half the time; skills for novel domains trigger
  near-perfectly. Encode what the model *gets wrong*, not what it already knows.

### The alias-over-engine pattern

When one capability wants both a memorable command *and* reuse by other skills,
split it in two rather than compromising:

- **the engine** — model-invoked, holds all the substance, routed normally, and
  callable by name from any other skill;
- **the alias** — user-invoked, a few lines, whose body just invokes the engine.

The user gets a verb they remember; the engine stays a single source of truth that
other skills compose with; and the two are validated under the rules that actually
apply to each. This is how `grill-me` (alias, 1 line of body) and `grilling`
(engine, 25 lines) are built. Do not duplicate the engine's content into the
alias — the point is that there is one copy.

## Body structure

**Target 25–150 lines; 500 is the hard ceiling, not the goal.** The most-installed
skills in the ecosystem are short: `grilling` 25 lines, `web-design-guidelines` 39,
`frontend-design` 51. Length past that belongs in `references/`, where it loads only
when the body asks for it.

Recommended order — aggressive H2/H3 structure, no long prose walls:

1. Purpose (one paragraph)
2. When to use / **when NOT to use** (anti-triggers — the highest-leverage section
   most authors skip)
3. Numbered workflow with concrete commands
4. Output spec (what done looks like)
5. Failure modes & gotchas (the highest-signal content — grown from real failures)
6. Pointers to `references/` and `scripts/`

Write instructions as imperatives to the agent. Move volatile, time-sensitive facts
out of the body (they decay). Support `$ARGUMENTS` if the skill takes slash args.

## One flow, one entry skill

One purpose per skill stays the rule. But when a repo's skills are the steps of
**one job** — each leaves something the next one needs — the user should not
have to know the order. Give the set an **entry skill**: one more skill that
runs the steps in order. The steps stay skills of their own, usable alone.

**Build one when all three hold:** the steps depend on each other in a fixed
order; someone asks for the end result in one line ("make the video"); and run
by hand, an agent skips a step, reorders them or calls it done early.
**Do not** put a router in front of skills that are alternatives or independent
tools: disjoint descriptions already route those, and a router in front of a
small catalog measured *worse* than none (83% against 90% in one test; in
another a broad router took three of its own specialists' requests). One level
only — an entry skill never runs another entry skill.

**Its description claims the whole job and nothing else.** The finished result,
the phrasings that ask for all of it, and "Not for one step (only the
storyboard, only the export) - use that step's skill". No list of the steps'
own trigger words, and no summary of the procedure: an agent given the
procedure in the description follows the summary and skips the body. The steps
give the whole job away in turn — above all the last one, which shares its
result's name ("Not for the finished video end to end").

**Its body is the order and the gates — the method stays in the steps.**

- First lines: the stop rule, and what happens after every step. A step's
  skill is added to the same conversation and nothing hands control back: the
  best-documented failure is a step that runs while the rest of the flow never
  does. So the rule is mechanical — "after each step, run the status script
  again and do what it says" — and it sits at the top, because after compaction
  only the start of a skill is re-attached. Keep the body short.
- One numbered line per step, with four parts: the skill that runs it (its name
  in backticks), what it leaves on disk, the gate that must pass before the
  next step (a command that exits 0, a file that exists), and what goes back to
  the user.
- How to run a step, once, in harness-neutral words: "load the skill by name
  with your harness's skill loader (Claude Code: the Skill tool). If the loader
  refuses it or the skill is not installed, stop and tell the user which skill
  it is — never read its file to get around a refusal, never improvise a step."
  A refusal is a decision (the step is manual-only), and a step's file read
  from outside loses its arguments and its own script folder. Only a harness
  with no loader at all reads the step's `SKILL.md` from its catalog, and runs
  that step's scripts from the step's own folder. The call
  syntax differs per harness (`/x`, `$x`, `@x`), and a slash name written in a
  body is prose, not a call. Say in words what the step gets (which file, which
  target): arguments do not travel between skills.
- State lives in files, never in the conversation. Ship a script that reads
  them and prints each gate's state and the next step, so a resumed or
  compacted session starts from the facts.
- Yield: a request for one step goes to that step's skill, and the entry skill
  stops driving.
- Stop and ask before anything irreversible or outward-facing, when a gate
  fails twice, and where the choice is the user's — and name those stops, each
  one. Everything else it does without asking: an entry skill with a vague
  "check with the user" rule stops before harmless steps and measured *worse*
  than its steps alone (2 of 5 runs against 5 of 5). Say "not done" with the
  open gate; a defect goes back to the step that owns it, and every later gate
  runs again.

**The steps do not know they are steps.** A skill cannot see who called it, so
a step never mentions the entry skill and needs no "pipeline mode". A step must
stay model-invocable: another skill cannot load one marked
`disable-model-invocation: true` (the harness refuses the call). A step that has
to stay manual — a deploy — is where the entry skill stops and tells the user
what to type. Do not set `context: fork` on the entry skill: a forked skill does
not see the conversation. The entry skill itself is model-invoked like any
other; make it manual-only (`/name`) only when starting the job is costly or
has side effects — then nothing routes it, and nobody's one-line request
starts it.

**Declare it, then measure it.** `"orchestrates": ["step-a", "step-b"]` in the
entry skill's `evals.json` (the file the validator and the harness already
read) makes `make check` verify what a machine can — the steps exist, another
skill can load them, the body names each in the declared order — and the
harness measure the entry
skill with its steps installed (`evals.md`). If the repo's skills pass the
whole-job case without it, the steps already chain: drop it and say so. If
both arms fail, nothing was shown: fix the case first.

## Progressive disclosure

Three tiers: (1) name+description always resident; (2) body loads on invocation —
keep **under 500 lines**; (3) `references/` read only when the body directs, and
`scripts/` executed via Bash so their source never enters context. Link references
**one level deep only** — reference-to-reference chains get partially read. Give any
reference over 100 lines a table of contents so a partial read reveals its scope.
**Name every bundled file in the body, and say when to open it**: agents do not
prefetch, and in one test a linked reference was read in 16 of 16 runs while an
unmentioned one was read in 0 of 4. `make check` errors on a named file that is
missing and warns on a shipped one nothing names.
After context compaction each skill gets at most ~5k tokens re-attached — oversized
bodies get truncated mid-instruction.

## Scripts vs prose

Prose for judgment; **scripts for anything deterministic or fragile** (validation,
parsing, scaffolding, API calls). Scripts must exit non-zero on failure and print
machine-readable errors — that's what lets the agent self-correct. Pin every
downloaded dependency; a skill that runs `uvx`/`npx` unpinned is a supply-chain hole.

## Gotchas (silent failure modes)

1. **Multi-line description** (`description: >` / `|`, often introduced by a
   Markdown formatter) → has silently failed to load in some runtimes/versions and
   breaks naive Agent Skills parsers. Single line, always.
2. Missing opening `---` on line 1, or a missing closing `---` → frontmatter parsed
   as body (or body parsed as YAML). No error is shown.
3. Tabs, unquoted colons, angle brackets in frontmatter break parsing.
4. `name` ≠ folder name → discovery and `/name` break.
5. Trigger theft: two skills with overlapping descriptions — one silently wins.
   Make descriptions disjoint; `pdf-extract` + `pdf-create`, never `pdf` +
   `pdf-tools`. A router is not the fix for a small set
   ([One flow, one entry skill](#one-flow-one-entry-skill)).
6. Model upgrades shift trigger behavior — re-run trigger evals after each release.
7. Headless behaviour changes between harness versions: older Claude Code did not
   auto-trigger skills under `claude -p`, current versions do. Never assume either —
   the live harness proves its detector on a known load before every batch.
8. An `allowed-tools` empty list means deny-all; a missing field inherits everything.

## Anti-patterns

- **Persona skills** ("you are a world-class engineer") — prompt sludge; delete.
- Mega-skills covering a whole domain — 2–3 focused skills beat one comprehensive
  one, measurably. A flow gets an entry skill over its steps, not one big skill.
- A step marked manual-only that an entry skill is supposed to run — it never
  loads; and an entry skill whose description lists its steps' keywords — it
  takes their requests.
- Restating what a one-line request already gets — zero delta, pure context tax.
- LLM-generated context files shipped unreviewed — measured to *hurt* success.
- A skill written in one pass and never run against an agent — as a class these
  scored below having no skill at all. Measure it against a no-skill baseline.
- "Improving" a working skill with no failing case to aim at — unguided rewrites
  drift toward what the model would have written anyway and drop the expert
  detail that was the point. Reproduce the failure first (`evals.md`).
- More than ~10 skills installed without a pruning audit — the shared description
  budget silently drops the rest.

**A good skill is a scar, not a resume**: it encodes the fix for a specific,
repeatable failure you have actually observed — the agent getting it wrong, or
the brief you had to type out again to get it right.
