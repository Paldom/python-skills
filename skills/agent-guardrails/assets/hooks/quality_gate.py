#!/usr/bin/env python3
"""The quality gate behind stop_verify.py and guard_bash.py: does this change get in?

Two questions about the working tree, untracked files included:

* `judge` - do the repository's own checks pass? With `.pre-commit-config.yaml` that is
  pre-commit itself over the changed files, the commit stage AND the pre-push stage, where
  types and tests usually live. Without one it is VERIFY_CMDS.
* `taken_away` - what did the change take from the gate (gate_changes.py)? A suppression, a raised limit, a
  skipped or deleted test, an edited hook. A person decides about those.

Fails closed: a check that is missing, crashes or times out is not a pass.
As a command it lists what was weakened: `python3 .claude/hooks/quality_gate.py [base]`.
Stdlib only, Python >= 3.9.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from pathlib import Path

from gate_changes import TOOLING, weakened
from size_limits import too_long

# Without pre-commit: every one of these must pass. Remove a line only when the repository
# really has no such check.
VERIFY_CMDS = [
    ["uv", "run", "ruff", "check", "."],
    ["uv", "run", "ruff", "format", "--check", "."],
    ["uv", "run", "complexipy", "--plain", "--failed"],
    ["uv", "run", "mypy", "."],
    ["uv", "run", "pytest", "-q"],
]
BUDGET = 270  # seconds for all checks; keep the settings.json timeout above it, because a
# hook that hits the outer timeout is no decision at all
TAIL = 40
CACHE = re.compile(r"(^|/)(__pycache__|\.(mypy|pytest|ruff|complexipy|hypothesis)_?cache)(/|$)")


class NotFinished(Exception):
    """The gate could not come to a verdict. That is not a pass."""


def git(root: str, *args: str, env: dict | None = None) -> str | None:
    try:
        done = subprocess.run(
            ["git", *args], cwd=root, env=env, input="", capture_output=True, text=True,
            errors="replace", timeout=60, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.rstrip("\n") if done.returncode == 0 else None


def absolute(root: str, *args: str) -> str | None:
    return git(root, "rev-parse", "--path-format=absolute", *args)


def active_root(payload: dict, project_dir: str) -> str:
    """The checkout to verify: the worktree the session is in, if it is one of ours.

    CLAUDE_PROJECT_DIR stays on the starting checkout when the agent moves into a git
    worktree; the event's `cwd` follows it. Use that worktree only when it shares this
    repository's git dir, otherwise stay on the project dir.
    """
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not os.path.isdir(cwd):
        return project_dir
    here, there = absolute(project_dir, "--show-toplevel"), absolute(cwd, "--show-toplevel")
    if not here or not there or here == there:
        return project_dir  # same checkout: keep the project dir (it may be a subproject)
    if not same_repository(project_dir, cwd):
        return project_dir
    inside = os.path.relpath(os.path.realpath(project_dir), os.path.realpath(here))
    return os.path.normpath(os.path.join(there, inside))


def same_repository(one: str, other: str) -> bool:
    common = absolute(one, "--git-common-dir")
    return common is not None and common == absolute(other, "--git-common-dir")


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


def find_root(payload: dict) -> str:
    project = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    return gate_root(os.path.abspath(active_root(payload, project)))


class State:
    """Small memory inside .git, one per gate root: the last tree that passed, what was said."""

    def __init__(self, root: str) -> None:
        top = os.path.realpath(absolute(root, "--show-toplevel") or root)
        part = os.path.relpath(os.path.realpath(root), top)
        name = "" if part == "." else "-" + hashlib.sha256(part.encode()).hexdigest()[:8]
        self.path = absolute(root, "--git-path", f"agent-gate{name}.json")
        self.data = {"green": "", "session": "", "rounds": 0, "told": []}
        with contextlib.suppress(OSError, ValueError):  # first run, or not a git repository
            self.data.update(json.loads(Path(self.path or "").read_text(encoding="utf-8")))

    def save(self, **changes) -> None:
        self.data.update(changes)
        if self.path:
            Path(self.path).write_text(json.dumps(self.data), encoding="utf-8")


def tree_of(
    root: str, adds: list[list[str]], cwd: str = "", paths: Sequence[str] = (), only: bool = False
) -> str | None:
    """Tree id of the index plus what the git commands `adds` stage and `paths` take along.

    Made in a throwaway index: the real one is not touched. `paths` are those of
    `git commit <paths>`: files git knows, as they are in the working tree. `only`: nothing
    else that is staged. None when git refuses one of the steps.
    """
    real = absolute(root, "--git-path", "index")
    if real is None:
        return None
    where = cwd or root
    with tempfile.TemporaryDirectory() as tmp:
        index = os.path.join(tmp, "index")
        if os.path.exists(real):
            # copy2 keeps the timestamp: git re-reads files as new as the index, and a fresh
            # one would hide a same-size edit (15 -> 99) made in the same second.
            shutil.copy2(real, index)
        env = {**os.environ, "GIT_INDEX_FILE": index}
        if any(git(where, *step, env=env) is None for step in adds):
            return None
        known = git(where, "ls-files", "-z", "--", *paths, env=env) if paths else ""
        if only and has_head(root):
            git(root, "read-tree", "HEAD", env=env)
            known = (known or "") + (git(where, "ls-files", "-z", "--", *paths, env=env) or "")
        if paths and not known:
            return None
        names = sorted({f":(literal){name}" for name in (known or "").split("\0") if name})
        if names and git(where, "add", "-A", "--", *names, env=env) is None:
            return None
        return git(root, "write-tree", env=env)


def working_tree(root: str) -> str | None:
    """Tree id of the whole working tree: untracked files included, ignored ones not."""
    return tree_of(root, [["add", "-A", "--", ":/"]])


@contextlib.contextmanager
def snapshot(root: str, tree: str) -> Iterator[str]:
    """A temporary git worktree that holds exactly `tree`; yields its copy of `root`.

    Used when a commit differs from the working tree: what is not in it must not make it look
    green, and fixing hooks must not touch unfinished files. Ignored files (.venv, .env,
    generated code) and submodules are linked in, because the checks need them; caches are
    not. Run commands there with `snapshot_env`, or they work on the linked originals.
    """
    top = os.path.realpath(absolute(root, "--show-toplevel") or root)
    copy = os.path.realpath(tempfile.mkdtemp(prefix="agent-gate-"))
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    kind = (
        ["--detach", "--no-checkout"]
        if has_head(root)
        else ["--orphan", "-b", os.path.basename(copy)]
    )
    try:
        if (
            git(top, "worktree", "add", "-q", *kind, copy, env=env) is None
            or git(copy, "read-tree", "--reset", "-u", tree, env=env) is None
        ):
            raise NotFinished("could not check out what would be committed")
        listed = git(
            top, "ls-files", "-o", "-i", "--exclude-standard", "--directory", "-z", env=env
        )
        for name in (listed or "").split("\0"):
            link_ignored(top, copy, name.rstrip("/"))
        modules = git(copy, "config", "-f", ".gitmodules", "--get-regexp", "path$", env=env)
        for line in (modules or "").splitlines():
            place_submodule(top, copy, line.split(" ", 1)[1], env)
        yield os.path.normpath(os.path.join(copy, os.path.relpath(os.path.realpath(root), top)))
    finally:
        git(top, "worktree", "remove", "--force", copy, env=env)
        shutil.rmtree(copy, ignore_errors=True)


def link_ignored(top: str, copy: str, name: str) -> None:
    target = os.path.join(copy, name)
    if not name or CACHE.search(name) or os.path.lexists(target):
        return
    if os.path.isdir(os.path.dirname(target)):
        os.symlink(os.path.join(top, name), target)


def place_submodule(top: str, copy: str, name: str, env: dict[str, str]) -> None:
    """Put a submodule at the revision the commit records, not at the one checked out now."""
    here, there = os.path.join(top, name), os.path.join(copy, name)
    if not os.path.exists(os.path.join(here, ".git")):
        return  # not checked out here either
    revision = git(copy, "rev-parse", f":{name}", env=env) or ""
    clean = git(here, "status", "--porcelain", "-uno", env=env) == ""
    if clean and git(here, "rev-parse", "HEAD", env=env) == revision:
        shutil.rmtree(there, ignore_errors=True)
        link_ignored(top, copy, name)
        return
    index = {**env, "GIT_INDEX_FILE": f"{copy}.index"}
    placed = git(here, "read-tree", revision, env=index) is not None
    placed = (
        placed and git(here, "checkout-index", "-a", f"--prefix={there}/", env=index) is not None
    )
    Path(f"{copy}.index").unlink(missing_ok=True)
    if not placed:
        raise NotFinished(f"submodule {name}: the recorded revision is not available here")


def snapshot_env(root: str, copy: str) -> dict[str, str]:
    """The environment for commands in a snapshot, which shares the project's .venv.

    uv must not sync there: it would point the project's editable install at the copy, which
    is deleted afterwards. And the copy's code has to win over that editable install.
    """
    editable = []
    for pth in Path(root, ".venv").glob("[Ll]ib/**/site-packages/*.pth"):
        for line in pth.read_text(encoding="utf-8", errors="replace").splitlines():
            inside = os.path.relpath(os.path.realpath(line), os.path.realpath(root))
            if os.path.isabs(line) and not inside.startswith(".."):
                editable.append(os.path.normpath(os.path.join(copy, inside)))
    paths = [*editable, os.path.join(copy, "src"), copy, os.environ.get("PYTHONPATH", "")]
    return {**os.environ, "UV_NO_SYNC": "1", "PYTHONPATH": os.pathsep.join(p for p in paths if p)}


def has_head(root: str) -> bool:
    return git(root, "rev-parse", "-q", "--verify", "HEAD") is not None


def taken_away(root: str, tree: str | None, base: str = "") -> list[str]:
    """What `tree` takes from the gate since the last commit (since nothing, before the first).

    In a merge, only what neither side had: the other branch's changes were reviewed there.
    """
    if not tree:
        return []

    def against(revision: str) -> list[str]:
        return weakened(lambda *args, env=None: git(root, *args, env=env), revision, tree)

    if base:
        return against(base)
    if not has_head(root):
        return against(git(root, "hash-object", "-t", "tree", "--stdin") or "")
    taken = against("HEAD")
    if not taken or git(root, "rev-parse", "-q", "--verify", "MERGE_HEAD") is None:
        return taken
    other = against("MERGE_HEAD")
    return [line for line in taken if line in other]


def bullets(lines: list[str]) -> str:
    return "\n".join(f"  - {line}" for line in lines)


class Checks:
    """One run of the repository's checks inside a shared time budget."""

    def __init__(self, root: str, env: dict | None = None) -> None:
        self.root, self.env = root, env
        self.deadline = time.monotonic() + BUDGET

    def run(self, argv: list[str]) -> subprocess.CompletedProcess:
        left = self.deadline - time.monotonic()
        try:
            if left <= 0:
                raise subprocess.TimeoutExpired(argv, BUDGET)
            return subprocess.run(
                argv, cwd=self.root, env=self.env, capture_output=True, text=True, errors="replace",
                timeout=left, check=False,
            )  # fmt: skip
        except (OSError, subprocess.SubprocessError) as error:
            raise NotFinished(f"{' '.join(argv[:4])}: {error}") from error

    def changed(self, *args: str) -> set[str]:
        """NUL-separated git file list: names with spaces survive, a git failure raises."""
        done = self.run(["git", *args, "-z"])
        if done.returncode != 0:
            raise NotFinished(f"git {args[0]} failed: {done.stderr.strip()}")
        return {p for p in done.stdout.split("\0") if p}

    def pre_commit(self) -> list[str] | None:
        # The project's own version first: a global one may be too old to read the config.
        uv = ["uv", "run", "--no-sync", "pre-commit"]
        if shutil.which("uv") and self.run([*uv, "--version"]).returncode == 0:
            return uv
        return ["pre-commit"] if shutil.which("pre-commit") else None

    def files(self) -> list[str]:
        """Changed, staged and untracked files that exist. No HEAD needed (unborn branch)."""
        diff = ("diff", "--relative", "--name-only", "--diff-filter=d")
        touched = self.changed(*diff) | self.changed(*diff, "--cached")
        touched |= self.changed("ls-files", "--others", "--exclude-standard")
        return sorted(p for p in touched if os.path.isfile(os.path.join(self.root, p)))

    def unchanged(self) -> list[str]:
        tracked = sorted(self.changed("ls-files", "*.py"))
        there = [p for p in tracked if os.path.isfile(os.path.join(self.root, p))]
        return [".pre-commit-config.yaml", *there[:1]]

    def too_long(self, files: list[str]) -> list[str]:
        out = []
        for name in files:
            if name.endswith(".py") and not TOOLING.search(name):
                now = Path(self.root, name).read_text(encoding="utf-8", errors="replace")
                out += too_long(name, now, git(self.root, "show", f"HEAD:./{name}") or "")
        return out

    def verdict(self) -> str:
        """An empty string when everything passes, else what to fix. Raises NotFinished."""
        files = self.files() if absolute(self.root, "--git-dir") else []
        config = Path(self.root, ".pre-commit-config.yaml")
        if config.is_file():
            stages = [[], ["--hook-stage", "pre-push"]]
            if "push" not in config.read_text(encoding="utf-8", errors="replace"):
                stages.pop()
            problems = self.commit_gate(files, stages)
        else:
            problems = [self.command(argv) for argv in VERIFY_CMDS]
        return "\n\n".join(p for p in [*problems, *self.too_long(files)] if p)

    def command(self, argv: list[str], runs: int = 1) -> str:
        """Run a check up to `runs` times; the last verdict counts."""
        for _ in range(runs):
            done = self.run(argv)
            if done.returncode == 0:
                return ""
        return f"[{' '.join(argv).split(' --files ')[0]}]\n{tail(done)}"

    def commit_gate(self, files: list[str], stages: list[list[str]]) -> list[str]:
        pc = self.pre_commit()
        if pc is None:
            return [
                "this repo has a commit gate (.pre-commit-config.yaml) but pre-commit is not "
                "runnable. Install it: uv add --dev pre-commit && uv run pre-commit install "
                "--install-hooks"
            ]
        # A deletion can break types and tests too, but leaves no file to pass, and hooks
        # without a file are skipped. Pass files that did not change instead.
        # A name like `-x.py` would be read as an option.
        names = [f"./{p}" if p.startswith("-") else p for p in files or self.unchanged()]
        # Fixers fail after repairing the tree, so the second run is the verdict.
        return [self.command([*pc, "run", *stage, "--files", *names], runs=2) for stage in stages]


def tail(done: subprocess.CompletedProcess) -> str:
    text = (done.stdout + done.stderr).strip()
    # pre-commit prints one line per hook; only the ones that failed matter.
    lines = [ln for ln in text.splitlines() if not re.search(r"\.(Passed|Skipped)$|\)Skipped$", ln)]
    return "\n".join(lines[-TAIL:])


def judge(root: str, state: State) -> str:
    """Run the checks on the working tree, unless exactly this content already passed."""
    problems = ""
    for _ in range(3):
        tree = working_tree(root)
        if tree and tree == state.data["green"]:
            return ""
        problems = Checks(root).verdict()
        # Fixers (or someone else) changed files meanwhile: that content was not checked yet.
        if problems or tree == working_tree(root):
            break
    else:
        raise NotFinished("the files kept changing while they were checked")
    if not problems and tree:
        state.save(green=tree)
    return problems


def judge_tree(root: str, tree: str, state: State) -> str:
    """The same for content that is about to be committed."""
    if tree == state.data["green"]:
        return ""
    if tree == working_tree(root):
        return judge(root, state)
    with snapshot(root, tree) as copy:
        problems = Checks(copy, snapshot_env(root, copy)).verdict()
    if not problems:
        state.save(green=tree)
    return problems


def main() -> int:
    root = find_root({})
    base = sys.argv[1] if len(sys.argv) > 1 else ""
    tree = working_tree(root)
    found = taken_away(root, tree, base) if tree else ["not a git repository"]
    print(bullets(found) if found else f"nothing weakened since {base or 'the last commit'}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
