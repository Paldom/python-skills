#!/usr/bin/env python3
"""PostToolUse hook (matcher: Edit|Write|NotebookEdit): check ONLY the Python file just edited.

Exit 2 cannot undo the edit (it already happened); it feeds the findings back into
the agent's context so it self-corrects immediately. This hook reports, it does not
rewrite: an in-place `--fix`/`format` here changes the file under the agent, and its
next Edit fails the stale-file check. Auto-fixing belongs to pre-commit and to the
Stop gate's second pass. Keep this sub-second: it runs on every matching tool call.
Stdlib only — no jq. Ruff comes from the project environment (`uv run ruff`), so the
version is the one pyproject/uv.lock pins; a repo without ruff skips silently. When the
repo configures complexipy, the file's cognitive complexity is checked the same way.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True  # a __pycache__ here would show up as a changed gate file
from size_limits import too_long  # noqa: E402 - after the line above on purpose

TIMEOUT = 20  # per ruff call; keep the settings.json timeout above 2x this


def uses_complexipy(project_dir: str) -> bool:
    for name in ("pyproject.toml", "complexipy.toml", ".complexipy.toml"):
        try:
            with open(os.path.join(project_dir, name), encoding="utf-8") as config:
                if name != "pyproject.toml" or "[tool.complexipy]" in config.read():
                    return True
        except OSError:
            pass
    return False


def edited_file(payload: dict, project_dir: str) -> str:
    """The Python file this event wrote, or "" when there is nothing to check."""
    tool_input = payload.get("tool_input") or {}
    path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    if not path.endswith((".py", ".pyi", ".ipynb")):
        return ""
    path = os.path.join(project_dir, path)  # an absolute path stays as it is
    return path if os.path.isfile(path) else ""  # the tool may have errored


def checks_for(path: str, project_dir: str) -> list[tuple[str, list[str]]]:
    # --no-fix: a project config with `fix`/`fix-only` would otherwise rewrite the file.
    lint = ["check", "--no-fix", "--no-fix-only", "--force-exclude", "--output-format=concise"]
    checks = [
        ("lint", ["ruff", *lint]),
        ("format", ["ruff", "format", "--check", "--force-exclude"]),
    ]
    if path.endswith(".py") and uses_complexipy(project_dir):
        options = ["--plain", "--failed", "--force-exclude"]
        checks.append(("cognitive complexity", ["complexipy", *options]))
    return checks


def finding(argv: list[str], project_dir: str) -> str:
    """The tool's findings, or "" for a clean file."""
    proc = subprocess.run(
        argv, capture_output=True, text=True, timeout=TIMEOUT, cwd=project_dir, check=False
    )
    # Both tools exit 1 for findings. Anything else non-zero is tooling (not a dependency
    # here, bad config): it says nothing about the file, so skip it.
    return (proc.stdout or proc.stderr).strip() if proc.returncode == 1 else ""


def lengths(path: str, project_dir: str) -> list[str]:
    """Function and file length, compared with the last commit."""
    name = os.path.relpath(path, project_dir)
    if not path.endswith(".py") or name.startswith((".claude", "..")):
        return []
    show = ["git", "show", f"HEAD:./{name}"]
    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            now = file.read()
        before = subprocess.run(
            show, capture_output=True, text=True, cwd=project_dir, timeout=TIMEOUT, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return too_long(name, now, before.stdout if before.returncode == 0 else "")


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    project_dir = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    path = edited_file(payload, project_dir)
    prefix = ["uv", "run", "--no-sync"] if shutil.which("uv") else []
    if not path or not (prefix or shutil.which("ruff")):
        return 0  # nothing to check, or no ruff here: pre-commit/CI still enforce
    problems: list[str] = []
    for label, argv in checks_for(path, project_dir):
        try:
            found = finding([*prefix, *argv, path], project_dir)
        except (OSError, subprocess.SubprocessError):
            break  # tooling problem, not a code problem: keep what we already found
        if found:
            problems.append(f"[{label}]\n{found}")
    problems += [f"[length]\n{found}" for found in lengths(path, project_dir)]
    if not problems:
        return 0
    sys.stderr.write("Problems in the file just written:\n" + "\n".join(problems) + "\n")
    sys.stderr.write(
        "Fix them now (`uv run ruff check --fix <file> && uv run ruff format <file>` handles most); "
        "split a function that is too complex. Do not add a noqa to get past this.\n"
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
