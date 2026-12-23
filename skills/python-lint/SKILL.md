---
name: python-lint
description: Sets up and tunes Ruff linting and formatting for a Python package and answers questions about it — pyproject [tool.ruff] rule selection, a strict profile with complexity limits, Black/Flake8/isort migration — and fixes lint or format failures. Use when the user says 'set up linting', 'add ruff', 'make the linter strict', 'fix lint errors', 'configure the formatter', however short the question (which rules, per-file ignores, what Ruff replaces, adopting it in old code). Not for type errors, pre-commit wiring, or CI workflows.
license: MIT
---

# python-lint

## Purpose

Configure Ruff as the single linter and formatter for a Python package — replacing
Black, Flake8 (+ plugins), isort, and pyupgrade — with an explicit rule set in
`pyproject.toml`, then drive `ruff check` and `ruff format --check` to a clean exit.
Covers fresh setup, migration from the legacy stack, rule tuning, and fixing lint or
format failures. Every command below runs in the user's package repository.

## When NOT to use

- **Type errors / mypy / pyright / ty** — Ruff performs no type inference; `ANN`
  rules only police annotation *style*. The python-typing skill, if installed,
  owns this.
- **Pre-commit wiring** (`.pre-commit-config.yaml`, hook rev pinning, staged-file
  runs) — the python-precommit skill. This skill only defines what Ruff should do.
- **CI workflow YAML** (GitHub Actions jobs, matrices, caching) — the python-ci
  skill. This skill supplies the commands a CI job should run, not the workflow.
- **Formatting YAML / JSON / TOML / Markdown prose** — Ruff formats Python
  (including, since 0.16, Python code fences inside Markdown) and nothing else,
  by deliberate maintainer decision
  ([astral-sh/ruff#10738](https://github.com/astral-sh/ruff/issues/10738));
  the python-precommit skill covers non-Python files.
- **Running Ruff automatically on agent edits** (Claude Code hooks) — the
  agent-guardrails skill.
- **Unused or missing dependencies, layer contracts, dead-code reports** — the
  python-project-lint skill. Ruff sees one file at a time.

## Workflow

### 1. Inspect before touching anything

```bash
ls .flake8 .isort.cfg setup.cfg tox.ini ruff.toml .ruff.toml 2>/dev/null
grep -nE '^\[tool\.(ruff|black|isort)|^\[flake8\]|^\[isort\]' pyproject.toml setup.cfg tox.ini 2>/dev/null
grep -n 'requires-python' pyproject.toml
```

Pick the path: fresh setup (steps 2–3), migration off Black/Flake8/isort (step 5),
tuning an existing config (step 4), or fixing a red lint gate (step 6).

### 2. Install a pinned Ruff

```bash
uv add --dev "ruff==0.17.8"        # example pin — check the latest release and pin that
# one-off, no project change:
uvx --from 'ruff==0.17.8' ruff check .
```

No-uv fallback (once, applies to every command below): `python -m pip install
'ruff==0.17.8'` and drop the `uv run` prefix.

Why pin — formatter output and the rule catalog change between minor releases:
0.15 shipped a "2026 style guide" that changed lambda and empty-line formatting
([astral.sh/blog/ruff-v0.15.0](https://astral.sh/blog/ruff-v0.15.0)), and 0.16
(2026-07-23) grew the **default** rule set from 59 to 413 rules while dropping 18
`E`/`F` codes from it, so an unconfigured repo's findings changed overnight
([astral.sh/blog/ruff-v0.16.0](https://astral.sh/blog/ruff-v0.16.0)). An unpinned
Ruff makes local, teammate, and CI runs disagree — the top reported lint-workflow
failure. Optionally enforce the pin in config with
`required-version = "==0.17.8"` under `[tool.ruff]`. Note that `uv format`
(experimental since uv 0.8.13) picks its own Ruff version, which can differ from
the project's pin — keep `ruff` in dev dependencies as the source of truth and
treat `uv format` as a convenience wrapper.

### 3. Write the config (fresh setup)

All Ruff config lives in `pyproject.toml`. Keep exactly one config file — a
`ruff.toml` next to a `[tool.ruff]` section is a recipe for confusion. Starter:

```toml
[tool.ruff]
required-version = "==0.17.8"     # a different Ruff refuses to run
target-version = "py311"          # lowest Python you support; gates UP rewrites
line-length = 88
force-exclude = true              # excludes hold even when files are passed by path
extend-exclude = ["migrations", ".claude"]   # generated code; agent hook scripts

[tool.ruff.lint]
select = [
    "E", "W", "F", "I", "N", "UP",                      # style, pyflakes, imports, naming, pyupgrade
    "B", "A", "C4", "SIM", "RUF", "PL", "FURB", "PIE",  # likely bugs and needless complexity
    "RET", "RSE", "TRY", "BLE", "LOG", "G", "PERF",     # returns, exceptions, logging, performance
    "ASYNC", "DTZ", "S",                                # async misuse, naive datetimes, security
    "C90", "ARG", "SLF", "ERA", "T10", "T20", "FBT",    # complexity, dead args/code, print, bool traps
    "TID", "TC", "ICN", "ISC", "INP", "PTH", "PT", "PGH", "FLY",
    "YTT", "EXE", "FA", "INT", "PYI", "D419",           # the rest of Ruff's own default families
]
ignore = ["E501", "W191"]         # line length and indentation are the formatter's job

[tool.ruff.lint.per-file-ignores]
"tests/**/*.py" = ["S101", "PLR2004", "ARG001", "SLF001", "FBT001", "INP001"]

[tool.ruff.lint.mccabe]
max-complexity = 10

[tool.ruff.lint.pylint]
max-args = 5
max-branches = 12
max-returns = 6
max-statements = 40               # the function-length limit Ruff has

[tool.ruff.lint.flake8-tidy-imports]
ban-relative-imports = "all"

[tool.ruff.lint.flake8-tidy-imports.banned-api]
"os.system".msg = "Use subprocess.run with an argv list."

[tool.ruff.lint.isort]
known-first-party = ["yourpackage"]

[tool.ruff.format]
quote-style = "double"
docstring-code-format = true      # formats Python snippets inside docstrings

[tool.complexipy]                 # uv add --dev complexipy; run: uv run complexipy
paths = ["src", "tests"]
max-complexity-allowed = 15       # cognitive complexity: how hard a function is to follow
```

This is the strict profile and the default for new code: 700 rules on Ruff 0.17.8,
a superset of Ruff's own 407 defaults. Non-obvious decisions baked into this block:

- **Never ship less than Ruff's defaults.** Since 0.16 an unconfigured Ruff enables
  about 400 rules across `B`, `UP`, `SIM`, `PL`, `ASYNC`, `DTZ` and more; a short
  hand-written `select` (`E`, `F`, `I`, `B`, …) *replaces* that set and silently
  turns most of it off. `select` here names every family the defaults draw from.
- **An explicit `select` plus a pinned version is what freezes the gate.** A prefix
  such as `"B"` still picks up rules added to that family on upgrade, so the pin
  and `required-version` matter as much as the list. Review the diff of
  `ruff check --show-settings` when bumping the pin.
- **Limits are the loosest this profile ships with** (complexity 10, 5 args, 40
  statements, cognitive complexity 15). Tighten per repo; never raise them to make a
  gate pass. Ruff counts branches and statements; **complexipy** adds the readability
  measure Ruff lacks: nested code scores higher than flat code with the same branches.
  On old code record a baseline with `complexipy --snapshot-create`.
- **`banned-api` (`TID251`) is the policy hook**: one line per call or import the
  project forbids, each with the replacement in `msg`.
- **`ignore = ["E501", "W191"]` whenever the formatter is enabled** — `ruff format`
  already wraps at `line-length` and owns indentation; linting them too
  double-reports on lines the formatter cannot break (URLs, long strings).
- **`target-version` gates `UP` (pyupgrade) rewrites.** If unset, Ruff falls back
  to `project.requires-python`; if that is also absent it assumes py311 (0.17),
  and autofixes can emit syntax that crashes older supported runtimes.
- Avoid `select = ["ALL"]` — it silently enables every new rule family on every
  Ruff upgrade and needs a long conflict `ignore` list
  ([docs.astral.sh/ruff/linter/](https://docs.astral.sh/ruff/linter/)).
- The opinionated line is `C90 … FBT` plus `INP`/`PTH`. If the team rejects one,
  remove that prefix and say so in the report; do not thin the bug, async,
  datetime or security families. Legacy codebase → adopt in tiers
  (`references/migration.md`), keeping this block as the target.

Deeper rule catalog, what still needs another tool, tier strategy, and sub-table options (isort, pydocstyle,
bugbear): `references/rule-selection.md`.

### 4. Tune an existing config

- Noise in one area (tests, scripts, notebooks) → scope it with
  `[tool.ruff.lint.per-file-ignores]`; never delete the rule from `select` globally
  because tests complain. Common: `"tests/**/*.py" = ["S101", "PLR2004"]`,
  `"scripts/*" = ["T201"]`.
- A single intentional violation → `# noqa: <CODE>` with the specific code and a
  short reason. Bare `# noqa` hides every rule on the line.
- Codes from non-Ruff tools in `# noqa` comments (custom Flake8 plugin) →
  declare `external = ["XX"]` in `[tool.ruff.lint]`, or `RUF100` strips those
  comments on the next `--fix`.
- Below the step-3 profile? Widen toward it one prefix at a time, run
  `uv run ruff check .` after each addition, and fix or scope before adding more.
- Project policy ("never call X", "import Y only from Z") → a `banned-api` entry
  (`TID251`), not a review comment.
- Sanity-check the result: `python3 "${CLAUDE_SKILL_DIR}/scripts/check_ruff_config.py" --root .`
  (read-only; flags E501 double-reporting, `ALL`, formatter-conflicting rules,
  leftover legacy configs, missing target-version; `--floor` also fails a config
  below Ruff's own default families plus `S`, `C90`, `TID` and the size limits — the
  opinionated prefixes of step 3 are yours to keep or drop and are not checked).

### 5. Migrate from Black / Flake8 / isort

Full mapping tables (commands, config keys, Flake8-plugin→prefix) and the
large-legacy-codebase strategy: `references/migration.md`. The sequence:

1. **Translate config first.** `[tool.black]` → `[tool.ruff]` + `[tool.ruff.format]`,
   `[tool.isort]`/`.isort.cfg` → `[tool.ruff.lint.isort]` (kebab-case keys),
   `.flake8` → `select`/`ignore`/`per-file-ignores`. Ruff never reads
   `[tool.black]` or `.flake8` — anything not translated is silently lost.
2. **Check plugin parity.** For each Flake8 plugin in use, confirm a Ruff prefix
   exists (table in the reference). A business-critical plugin with no equivalent
   → hybrid: keep Flake8 scoped to that plugin, add its codes to
   `external = [...]`.
3. **One-time cleanup as its own reviewed commit**, before any gate is switched:
   ```bash
   uv run ruff check . --fix && uv run ruff format .
   ```
   Review the diff — Ruff's formatter is close to Black on large codebases but not
   byte-identical; deviations are documented at
   [docs.astral.sh/ruff/formatter/black/](https://docs.astral.sh/ruff/formatter/black/).
   For a large reformat, record the commit in `.git-blame-ignore-revs`.
4. **Retire the old stack in the same PR**: remove black/flake8/isort (and their
   plugins) from dev dependencies; delete `.flake8`, `.isort.cfg`, `[tool.black]`,
   `[tool.isort]`. Two active formatters will fight over the same lines
   ([astral-sh/ruff#1307](https://github.com/astral-sh/ruff/issues/1307)).
5. **Tell the user to repoint whatever invoked the old tools** — pre-commit hooks
   (python-precommit skill) and CI jobs (python-ci skill). Provide only the
   commands: `ruff check .` and `ruff format --check .`.

An existing Black+Flake8 setup that works and hurts nobody is a valid reason to
not migrate — churn has cost. Migrate when there is friction (speed, config
sprawl, plugin abandonment), not for fashion.

### 6. Fix lint / format failures

```bash
uv run ruff check . --fix    # 1. autofix what's safe
uv run ruff format .         # 2. THEN format — fixes can leave code needing reformat
uv run ruff check .          # 3. see what's left; --fix only applies the safe fixes
```

Order matters: `--fix` rewrites imports/comprehensions that then need reformatting.
For what remains:

- Fix the code. Reach for suppressions only when the violation is intentional, and
  then the narrowest one: specific `# noqa: <CODE>` > per-file-ignores > global
  `ignore`. Never make a red gate green by deleting rules from `select`.
- A finding that went quiet is not a fixed bug. `except Exception: log(...)` clears
  `S110`/`SIM105`, a `suppress()` or a narrower `except` clears `BLE001`, and the error
  is still swallowed. Before editing a rule about exceptions, resources or async, state
  what must happen on the failing path (propagate, retry, convert); afterwards run a
  test that takes that path. Ruff and the happy-path suite both pass either way.
- "Safe" is the rule author's label, not a proof. Read `uv run ruff check . --diff`
  before a bulk `--fix`, and run the tests after it.
- Some fixes are deliberately held back as unsafe (could change behavior). Review
  them explicitly with `uv run ruff check . --fix --unsafe-fixes --diff` before
  applying.
- In GitHub Actions logs, `uv run ruff check . --output-format=github` emits
  file/line annotations on the PR (the workflow YAML itself is python-ci
  territory).

### 7. Verify done

```bash
uv run ruff check . && uv run ruff format --check . && uv run complexipy && echo LINT-OK
python3 "${CLAUDE_SKILL_DIR}/scripts/check_ruff_config.py" --root . --floor
```

### 8. Make it binding

A limit nobody is stopped by is a suggestion. When the task is to set up or tighten
linting, finish with the `agent-guardrails` skill (hooks that hold a coding agent to
these limits on every edit, before it finishes and before it commits) and
`python-precommit` (the same checks for everyone who commits), unless the user said
no. Not installed → name them in the report. A plain "fix these lint errors" task
stops at step 7.

## Output spec

Done means all of:

- `pyproject.toml` has `[tool.ruff]` with an explicit `select` no narrower than
  Ruff's defaults (the step-3 profile unless the user chose less), complexity
  limits, `E501` ignored while the formatter is in use, and a resolved
  `target-version` (or `requires-python`).
- Ruff pinned in dev dependencies and `required-version` in config.
- `uv run ruff check .`, `uv run ruff format --check .` and `uv run complexipy` exit 0.
- No leftover `.flake8` / `.isort.cfg` / `[tool.black]` / `[tool.isort]`, and no
  black/flake8/isort in dev dependencies (unless the documented hybrid pattern).
- Migrations: the mechanical reformat isolated in its own commit; suppressions
  carry rule codes and reasons.
- `scripts/check_ruff_config.py` reports 0 errors.

## Failure modes & gotchas

| Symptom | Cause | Fix |
| --- | --- | --- |
| Ruff installed but finds too little (pre-0.16) or floods CI after an upgrade (0.16+) | Running on the default rule set, which changed from `E`+`F` to about 400 rules in 0.16 | Write an explicit `select` (step 3) and pin the version |
| Ruff configured but misses async, datetime or security bugs an unconfigured Ruff would catch | A short `select` replaced the defaults | Use the step-3 profile; `check_ruff_config.py --floor` flags the gap |
| E501 violations the formatter refuses to fix | Linter and formatter both own line length | `ignore = ["E501"]`; the formatter wraps what it can |
| Routine Ruff upgrade suddenly fails checks | `select = ["ALL"]` auto-enables new rules | Explicit `select`; pin the Ruff version |
| Formatter and linter fight (commas, quotes, indentation) | `COM812`/`COM819`, `Q000`–`Q004`, `D203`/`D206`/`D300`, `W191`, `E111`/`E114`/`E117` (and `ISC002` without `ISC001` + `allow-multiline = false`) conflict with `ruff format` | Drop them from `select`/add to `ignore` — see [conflicting rules](https://docs.astral.sh/ruff/formatter/#conflicting-lint-rules) |
| `--fix` deletes `# noqa: XY123` comments | `RUF100` treats unknown codes as unused suppressions | `external = ["XY"]` in `[tool.ruff.lint]` |
| Autofix emits syntax that breaks the oldest supported Python | No `target-version` / `requires-python` → py311 assumed (py310 before 0.17) | Set `target-version` to the real minimum |
| Excluded files still linted when paths are passed one-by-one | Explicit file args bypass `exclude` ([ruff#9585](https://github.com/astral-sh/ruff/issues/9585)) | `force-exclude = true` (in the step-3 profile), which makes `exclude` hold for explicit paths too; hook-layer wiring belongs to python-precommit |
| `ruff check --fix` looks done, CI still red | Only *safe* fixes auto-apply; the rest still report and the exit code stays non-zero | Read the remaining output; fix manually or review `--unsafe-fixes --diff` |
| Files keep flip-flopping between formats | Black (or an IDE Black plugin) still active alongside Ruff | One formatter only — remove Black, update editor settings |
| Old `.flake8` / `[tool.black]` settings "stopped working" | Ruff never reads them | Translate into `[tool.ruff]`, then delete the originals |
| Passes locally, fails elsewhere | Version drift across dev/CI/hooks | Same pinned version everywhere; `required-version` makes mismatch a hard error |
| Expected Ruff to format YAML/Markdown/TOML | Python-only by design; since 0.16 Python *code fences* in Markdown are formatted by default (opt out with `fmt: off` comments or `extend-exclude`) | python-precommit skill covers non-Python formatting; scope Prettier/mdformat so they do not fight Ruff on fenced Python |
| First CI run after adding Ruff fails hard | No local cleanup pass before wiring the gate | Run step 6 locally, commit, then gate |
| `ruff check` green but diffs look unformatted | Lint and format are separate concerns — `check` doesn't verify formatting | Always run both gates (step 7) |

## Bundled resources

- `references/rule-selection.md` — rules by defect class, rule-prefix→origin map,
  tiered adoption strategy, complexity limits, banned-API recipes, `select` vs `extend-select` vs `ALL` trade-offs, per-file-ignore
  conventions, isort/pydocstyle/bugbear sub-tables, fix-safety knobs.
- `references/migration.md` — old-command→Ruff mapping, Black/isort/Flake8 config
  key translation, Flake8-plugin→prefix table, custom-plugin hybrid, incremental
  adoption for large legacy codebases.
- `scripts/check_ruff_config.py` — read-only config sanity checker; exits non-zero
  on findings. Run `python3 "${CLAUDE_SKILL_DIR}/scripts/check_ruff_config.py" --root <repo>`
  (`--strict` to fail on warnings too, `--floor` to require the default families plus security, banned calls and size limits).
