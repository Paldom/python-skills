#!/usr/bin/env python3
"""Stop hook: refuse to end the turn while `make check` is red.

AGENTS.md names `make check` as the only gate, so an agent may sign off only what
that gate accepts — the same rule the bundled agent-guardrails skill installs in
consumer repos. Exit 2 on Stop means "keep working"; stderr carries the failing
output. The `stop_hook_active` guard is mandatory: the flag means the agent already
had one fix round, so the hook re-verifies and, if still red, releases (exit 0) with a
visible NOT-verified message. One retry, no state, no loop; CI stays the authority.
A clean working tree skips the run; a dirty one runs the full gate, pre-existing
changes included. Verifies the worktree the session is in, not only the start checkout.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

TAIL_LINES = 30
# Below the 240 s wired in settings.json, so a slow gate reports instead of
# vanishing: a hook that hits the outer timeout is silently non-blocking.
MAKE_TIMEOUT = 200


def release(message: str) -> None:
    """Exit-0 path that still reaches the transcript.

    On exit 0 Claude Code shows stderr only in its debug log; `systemMessage` on
    stdout is the documented channel for a warning the user should actually see.
    """
    sys.stderr.write(message + "\n")
    print(json.dumps({"systemMessage": message}))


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


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0  # unparseable event: never block on our own bug
    project_dir = active_root(payload, os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    if not os.path.isfile(os.path.join(project_dir, "Makefile")):
        return 0

    try:
        status = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-C",
                project_dir,
                "status",
                "--porcelain",
                "--untracked-files=normal",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if status.returncode == 0 and not status.stdout.strip():
            return 0  # clean tree: nothing to verify
    except (OSError, subprocess.SubprocessError):
        pass  # cannot tell whether the tree is clean: run the gate

    try:
        proc = subprocess.run(
            ["make", "-C", project_dir, "check"],
            capture_output=True,
            text=True,
            timeout=MAKE_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        release(f"verify_stop: could not run `make check` ({exc}) — NOT verified")
        return 0  # tooling problem, not a repo problem: never block on it
    if proc.returncode == 0:
        return 0

    output = proc.stdout + proc.stderr
    tail = "\n".join(output.splitlines()[-TAIL_LINES:])
    if payload.get("stop_hook_active"):
        release(
            "verify_stop: `make check` is still red after a fix round — releasing to "
            "avoid a loop. NOT verified:\n" + tail
        )
        return 0
    sys.stderr.write(
        "`make check` is red — fix it before finishing (AGENTS.md: it is the only gate):\n"
        + tail
        + "\n"
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
