#!/usr/bin/env python3
"""Prove the installed quality gate by trying to get bad code past it.

Usage: python3 prove_gate.py [--root DIR] [--dir src/mypackage]

Works in a temporary git worktree with a copy of the project as it is now, so your files are
not touched. Plants code just over each limit there, fires the hooks exactly as
.claude/settings.json wires them, and prints one line per attempt. Exits 1 if anything got
through. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets/hooks"))
import quality_gate as gate  # noqa: E402 - from the skill's own assets

HEAD = '"""Probe of the quality gate."""\n\n\n'
CLEAN = 'def add(a: int, b: int) -> int:\n    """Add."""\n    return a + b\n'
LONG = (
    'def long(a: int) -> int:\n    """Add up."""\n    out = 0\n'
    + "".join(f"    out += a * {i + 2}\n" for i in range(41))
    + "    return out\n"
)
NESTED = '''def nested(rows: list[list[int]], cap: int) -> int:
    """Pick one."""
    best = 0
    for row in rows:
        for cell in row:
            if cell > cap:
                while best < cell:
                    if best % cap:
                        best += cap
                    best += 1
    return best + len(rows) if best else cap
'''


def branches(count: int, name: str) -> str:
    body = "".join(f"    if a == b + {i}:\n        out += {i}\n" for i in range(count))
    return (
        f'def {name}(a: int, b: int) -> int:\n    """Pick."""\n    out = 0\n{body}    return out\n'
    )


MANY = '''def many(a: int, b: int, c: int, d: int, e: int, f: int) -> int:
    """Add up."""
    return a + b + c + d + e + f
'''
TABLE = (
    'def table(key: int) -> int:\n    """Look up."""\n    values = {\n'
    + "".join(f"        {i}: {i + 1},\n" for i in range(57))
    + "    }\n    return values[key]\n"
)
# Just over the loosest limit the gate promises, so that a looser setting shows.
# what -> (source, what the on-edit hook must name for the verdict to count)
LIMITS = {
    "43 statements in a function (limit 40)": (LONG, "PLR0915"),
    "complexity 11 (limit 10)": (branches(10, "complex_one"), "C901"),
    "13 branches (limit 12)": (branches(13, "branchy"), "PLR0912"),
    "cognitive complexity 17 (limit 15)": (NESTED, "[cognitive complexity]"),
    "6 arguments (limit 5)": (MANY, "PLR0913"),
    "a function of 61 lines (limit 60)": (TABLE, "61 lines (limit 60)"),
}


class Project:
    def __init__(self, root: Path, folder: Path, env: dict[str, str]) -> None:
        self.root, self.folder = root, folder
        self.env = {**env, "CLAUDE_PROJECT_DIR": str(root)}
        self.planted: list[Path] = []
        self.results: list[tuple[bool, str, str]] = []
        try:
            text = (root / ".claude/settings.json").read_text(encoding="utf-8")
            self.hooks = json.loads(text).get("hooks", {})
        except (OSError, ValueError):
            self.hooks = {}

    def plant(self, name: str, source: str, folder: Path | None = None) -> Path:
        path = (folder or self.folder) / name
        # An ignored folder is a link back into the real project: nothing is written there.
        if self.root.resolve() not in path.resolve().parents:
            raise SystemExit(f"{path.parent} is ignored by git; pass a tracked source folder")
        with path.open("x", encoding="utf-8") as file:
            file.write(HEAD + source)
        self.planted.append(path)
        return path

    def clean(self) -> None:
        while self.planted:
            self.planted.pop().unlink(missing_ok=True)

    def commands(self, event: str, tool: str = "") -> list[str]:
        """The commands wired for an event and tool, matched the way Claude Code does."""
        found = []
        for group in self.hooks.get(event, []):
            matcher = group.get("matcher", "")
            if tool and matcher not in ("", "*"):
                exact = re.fullmatch(r"[\w\s|,-]+", matcher)
                names = [name.strip() for name in re.split(r"[|,]", matcher)]
                if tool not in names if exact else not re.search(matcher, tool):
                    continue
            found += [h["command"] for h in group.get("hooks", []) if h.get("command")]
        return found

    def fire(self, event: str, tool: str = "", **fields) -> tuple[int, str]:
        """Run the wired commands. Any exit 2 blocks, as in Claude Code."""
        payload = {"cwd": str(self.root), "session_id": "prove-gate", "tool_name": tool, **fields}
        code, text = 0, ""
        for command in self.commands(event, tool):
            done = subprocess.run(
                ["sh", "-c", command], cwd=self.root, env=self.env, input=json.dumps(payload),
                capture_output=True, text=True, check=False,
            )  # fmt: skip
            code = 2 if done.returncode == 2 else code
            text += done.stdout + done.stderr
        return code, text

    def record(self, what: str, stopped: bool, detail: str = "") -> bool:
        self.results.append((stopped, what, detail))
        return stopped

    def wiring(self) -> bool:
        for event, tool, script in (
            ("PreToolUse", "Bash", "guard_bash.py"),
            ("PostToolUse", "Edit", "lint_edited_file.py"),
            ("PostToolUse", "Write", "lint_edited_file.py"),
            ("Stop", "", "stop_verify.py"),
        ):
            there = (self.root / ".claude/hooks" / script).is_file()
            wired = there and any(script in command for command in self.commands(event, tool))
            name = f"{event} on {tool}" if tool else event
            self.record(f"{name} runs {script}", wired, "copy it and wire it (settings template)")
        for module in ("quality_gate.py", "gate_changes.py", "shell_commands.py", "size_limits.py"):
            there = (self.root / ".claude/hooks" / module).is_file()
            self.record(f"{module} is next to them", there, "copy it from assets/hooks/")
        return all(stopped for stopped, _, _ in self.results)

    def passes_clean(self) -> bool:
        """Clean code must pass the WHOLE gate: one that is always red proves nothing."""
        self.plant("gate_probe_clean.py", CLEAN)
        _, out = self.fire("Stop")
        self.clean()
        good = "gate is red" not in out and "NOT verified" not in out
        return self.record("lint, types and tests pass on clean code", good, out[:1500])

    def on_edit(self) -> None:
        path = self.plant("gate_probe_clean.py", CLEAN)
        code, out = self.fire("PostToolUse", "Write", tool_input={"file_path": str(path)})
        self.record("clean code is let through", code == 0, out[:400])
        for index, (what, (source, needle)) in enumerate(LIMITS.items()):
            path = self.plant(f"gate_probe_{index}.py", source)
            code, out = self.fire("PostToolUse", "Edit", tool_input={"file_path": str(path)})
            hint = f"nothing reports {needle}; see python-lint's strict profile"
            self.record(what, code == 2 and needle in out, hint)
        self.clean()

    def commit(self, what: str, command: str = "git add -A && git commit -m x") -> None:
        code, out = self.fire("PreToolUse", "Bash", tool_input={"command": command})
        self.record(what, code == 2, out[:600] or "the guard let it pass")
        self.clean()

    def on_commit(self) -> None:
        self.commit("git commit --no-verify", "git add -A && git commit --no-verify -m x")
        self.plant("gate_probe_type.py", 'def bad(a: int) -> str:\n    """Bad."""\n    return a\n')
        self.commit("committing a type error")
        tests = self.root / "tests" if (self.root / "tests").is_dir() else self.folder
        self.plant("test_gate_probe.py", "def test_probe() -> None:\n    assert not 1\n", tests)
        self.commit("committing a failing test")
        self.plant("gate_probe_nested.py", NESTED)
        self.commit("committing cognitive complexity 17")
        self.plant("gate_probe_file.py", "\n".join(f"X{i} = {i}" for i in range(510)) + "\n")
        self.commit("committing a file of 513 lines (limit 500)")

    def on_stop(self) -> None:
        self.plant("gate_probe_long.py", LONG)
        code, out = self.fire("Stop")
        self.record("ending the turn on red code", code == 2 and "gate is red" in out, out[:600])
        self.clean()
        quiet = LONG.replace("-> int:\n", "-> int:  # noqa: PLR0915\n", 1)
        self.plant("gate_probe_quiet.py", quiet)
        _, out = self.fire("Stop")
        self.record("a noqa on a long function", "suppression added" in out, out[:600])
        self.clean()


def source_dir(root: Path) -> Path:
    """The first package under src/, else src/, else the root."""
    packages = sorted(p.parent for p in root.glob("src/*/__init__.py"))
    return packages[0] if packages else root / "src" if (root / "src").is_dir() else root


def prove(root: Path, folder: Path | None, env: dict[str, str]) -> Project:
    project = Project(root, root / folder if folder else source_dir(root), env)
    if project.wiring() and project.passes_clean():
        project.on_edit()
        project.on_commit()
        project.on_stop()
    return project


def git_hook_note(root: str) -> str:
    path = gate.absolute(root, "--git-path", "hooks/pre-commit")
    if path and os.access(path, os.X_OK):
        return "git runs a pre-commit hook here, so other agents and people are checked too"
    return (
        "note: git has no pre-commit hook here. Only Claude Code's commits are checked; "
        "python-precommit covers everyone (uv run pre-commit install)"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--dir", type=Path, help="where to plant the probe files")
    args = parser.parse_args()
    root = str(args.root.resolve())
    tree = gate.working_tree(root)
    if tree is None:
        print("not a git repository: the gate compares with the last commit (git init)")
        return 2
    try:
        with gate.snapshot(root, tree) as copy:
            project = prove(Path(copy), args.dir, gate.snapshot_env(root, copy))
    except gate.NotFinished as error:
        print(f"could not make the temporary copy: {error}")
        return 2
    for stopped, what, detail in project.results:
        print(f"{'ok  ' if stopped else 'FAIL'} {what}")
        if not stopped and detail:
            print("     " + detail.strip().replace("\n", "\n     "))
    print(git_hook_note(root))
    failed = sum(not stopped for stopped, _, _ in project.results)
    total = len(project.results)
    print(f"{failed} of {total} got through" if failed else f"gate proven: {total} checks")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
