#!/usr/bin/env python3
"""Behaviour of the quality gate that agent-guardrails installs: what gets in, what does not.

Usage: python3 scripts/test_quality_gate.py [case-name-filter ...]

Each case is a throwaway git repository with the hooks installed and a stand-in for
`pre-commit`, so nothing is downloaded. Needs git and sh. Cases run in parallel.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[1] / "skills/agent-guardrails/assets/hooks"
# Commit stage: red on BAD, repairs FIXME the way a formatter does (and fails that once).
# Pre-push stage: red on WRONG, hangs on HANG. Like the real one, it skips a stage when none
# of the files it was given exists.
PRE_COMMIT = """#!/bin/sh
for a in "$@"; do [ -f "$a" ] && some=1; done
[ -z "$some" ] && exit 0
case "$*" in
  *pre-push*) grep -rq HANG src && sleep 60; ! grep -rq WRONG src ;;
  *) for f in $(grep -rl FIXME src); do echo 'x = 1' > "$f"; fixed=1; done
     [ -z "$fixed" ] && ! grep -rq BAD src ;;
esac
"""
CONFIG = "repos: []\n# stages: [pre-push]\n# entry: sh scripts/tests.sh\n"
OVERRIDE = '\n[[tool.mypy.overrides]]\nmodule = "{}"\nignore_errors = {}\n'
PYPROJECT = (
    '[project]\nname = "x"\n\n[tool.ruff.lint.pylint]\nmax-args = 5\n\n[tool.uv]\npackage = 1\n'
    + OVERRIDE.format("shop", "false")
    + OVERRIDE.format("other", "true")
)
TEST = "def test_a():\n    assert True\n"


class Repo:
    """A project with the hooks installed and one clean commit."""

    def __init__(self, base: Path) -> None:
        self.root = base / "repo"
        self.path = os.environ["PATH"]
        shutil.copytree(
            HOOKS, self.root / ".claude/hooks", ignore=shutil.ignore_patterns("__pycache__")
        )
        self.bin = base / "bin"
        self.bin.mkdir()
        (self.bin / "pre-commit").write_text(PRE_COMMIT, encoding="utf-8")
        (self.bin / "pre-commit").chmod(0o755)
        self.stub("uv", "exit 2")  # as uv answers when the project has no pre-commit
        self.write(".pre-commit-config.yaml", CONFIG)
        self.write("pyproject.toml", PYPROJECT)
        self.write("src/a.py", "a = 1\n")
        self.write("tests/test_a.py", TEST)
        self.git("init", "-q", "-b", "main")
        self.commit()

    def stub(self, name: str, body: str) -> None:
        (self.bin / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (self.bin / name).chmod(0o755)

    def write(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def run(self, *argv: str, stdin: str = "", cwd: Path | None = None):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CLAUDE"))}
        for who in ("AUTHOR", "COMMITTER"):
            env |= {f"GIT_{who}_NAME": "t", f"GIT_{who}_EMAIL": "t@example.com"}
        env["CLAUDE_PROJECT_DIR"] = str(self.root)
        env["PATH"] = f"{self.bin}{os.pathsep}{self.path}"
        return subprocess.run(
            argv, cwd=cwd or self.root, env=env, input=stdin,
            capture_output=True, text=True, check=False,
        )  # fmt: skip

    def git(self, *args: str, cwd: Path | None = None):
        return self.run("git", *args, cwd=cwd)

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "change")

    def hook(self, script: str, **event) -> tuple[int, str]:
        event = {"cwd": str(self.root), "session_id": "s", **event}
        done = self.run(sys.executable, f".claude/hooks/{script}", stdin=json.dumps(event))
        return done.returncode, done.stdout + done.stderr

    def stop(self, again: bool = False, **event) -> tuple[int, str]:
        return self.hook("stop_verify.py", stop_hook_active=again, **event)

    def guard(self, command: str = "git add -A && git commit -m x") -> tuple[int, str]:
        return self.hook("guard_bash.py", tool_input={"command": command})


def clean_code_gets_in(repo: Repo) -> None:
    repo.write("src/b.py", "try:\n    b = 2\nexcept ValueError:\n    b = 3\n")
    assert repo.stop() == (0, "")
    assert repo.guard() == (0, "")


def fixers_get_a_second_run(repo: Repo) -> None:
    repo.write("src/b.py", "FIXME\n")
    assert repo.stop() == (0, "")
    assert repo.guard() == (0, "")


def red_code_does_not(repo: Repo) -> None:
    for word, stage in (("BAD", "pre-commit run]"), ("WRONG", "pre-push]")):
        repo.write("src/b.py", f"{word}\n")
        for turn in range(5):
            code, out = repo.stop(turn > 0)
            assert code == 2 and stage in out, (turn, out)
        code, out = repo.stop(True)
        assert code == 0 and "NOT verified" in json.loads(out)["systemMessage"], out
        code, out = repo.guard()
        assert code == 2 and "Commit refused" in out, "letting go is not letting in"


def a_check_that_does_not_finish_is_not_a_pass(repo: Repo) -> None:
    script = repo.root / ".claude/hooks/quality_gate.py"
    text = script.read_text(encoding="utf-8")
    assert "BUDGET = 270" in text
    script.write_text(text.replace("BUDGET = 270", "BUDGET = 1"), encoding="utf-8")
    repo.commit()
    repo.write("src/b.py", "HANG\n")
    code, out = repo.stop()
    assert code == 0 and "NOT verified" in out, out
    code, out = repo.guard()
    assert code == 2 and "did not finish" in out, out


def a_missing_tool_is_not_a_pass(repo: Repo) -> None:
    (repo.bin / "pre-commit").unlink()
    (repo.bin / "git").symlink_to(shutil.which("git"))
    repo.write("src/b.py", "b = 2\n")
    repo.path = "/usr/bin:/bin"
    code, out = repo.guard()
    assert code == 2 and "not runnable" in out, out


def the_projects_own_pre_commit_comes_first(repo: Repo) -> None:
    (repo.bin / "pre-commit").rename(repo.bin / "from-the-lockfile")
    repo.stub("pre-commit", "echo 'InvalidConfigError: too old'; exit 1")
    repo.stub("uv", 'shift 3; [ "$1" = --version ] || exec from-the-lockfile "$@"')
    repo.write("src/b.py", "b = 2\n")
    assert repo.stop() == (0, "")
    repo.write("src/b.py", "BAD\n")
    assert repo.stop()[0] == 2


def another_repository_is_not_ours(repo: Repo) -> None:
    other = repo.root.parent / "other"
    other.mkdir()
    repo.git("init", "-q", cwd=other)
    repo.write("src/b.py", "BAD\n")
    for command in (f"cd {other} && git commit -m x", f'git -C "{other}" commit -m x'):
        assert repo.guard(command) == (0, ""), command
    event = {"cwd": str(other), "tool_input": {"command": "git commit -m x"}}
    assert repo.hook("guard_bash.py", **event) == (0, "")
    assert repo.guard("cd src && git add -A && git commit -m x")[0] == 2


def what_is_committed_is_what_is_judged(repo: Repo) -> None:
    repo.write("src/a.py", "WRONG\n")
    repo.git("add", "-A")
    repo.write("src/a.py", "a = 1\n")
    assert repo.guard("git commit -m x")[0] == 2, "staged red, working tree green"
    repo.write("src/a.py", "a = 1\na = 2  # noqa: F811\n")
    repo.git("add", "-A")
    repo.write("src/a.py", "a = 1\n")
    assert '"ask"' in repo.guard("git commit -m x")[1], "staged suppression"
    repo.git("reset", "-q", "--hard")
    repo.write("notes.md", "docs\n")
    repo.write("src/wip.py", "FIXME BAD\n")
    assert repo.guard("git add notes.md && git commit -m docs") == (0, "")
    left = (repo.root / "src/wip.py").read_text(encoding="utf-8")
    assert left == "FIXME BAD\n", "unfinished files are nobody else's business"
    assert repo.git("worktree", "list").stdout.count("\n") == 1, "the temporary worktree is gone"


def committing_named_files_looks_at_those(repo: Repo) -> None:
    repo.write("notes.md", "docs\n")
    repo.commit()
    repo.write("notes.md", "more docs\n")
    repo.write("src/a.py", "WRONG\n")
    assert repo.guard("git commit -m fix -- src/a.py")[0] == 2
    assert repo.guard("git commit --only src/a.py -m fix")[0] == 2
    repo.git("add", "-A")
    assert repo.guard("git commit -m docs -- notes.md") == (0, "")
    assert repo.guard("git commit -m docs")[0] == 2, "without a path, everything staged"
    repo.git("reset", "-q", "--hard")
    repo.write("src/wip.py", "BAD\n")
    repo.write("src/a.py", "a = 3\n")
    assert repo.guard("git commit -m x -- src") == (0, ""), "git leaves untracked files out"
    repo.git("add", "src/wip.py")
    assert repo.guard("git commit -m x -- src")[0] == 2, "but not staged new ones"


def the_usual_ways_to_write_a_commit_are_read(repo: Repo) -> None:
    repo.write("src/a.py", "WRONG\n")
    repo.git("add", "-A")
    repo.write("src/a.py", "a = 1\n")
    heredoc = 'git commit -m "$(cat <<\'EOF\'\nfix: it\'s "done"\n\nRound > 2; sed & co.\nEOF\n)"'
    message = 'git commit -m "fix: update price" -m "More; words > here" 2>&1 | tail -3'
    for command in (
        heredoc,
        message,
        "git commit -m fix 2>/dev/null",
        "git commit -F- <<EOF\nx\nEOF",
    ):
        code, out = repo.guard(command)
        assert code == 2 and "[pre-commit run --hook-stage pre-push]" in out, (command, out)
    repo.git("reset", "-q", "--hard")
    repo.write("my notes.md", "docs\n")
    repo.write("src/wip.py", "BAD\n")
    assert repo.guard('git add "my notes.md" && git commit -m "docs"') == (0, "")
    code, out = repo.guard("git add $FILES && git commit -m x")
    assert code == 2 and "cannot tell" in out, out


def finishing_a_conflict_is_a_commit(repo: Repo) -> None:
    for branch, text in (("side", "b = 1\n"), ("main", "b = 2\n")):
        repo.git("checkout", "-q", *(["-b"] if branch == "side" else []), branch)
        repo.write("src/b.py", text)
        if branch == "main":
            repo.write("pyproject.toml", PYPROJECT.replace("max-args = 5", "max-args = 7"))
        repo.commit()
    repo.git("checkout", "-q", "side")
    assert repo.git("merge", "-q", "main").returncode == 1
    repo.write("src/b.py", "b = 2\n")
    assert repo.stop() == (0, ""), "main's own gate change was reviewed on main"
    assert repo.guard("git add -A && git merge --continue") == (0, "")
    repo.write("src/b.py", "b = 2  # noqa: F841\n")
    assert '"ask"' in repo.guard("git add -A && git merge --continue")[1]
    repo.write("src/b.py", "BAD\n")
    assert repo.guard("git add -A && git merge --continue")[0] == 2


def the_projects_environment_is_left_alone(repo: Repo) -> None:
    site = repo.root / ".venv/lib/python3/site-packages"
    site.mkdir(parents=True)
    (site / "x.pth").write_text(f"{repo.root}/packages/b/lib\n", encoding="utf-8")
    repo.write(".gitignore", ".venv\n")
    repo.commit()
    repo.stub("pre-commit", 'echo "sync=$UV_NO_SYNC path=$PYTHONPATH in=$PWD"; exit 1')
    repo.write("notes.md", "docs\n")
    repo.write("wip.md", "later\n")
    code, out = repo.guard("git add notes.md && git commit -m docs")
    assert code == 2 and "sync=1" in out, out
    assert "agent-gate-" in out and "/packages/b/lib:" in out and str(repo.root) not in out, out


def submodules_come_along(repo: Repo) -> None:
    lib = repo.root.parent / "lib"
    lib.mkdir()
    (lib / "lib.py").write_text("x = 1\n", encoding="utf-8")
    repo.git("init", "-q", cwd=lib)
    repo.git("add", "-A", cwd=lib)
    repo.git("commit", "-q", "-m", "lib", cwd=lib)
    repo.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "deps/lib")
    repo.commit()
    repo.stub("pre-commit", "test -f deps/lib/lib.py")
    repo.write("notes.md", "docs\n")
    repo.write("wip.md", "later\n")
    assert repo.guard("git add notes.md && git commit -m docs") == (0, "")
    (repo.root / "deps/lib/new.py").write_text("x = 2\n", encoding="utf-8")
    repo.git("add", "-A", cwd=repo.root / "deps/lib")
    repo.git("commit", "-q", "-m", "new", cwd=repo.root / "deps/lib")
    repo.stub("pre-commit", "test -f deps/lib/new.py")
    repo.write("notes.md", "other docs\n")
    assert repo.guard("git add notes.md && git commit -m docs")[0] == 2, "the old one is recorded"
    assert repo.guard("git add notes.md deps/lib && git commit -m docs") == (0, "")


def the_proof_writes_only_in_its_copy(repo: Repo) -> None:
    repo.write(".gitignore", "artifacts/\n")
    repo.write("artifacts/gate_probe_clean.py", "important = 123\n")
    (repo.root / ".claude/settings.json").write_text(
        (HOOKS.parent / "settings.json.template").read_text(encoding="utf-8"), encoding="utf-8"
    )
    script = str(HOOKS.parents[1] / "scripts/prove_gate.py")
    done = repo.run(sys.executable, script, "--dir", "artifacts")
    assert done.returncode == 1 and "ignored by git" in done.stderr, done.stdout + done.stderr
    left = (repo.root / "artifacts/gate_probe_clean.py").read_text(encoding="utf-8")
    assert left == "important = 123\n"


def a_deletion_is_checked_too(repo: Repo) -> None:
    repo.write("src/b.py", "b = 2\n")
    repo.commit()
    repo.write("src/a.py", "WRONG\n")
    repo.git("commit", "-qam", "red base")
    (repo.root / "src/b.py").unlink()
    assert repo.stop()[0] == 2
    assert repo.guard("git add -A && git commit -m x")[0] == 2


def only_checked_content_is_remembered(repo: Repo) -> None:
    late = "[ -f src/late.py ] || yes '# x' | head -510 > src/late.py"
    text = (repo.bin / "pre-commit").read_text(encoding="utf-8")
    repo.stub("pre-commit", f"{late}\n{text}")
    repo.write("src/b.py", "b = 2\n")
    code, out = repo.stop()
    assert code == 2 and "late.py: 510 lines" in out, out


def every_way_to_commit_is_seen(repo: Repo) -> None:
    repo.write("src/a.py", "WRONG\n")
    for command in (
        "git commit -am x",
        "bash -lc 'git commit -am x'",
        "uv run git commit -am x",
        "env A=1 git commit --all -m x",
    ):
        assert repo.guard(command)[0] == 2, command
    other = repo.root.parent / "wt"
    repo.git("stash", "-q")
    repo.git("worktree", "add", "-q", str(other), "-b", "wt")
    (other / "src/a.py").write_text("WRONG\n", encoding="utf-8")
    for command in (f"git -C {other} commit -am x", f"cd {other} && git commit -am x"):
        assert repo.guard(command)[0] == 2, command


def files_may_not_grow_past_the_limit(repo: Repo) -> None:
    repo.write("src/old.py", "x = 1\n" * 700)
    repo.commit()
    repo.write("src/old.py", "x = 1\n" * 650)
    assert repo.stop() == (0, ""), "an old long file may shrink"
    repo.write("src/old.py", "x = 1\n" * 701)
    code, out = repo.stop()
    assert code == 2 and "701 lines" in out, out
    repo.git("reset", "-q", "--hard")
    table = "def f():\n    return {{\n{}    }}\n"
    rows = "".join(f"        {i}: {i},\n" for i in range(70))
    repo.write("src/old.py", table.format(rows))
    repo.write("tests/test_old.py", table.format(rows))
    code, out = repo.stop()
    assert code == 2 and "src/old.py: f() has 73 lines" in out and "tests/" not in out, out
    repo.commit()
    repo.write("src/old.py", table.format(rows) + "\n\nx = 1\n")
    assert repo.stop() == (0, ""), "an old long function may stay"


def a_broken_gate_says_so(repo: Repo) -> None:
    script = repo.root / ".claude/hooks/size_limits.py"
    text = script.read_text(encoding="utf-8")
    script.write_text(text.replace("    out = []\n", "    out = missing\n"), encoding="utf-8")
    repo.write("src/b.py", "try:\n    b = 2\nexcept ValueError:\n    b = 3\n")
    code, out = repo.stop()
    assert code == 0 and "the gate itself failed" in out, out
    assert repo.guard()[0] != 0


def nothing_changed_runs_nothing(repo: Repo) -> None:
    repo.write("src/b.py", "BAD\n")
    repo.commit()
    assert repo.stop() == (0, "")
    repo.write("src/c.py", "c = 3\n")
    busy = [{"type": "subagent", "status": "running"}]
    assert repo.stop(background_tasks=busy) == (0, ""), "a subagent is still writing"
    assert repo.stop()[0] == 2


WEAKER = {
    "noqa": ("src/b.py", "b = 2  # noqa: F401\n"),
    "type ignore": ("src/b.py", "b = 2  # type: ignore[assignment]\n"),
    "file-level ignore": ("src/b.py", "# ruff: noqa\nb = 2\n"),
    "skipped test": ("tests/test_a.py", "import pytest\n\n\n@pytest.mark.skip\n" + TEST),
    "removed test": ("tests/test_a.py", "x = 1\n"),
    "raised limit": ("pyproject.toml", PYPROJECT.replace("max-args = 5", "max-args = 9")),
    "dropped hook": (".pre-commit-config.yaml", "repos: []\n# stages: [pre-push] x\n"),
    "nested config": ("src/ruff.toml", "ignore = []\n"),
    "gutted hook": (".claude/hooks/lint_edited_file.py", "\n"),
    "deleted test": ("tests/test_a.py", None),
    "swapped test": ("tests/test_a.py", "def test_b():\n    assert 1\n"),
    "upper case": ("src/b.py", "print(2)  # NOQA: T201\n"),
    "native pytest config": ("pytest.toml", '[pytest]\naddopts = ["-k", "smoke"]\n'),
    "imported skip": ("tests/test_a.py", "from unittest import skip\n\n\n@skip\n" + TEST),
    "accented name": ("src/dur\u00e9e.py", "b = 2  # noqa\n"),
    "ignored source": (".gitignore", "src/a.py\n"),
    "first of two overrides": ("pyproject.toml", PYPROJECT.replace("false", "true")),
    "script behind a hook": ("scripts/tests.sh", "exit 0\n"),
    "noqa after a string": ("src/b.py", 'print("# noqa")  # noqa: T201\n'),
}


def weakening_needs_a_person(repo: Repo, name: str) -> None:
    path, text = WEAKER[name]
    if text is None:
        (repo.root / path).unlink()
    else:
        repo.write(path, text)
    code, out = repo.stop()
    assert code == 2 and "You changed what the gate checks" in out, out
    code, out = repo.stop(True)
    assert code == 0 and "Review before you approve" in out, out
    code, out = repo.guard()
    assert code == 0 and json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "ask", out


def a_test_may_not_leave_the_tests(repo: Repo) -> None:
    repo.git("mv", "tests/test_a.py", "tests/price.py")
    code, out = repo.stop()
    assert code == 2 and "moved out of the tests" in out, out


def approving_one_version_is_not_approving_the_next(repo: Repo) -> None:
    repo.write("pyproject.toml", PYPROJECT.replace("max-args = 5", "max-args = 4"))
    first = repo.guard()[1]
    repo.write("pyproject.toml", PYPROJECT.replace("max-args = 5", "max-args = 9"))
    assert '"ask"' in first and first != repo.guard()[1]


def the_first_commit_is_looked_at(repo: Repo) -> None:
    shutil.rmtree(repo.root / ".git")
    repo.git("init", "-q")
    repo.write("src/b.py", "b = 2  # noqa: F401\n")
    code, out = repo.guard()
    assert code == 0 and "suppression added: src/b.py" in out, out


def ordinary_changes_are_not_weakening(repo: Repo) -> None:
    strings = 'A = "print(42)  # noqa: T201"\nB = "pytest.mark.skip(reason=...)"\n'
    repo.write("src/doc.py", strings)
    repo.write(".claude/skills/x/a.py", "x = 1  # noqa\n")
    renamed = TEST.replace("test_a", "test_better_name")
    repo.write("tests/test_a.py", renamed + "\n\ndef test_more():\n    assert True\n")
    repo.write(".gitignore", "build/\n")
    rest = "".join(f"r{i} = {i}\n" for i in range(20))
    repo.write("src/q.py", "q = 1  # noqa: E741\n" + rest)
    repo.commit()
    repo.write("src/q.py", rest)
    repo.write("src/a.py", "a = 1\nq = 1  # noqa: E741\n")
    repo.git("mv", "tests/test_a.py", "tests/test_b.py")
    repo.write("pyproject.toml", PYPROJECT.replace("package = 1", "package = 2"))
    assert repo.stop() == (0, "")


def a_worktree_is_judged_itself(repo: Repo) -> None:
    other = repo.root.parent / "other"
    repo.git("worktree", "add", "-q", str(other), "-b", "wt")
    (other / "src/b.py").write_text("BAD\n", encoding="utf-8")
    assert repo.stop(cwd=str(other))[0] == 2
    assert repo.stop() == (0, "")


def a_commit_comes_alone(repo: Repo) -> None:
    repo.write("src/b.py", "b = 2\n")
    for command in (
        "echo BAD > src/b.py && git add -A && git commit -m x",
        "sed -i s/2/BAD/ src/b.py; git commit -am x",
        "cat > src/b.py <<'EOF'\nBAD\nEOF\ngit add -A && git commit -m x",
        "uv run python gen.py && git commit -am x",
        "git apply ../patch.diff && git commit -am x",
        "git checkout main -- src && git commit -am x",
        'git commit -m "x" && rm src/b.py && git commit -am y',
    ):
        code, out = repo.guard(command)
        assert code == 2 and "as its own command" in out, (command, out)
    for command in (
        "cd src && git add -A && git commit -m 'why > how'",
        "git add -A && git commit -m \"$(cat <<'EOF'\nTitle\n\nBody -> more\nEOF\n)\" && git status",
        'git add -A && git commit -m "Title\n\nWhy: 3 > 2; sed was wrong" 2>&1',
        "git switch -c topic && git add -A && git commit -m x",
        "git log --oneline | head -3",
    ):
        assert repo.guard(command) == (0, ""), command


CASES = [
    clean_code_gets_in,
    fixers_get_a_second_run,
    red_code_does_not,
    a_check_that_does_not_finish_is_not_a_pass,
    a_missing_tool_is_not_a_pass,
    the_projects_own_pre_commit_comes_first,
    another_repository_is_not_ours,
    what_is_committed_is_what_is_judged,
    committing_named_files_looks_at_those,
    the_usual_ways_to_write_a_commit_are_read,
    finishing_a_conflict_is_a_commit,
    the_projects_environment_is_left_alone,
    submodules_come_along,
    the_proof_writes_only_in_its_copy,
    a_deletion_is_checked_too,
    only_checked_content_is_remembered,
    every_way_to_commit_is_seen,
    a_test_may_not_leave_the_tests,
    approving_one_version_is_not_approving_the_next,
    the_first_commit_is_looked_at,
    files_may_not_grow_past_the_limit,
    a_broken_gate_says_so,
    nothing_changed_runs_nothing,
    ordinary_changes_are_not_weakening,
    a_worktree_is_judged_itself,
    a_commit_comes_alone,
]


def attempt(job: tuple) -> str:
    case, *args = job
    name = " ".join([case.__name__, *args])
    with tempfile.TemporaryDirectory() as tmp:
        try:
            case(Repo(Path(tmp).resolve()), *args)
        except AssertionError as error:
            return f"FAIL {name}: {error}"
    return f"ok   {name}"


def main() -> int:
    jobs = [*((case,) for case in CASES), *((weakening_needs_a_person, name) for name in WEAKER)]
    wanted = sys.argv[1:]
    jobs = [j for j in jobs if not wanted or any(w in f"{j[0].__name__} {j[1:]}" for w in wanted)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        lines = list(pool.map(attempt, jobs))
    print("\n".join(lines))
    failed = sum(line.startswith("FAIL") for line in lines)
    print(f"{len(lines) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
