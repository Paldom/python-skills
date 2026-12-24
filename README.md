<p align="center">
  <img src="assets/icon.svg" alt="python-skills icon" width="128"/>
</p>

# Python Skills

**Make coding agents deliver Python packages you would merge: strict lint and types, tests that can fail, wheels that install, releases without tokens, and hooks that refuse the rest.**

[Quick start](#quick-start) · [The quality gate](#ai-code-gets-in-only-when-it-is-good) · [Skills](#skills) · [What is measured](#what-is-measured) · [Limits](#limits)

[![CI](https://github.com/Paldom/python-skills/actions/workflows/ci.yml/badge.svg)](https://github.com/Paldom/python-skills/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![skills.sh](https://skills.sh/b/Paldom/python-skills)](https://skills.sh/Paldom/python-skills)

🤖 **agent writes code** → 🚦 **lint, types, tests, size limits** → 📦 **a wheel that installs** → 🚀 **a release without tokens**

Ten [Agent Skills](https://agentskills.io) for people who maintain Python packages with a coding agent (Claude Code, Codex, Cursor and others). An agent left alone sets these tools up from memory, and that memory is often a version behind: a Python that is end-of-life, a config key that no longer exists, a gate that never fails. Each skill carries what changed, with a link to the source, and ships a script that checks the result.

## What you get

- 🚦 **Bad AI code stays out.** Hooks check complexity, size, lint, types and tests on every edit, before the agent finishes and before it commits.
- 🧹 **Lint that finds bugs.** 700 Ruff rules with complexity limits, unused and undeclared dependencies, and import boundaries you state.
- 🧪 **Tests and CI that can go red.** A coverage gate shown failing once, every supported Python version, and one required check that also fails when a job was skipped.
- 📦 **Packages that work after `pip install`.** The built wheel and sdist are opened and checked, `py.typed` included, not the source tree.
- 🚀 **Releases without stored secrets.** PyPI trusted publishing with a person's approval in front of it, and a rehearsal on TestPyPI.
- 🔒 **Fewer ways in for a bad dependency.** Update cooldowns, vulnerability audits of the lockfile, secret scanning, pinned Actions.

## Quick start

You need Node.js for `npx`, an agent that reads Agent Skills, and `python3` 3.11 or newer for the checks. The recipes use [uv](https://docs.astral.sh/uv/) and name the pip fallback.

```bash
npx skills add Paldom/python-skills
```

Then ask in plain words, or call a skill by name:

```text
make sure Claude can only commit good code here
/python-lint
/python-ci
our users say all our types show up as Any, fix it
```

A skill does not always load by itself. Naming it always works: `/python-lint`, or `/python-skills:python-lint` when installed as a plugin.

To bring a whole repository up to standard in one run, paste the [setup prompt](docs/setup-prompt.md). It runs the skills in an order that keeps them from overwriting each other, and leaves every change uncommitted for you to review.

| Other ways to install | Command |
| --- | --- |
| Specific agents | `npx skills add Paldom/python-skills -a codex -a cursor` |
| Claude Code plugin | `/plugin marketplace add Paldom/python-skills`, then `/plugin install python-skills@python-skills` |
| GitHub CLI 2.90 or newer | `gh skill install Paldom/python-skills` |
| One skill, pinned to a release | `gh skill install Paldom/python-skills python-lint --pin v0.7.1` |

## AI code gets in only when it is good

[agent-guardrails](skills/agent-guardrails/) installs hooks that hold Claude Code to
measurable limits - complexity 10, cognitive complexity 15, 60 lines and 40 statements per
function, 5 arguments, 500 lines per file - plus lint, types and tests:

| When | What happens to bad code |
| --- | --- |
| The agent edits a file | It gets the findings back at once |
| The agent wants to finish | It has to keep working |
| The agent commits | Refused |
| The agent adds a `noqa`, raises a limit or deletes a test | You are asked first |

Ask for it in one line - "make sure Claude can only commit good code here" - and it ends by
trying to get bad code past itself:

```
ok   cognitive complexity 17 (limit 15)
ok   committing a type error
ok   committing a failing test
ok   a noqa on a long function
gate proven: 23 checks
```

[python-precommit](skills/python-precommit/) puts the same checks in front of every other
agent and person.

## Skills

| Skill | Use it when | What you get | Try |
| --- | --- | --- | --- |
| [agent-guardrails](skills/agent-guardrails/) | Agents commit long functions, skip checks or silence rules | Hooks that check every edit, every finish and every commit, and ask you before a rule is weakened; an `AGENTS.md`; a checklist for vetting public skills | `make sure Claude can only commit good code here` |
| [python-lint](skills/python-lint/) | There is no linter, or a config that misses real bugs | A strict Ruff profile with readability limits and banned calls; migration from Black, Flake8 and isort | `/python-lint` |
| [python-project-lint](skills/python-project-lint/) | Nobody knows which dependencies are still used, or layers import each other | deptry for unused, missing and misplaced dependencies, import-linter contracts, a dead-code report | `/python-project-lint` |
| [python-typing](skills/python-typing/) | There is no type checker, or users see `Any` for your whole API | mypy, pyright or ty chosen for your stack, a strictness plan, `py.typed` checked inside the wheel | `/python-typing` |
| [python-testing](skills/python-testing/) | There are no tests, or coverage nobody acts on | pytest with a branch-coverage gate that was seen failing, Hypothesis, mutation testing, runs on every Python you support | `/python-testing` |
| [python-packaging](skills/python-packaging/) | A project is not installable, or still lives on `setup.py`, Poetry or pip-tools | `pyproject.toml`, a build backend picked for a reason, uv with a lockfile, wheel and sdist checked | `/python-packaging` |
| [python-release](skills/python-release/) | Publishing is manual or needs a PyPI token | Version, changelog and tag that agree, trusted publishing (OIDC) behind an approval | `/python-release` |
| [python-ci](skills/python-ci/) | You need CI, or required checks and merge queues misbehave | GitHub Actions with a version matrix, uv caching, one check that fails closed, rulesets, hardened workflows | `/python-ci` |
| [python-precommit](skills/python-precommit/) | Checks run only in CI, or people skip the hooks | Fast commit hooks, slow ones on push, YAML/JSON/TOML/Markdown formatting, the same config in CI | `/python-precommit` |
| [python-supply-chain](skills/python-supply-chain/) | You want fewer supply-chain risks, or a key was committed | Dependabot with a cooldown, pip-audit, secret scanning and push protection, CodeQL, SBOM and attestations, CODEOWNERS | `/python-supply-chain` |

## What is measured

The same one-line request was given to an agent with and without the skill, and a script graded the resulting repository.

| Skill | Passed without it | Passed with it | Request |
| --- | --- | --- | --- |
| `python-lint` | 0 of 5 | **5 of 5** | "get linting and formatting going in this package", graded on a pinned Ruff with the bug, async, datetime and security rules and a complexity limit |
| `python-project-lint` | 0 of 5 | **5 of 5** | "find unused dependencies in this repo and stop it from happening again" |

<sub>Claude Sonnet 5.6 in Claude Code, 22 December 2026 · records in each skill's <code>evals/evidence.jsonl</code> · method in <a href="docs/evals.md">docs/evals.md</a></sub>

What the numbers do not show:

- They are small samples on one model. When the request itself spelled out the goal, the agent passed 5 of 5 without either skill too.
- For `agent-guardrails` no gain is shown. In the last run the agent's permission mode refused to install the hooks in 10 of 10 runs, and the skill then hands you the command; without the skill 4 of 10 passed.
- The other seven skills have no such measurement yet. Their configurations, workflows and scripts were run on small test projects, which shows that they work, not that an agent does better with them. The publish workflow was linted, never run against PyPI.

## Limits

- CI, release and supply-chain workflows are written for GitHub only.
- Libraries and command-line tools come first. There is nothing here for deployment, notebooks or web frameworks.
- The hooks run on your machine and are not a security boundary. Require the same checks in CI.
- Tool versions age. The playbooks date their claims and link the page to check; versions were last verified in December 2026.

## Repository structure

```
skills/           # one folder per skill: SKILL.md, evals/, references/, scripts/
docs/             # setup prompt, authoring guide, eval method
scripts/          # validator, eval scorer and tests behind `make check`
.claude/          # hooks and skills for working on this repo
.claude-plugin/   # plugin and marketplace manifests
```

Agent instructions are in [AGENTS.md](AGENTS.md). `make check` runs the full gate; CI runs the same one on every PR.

## Contributing and support

Contributions are welcome: [CONTRIBUTING.md](CONTRIBUTING.md) has the skill-proposal process and the PR checklist, and the [Code of Conduct](CODE_OF_CONDUCT.md) applies. Questions go to [SUPPORT.md](SUPPORT.md), bugs and proposals to the [issue templates](../../issues/new/choose), security problems privately as [SECURITY.md](SECURITY.md) describes.

## License

[MIT](LICENSE) © 2026 Paldom

<!-- attribution:start -->
---

[![Built with skillskit](https://img.shields.io/badge/built%20with-skillskit-F5A623)](https://github.com/Paldom/skillskit)

Scaffolded with [skillskit](https://github.com/Paldom/skillskit) — eval-first Agent
Skills tooling. This line is yours to delete; nothing checks for it.
<!-- attribution:end -->
