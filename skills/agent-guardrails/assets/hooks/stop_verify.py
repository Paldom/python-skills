#!/usr/bin/env python3
"""Stop hook: refuse to end the turn while the repo's own commit gate would reject it.

Parity rule: an agent may only sign off a change set the commit gate accepts. When
`.pre-commit-config.yaml` exists this runs pre-commit itself over the changed +
untracked working-tree files — the same configured checks `git commit` runs (commit
time sees staged content, so partially staged files can differ). Auto-fixing hooks
exit non-zero AFTER repairing the tree, so it runs twice and the second verdict counts.
Exit 2 on Stop means "keep working". The `stop_hook_active` guard is MANDATORY: the
flag means the agent already had one fix round, so the hook re-verifies and, if still
red, releases (exit 0). One retry, no state, no loop. A release is reported through
`systemMessage` on stdout, because stderr on exit 0 only reaches the debug log.
Verifies the git worktree the session is in (the event's `cwd`) when it belongs to
this repository, else $CLAUDE_PROJECT_DIR. Stdlib only.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time

# No pre-commit in this repo: ONE fast, project-specific verify command (seconds,
# not minutes — it runs at the end of every turn; the full suite belongs in CI).
VERIFY_CMD = ["uv", "run", "ruff", "check", "."]
# Examples: ["make", "check"] · ["uv", "run", "pytest", "-q", "-x", "tests/smoke"]
TIMEOUT = 240  # total budget for the whole hook; keep the settings.json timeout above it,
# because a hook that hits the outer timeout is a silent pass
TAIL = 30


def active_root(payload: dict, project_dir: str) -> str:
    """The checkout to verify: the worktree the session is in, if it is one of ours.

    CLAUDE_PROJECT_DIR stays on the starting checkout when the agent moves into a
    git worktree; the event's `cwd` follows it. Use that worktree only when it shares
    this repository's git dir, otherwise stay on the project dir.
    """

    def git(cwd: str, *args: str) -> str:
        try:
            out = subprocess.run(
                ["git", "-C", cwd, "rev-parse", "--path-format=absolute", *args],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return out.stdout.strip() if out.returncode == 0 else ""

    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not os.path.isdir(cwd):
        return project_dir
    common = git(project_dir, "--git-common-dir")
    here, there = git(project_dir, "--show-toplevel"), git(cwd, "--show-toplevel")
    if not (common and here and there) or common != git(cwd, "--git-common-dir"):
        return project_dir
    if here == there:
        return project_dir  # same checkout: keep the project dir (it may be a subproject)
    # Another worktree of this repo: the same subdirectory inside it.
    return os.path.normpath(
        os.path.join(there, os.path.relpath(os.path.realpath(project_dir), os.path.realpath(here)))
    )


def gate_root(root: str) -> str:
    """The nearest directory from `root` up to the checkout's top with a pre-commit config.

    A session started in a monorepo subproject must still run the repository's own gate.
    """
    here = root
    while True:
        if os.path.isfile(os.path.join(here, ".pre-commit-config.yaml")):
            return here
        parent = os.path.dirname(here)
        if os.path.exists(os.path.join(here, ".git")) or parent == here:
            return root
        here = parent


def emit(message: str) -> None:
    sys.stderr.write(message + "\n")
    print(json.dumps({"systemMessage": message}))


_DEADLINE = time.monotonic() + TIMEOUT


def run(argv: list[str], cwd: str) -> subprocess.CompletedProcess:
    """Run within what is left of the shared budget (not TIMEOUT per call)."""
    remaining = _DEADLINE - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(argv, TIMEOUT)
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=remaining, cwd=cwd, check=False
    )


def git_files(root: str, *args: str) -> set[str]:
    """NUL-separated git file list: names with spaces survive, a git failure raises."""
    proc = run(["git", *args, "-z"], root)
    if proc.returncode != 0:
        raise OSError(f"git {args[0]} failed: {proc.stderr.strip()}")
    return {p for p in proc.stdout.split("\0") if p}


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    active = bool(payload.get("stop_hook_active"))
    root = active_root(payload, os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    root = gate_root(os.path.abspath(root))

    def block(reason: str, detail: str = "") -> int:
        tail = "\n".join(detail.splitlines()[-TAIL:])
        if active:
            emit(
                "stop-verify: still failing after a fix round — releasing to avoid a loop. NOT verified: "
                + reason
                + ("\n" + tail if tail else "")
            )
            return 0
        sys.stderr.write(reason + ("\n" + tail if tail else "") + "\n")
        return 2

    try:
        if os.path.isfile(os.path.join(root, ".pre-commit-config.yaml")):
            if shutil.which("pre-commit"):
                pc = ["pre-commit"]
            elif (
                shutil.which("uv")
                and run(["uv", "run", "--no-sync", "pre-commit", "--version"], root).returncode == 0
            ):
                pc = ["uv", "run", "--no-sync", "pre-commit"]
            else:
                return block(
                    "this repo has a commit gate (.pre-commit-config.yaml) but pre-commit is not runnable. "
                    "Install it (uv add --dev pre-commit && uv run pre-commit install --install-hooks) and "
                    "run it on the changed files until green before finishing."
                )
            # Unstaged + staged + untracked; no HEAD needed, so an unborn branch works.
            changed = git_files(root, "diff", "--relative", "--name-only", "--diff-filter=d")
            staged = git_files(
                root, "diff", "--cached", "--relative", "--name-only", "--diff-filter=d"
            )
            untracked = git_files(root, "ls-files", "--others", "--exclude-standard")
            touched = changed | staged | untracked
            if (
                not touched
                and not git_files(root, "diff", "--relative", "--name-only", "HEAD")
                and not git_files(root, "diff", "--cached", "--relative", "--name-only")
            ):
                return 0  # nothing changed at all
            # Deletion-only change sets leave no file to pass, but `always_run` hooks
            # still have to run: `--files` with an empty list does that.
            files = sorted(p for p in touched if os.path.isfile(os.path.join(root, p)))
            # Paths above are relative to `root` (--relative), also in a monorepo subproject.
            # With nothing left to pass (deletion-only), a non-existent placeholder keeps
            # pre-commit in working-tree mode; a bare `--files` would stash and check HEAD.
            files = files or [".stop-verify-no-files"]
            # `-name.py` would be read as an option by pre-commit.
            files = [f"./{p}" if p.startswith("-") else p for p in files]
            if run([*pc, "run", "--files", *files], root).returncode == 0:
                return 0  # clean first pass
            second = run(
                [*pc, "run", "--files", *files], root
            )  # auto-fixers converge on the second run
            if second.returncode == 0:
                return 0
            return block(
                "pre-commit would reject this change set — the same gate `git commit` runs. Fix, or run "
                f"`{' '.join(pc)} run --files <file>...` until green:",
                second.stdout + second.stderr,
            )
        proc = run(VERIFY_CMD, root)
        if proc.returncode == 0:
            return 0
        return block(
            f"Verification failed ({' '.join(VERIFY_CMD)}). Fix before finishing:",
            proc.stdout + proc.stderr,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        emit(f"stop-verify: could not run the gate ({exc}) — NOT verified")
        return 0


if __name__ == "__main__":
    sys.exit(main())
