# Skill Evals

A skill is tested at three layers, and each answers a different question. Passing
one says nothing about the next.

| Layer | Question | Tool | Runs in CI |
| --- | --- | --- | --- |
| Static | Will every runtime load it, and is anything in it broken? | `make check` | yes |
| Routing | Does the description get it loaded when it should, and only then? | `scripts/live_evals.py route` | no — needs an agent |
| Outcome | Once loaded, does the same request get a better result than with no skill at all? | `scripts/live_evals.py lift` | no — needs an agent |

Why all three (published results, 2026): skills generated in one pass scored 8–11
points *below* having no skill, while human-curated ones raised pass rates from 34%
to 51% (SkillsBench, June); a shipped skill went uninvoked in 56% of cases (Vercel);
and wording-quality scores barely correlate with what a skill does at runtime. So
the static layer gates hard failures only, and the two claims that matter are
measured against a real agent and recorded.

Write the cases **before** the skill body. If you cannot, the scope is not
understood yet — that is a brief problem, not a skill problem.

## evals.json

`skills/<name>/evals/evals.json`:

```json
{
  "skill": "example-skill",
  "cases": [
    { "type": "should_trigger", "prompt": "can u add test coverage here" },
    { "type": "should_not_trigger", "prompt": "why is this test failing?" },
    {
      "type": "quality",
      "prompt": "add tests for the parser module",
      "files": { "src/parser.py": "def parse(text):\n    return text.split(',')\n" },
      "expected_behavior": ["creates a test file next to the code", "runs the tests"],
      "checks": [
        { "file_exists": "tests/test_parser.py" },
        { "file_regex": ["tests/test_parser.py", "def test_\\w+"] },
        { "command": ["python3", "-m", "pytest", "-q"] }
      ]
    }
  ]
}
```

- **≥ 8 `should_trigger`** — vary formality, typos, terseness; at least two never
  name the skill. Never paste one into the skill: a prompt the description quotes
  word for word tests string matching (`make check` warns).
- **≥ 8 `should_not_trigger`** — near-misses that share keywords but belong to a
  sibling skill or to no skill.
- **3–5 `quality` cases**, each with `expected_behavior` (what a reviewer looks
  for) and **`checks`** (what a machine grades). `files` seeds the workspace.
- **Write each quality `prompt` as the request you would actually type** —
  usually one line. Leave out whatever the skill is there to supply: the
  conventions, the steps, the output format, where the result goes. Both arms of
  the measurement get the same prompt, so a prompt that spells the brief out
  hands it to the no-skill arm as well: both pass, and the verdict reads "no
  effect" for a skill that was never tested. What the brief asks for belongs in
  `checks`, not in the prompt.

Both trigger counts are waived for **user-invoked** skills
(`disable-model-invocation: true`): nothing routes them. Their quality cases stay.

An **entry skill** — one that runs sibling skills in order
(`skill-authoring.md`) — declares them beside `cases`:
`"orchestrates": ["step-a", "step-b"]`. Its cases then test the set:

- `should_not_trigger`: a request for **each** single step, one per step at
  least. Those belong to the step's skill; and each step's own
  `should_not_trigger` carries the whole-job request. Routing is judged on the
  first skill a request loads, so a step the entry skill then runs does not
  count against the step.
- `quality`: the one-line whole-job request, with `checks` on what the **last**
  step leaves behind. A check only on the first step's output passes even when
  the flow stopped there, which is the failure this is for.

| Check | Passes when |
| --- | --- |
| `output_contains` / `output_not_contains` | the answer does / does not contain the text (case and spacing ignored) |
| `output_regex` | the answer matches |
| `file_exists` | the workspace has the file |
| `file_contains` / `file_regex` | `["path", "text or pattern"]` holds for that file |
| `command` | the argv list exits 0 in the workspace (needs `--allow-exec`) |

A case without `checks` cannot be graded and is skipped. **Check a task-specific
result, never a phrase the skill prints.** If a literal a case looks for — or a
pattern it matches the answer against — is satisfied by the skill's own text, the
case can pass by copying and earns no credit, even beside an honest check. In one
benchmark audit about 79% of the reported gain came from skills that contained
the scoring rule or the answer.

`files` and file checks name plain task files inside the workspace. Dot-directories
and `CLAUDE.md` / `AGENTS.md` are refused: a seeded `.claude/settings.json` would
run hooks on the machine doing the measuring, and a check on the installed skill
would pass by installation alone.

## Layer 1 — static: `make check`

Errors are limited to things that are broken for certain: frontmatter a strict
parser rejects, `name` ≠ folder, a multi-line description, a reference the body
names that is not in the folder, executable security patterns, malformed evals.
A bundled script or reference the body never names is a warning — agents do not
prefetch a skill's files, and an unnamed one is never opened.

`scripts/run_evals.py` (`make evals`) then scores every trigger prompt against
every description in the repo. It is a lexical proxy (TF-IDF, no model call), so it
catches only the mechanical failures:

| Check | Fails when |
| --- | --- |
| vocabulary overlap | a `should_trigger` prompt shares no words with the description |
| top-K rank | a sibling outranks the skill on the skill's own prompt |
| routing collision | two descriptions are near-duplicates (cosine ≥ 0.75; ≥ 0.50 warns) |
| negative aim | a `should_not_trigger` prompt matches better than every `should_trigger` one |
| rank-1 ratchet | the share of prompts ranking #1 falls below the floor in the `Makefile` |

## Layer 2 — routing: `live_evals.py route`

```bash
python3 scripts/live_evals.py holdout --skill <name>   # once: write the sealed set
python3 scripts/live_evals.py route --skill <name>
```

Each prompt runs 3 times; it "triggers" at a rate of ½ or more. What makes the
number mean something:

- **Only the harness's own load event counts** — a `Skill` call that succeeded.
  An answer that merely sounds right is the model's general ability.
- **The catalog is controlled and recorded.** Runs load project settings only, so
  the machine's personal skills and plugins stay out; the catalog is this repo's
  skills plus the harness's built-ins, and its fingerprint goes in the record.
  `--decoys <skills-dir>` adds the descriptions of a real crowd as competition.
- **No tool that can list or read files is allowed**, so the agent cannot find the
  skill by exploring — the fixture bug that made a skill "trigger" 10 of 10 times
  after its description was deleted.
- **Missed and false triggers are reported apart**, never as one score.
- **A broken run is not a non-trigger.** Errors are set aside; over 10% voids the
  batch. Every batch first proves the detector on a known load and a known miss.

**The sealed holdout.** `holdout` has a separate session write fresh prompts and
stores them outside the repo. Only its totals are ever printed. It exists because
the author of a description also reads its eval file: of 21 self-improved skills in
one study, 5 kept their gain on tasks they had not been tuned on. Do not open it
from a session that edits the skill. After five verdicts it is tuning data —
`holdout --rotate`.

Pass = loaded on ≥ 80% of the prompts it should, and on ≤ 10% of those it should
not, judged on the holdout. Without one the verdict says "train" and does not
count toward release.

Fixing what it finds — and then stopping: one good rewrite captures most of the
available gain; further rounds measured inside the noise.
- Under-triggering → add the verb or noun users actually type; quote a terse phrasing.
- Over-triggering → a "Not for …" clause built from the false positives' vocabulary.
- A sibling loaded instead (reported) → make the two descriptions disjoint.

## Layer 3 — outcome: `live_evals.py lift`

```bash
python3 scripts/live_evals.py lift --skill <name>             # add --allow-exec if it runs scripts
python3 scripts/live_evals.py lift --skill <name> --agent acpx:codex
```

Every graded case runs 5 times in each of two arms, each run in a fresh workspace:
**none** (the skill is not installed) and **forced** (the agent is told to use
it). Forcing keeps a routing problem from masquerading as a bad skill; `--natural`
adds a third arm that shows how often it loads unprompted. Only the final answer
is graded, not a draft on the way to it.

The baseline is a choice, and the record says which. By default the repo's other
skills are installed in both arms, so the answer is *what this skill adds to the
rest of the repo* — which can be nothing when a sibling carries the same rulebook.
`--bare` installs nothing else in either arm: *does it beat no skill at all*.
A skill can fail the first and pass the second; report both.

An entry skill is installed with the steps it declares in every arm that has
it. So the default asks *what the entry skill adds to the repo's skills without
it* — when both arms pass, the steps already chain and the entry skill can go;
when both fail, the case shows nothing. `--bare` asks *what the whole set adds
over nothing*: a result about the steps, which `status` never accepts as the
entry skill's evidence. That evidence goes stale when a step changes, and a
declared step that is missing or manual-only is reported, not skipped.

The request is the other half of the baseline: both arms get the case's prompt
word for word. Written as the one line a user would send, `HELPS` covers both
things a skill can be for (`skill-authoring.md`): a method the agent lacks, and a
brief the user would otherwise spell out every time. The second is not a lesser
result — a team that no longer pastes its rules into every request has gained
something — but only a short prompt can show it.

**No run is ever dropped to flatter the skill.** A run that never finishes is a
failure in whichever arm it happened. A forced run where the skill did not load is
a failure of the forced arm. A no-skill run that reached the skill anyway is a
*pass* for the baseline. Each doubtful run is scored against the skill, and when
more than a fifth of an arm is doubtful the batch is `INCONCLUSIVE` instead.
Fewer than 5 countable runs per arm cannot carry a verdict.

| Verdict | Meaning | Do |
| --- | --- | --- |
| `HELPS` | the whole 95% interval of (forced − none) is above zero | ship |
| `HURTS` | the whole interval is below zero | fix or delete — it makes users worse off |
| `NO_MEASURED_EFFECT` | the interval spans zero | read the case prompts first: if they spell out what the skill supplies, it was never tested — add the one-line request as a case. Otherwise more trials, sharper checks, or delete: a skill the model does not need is context tax |
| `UNMEASURED` | no gradable case | write `checks` |

It also lists bundled files no forced run opened — instructions nobody follows.

**There is no sandbox.** A run's working directory is a throwaway folder, but the
agent reads and writes with your permissions, and `--allow-exec` adds its shell
and every `command` check on top. Run it on eval files you have read. Never use
`--allow-exec` on a skill whose workflow reaches outside the workspace —
publishing, creating repositories, sending anything — unless its cases are written
as dry runs. Without the flag a skill that bundles scripts is refused rather than
measured with its hands tied.

**Other model families.** `--agent acpx:<agent>` runs the same comparison through
[acpx](https://github.com/openclaw/acpx) on Codex, Gemini, Grok, GLM and others. A
skill tuned on one model has collapsed on another, so measure a second family
before claiming it travels. Three limits apply there, and the record says so
(`controlled: false`):

- **No routing claim.** Those harnesses expose no load event, and a file read
  cannot be told from the agent exploring the folder. The forced arm therefore
  carries the skill text in the prompt.
- **Read-only.** Writes are refused, so only checks on the answer text are graded.
- **The baseline can leak.** Personal skills, session history and memory cannot be
  switched off from outside; in testing, one agent recovered a skill's output
  format from its own earlier sessions. A no-skill run seen going after the skill
  counts as a baseline pass, and the batch is inconclusive when that happens
  often. What goes unseen also pushes the measured lift toward zero, so `HELPS`
  there is conservative and `NO_MEASURED_EFFECT` may be the agent, not the skill.

## The record: `evals/evidence.jsonl`

Every run appends one line: the verdict, the digest of the skill as installed, the
digest of the eval file, the harness, its version, the model, and the catalog
fingerprint. It is append-only — a failed run that disappears is how "rerun until
green" becomes invisible. Raw transcripts stay in the gitignored `.live-evals/`.

```bash
python3 scripts/live_evals.py status      # what is measured, and what has gone stale
make release-check                        # make check + current, passing evidence for every skill
```

Evidence stops counting when the skill changes, when its eval cases change, when
a sibling's description changes (routing only — the competition is different), or
after 30 days: models and harnesses move, and a skill that helped can start
costing accuracy. `status` also checks *how* a record was made. A pass recorded
with the thresholds lowered, on an uncontrolled runner, on a holdout used more
than five times, or by rerunning unchanged content after it failed, does not count.

Two honest limits. A result is a claim about one model on one harness with one
catalog; say which when you describe a skill as validated. And the ledger is a
plain file in the working tree: it is evidence because a person reads it in the
diff, not because it cannot be edited. An agent must never write to it by hand.

## Changing a skill that already exists: `live_evals.py compare`

Rewriting a skill with nothing to check it against makes it worse — measured at
−14.6 points over 30 unguided rounds, mostly by dropping the expert detail the
model lacked. So an edit goes through a gate:

1. **Reproduce the failure as a case.** Add the prompt that went wrong to
   `evals.json`: a trigger case for a routing failure, a quality case with `checks`
   for an outcome failure.
2. **Make one kind of edit** — the frontmatter (in practice the description), or
   the body and its bundled files. Small enough to review.
3. `python3 scripts/live_evals.py compare --skill <name>` runs the committed
   version and the working tree side by side, interleaved, in the same
   environment. A description edit is measured on routing, a body edit on outcome
   with the skill forced — each can only move its own layer, so each is only
   credited there.
4. **A person reads the diff and merges or discards.** The gate never commits.

`ACCEPT` requires all of:

- one kind of edit, the invocation mode unchanged, and the static gate passing;
- no existing case removed, reworded or re-graded — a case is its prompt *and* its
  checks, so loosening a check counts — and no failing prompt pasted into the skill;
- every new case passing on the candidate;
- nothing worse: missed and false triggers each no higher, on the existing cases
  and on the sealed holdout, compared only where both versions were measured; no
  existing outcome case down by more than one run;
- a real improvement: a new case the committed version fails and the candidate
  passes **beyond chance** — crossing the threshold once happens a quarter of the
  time by luck, so a new trigger case is run nine times per version, where
  4/9 → 9/9 counts and 6/9 → 8/9 does not — or the sealed set moving by more than
  chance.

A description edit with no holdout, or one used more than five times, gets
`INSUFFICIENT_EVIDENCE`. An edit that fixes nothing reproducible is `REJECT`: noise.

## No harness in the repo?

`scripts/live_evals.py` ships with repos scaffolded by skillskit. Elsewhere, use
Anthropic's `skill-creator` if installed (scope it to *measure only*, confirm it
ran every case, and judge any description it proposes against your full case set),
or probe by hand: a fresh session per prompt, 3 runs each, and count a trigger
only when the session shows the skill being loaded. Record what you ran and on
which model. A hand probe certifies routing at best — say so.
