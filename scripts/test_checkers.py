#!/usr/bin/env python3
"""Regression cases for the scripts the skills ship: setups that were once judged wrong.

Usage: python3 scripts/test_checkers.py

Every case is a repository a checker got wrong (an aggregator that only prints a
result, a floor that `select = []` passed, a production job without OIDC next to a
rehearsal job with it). Stdlib only (Python >= 3.11); nothing is installed.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def check(script: str, files: dict[str, str], *args: str) -> tuple[int, str]:
    with tempfile.TemporaryDirectory() as tmp:
        for name, text in files.items():
            path = Path(tmp) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        cmd = [sys.executable, str(ROOT / "skills" / script), *[a.format(tmp=tmp) for a in args]]
        done = subprocess.run(cmd, capture_output=True, text=True, cwd=tmp, check=False)
        return done.returncode, done.stdout + done.stderr


def load(script: str):
    spec = importlib.util.spec_from_file_location("checked", ROOT / "skills" / script)
    module = importlib.util.module_from_spec(spec)
    sys.modules["checked"] = module
    sys.path.insert(0, str((ROOT / "skills" / script).parent))  # modules next to it
    spec.loader.exec_module(module)
    return module


AGGREGATOR = """on: pull_request
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: pytest
  lint:
    runs-on: ubuntu-latest
    steps:
      - run: ruff check
  all-checks-passed:
    if: always()
    needs: [test, lint]
    runs-on: ubuntu-latest
    steps:
      - {step}
"""


def test_aggregator_must_test_every_result() -> None:
    def run(step: str) -> int:
        files = {".github/workflows/ci.yml": AGGREGATOR.replace("{step}", step)}
        return check("python-ci/scripts/check_workflows.py", files, "--repo", "{tmp}")[0]

    both = "needs.test.result != 'success' || needs.lint.result != 'success'"
    assert run(f"if: {both}\n        run: exit 1") == 0
    each = "contains(needs.*.result, 'failure') || contains(needs.*.result, 'cancelled')"
    assert run(f"if: {each}\n        run: exit 1") == 1, "a skipped job passes"
    each += " || contains(needs.*.result, 'skipped')"
    assert run(f"if: {each}\n        run: exit 1") == 0
    env = "env:\n          T: ${{ needs.test.result }}\n          L: ${{ needs.lint.result }}\n"
    assert run(env + '        run: test "$T" = success && test "$L" = success') == 0
    green = "uses: re-actors/alls-green@" + "a" * 40
    assert run(green + "\n        with:\n          jobs: ${{ toJSON(needs) }}") == 0
    assert run("run: echo re-actors/alls-green@v1") == 1
    assert run("run: echo \"${{ needs.test.result == 'success' }}\"") == 1, "printed only"
    assert run("if: needs.test.result != 'success'\n        run: exit 1") == 1, "lint untested"
    assert run(f"if: {both}\n        run: echo failed") == 1, "nothing fails"
    assert run(f"if: {both.replace('||', '&&')}\n        run: exit 1") == 1, "both must fail"
    lint = "if: needs.lint.result != 'success'\n        run: "
    split = "if: needs.test.result != 'success'\n        run: exit 1\n      - " + lint
    assert run(split + "exit 1") == 0, "one step per job"
    assert run(split + "echo bad") == 1, "the lint step only prints"
    shell = 'run: |\n          if [ "${{ needs.test.result }}" != "success" ] && '
    shell += '[ "${{ needs.lint.result }}" != "success" ]; then exit 1; fi'
    assert run(shell) == 1, "a script that needs both to fail"
    commented = AGGREGATOR.replace(
        "[test, lint]", "# keep in sync\n      - test # suite\n      - lint"
    )
    step = "if: needs.test.result != 'success'\n        run: exit 1"
    files = {".github/workflows/ci.yml": commented.replace("{step}", step)}
    assert check("python-ci/scripts/check_workflows.py", files, "--repo", "{tmp}")[0] == 1
    weak = both.replace("needs.lint.result != 'success'", "needs.lint.result == 'failure'")
    assert run(f"if: {weak}\n        run: exit 1") == 1, "a cancelled lint passes"


def test_workflow_triggers_and_pins() -> None:
    script = "python-ci/scripts/check_workflows.py"
    lock = ".github/workflows/actions.lock"

    def run(on: str, step: str = "run: echo", extra: dict[str, str] | None = None) -> str:
        text = f"{on}\npermissions:\n  contents: read\njobs:\n  a:\n    steps:\n      - {step}\n"
        files = {".github/workflows/w.yml": text, **(extra or {})}
        return check(script, files, "--repo", "{tmp}", "--require-merge-group")[1]

    for on in ("on: pull_request_target", "on: [push, pull_request_target]"):
        assert "W002" in run(on), on
    assert "W002" not in run("on: push  # never pull_request_target")
    assert "W003" not in run("on: [push, merge_group]")
    assert "E001" in run("on: push", "{uses: actions/checkout@v4}"), "a flow mapping"
    composite = "runs:\n  steps:\n    - uses: actions/cache@v6\n"
    assert "E001" in run("on: push", extra={".github/actions/x/action.yml": composite})
    entry = "workflows:\n    '.github/workflows/{}':\n        - 'actions/checkout@v7.0.1'\n"
    step = "uses: actions/checkout@v7.0.1"
    assert "E001" not in run("on: push", step, {lock: entry.format("w.yml")}), "GitHub's lockfile"
    assert "E001" in run("on: push", step, {lock: entry.format("other.yml")}), "not onboarded"
    axis = "on: push\njobs:\n  a:\n    strategy:\n      matrix:\n        python: ['3.9',\n          3.10]\n"
    assert "E002" in check(script, {".github/workflows/w.yml": axis}, "--repo", "{tmp}")[1]


def test_ruff_floor() -> None:
    skill = (ROOT / "skills/python-lint/SKILL.md").read_text(encoding="utf-8")
    profile = re.search(r"```toml\n(\[tool\.ruff\]\n.*?)```", skill, re.S).group(1)
    project = '[project]\nname = "x"\nrequires-python = ">=3.11"\n'

    def run(text: str) -> tuple[int, str]:
        files = {"pyproject.toml": project + text, "tests/a.py": ""}
        return check("python-lint/scripts/check_ruff_config.py", files, "--floor")

    code, out = run(profile)
    assert code == 0, out
    thin = profile.replace('"E", ', "").replace('"TID", ', "")
    code, out = run(thin)
    assert thin != profile and code == 1 and "E, TID not enabled" in out, out
    assert run(profile.replace("max-statements = 40", "max-statements = 400"))[0] == 1
    for size in ("PLR09", "PLR0915", "C901"):
        muted = profile.replace('ignore = ["E501"', f'ignore = ["{size}", "E501"')
        code, out = run(muted)
        assert muted != profile and code == 1 and "size limits" in out, (size, out)
    empty = re.sub(
        r"select = \[.*?\n\]", 'select = []\nextend-select = ["S", "C90"]', profile, flags=re.S
    )
    code, out = run(empty)
    assert code == 1 and "floor:" in out, out


def test_project_lint_needs_an_installed_tool() -> None:
    script = "python-project-lint/scripts/check_project_lint.py"
    pyproject = '[project]\nname = "x"\n[tool.deptry]\n'
    assert check(script, {"pyproject.toml": pyproject}, "--root", "{tmp}")[0] == 1
    pinned = pyproject + '[dependency-groups]\ndev = ["deptry==0.25.1"]\n'
    assert check(script, {"pyproject.toml": pinned}, "--root", "{tmp}")[0] == 0
    elsewhere = pyproject + '[dependency-groups]\nlint = ["deptry==0.25.1"]\n'
    assert check(script, {"pyproject.toml": elsewhere}, "--root", "{tmp}")[0] == 1
    default = elsewhere + '[tool.uv]\ndefault-groups = ["lint"]\n'
    assert check(script, {"pyproject.toml": default}, "--root", "{tmp}")[0] == 0
    included = elsewhere + 'dev = [{include-group = "lint"}]\n'
    assert check(script, {"pyproject.toml": included}, "--root", "{tmp}")[0] == 0
    broken = pinned + '[tool.importlinter]\nroot_package = "x"\ncontracts = 1\n'
    code, out = check(script, {"pyproject.toml": broken}, "--root", "{tmp}")
    assert code == 1 and "Traceback" not in out, out
    odd = pinned + '[tool.importlinter]\nroot_package = "x"\ncontracts = ["domain"]\n'
    code, out = check(script, {"pyproject.toml": odd}, "--root", "{tmp}")
    assert code == 1 and "is not a table" in out and "Traceback" not in out, out


def test_included_requirements_are_read() -> None:
    script = "python-supply-chain/scripts/check_supply_chain.py"
    hashed = f"a==1.0 --hash=sha256:{'0' * 64}\n"
    files = {"requirements.txt": hashed + "-r more.in\n", "more.in": hashed}
    assert "hash-pinned requirements" in check(script, files, "--root", "{tmp}")[1]
    files["more.in"] = hashed.replace("==", ">=")
    assert "only partly hash-pinned" in check(script, files, "--root", "{tmp}")[1], "a range"
    files["more.in"] = hashed.replace("a==1.0", "a>=1.0 ; sys_platform == 'win32'")
    assert "only partly hash-pinned" in check(script, files, "--root", "{tmp}")[1], "a marker"
    files["more.in"] = "b==1.0\n-r requirements.txt\n"
    assert "only partly hash-pinned" in check(script, files, "--root", "{tmp}")[1]


def test_release_order_and_oidc() -> None:
    mod = load("python-release/scripts/check_release_setup.py")
    order = [
        "1.0.dev1",
        "1.0a1",
        "1.0b2",
        "1.0rc1.dev1",
        "1.0rc1",
        "1.0rc1.post0",
        "1.0rc2",
        "1.0",
        "1.0+build.2",
        "1.0+build.10",
        "1.0-1",
        "1.0.post2",
        "1.0.1",
        "1!0.5",
    ]
    shuffled = [*order[3:], *order[:3]]
    assert sorted(shuffled, key=mod.tag_order) == order
    assert mod.tag_order("v1.2") == mod.tag_order("1.2.0")
    oidc = "    permissions:\n      id-token: write\n"
    job = "  {name}:\n    runs-on: ubuntu-latest\n{perm}    steps:\n      - run: uv publish\n"
    test_job = job.format(name="testpypi", perm=oidc)
    assert mod.publish_job_has_oidc("on: push\njobs:\n" + test_job)
    bare = "on: push\njobs:\n" + test_job + job.format(name="pypi", perm="")
    assert not mod.publish_job_has_oidc(bare), "the production job has no permission"
    quoted = bare.replace("  pypi:", '  "pypi":')
    assert not mod.publish_job_has_oidc(quoted), "a quoted job name is a job"
    inline = job.format(name="pypi", perm="    permissions: {id-token: write}\n")
    assert mod.publish_job_has_oidc("on: push\njobs:\n" + inline)
    wide = "on: push\njobs:\n    build:\n        permissions:\n            id-token: write\n"
    wide += "    pypi:\n        steps:\n            - run: uv publish\n"
    assert not mod.publish_job_has_oidc(wide), "four-space indent, permission on another job"


def test_release_trigger_is_read_from_the_on_block() -> None:
    def run(head: str, job: str = "publish") -> str:
        body = f"jobs:\n  {job}:\n    permissions:\n      id-token: write\n    steps:\n      - run: uv publish\n"
        files = {
            "pyproject.toml": '[project]\nname = "x"\nversion = "1.0"\n',
            ".github/workflows/publish.yml": head + body,
        }
        return check("python-release/scripts/check_release_setup.py", files, "--repo", "{tmp}")[1]

    main = "on:\n  push:\n    branches: [main]\nconcurrency:\n  group: release\n"
    assert "WARN tag-trigger" in run(main, "release"), "a job name is no trigger"
    assert "OK tag-trigger" in run("on: [release]\n")
    noted = "# no PYPI_API_TOKEN, never pull_request_target\non:\n  push:\n    tags: ['v*']\n"
    out = run(noted)
    assert "legacy-token" not in out and "dangerous-trigger" not in out, "comments"
    odd = check(
        "python-release/scripts/check_release_setup.py",
        {"pyproject.toml": 'project = "x"\n'},
        "--repo",
        "{tmp}",
    )
    assert odd[0] == 1 and "Traceback" not in odd[1], odd


def test_commented_out_controls_do_not_count() -> None:
    script = "python-supply-chain/scripts/check_supply_chain.py"
    files = {
        ".github/dependabot.yml": "version: 2\nupdates:\n#  - package-ecosystem: uv\n",
        ".github/workflows/s.yml": "jobs:\n  a:\n    steps:\n    # - uses: gitleaks/gitleaks-action@v3\n",
        "pylock.toml": "",
    }
    out = check(script, files, "--root", "{tmp}")[1]
    assert "FAIL dependabot-python" in out and "WARN secret-scan-ci" in out, out
    assert "PASS lockfile: pylock.toml" in out, out


def test_default_stages_need_an_installed_hook_type() -> None:
    script = "python-precommit/scripts/check_precommit_config.py"
    repos = "repos:\n  - repo: local\n    hooks:\n      - id: x\n"

    def run(head: str) -> int:
        return check(script, {".pre-commit-config.yaml": head + repos}, "--strict")[0]

    assert run("default_stages: [pre-push]\n") == 1
    assert run("default_stages:\n  - pre-commit\n") == 0
    assert run("default_install_hook_types: [pre-push]\ndefault_stages: [pre-push]\n") == 0


def test_cooldown_is_judged_per_python_entry() -> None:
    script = "python-supply-chain/scripts/check_supply_chain.py"
    uv = "  - package-ecosystem: uv\n    directory: /\n"
    actions = "  - directory: /\n    package-ecosystem: github-actions\n    cooldown:\n      default-days: 7\n"
    cool = "    cooldown:\n      default-days: 7\n"

    def passes(entries: str) -> bool:
        files = {".github/dependabot.yml": "version: 2\nupdates:\n" + entries}
        out = check(script, files, "--root", "{tmp}")[1]
        return "cooldown configured" in out

    assert passes(uv + cool + actions)
    assert not passes(uv + actions), "the cooldown is on another ecosystem"
    assert not passes(uv + cool + uv.replace("/", "/docs")), "one of two entries has none"


def test_coverage_flag_overrides_the_config() -> None:
    base = '[tool.coverage.report]\nfail_under = 85\n[tool.pytest.ini_options]\naddopts = "{}"\n'

    def run(addopts: str) -> int:
        files = {"pyproject.toml": base.replace("{}", addopts)}
        return check("python-testing/scripts/check_test_config.py", files, "--root", "{tmp}")[0]

    assert run("--cov") == 0
    assert run("--cov --cov-fail-under=0") == 1
    shadow = {"pyproject.toml": base.replace("{}", "--cov"), "setup.cfg": "[coverage:report]\n"}
    code = check("python-testing/scripts/check_test_config.py", shadow, "--root", "{tmp}")[0]
    assert code == 1, "setup.cfg wins over pyproject.toml"
    for value, want in (("0", 1), ("0.0", 1), ("80", 0)):
        ini = f"[run]\nbranch = true\n[report]\nfail_under = {value}\n"
        files = {".coveragerc": ini, "pyproject.toml": "[tool.pytest]\n"}
        script = "python-testing/scripts/check_test_config.py"
        assert check(script, files, "--root", "{tmp}")[0] == want, value


def test_coverage_is_judged_where_it_is_configured() -> None:
    script = "python-testing/scripts/check_test_config.py"
    pytest = '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
    zero = "[run]\nbranch = true\n[report]\nfail_under = 0\n"
    cfg = "[tool:pytest]\n[coverage:run]\nbranch = true\n[coverage:report]\nfail_under = {}\n"
    gate = "[tool.coverage.run]\nbranch = true\n[tool.coverage.report]\nfail_under = 85\n"
    override = "[pytest]\naddopts = --cov --cov-fail-under=0\n"
    for files, want in (
        ({"pyproject.toml": pytest, ".coveragerc.toml": zero}, 1),
        ({"setup.cfg": cfg.format(0)}, 1),
        ({"setup.cfg": cfg.format(80)}, 0),
        ({"pyproject.toml": gate, "pytest.ini": override}, 1),
        ({"pyproject.toml": pytest + gate}, 0),
    ):
        code, out = check(script, files, "--root", "{tmp}")
        assert code == want, (files, out)
    assert "coverage is not" in check(script, {"pyproject.toml": pytest}, "--root", "{tmp}")[1]


def test_py_typed_location() -> None:
    mod = load("python-typing/scripts/check_py_typed.py")
    assert mod.contains_marker(["x-1.0/src/pkg/py.typed"], "pkg", nested=True)
    assert not mod.contains_marker(["x-1.0/tests/fixtures/pkg/py.typed"], "pkg", nested=True)
    assert mod.contains_marker(["x-1.0.data/purelib/pkg/py.typed"], "pkg")
    assert not mod.contains_marker(["other/pkg/py.typed"], "pkg")
    script = "python-typing/scripts/check_py_typed.py"
    space = {"src/acme/tool/__init__.py": "", "src/acme/tool/py.typed": ""}
    assert check(script, space, "--package", "acme.tool", "--source-only")[0] == 0, "a namespace"


def test_wheel_check_ignores_markers_of_other_packages() -> None:
    mod = load("python-packaging/scripts/check_wheel.py")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name in (
            "src/x/py.typed",
            "packages/y/src/y/py.typed",
            "packages/y/pyproject.toml",
            ".claude/worktrees/w/src/x/py.typed",
        ):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).touch()
        assert mod.find_source_py_typed(root) == ["x/py.typed"]


def test_recipes_pass_their_own_checker() -> None:
    """Every complete workflow the skills print, as printed."""
    seen = 0
    for doc in sorted((ROOT / "skills").rglob("*.md")):
        for block in re.findall(r"```ya?ml\n(.*?)```", doc.read_text(encoding="utf-8"), re.S):
            if not (re.search(r"^on:", block, re.M) and re.search(r"^jobs:", block, re.M)):
                continue
            # A template with visible holes for the owner to fill.
            block = re.sub(r"@<[a-z-]*sha>", "@" + "a" * 40, block)
            seen += 1
            code, out = check(
                "python-ci/scripts/check_workflows.py",
                {".github/workflows/w.yml": block},
                "--repo",
                "{tmp}",
            )
            assert code == 0, (doc.name, out)
            # zizmor (artipacked) fails a checkout that keeps the token for no reason.
            checkouts = len(re.findall(r"uses: actions/checkout@", block))
            assert block.count("persist-credentials:") == checkouts, (doc.name, block[:80])
    assert seen >= 5, seen


def test_stop_gate_finds_the_repository_config() -> None:
    mod = load("agent-guardrails/assets/hooks/quality_gate.py")
    with tempfile.TemporaryDirectory() as tmp:
        sub = os.path.join(tmp, "packages", "a")
        os.makedirs(sub)
        assert mod.gate_root(sub) == sub
        os.mkdir(os.path.join(tmp, ".git"))
        Path(tmp, ".pre-commit-config.yaml").write_text("repos: []\n", encoding="utf-8")
        assert mod.gate_root(sub) == tmp
        os.mkdir(os.path.join(sub, ".git"))  # a checkout of its own: do not climb out of it
        assert mod.gate_root(sub) == sub


def test_guardrail_audit_accepts_what_the_skill_ships() -> None:
    assets = ROOT / "skills/agent-guardrails/assets"
    files = {f".claude/hooks/{p.name}": p.read_text() for p in (assets / "hooks").glob("*.py")}
    files[".claude/settings.json"] = (assets / "settings.json.template").read_text()
    files["AGENTS.md"] = "# Rules\n"
    config = "repos:\n  - hooks:\n      - id: complexipy\n      - id: mypy\n      - id: pytest\n"
    audit = "agent-guardrails/scripts/check_guardrails.py"
    code, out = check(audit, files | {".pre-commit-config.yaml": config})
    assert code == 0 and "WARN" not in out, out
    untested = config.replace("pytest", "ruff  # not pytest")
    code, out = check(audit, files | {".pre-commit-config.yaml": untested})
    assert "does not run tests" in out, out
    code, out = check(audit, files)
    assert code == 0 and "WARN" not in out, "without pre-commit the shipped list covers it"
    gate = files[".claude/hooks/quality_gate.py"]
    files[".claude/hooks/quality_gate.py"] = gate.replace('"mypy"', '"ruff"')
    assert "does not run a type checker" in check(audit, files)[1]


GUARD = "agent-guardrails/assets/hooks/guard_bash.py"


def test_bash_guard() -> None:
    push = "git push --force origin main"
    blocked = (
        push,
        f"ls | xargs -n 1 {push}",
        f"bash <<'EOF'\n{push}\nEOF",
        f"bash -s arg <<'EOF'\n{push}\nEOF",
        f"echo \"x <<'EOF' # y\"\n{push}",
        f"echo 'a << b' # c\n{push}",
        f"cat <<EOF\n$({push})\nEOF",
        f"cat <<EOF\nhi\nEOF\n{push}",
        f'eval "{push}"',
        f'echo "$({push})"',
        f'echo "`{push}`"',
        "git config core.hooksPath /dev/null",
        "git push --no-verify",
    )
    allowed = (
        f"xargs echo {push}",
        f"cat <<EOF\n{push} is reserved\nEOF",
        f"cat <<'EOF'\n`{push}`\nEOF",
        f"cat <<'END-DOC'\n{push}\nEND-DOC",
        f"cat <<'EOF'\n  EOF\n{push}\nEOF",
        f"bash -c 'cat' <<'EOF'\n{push}\nEOF",
        f"bash ./render.sh <<'EOF'\n{push}\nEOF",
        f"cat <<'END DOC'\n{push}\nEND DOC",
        f"cat <<\\EOF\n{push}\nEOF",
        f"cat <<'EOF' && bash --version\n{push}\nEOF",
        f"echo '{push}'",
        "git config core.hooksPath; ls",
        "git config --unset core.hooksPath",
    )
    for want, commands in ((2, blocked), (0, allowed)):
        for command in commands:
            event = json.dumps({"tool_input": {"command": command}})
            cmd = [sys.executable, str(ROOT / "skills" / GUARD)]
            done = subprocess.run(cmd, input=event, capture_output=True, text=True, check=False)
            assert done.returncode == want, (command, done.returncode)


def main() -> int:
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    for name, test in tests:
        test()
        print(f"ok  {name}")
    print(f"OK: {len(tests)} passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
