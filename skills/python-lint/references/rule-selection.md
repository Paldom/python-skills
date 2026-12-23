# Ruff rule selection and tuning

**Contents:** [How selection works](#how-selection-works) ·
[Rules by defect class](#rules-by-defect-class) ·
[What still needs another tool](#what-still-needs-another-tool) ·
[Rule prefix → origin map](#rule-prefix--origin-map) ·
[Tiered adoption strategy](#tiered-adoption-strategy) ·
[Per-file-ignores conventions](#per-file-ignores-conventions) ·
[Sub-table options](#sub-table-options) · [Fix safety](#fix-safety) ·
[Formatter-conflicting rules](#formatter-conflicting-rules) · [Sources](#sources)

## How selection works

- Ruff's default set changed in 0.16 (2026-07-23): from **only `E4`/`E7`/`E9` + `F`**
  to about 400 rules (407 in 0.17.8) drawn from `B`, `UP`, `SIM`, `PL`, `ASYNC`,
  `DTZ`, `PYI`, `FURB` and more — see https://docs.astral.sh/ruff/default-rules/.
  Print the exact set for the installed version with
  `ruff check --isolated --show-settings <file>`.
- Consequence: a short hand-written `select` is now **weaker than no config**. The
  SKILL.md step-3 profile selects every family the defaults draw from, plus more.
- `select` **replaces** the default set; `extend-select` **adds to** whatever the
  current basis is. Trade-off, both positions defensible:
  - `select` (Astral's documented lean, [docs.astral.sh/ruff/linter/](https://docs.astral.sh/ruff/linter/)) —
    the enabled set is fully explicit in one place; upgrades cannot silently
    change it.
  - `extend-select` (recommended by some guides, e.g. pydevtools) — builds on
    defaults, shorter config; but the effective set now depends on what the
    installed Ruff version considers default.
  Prefer `select` for packages with multiple contributors; the explicitness is
  worth the extra lines. Neither form freezes the gate alone: a prefix picks up
  rules added to its family, so pin Ruff and set `required-version`.
- `select = ["ALL"]` enables every rule **including ones added in future Ruff
  releases** — checks break on routine upgrades with rules nobody chose. Ruff
  auto-disables a few mutually-conflicting rules under `ALL` (e.g. D203/D211),
  but that does not make it stable. If a team insists on `ALL`, pair it with a
  hard-pinned Ruff version and an explicit `ignore` list, and treat every
  version bump as a config-review event.
- Precedence: CLI flags (`--select`) override `pyproject.toml`; the nearest
  `pyproject.toml`/`ruff.toml` up the directory tree from each file wins. One
  root config covers a whole monorepo — per-package differences go in
  `per-file-ignores` keyed by path, not per-package config files.

## Rules by defect class

What each part of the strict profile is there to catch. Use it to answer "why is
this on" and to decide what a team may drop.

| Defect class | Prefixes | Keep even on legacy code? |
| --- | --- | --- |
| Undefined names, unused code, broken syntax | `F`, `E9`, `PLE` | yes |
| Likely bugs (mutable defaults, loop-variable capture, bad `except`) | `B`, `PLW`, `RUF`, `BLE`, `TRY`, `RSE` | yes |
| Async misuse (blocking calls, missing timeouts) | `ASYNC` | yes |
| Naive datetimes | `DTZ` | yes |
| Security (shell, `eval`, pickle, weak hashes, temp files) | `S` | yes, with `S101` scoped to tests |
| Size and complexity | `C90`, `PLR09xx` (`max-*` limits) | baseline, then hold |
| Dead code and leftovers | `ARG`, `ERA`, `T10`, `T20` | per team |
| API design (boolean traps, private access, shadowed builtins) | `FBT`, `SLF`, `A` | per team |
| Project policy (banned calls, relative imports) | `TID` | yes once a rule exists |
| Modernisation and idiom | `UP`, `SIM`, `C4`, `PIE`, `FURB`, `PERF`, `RET`, `PTH`, `FLY` | autofix-heavy; cheap |
| Imports and naming | `I`, `N`, `ICN`, `TC`, `INP` | cheap |
| Tests, stubs, logging | `PT`, `PYI`, `LOG`, `G` | cheap |

Not covered by Ruff at all: cognitive complexity, function and file length in lines
(`PLR0915` counts statements), type errors, unused dependencies, layer rules. The
last two belong to python-project-lint.

## What still needs another tool

Ruff loads no third-party checkers and infers no types. Give every diagnostic one
owner, and add a second tool only for a check on this list — never a whole second
linter "for coverage", which reports the same line twice under two codes.

| Check | Owner | How to add it without overlap |
| --- | --- | --- |
| Wrong arguments, missing attributes, `None` misuse | one type checker | python-typing |
| Readability of one function (cognitive complexity) | complexipy, limit 15 | `[tool.complexipy]` in the step-3 profile; keep `C90`, which measures branches |
| File length | the agent gate's `size_limits.py` (`agent-guardrails`), which limits functions in lines too, or Pylint `too-many-lines` | one of them, not both |
| Import cycles | import-linter `acyclic_siblings` | python-project-lint; Pylint `cyclic-import` only where Pylint already runs |
| Copy-pasted blocks | Pylint `duplicate-code` | `pylint --disable=all --enable=duplicate-code src` as a report, not a gate |
| Guaranteed checkpoints in Trio/AnyIO code | flake8-async `ASYNC910`/`ASYNC911` | flake8 scoped to those codes, listed in Ruff's `external` |
| Security findings with a baseline, confidence filter or SARIF | Bandit | instead of `S`, not beside it |

Ruff has no baseline file (open request: astral-sh/ruff#1149). The substitute is
`--add-noqa` plus `RUF100`, which reports each suppression once it is no longer needed.

## Rule prefix → origin map

| Prefix | Origin tool / plugin | What it catches |
| --- | --- | --- |
| `E`, `W` | pycodestyle | PEP 8 style errors / warnings |
| `F` | Pyflakes | unused imports/variables, undefined names |
| `I` | isort | import order and grouping |
| `N` | pep8-naming | naming conventions |
| `UP` | pyupgrade | outdated syntax for your target-version |
| `B` | flake8-bugbear | likely bugs and design problems |
| `C4` | flake8-comprehensions | inefficient comprehensions |
| `SIM` | flake8-simplify | needlessly complex constructs |
| `S` | flake8-bandit | security issues (asserts, subprocess, hashes) |
| `T20` | flake8-print | stray `print` / `pprint` |
| `PT` | flake8-pytest-style | pytest idioms |
| `Q` | flake8-quotes | quote style (conflicts with the formatter — skip) |
| `TID` | flake8-tidy-imports | banned/relative imports |
| `TC` (formerly `TCH`) | flake8-type-checking | imports movable into `TYPE_CHECKING` |
| `D` | pydocstyle | docstring conventions (**partial parity** — some checks missing) |
| `PL` (`PLC/PLE/PLR/PLW`) | Pylint (subset) | refactoring, magic values (`PLR2004`) |
| `C90` | mccabe | cyclomatic complexity |
| `ISC` | flake8-implicit-str-concat | implicit concatenation (formatter-safe; `ISC002` conflicts only without `ISC001`) |
| `ICN` | flake8-import-conventions | `import numpy as np`-style aliases |
| `ANN` | flake8-annotations | annotation *presence/style* — NOT type checking |
| `LOG`, `G` | flake8-logging(-format) | logging misuse |
| `FLY` | flynt | `%`/`.format` → f-string |
| `PTH` | flake8-use-pathlib | `os.path` → `pathlib` |
| `PERF` | Perflint | performance anti-patterns |
| `ARG` | flake8-unused-arguments | unused function arguments |
| `RUF` | Ruff-specific | rules with no upstream equivalent, incl. `RUF100` (unused noqa) |

Full catalog (900+ rules): [docs.astral.sh/ruff/rules/](https://docs.astral.sh/ruff/rules/).

## Tiered adoption strategy

Grow the set one tier at a time; run `ruff check .`, fix or scope, then advance.

| Tier | Add | Rationale |
| --- | --- | --- |
| 1 — never off | `F`, `E`, `W`, `I`, `PLE`, `ASYNC`, `DTZ`, `S` | real defects and security; low false-positive rate |
| 2 — correctness | `B`, `PLW`, `RUF`, `BLE`, `TRY`, `UP`, `SIM`, `C4`, `PIE`, `FURB` | bug detectors and modernisation; autofix-heavy |
| 3 — size and policy | `C90`, `PLR`, `TID`, `ARG`, `ERA`, `T20`, `FBT`, `SLF`, `A` | limits and conventions; baseline with `--add-noqa`, then hold |
| 4 — the rest of the profile | `N`, `PT`, `PTH`, `PERF`, `TC`, `RET`, `LOG`, `G`, `PYI`, … | cheap once 1–3 are clean |
| 5 — docs | `D` with `convention = "google"` (or numpy/pep257) | only when docstrings are a maintained artifact |

Tiers are the order to *adopt* the SKILL.md step-3 profile on existing code; new
code starts with all of 1–4.

Rules of thumb:

- Enable `S` (security) only with the `tests/` per-file-ignore in place, or the
  suite drowns in `S101` (assert).
- Skip `Q`, `COM` (and `D203`/`D206`/`D300`; ignore `W191`) when using `ruff format` (see
  [formatter-conflicting rules](#formatter-conflicting-rules)).
- `ANN` is high-noise; if the package uses a real type checker, that layer
  already enforces annotations where they matter.

## Per-file-ignores conventions

```toml
[tool.ruff.lint.per-file-ignores]
"tests/**/*.py" = [
    "S101",     # assert is the point of tests
    "PLR2004",  # magic values are fine in assertions
    "ARG001",   # fixtures produce "unused" arguments
]
"__init__.py" = ["F401"]      # re-export pattern
"scripts/*" = ["T201"]        # CLI scripts may print
"docs/conf.py" = ["A001"]     # sphinx shadows builtins
```

- Generated code (Django `migrations/`, protobuf output) goes in
  `extend-exclude`, not per-file-ignores — don't lint it at all.
- Keep per-file-ignores keyed by **pattern relative to the config file**; verify
  patterns actually match files (a typo silently ignores nothing). The bundled
  `check_ruff_config.py` flags non-matching patterns.
- Caution: when a runner passes file paths explicitly (pre-commit does),
  `exclude` is bypassed ([ruff#9585](https://github.com/astral-sh/ruff/issues/9585))
  unless `force-exclude = true` is set, which the profile does. Use per-file-ignores for a
  rule that must not fire on a file that is still linted.

## Sub-table options

```toml
[tool.ruff.lint.isort]
known-first-party = ["mypackage"]           # fixes first/third-party misgrouping
combine-as-imports = true
required-imports = ["from __future__ import annotations"]

[tool.ruff.lint.pydocstyle]
convention = "google"                       # or "numpy", "pep257"

[tool.ruff.lint.flake8-bugbear]
# stop B008 false positives on FastAPI-style call-in-default patterns
extend-immutable-calls = ["fastapi.Depends", "fastapi.Query"]

[tool.ruff.lint.mccabe]
max-complexity = 10                         # C901

[tool.ruff.lint.pylint]
max-args = 5                                # PLR0913
max-branches = 12                           # PLR0912
max-returns = 6                             # PLR0911
max-statements = 40                         # PLR0915 - statements, not lines

[tool.ruff.lint.flake8-tidy-imports]
ban-relative-imports = "all"                # TID252

[tool.ruff.lint.flake8-tidy-imports.banned-api]   # TID251
"os.system".msg = "Use subprocess.run with an argv list."
"requests".msg = "Use the project's http client wrapper."
```

`banned-api` keys are dotted paths to a module or member; each needs a `msg` that
names the replacement. Exempt the one module allowed to use the banned thing with a
per-file-ignore for `TID251`. `PLR1702` (`max-nested-blocks`) is preview-only as of
0.17.8 and has no effect without `preview = true`.

isort options translate from snake_case to kebab-case
(`known_first_party` → `known-first-party`); Ruff also respects
`# isort: skip` / `# isort: on/off` action comments. Parity has edge cases
around aliased imports and exotic multi-line grouping — diff one real commit
before trusting drop-in behavior.

## Fix safety

- `ruff check --fix` applies **safe fixes only** by default. The label is a claim by the
  rule's author and is sometimes wrong: preview with `--diff`, run the tests after. A clean `--fix` run
  does not mean zero violations — unsafe-fixable and unfixable diagnostics
  still report.
- `--unsafe-fixes` (or `unsafe-fixes = true` in config) opts into
  behavior-affecting rewrites. Review with `--diff` first. Example: `RUF015` turns
  `list(x)[0]` into `next(iter(x))`, so an empty `x` raises `StopIteration` where
  callers catch `IndexError`.
- Scope what autofix may touch with `fixable` / `unfixable` /
  `extend-fixable` in `[tool.ruff.lint]` — e.g. `unfixable = ["F401"]` stops
  `--fix` from deleting an import you were about to use, while still reporting it.
- Roughly speaking `--fix` clears the large majority of style debt automatically;
  the remainder needs human edits.

## Formatter-conflicting rules

When `ruff format` is in use, these lint rules fight it — leave them out of
`select` (Ruff warns about some of them at runtime):

- `E501` (line length — the formatter owns it; `ignore = ["E501"]`)
- `COM812` / `COM819` (trailing commas)
- `ISC002` — only when `ISC001` is *not* selected and `allow-multiline = false`
  (`ISC001` itself is fine with the formatter)
- `Q000`–`Q004` (quote style — set `[tool.ruff.format] quote-style` instead)
- `W191`, `D203`, `D206`, `D300` (indentation/docstring mechanics the formatter
  normalizes). `W191` is stable and comes with `"W"`, so put it in `ignore`;
  `E111`/`E114`/`E117` are preview-only and only matter with `preview = true`

Authoritative list: [docs.astral.sh/ruff/formatter/#conflicting-lint-rules](https://docs.astral.sh/ruff/formatter/#conflicting-lint-rules).

## Sources

- Ruff linter docs & rule catalog — <https://docs.astral.sh/ruff/linter/>, <https://docs.astral.sh/ruff/rules/>
- Ruff settings reference — <https://docs.astral.sh/ruff/settings/>
- pydevtools Ruff guide — <https://pydevtools.com/handbook/explanation/ruff-complete-guide/>
- Community config threads — <https://www.reddit.com/r/Python/comments/1dp4jrm/share_your_ruff_config/>
