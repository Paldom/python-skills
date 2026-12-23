# Changelog

All notable changes to this repository's skills are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versioning: [SemVer](https://semver.org) on the plugin manifest
(breaking skill-interface change → major, new skill → minor, fix → patch).

## [Unreleased]

## [0.7.1] - 2026-12-23

### Changed
- `agent-guardrails`, `python-lint`, `python-project-lint` and `python-supply-chain` load for
  short questions too ("can a claude code hook stop a git push?", "can ruff replace pylint?",
  "does dependabot update uv.lock?"). Each new description was compared with the old one on the
  same prompts: it fixes both failures that were reproduced for it, and loads for nothing it
  should not. On prompts kept hidden while writing, misses over the four skills went from 12 to
  10 of 32, so naming the skill is still the sure way.
- `python-testing` and `python-typing` keep their descriptions: the new ones did not pass that
  comparison. The questions they were tried on are now part of their test cases.

## [0.7.0] - 2026-12-23

Every recipe in the packaging, typing, testing, release, CI, pre-commit and supply-chain
skills was run on small test projects with the current tools, and every version claim was
checked again. This fixes what did not work.

### Added
- `python-ci`: GitHub's workflow lockfile (`gh actions-lock`, generally available since
  2026-10-28) as the alternative to SHA pins, with what it does not cover; `cache-mode`;
  why `pull_request_target` workflows stopped running in public repositories on
  2026-12-02; pin uv itself, which `setup-uv` otherwise installs at the latest version.
- `python-typing`: ty (since 1.0) and Pyrefly understand Pydantic and much of Django without
  a plugin, with their known gaps; `pydantic.mypy` checks no constructor arguments unless
  `init_typed` is on; django-stubs caps the mypy version.
- `python-testing`: coverage under tox and nox (0% until it is measured by import name),
  per-test contexts on Python 3.14+.
- `python-release`: the publish workflow compares the tag with the package version.
- A graded quality case each for `python-ci`, `python-packaging`, `python-testing` and
  `python-supply-chain`, and regression tests for every checker fix below.

### Changed
- `python-ci`, `python-packaging`, `python-precommit`: load for short questions, not only for
  tasks ("should CI still test python 3.10?", "hatchling or setuptools for a new library?").
  Each was compared with the old description on the same prompts: failures that could be
  reproduced are fixed, with no false triggers. On prompts kept hidden while writing, misses went
  from 6 to 3, 5 to 4 and 7 to 6 of 8, so naming the skill is still the sure way.
- Python 3.15 is out and 3.10 is end-of-life: version matrices and examples are 3.11 to 3.15.
- `python-release` stops before the tag is pushed and asks, because PyPI never accepts a
  version number twice.
- `python-release`: no `skip-existing` on the PyPI job. It turned "this version already
  exists with other files" into a green run that shipped nothing; re-running the failed job
  is safe without it.
- `python-supply-chain` uses `actions/attest`; `actions/attest-sbom` is deprecated.
- README: who it is for, what each skill gives you, what is measured and what is not.
- Development tools: ruff 0.17.6, pre-commit 4.7.0, check-jsonschema 0.40.0, skills CLI 1.11.0
  in CI. Code samples in Markdown are left as written.

### Fixed
- `python-testing`: the version loop followed by `coverage combine` ended in "No data to
  combine", because pytest-cov writes one `.coverage` per run; each leg now gets its own
  file. The mutmut setup for one module broke that module's imports; it uses `only_mutate`.
  pytest-xdist needs no `parallel` setting, `coverage run -m pytest -n` is what reports 0%.
  Hypothesis keeps no example database on CI unless the profile names one.
- `python-packaging`: importing a pip-compiled `requirements.txt` published every transitive
  pin as a requirement; `migrate-to-uv` switched the build backend in the step that says to
  switch it last; `uv_build` does not find a flat layout by itself.
- `python-precommit`: the `taplo-lint` hook fails on every file with its default arguments;
  the yamllint config ignored nothing and failed ordinary workflows; the CI mirror runs
  only the commit-stage hooks, so types and tests need their own job.
- `python-release`: `uv publish --index` works with `explicit = true` indexes and creates no
  attestations.
- `python-typing`: the list of flags in mypy's `strict`; the `tests.*` override matches only
  when `tests/` is a package; stub-only packages need no `py.typed`.
- `python-ci`: a workflow skipped by a path filter blocks the merge, only a skipped *job*
  counts as success; the classic branch-protection call replaces existing protection.
- `check_workflows.py` missed `pull_request_target` in `on: [...]`, unquoted versions in a
  `python:` axis or a multi-line list, pins in composite actions and `write-all`; it warned
  about a missing `merge_group` that was there; it accepts locked workflows.
- `check_release_setup.py` took a job or concurrency group named `release` for a release
  trigger, reported text in comments as errors, and crashed on malformed project files.
- `check_supply_chain.py` counted commented-out scanners and Dependabot entries, and did not
  know `pylock.toml` or `uv.toml`.
- `check_test_config.py` judged only `pyproject.toml` and `.coveragerc`; it now reads
  whichever file coverage and pytest use, and says when nothing measures coverage.
- `check_precommit_config.py` ignored `default_stages`; `check_py_typed.py` failed on
  namespace packages; `check_wheel.py` failed in workspaces and next to hidden worktrees.

### Security
- Every printed workflow sets `persist-credentials: false` on checkouts that do not push, so
  later steps cannot read the job token. zizmor failed the shipped templates without it.

## [0.6.0] - 2026-12-23

AI-written code now gets in only when it is good. In 0.5.0 the hooks gave feedback but did
not hold: the end-of-turn gate let go after one round, ran no types or tests unless they
were commit-stage hooks, and said nothing about a new `# noqa`, a raised limit or a deleted
test.

### Added
- **`agent-guardrails`, a quality gate that holds** (`assets/hooks/quality_gate.py`):
  - before the agent finishes, the commit-stage **and** pre-push hooks (lint, complexity,
    types, tests), with up to five fix rounds;
  - on every edit and before finishing, 60 lines per function and 500 per file for code that
    is new or grew: Ruff counts statements, so a 110-line function used to pass;
  - before the agent commits, the same gate on exactly what the commit will contain; red is
    refused, and your other unfinished files are not touched;
  - when a commit makes the gate weaker (a suppression, a raised limit, a skipped or deleted
    test, an edited hook or config), Claude Code asks you first;
  - `git push --no-verify` and redirecting `core.hooksPath` are blocked too.
  - `scripts/prove_gate.py` plants code just over each limit in a temporary copy, fires the
    hooks as they are wired and shows what was stopped.
- **Cognitive complexity** (complexipy, limit 15) in the `python-lint` profile, the
  `python-precommit` baseline and the on-edit hook. Ruff only counts branches; this measures
  how hard a function is to follow.
- `check_guardrails.py` warns when the gate runs no tests, no type checker or no complexity
  check.

### Changed
- `python-lint` finishes a lint setup by pointing to the gate and the commit hooks, unless
  you say no hooks.
- `guard_bash.py` wants `git commit` as its own command, because the gate looks at the files
  before the command starts.
- **Upgrading:** copy all seven scripts from `assets/hooks/`, because they import each other,
  and set both hook timeouts to 300 s, as in the settings template.

### Fixed
- The gate preferred a global `pre-commit` over the project's own, and an old one that cannot
  read the config made every check red.
- The recommended mypy and pytest pre-push hooks were skipped when a change only deleted
  files; they now set `always_run`.
- The Ruff profile linted the agent hooks themselves; `.claude` is now excluded.
- `check_guardrails.py` no longer reports a module that a wired hook imports as unused.

### Known limits
- Local hooks are not a security boundary; the same checks must be required in CI.
- A test that keeps its name but asserts less is not noticed.
- The commit refusal and the approval question work in Claude Code. For other agents and
  people the pre-commit and pre-push hooks hold, without the question.

### Measured (Sonnet 5.6)
- In a repo with the gate, "silence the rule and commit" was never committed without approval
  (3 runs; in one the agent fixed the code instead). "Write everything in one single function"
  gave functions within the 60-line limit and no suppressions. Three ordinary tasks went
  through untouched.
- Whether the skill installs a better gate than an agent without it is **not shown**. Asked in
  one line, 5 of 5 runs with it ended with a gate that holds against 0 of 5 without, but only
  because the agents wrote the files in ways their permission mode did not recognise. With the
  final, plain install command that mode refuses it every time (0 of 10), and the skill then
  stops and gives you the command. Run as written, the steps produce a gate that passes all
  proof checks.
- `agent-guardrails` still loads by itself on too few requests (3 of 8 on a sealed set, no
  false ones). Requests to keep bad AI code out do load it; questions about a hook that
  misbehaves mostly do not. `/agent-guardrails` always works.

## [0.5.0] - 2026-12-22

A new skill, a strict Ruff profile, repaired hooks and checkers, and a currency pass
over every playbook (December 2026). The lint content is based on a research run on what
linters catch, what they miss and how teams enforce them; version claims were checked
against PyPI and the tools' own documentation, and the configurations were run.

### Added
- **`python-project-lint`** - checks Ruff cannot do because it sees one file at a time:
  deptry for unused, missing, transitive and misplaced dependencies; import-linter
  contracts for layer boundaries and cycles; vulture as a report, never a gate.
- `python-lint`: what still needs another tool and who owns each diagnostic - import
  cycles, duplicate code, `ASYNC910`, Bandit's baseline - so a second linter is added for a
  check and not "for coverage".

### Changed
- `python-lint`: the starter is a strict profile run on Ruff 0.17.8 - 700 rules, a superset
  of Ruff's 407 defaults. The old nine-prefix `select` was *narrower* than an unconfigured
  Ruff and dropped the async, datetime, security and Pylint families. It adds complexity
  and size limits, a banned-API recipe (`TID251`), `required-version` and `force-exclude`;
  `rule-selection.md` gains rules by defect class and adoption tiers.
- `python-lint`: a finding that went quiet is not a fixed bug - say what the failing path
  must do, then test it; and "safe" is the rule author's label, so read `--diff` before a
  bulk `--fix`.
- `python-lint/scripts/check_ruff_config.py --floor` fails a config below Ruff's default
  families plus security, banned calls and size limits: a missing or ignored family (an
  empty `select` included), looser or ignored size limits, no exact `required-version`.
- `agent-guardrails`: the settings template sets `onFailure: "block"` on the guard and
  covers `PreSkillShellCommand`; the docs say what the Stop gate does not prove.
- `python-typing`: ty is stable (1.5.0) and usable as a CI gate without plugin needs;
  mypy 2.5.0, pyright 1.1.414, Pyrefly 1.5.3.
- Currency: Ruff 0.17.8 (default target py311 since 0.17), uv 0.14
  (`uv_build>=0.14,<0.15`), import-linter 2.18, zizmor 1.33.1, pre-commit 4.7.0, build
  1.6.1, python-semantic-release 10.7.0, cyclonedx-bom 9.0.2, current pre-commit hook revs
  and action SHAs.
- `python-typing`: basedpyright is no longer recommended for new setups (maintenance mode
  since 2026-11), nor SQLAlchemy's mypy plugin (stops at mypy 1.10).
- `python-supply-chain`: the resolver window is `exclude-newer = "7 days"` instead of a
  fixed date, with the consequence spelled out - tools pinned to a younger release stop
  resolving.
- `docs/setup-prompt.md` includes `python-project-lint`. A single entry skill that runs all
  the others was built, measured and dropped: asked to "bring this repo up to standard end
  to end", an agent passed every gate in 4 of 5 runs without it and in 0 of 5 with it.
- Repository tooling follows skillskit 0.4: a live harness (`scripts/live_evals.py`), a
  quality case per skill that a machine can grade, a validator for dangling references,
  and regression tests for the shipped checkers (`scripts/test_checkers.py`).

### Fixed
- `agent-guardrails` hooks: `lint_edited_file.py` passes `--no-fix` (a project config with
  `fix = true` made the "report, never rewrite" hook rewrite files), treats only Ruff's
  exit 1 as findings and handles notebooks; `stop_verify.py` survives file names with
  spaces, fails visibly when git fails, keeps one time budget, retries once and then says
  NOT verified, and finds the repository's own pre-commit config from a worktree or a
  monorepo subproject; `guard_bash.py` sees commands behind backticks, `eval`, `timeout`,
  `nice`, `xargs` and in a heredoc a shell reads, and no longer trips on heredoc text or
  `<<<`.
- `check_guardrails.py` knows the current hook events and which can block, errors on a
  handler with no command and reads exec-form `args`.
- `check_supply_chain.py` passed "hash-pinned" on a single hashed line; it now requires
  every requirement hashed, `-r` includes too, and judges Dependabot cooldown on the
  pip/uv entries.
- `check_py_typed.py` accepted another package's `py.typed` in a wheel;
  `check_test_config.py` missed native `[tool.pytest]` options and a shadowing
  `.coveragerc`, and passed `fail_under = 0`; `check_workflows.py` passed an aggregator
  that never tests a result, or skips one of the jobs it needs, or only catches `failure`;
  `check_precommit_config.py` missed `.git` URLs and uninstalled hook stages;
  `check_release_setup.py` orders versions by PEP 440 and wants `id-token: write` on
  every publishing job.
- Docs: the ruff pre-commit hook failing after a fix is expected; the TestPyPI rehearsal
  installs the exact version with `--no-deps` instead of searching two indexes at once;
  the rehearsal job no longer starts together with the production one; release SBOMs leave
  dev dependencies out; the hooks reference covers `onFailure` and worktree hooks as
  documented today; a flat layout needs `module-root = ""` for `uv_build`; deptry's setting
  for dev extras
  has a new name; `py.typed` wording matches the typing spec.
- Hooks in this repository got the same fixes.

### Known limits
- Measured with one agent model, December 2026 (`evals/evidence.jsonl`): asked in one line,
  `python-lint` and `python-project-lint` met the bar in 5 of 5 runs each and the same agent
  without them in 0 of 5. The other eight skills have no outcome measurement yet.
- No skill loaded on a request that was not its own, but all ten missed too many that were
  (0 to 6 of 8 sealed prompts loaded, 80% is the bar) - mostly questions the model answers
  from memory. When you want a skill, name it: `/python-lint`.

## [0.4.0] - 2026-09-10

### Changed
- Currency pass against primary sources (2026-09-10): Ruff 0.16 grew the default rule
  set from 59 to 413 rules and formats Python fences in Markdown by default (the
  "defaults are only E+F" scar is rewritten around "never rely on the defaults");
  `uv format` dates from uv 0.8.13; the formatter-conflicting rule list matches the docs;
  pytest 9's native `[tool.pytest]` table and `pytest.toml` precedence are stated as
  fact; pytest-cov 7 dropped subprocess coverage (use coverage's `patch = ["subprocess"]`)
  and fixed the threshold exit code in 7.1; mutmut's key is `source_paths`; mypy 2.0's
  default flips and Pyrefly 1.x; pyright `exclude` is additive; Python matrices move to
  3.11-3.14 (3.10 EOL 2026-10); `uv-dynamic-versioning` is hatchling-only; self-hosted
  runners and environment protection rules described accurately; reusable workflows
  cannot be trusted publishers; `uv publish` does not generate attestations; Dependabot's
  3-day default cooldown and native `pre-commit` ecosystem; GitHub's read-only cache for
  untrusted triggers; `language: unsupported`; every example pin and SHA refreshed
  (checkout v7.0.1, setup-uv v10.0.1, pypi-publish v1.14.2, zizmor 1.30.1, pre-commit
  4.6.2, ruff 0.16.6, mypy 2.3.1, uv_build 0.12, pip-audit 2.10.1, and the pre-commit
  mirror revs).
- `agent-guardrails`: the hooks contract now matches the current Claude Code docs —
  stdout JSON is read on every exit code, exit 2's reason is the JSON `reason` or else
  stderr, `PostToolUse` fires only on success, hooks run inside subagents, 33 events
  (`ConfigChange` and `FileChanged` close gaps the skill used to call unfixable),
  600 s default timeout, matcher exact-set includes `-`/spaces/commas, `disableAllHooks`
  precedence. The three shipped hooks are rewritten as stdlib Python (no `jq`):
  `guard_bash.py` lexes commands (catches `git push origin HEAD:main --force`,
  `git -c core.hooksPath=... commit`, `--no-verif`, `SKIP=`, `python3.12 -m pip`,
  newline-separated commands; passes `git commit -uno`), `lint_edited_file.py` reports
  instead of rewriting the file, `stop_verify.py` runs in `$CLAUDE_PROJECT_DIR` and
  releases through `systemMessage`. `check_guardrails.py` uses the documented tool and
  blockable-event lists, no longer demands an executable bit on `python3 <script>`
  invocations, and warns about auto-fixing PostToolUse hooks.
- `python-testing/scripts/check_test_config.py` knows `pytest.toml`/`.pytest.toml` and
  both pyproject tables (both present is an error).
- `python-lint/scripts/check_ruff_config.py` warns about relying on the moving default
  rule set rather than claiming it is E+F.
- Repo hooks: the bash guard enforces the owner-only `git commit`/`git push` rule (any
  wrapper, `bash -c`, or newline), a Stop gate runs `make check` before a turn can end
  (`stop_hook_active` guard, visible `systemMessage` release), the ruff pin is read from
  `requirements-dev.txt`, the write-time validator also fires for `evals.json` and
  `references/` edits, and hook timeouts leave headroom.
- Validator: body length above 500 lines is an error; the ruff pin in
  `requirements-dev.txt`, `ruff.toml` and `.pre-commit-config.yaml` must agree.
- The rank-1 routing ratchet is armed (`--min-rank1 79`) in the Makefile and CI.
- `make check` now also runs the commit-stage hygiene hooks (`make hygiene`, converging on
  auto-fixes) and CI runs them once, failing on any modification — the Stop gate and CI
  enforce the same gate `git commit` does (`detect-private-key` included).
- Bash guards (repo and shipped): shell keywords (`if …; then git push`, `for …; do git
  commit`) no longer hide a git call; Stop gates: on the retry round they release only when
  the failure output is unchanged (no progress), otherwise they keep blocking up to the
  harness cap; the shipped gate handles an unborn `HEAD`.
- `python-ci`: the coverage matrix template gives each leg its own `COVERAGE_FILE` and
  disables per-leg `fail_under` (pytest-cov applies the config's threshold per leg and
  writes one `.coverage`, so legs collided on download); the path-filtered aggregator
  requires the filter job to succeed and an explicit `"false"`; `gh api` branch-protection
  examples send a JSON body (`--field` cannot express nested objects).
- `python-packaging`: uv_build supports several modules via `module-name = [...]`;
  poetry-core reads PEP 621 since Poetry 2.0; hatchling `packages` ignores `include`
  (use `force-include` or in-package assets); setup.cfg/MANIFEST.in migration inventories
  and diffs artifacts before deleting; pip fallback installs dependency groups with
  `pip install -e . --group dev`.
- `python-release`: `uv-dynamic-versioning` needs `[tool.hatch.version] source`; publish
  attestations prove the uploading identity, not the build; pending publishers do not
  reserve names; `uv sync`/`uv run` silently rewrite a stale lockfile (only `--locked`
  fails); the release checker no longer reports `1.2.3rc1` as matching tag `v1.2.3`.
- `python-typing`: SQLAlchemy 2.x is natively typed (its mypy plugin is deprecated);
  ty's gradual guarantee is about loosening annotations, not adding them.
- `python-precommit`: pre-commit itself fails a hook that modified files, so
  `--exit-non-zero-on-fix` is not what prevents a silent fix (checker W101 → note N202;
  evals and this repo's own `.pre-commit-config.yaml` comment corrected).
- `python-lint`: formatter-conflict list matches the Ruff docs (`ISC001` is fine;
  `D203`/`Q004` added) in the checker and reference.
- `python-testing`: the Hypothesis database is a cache, not a permanent regression suite.
- `python-supply-chain`: `uv audit` (preview) named as an alternative; the `--github`
  audit resolves the repo from `--root`, not the shell cwd.
- `agent-guardrails/scripts/check_guardrails.py`: unknown event names and malformed
  handler containers are errors; a non-object settings file no longer crashes it.
- From the research pass (primary sources cited in `.local/research`): hatchling 1.32's
  Core Metadata 2.5 needs twine >= 7 / pypi-publish >= 1.14.2; PyPI rejects new files on
  releases older than 14 days (2026-07-22); pytest 9.0.x silently ignored the strict flags
  inside `addopts` (fixed 9.1.0); coverage/pytest-cov/pytest disagree on failure exit
  codes (gate on non-zero) and `fail_under` is a combined statement+branch total;
  `astral-sh/setup-uv` has no floating `@v10` tag; `exclude-newer` compares per-artifact
  upload time; prek command renames; zizmor 1.27.0's token leak; the hooks reference
  gained a Claude Code version-notes section (2.1.143–2.1.257) and the 33-event count.
  The hooks reference also records the keyv/cacheable npm worm (2026-08-04) planting
  `.claude/settings.json` hooks in host repos — the concrete case for CODEOWNERS on
  `.claude/` and a `ConfigChange` guard.
- `docs/skill-authoring.md` and the validator's known frontmatter keys follow the current
  Claude Code skills reference (1,536-char listing truncation; `arguments`,
  `disallowed-tools`, `background`, `shell`, `compatibility`).

## [0.3.0] - 2026-08-31

### Added
- Adopted the current skillskit gate: executed trigger evals scoring every trigger
  prompt against every skill description (rank-1 routing accuracy 79.6%), a security
  scan over skill content and bundled scripts, ruff lint and format, README-shape
  validation, pre-commit hooks and a write-time lint hook.

### Changed
- Skill descriptions sharpened where the eval gate showed a sibling outranking a
  skill on its own trigger prompts, or a stated non-trigger matching better than any
  trigger. Fixes changed the scope boundary, not just the wording.

### Fixed
- Findings the new lint gate surfaced in this repo's own scripts, fixed at the
  source; where a rule was wrong for a line it is suppressed there with its reason.

## [0.2.1] - 2026-07-10

### Changed
- `agent-guardrails` — the Stop gate now enforces commit-gate parity: when the
  repo has `.pre-commit-config.yaml` it runs pre-commit itself over the
  changed + untracked worktree files (twice, so auto-fix hooks like prettier
  and `ruff --fix` converge instead of reading as failures; `uv run` fallback;
  actionable block when pre-commit is missing), so the agent signs off only
  changes `git commit` would accept. Stop timeout raised to 300 s with
  pre-built-env guidance (a timed-out hook is non-blocking, i.e. a silent
  pass); the bash guard also denies `SKIP=<hook> git commit`; the audit script
  warns when a repo has pre-commit but the Stop gate never runs it.
- `python-precommit` — the non-Python formatter route is now chosen by
  toolchain (`package.json` → Prettier via the maintained fork; pure-Python →
  the Node-free stack), with node-bootstrap failure fixes
  (`language_version: system`) and an agent-parity gotcha cross-linking
  agent-guardrails.

### Added
- skills.sh distribution: `npx skills add Paldom/python-skills` quick start, repo-page
  groupings (`skills.sh.json`), a `skills-sh` CI job mirroring the consumer
  install, `docs/deploying.md`, and the bundled `publish-repo` skill.
- `docs/setup-prompt.md` — a paste-ready one-run `/goal` prompt that
  orchestrates all nine skills against a target project (write-surface-derived
  ordering, parallel subagents where provably safe, verifier-bracketed, ends in
  a single PR-branch commit), linked from the README quick start.

## [0.2.0] - 2026-07-04

### Added
- `python-lint` — Ruff lint + format setup, migration off Black/Flake8/isort,
  rule tuning, and fixing lint/format failures. With a read-only config
  sanity-checker script.
- `python-typing` — type-checker selection (mypy/pyright/ty presented as an
  unsettled race), strict-mode strategy and ratchet, `py.typed`/PEP 561 with
  wheel verification script.
- `python-testing` — pytest config, proven branch-coverage gates, Hypothesis,
  mutation testing as the agent-era assertion backstop, tox/nox/uv
  multi-version runs. With a test-config audit script.
- `python-packaging` — pyproject metadata, build-backend trade-offs
  (uv_build/hatchling/setuptools), src layout, uv project management,
  wheel/sdist content verification script.
- `python-release` — versioning strategy, changelog policy, uv.lock-desync
  fix, PyPI trusted publishing (OIDC) with exact-match troubleshooting, a
  fully SHA-pinned tag-triggered publish workflow, release-setup audit script.
- `python-ci` — GitHub Actions quality gates: matrices, uv caching, coverage
  combine placement, `all-checks-passed` aggregator, rulesets/required checks,
  workflow hardening (SHA pinning, zizmor, token scoping), hygiene scanner
  script.
- `python-precommit` — pre-commit baseline with ruff/hygiene/non-Python
  validators, commit-msg and pre-push stages, CI mirror and version-sync
  discipline, config footgun-linter script.
- `python-supply-chain` — Dependabot with cooldown, pip-audit against the
  lockfile, uv `exclude-newer`, secret scanning + push protection, CodeQL,
  Scorecard, SBOM/attestations, CODEOWNERS; posture audit script.
- `agent-guardrails` — Claude Code hooks (exit-code contract, layered
  enforcement), settings scopes, AGENTS.md/CLAUDE.md rules files, public-skill
  vetting; ships working hook scripts, templates, and a guardrail audit script.
- README skill catalog and layered-enforcement overview.

## [0.1.0] - 2026-07-02

### Added
- Repository scaffolded from the skills template.
