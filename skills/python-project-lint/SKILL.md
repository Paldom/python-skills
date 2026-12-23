---
name: python-project-lint
description: Adds import-graph checks Ruff cannot do to a Python package and answers questions about them — deptry for unused, missing and misplaced dependencies; import-linter contracts for architecture layer boundaries; dead-code detection. Use when the user says 'find unused dependencies', 'set up deptry', 'enforce architecture boundaries', 'add import-linter', 'find dead code', however short the question (is this still used, which layer may import which). Not for Ruff rules, vulnerability audits, or type errors.
license: MIT
---

# python-project-lint

## Purpose

Add the checks that need the whole package: which declared dependencies nothing
imports, which imports nothing declares, and which packages must not import which.
Ruff sees one file at a time and cannot answer any of these. Every command below
runs in the user's package repository.

## When NOT to use

- **Lint rules, formatting, unused imports inside a file, banned calls** — the
  python-lint skill (`TID251` bans a call; this skill constrains the import graph).
- **Vulnerable or malicious dependencies, lockfile policy** — python-supply-chain.
- **Declaring dependencies, extras, dependency groups** — python-packaging. This
  skill reports what is wrong with the declarations; that one owns their shape.
- **`ModuleNotFoundError` / unresolved imports in the type checker** — python-typing.
- **CI workflow YAML and pre-commit wiring** — python-ci, python-precommit.

## Workflow

### 1. Inspect

```bash
grep -nE '^\[project\]|^dependencies|^\[dependency-groups|^\[tool\.(deptry|importlinter)' pyproject.toml
ls src 2>/dev/null; ls .importlinter setup.cfg 2>/dev/null
```

Note the layout (`src/` or flat), the import name of the package (it can differ
from the distribution name), and where dev dependencies live.

### 2. Dependency declarations — deptry

```bash
uv add --dev "deptry==0.25.1"     # example pin — check the latest release and pin that
uv run deptry src                 # flat layout: uv run deptry .
```

| Code | Meaning | Usual fix |
| --- | --- | --- |
| `DEP001` | imported, not declared | add it to `dependencies` |
| `DEP002` | declared, never imported | remove it, or it is a plugin/CLI used without import — ignore with a reason |
| `DEP003` | imported, but only a transitive dependency | declare it directly |
| `DEP004` | a dev dependency imported from shipped code | move it to `dependencies` |

Configure in `pyproject.toml`, narrowly and with a reason on every entry:

```toml
[tool.deptry]
known_first_party = ["yourpackage"]

[tool.deptry.package_module_name_map]
pillow = "PIL"                    # distribution name != import name

[tool.deptry.per_rule_ignores]
DEP002 = ["uvicorn"]              # started from the command line, never imported
```

Read the findings before changing anything. A `DEP002` on a package that is only
used by tests means it belongs in a dev group, not that it should be deleted.

### 3. Layer boundaries — import-linter

Encode **only boundaries the user states**. Ask when none are stated; never derive
layers from directory names. One contract per sentence:

```bash
uv add --dev "import-linter==2.18"
```

```toml
[tool.importlinter]
root_package = "yourpackage"

[[tool.importlinter.contracts]]
name = "domain does not import infra"
type = "forbidden"
source_modules = ["yourpackage.domain"]
forbidden_modules = ["yourpackage.infra"]
```

```bash
uv run lint-imports
```

The package must be importable for the run: installed in the environment (`uv
sync` on a project with a build system) or on `PYTHONPATH` (`PYTHONPATH=src`).
Contract types (`forbidden`, `layers`, `independence`, `acyclic_siblings`) and existing-violation
handling: `references/contracts.md`.

### 4. Prove each rule

Plant one violation — an undeclared import, a `domain → infra` import — run the
command, see it exit non-zero and name the violation, then remove it. A contract
that has never been seen failing may be scoped to the wrong modules.

### 5. Dead code — a report, not a gate

```bash
uvx --from 'vulture==2.16' vulture src --min-confidence 80
```

Vulture cannot see dynamic access, framework hooks, or a library's public API, so
at lower confidence it flags live code. Show the list, let the user decide, and
delete nothing on its word alone. Unused imports and variables stay with Ruff
(`F401`, `F841`).

### 6. Wire and verify

Give CI one read-only command built from the checks that were set up (drop the
half that was not; flat layout: `deptry .`) and hand the workflow to python-ci. The
checker covers deptry and import-linter — skip it for a dead-code-report-only request:

```bash
uv run deptry src && uv run lint-imports && echo PROJECT-LINT-OK
python3 "${CLAUDE_SKILL_DIR}/scripts/check_project_lint.py" --root .
```

## Output spec

Done means all of:

- deptry and import-linter (whichever were asked for) pinned in dev dependencies.
- `[tool.deptry]` / `[tool.importlinter]` committed, every ignore carrying a reason.
- Each contract shown failing once on a planted violation.
- `uv run deptry <src>` and `uv run lint-imports` exit 0, or the remaining findings
  are listed for the user.
- `scripts/check_project_lint.py` reports 0 errors.

## Failure modes & gotchas

| Symptom | Cause | Fix |
| --- | --- | --- |
| `DEP001` on a package that is installed and declared | distribution and import names differ | `package_module_name_map` |
| `DEP002` floods for tooling (pytest, ruff, mypy) | dev tools declared in `dependencies`, or deptry not seeing the dev group | move them to `[dependency-groups]` (always read as dev); dev tools in an *extra* are named in `optional_dependencies_dev_groups` |
| deptry reports first-party modules as missing | flat layout or namespace package not detected | `known_first_party` |
| `lint-imports` cannot find the package | not importable in the run environment | install the project or set `PYTHONPATH=src` |
| Contract passes but the violation is visibly there | the contract names a sibling module, the import is listed in `ignore_imports`, or `exclude_type_checking_imports` hides it | read the contract against the actual import path; see the reference |
| Contract added to a legacy codebase fails everywhere | real existing violations | list them in `ignore_imports` with a reason and burn down; do not delete the contract |
| Team wants cycles blocked | `layers`/`independence` are stronger than asked (they forbid legitimate one-way imports) | an `acyclic_siblings` contract — see the reference |

## Bundled resources

- `references/contracts.md` — import-linter contract types with examples, handling
  existing violations, type-checking imports, monorepo and namespace notes.
- `scripts/check_project_lint.py` — read-only checker: tools pinned, config present,
  `root_package` resolvable, ignores carry reasons; exits non-zero on findings.
