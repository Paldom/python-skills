#!/usr/bin/env python3
"""PreToolUse hook (matcher: Bash): deny a short list of never-do commands, and let the
agent commit only what the repository's quality gate accepts.

Exit 2 blocks the call; the reason on stderr is fed back to the agent. Commands are
lexed (shlex), split on `;`, `&&`, `||`, `|`, `&` and newlines, unwrapped through
sudo/env/time/nohup/timeout/xargs, backticks, `eval` and one level of `bash -c '...'`, so `git -C . commit -n`,
`git push origin HEAD:main --force` and `python3.12 -m pip install x` are all seen
for what they are. Stdlib only — no jq. Unparseable input never blocks (exit 0).

Scope honesty: this guards the *agent's* Bash tool as a convenience. Aliases,
variable indirection, and other tools route around it; server-side rulesets and CI stay the
real gate. Extend the checks in `check_segment` rather than the parser when a new pattern
bites.

A `git commit` runs the full gate first (quality_gate.py: the commit AND the pre-push checks;
instant when the Stop hook just passed the same content). Red is refused. A change that
weakens the gate is put to the user as a permission question.
"""

from __future__ import annotations

import json
import os
import re
import sys

sys.dont_write_bytecode = True  # a __pycache__ here would show up as a changed gate file
from shell_commands import (  # noqa: E402 - after the line above on purpose
    all_segments,
    git_call,
    leading_assignments,
    lex,
    nested_command,
    plain_parts,
    segments,
    skip_flags,
    strip_wrappers,
)

MAIN_REF_RE = re.compile(r"(^|:)(refs/heads/)?(main|master)$")
PYTHON_RE = re.compile(r"^python(3(\.\d+)?)?$")
PIP_RE = re.compile(r"^pip3?(\.\d+)?$")
BROAD_PATHS = {"/", "~", ".", "*", "..", "$HOME", "${HOME}"}


def is_force_flag(t: str) -> bool:
    return t == "--force" or bool(re.match(r"^-[a-zA-Z]*f[a-zA-Z]*$", t))


COMMIT_BOOL_SHORTS = set("aspvqneioz")  # short flags that take no value; -u/-m/-c/-C/-F/-S/-t do


def has_noverify(args: list[str]) -> bool:
    # git accepts unambiguous abbreviations of long options: --no-verif, --no-ver, ...
    # A short cluster counts only if every letter is a boolean flag (`-an`), so
    # `-uno` (= --untracked-files=no) is not mistaken for -n.
    for t in args:
        if t == "-n" or (t.startswith("--no-v") and "--no-verify".startswith(t)):
            return True
        if re.match(r"^-[a-zA-Z]+$", t) and "n" in t and set(t[1:]) <= COMMIT_BOOL_SHORTS:
            return True
    return False


def check_commit(args: list[str], opts: list[str], assignments: list[str]) -> str | None:
    hooks_off = any(re.search(r"core\.hooks[Pp]ath=", o) for o in opts) or any(
        a.startswith("--hooksPath=") for a in args
    )
    if has_noverify(args) or hooks_off:
        return (
            "Blocked: `git commit --no-verify` (or -n, or a redirected core.hooksPath) bypasses "
            "this repo's quality gates. Fix the failing checks, then commit normally."
        )
    if any(a.startswith("SKIP=") for a in assignments):
        return (
            "Blocked: `SKIP=<hook> git commit` skips part of the commit gate. Fix the failing hook; "
            "SKIP is a human escape hatch, not an agent one."
        )
    return None


PUSH_VALUE_OPTS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}


def refspecs_of(args: list[str]) -> list[str]:
    positionals: list[str] = []
    k = 0
    while k < len(args):
        k = skip_flags(args, k, PUSH_VALUE_OPTS)
        positionals += args[k : k + 1]
        k += 1
    return positionals[1:]  # positionals[0] is the remote


def check_push(args: list[str]) -> str | None:
    if any(t.startswith("--no-v") and "--no-verify".startswith(t) for t in args):
        return (
            "Blocked: `git push --no-verify` skips the pre-push checks (types, tests). Fix what "
            "they report, then push normally."
        )
    lease = ("--force-with-lease", "--force-if-includes")
    forced = any(is_force_flag(t) for t in args if t.startswith("-") and not t.startswith(lease))
    refspecs = refspecs_of(args)
    plus_main = any(r.startswith("+") and MAIN_REF_RE.search(r[1:]) for r in refspecs)
    target_main = any(MAIN_REF_RE.search(r.lstrip("+")) for r in refspecs)
    if plus_main or (forced and (target_main or not refspecs)):
        return (
            "Blocked: force-pushing main/master (or a force push with no explicit branch) "
            "rewrites shared history. Push a feature branch, or use --force-with-lease on a "
            "branch you own."
        )
    return None


def check_git(sub: str, args: list[str], opts: list[str], assignments: list[str]) -> str | None:
    if sub == "commit":
        return check_commit(args, opts, assignments)
    if sub == "push":
        return check_push(args)
    # Without a value (`git config core.hooksPath`) it only reads.
    if sub == "config" and any(a.lower() == "core.hookspath" for a in args[:-1]):
        reads = {"--get", "--get-all", "get", "list", "--unset", "unset"} & set(args)
        if not reads:
            return (
                "Blocked: redirecting core.hooksPath switches the commit gate off. Fix the "
                "failing checks instead."
            )
    return None


def first_verdict(line: str) -> str | None:
    return next(filter(None, (check_segment(seg) for seg in segments(lex(line)))), None)


def check_pip(cmd: str, inner: list[str]) -> str | None:
    # Command position only: `uv run python`, `grep pip` and `which pip` stay legal.
    if PIP_RE.match(cmd) and inner[1:2] == ["install"] and not {"-h", "--help"} & set(inner):
        return (
            "Blocked: bare `pip install` breaks the uv-managed environment. Use `uv add <pkg>` "
            "(or `uv add --dev <pkg>`)."
        )
    if PYTHON_RE.match(cmd) and len(inner) > 2 and inner[1] == "-m" and PIP_RE.match(inner[2]):
        return "Blocked: `python -m pip` bypasses uv. Use `uv add` / `uv pip` inside the project environment."
    return None


def check_rm(inner: list[str]) -> str | None:
    flags = [t for t in inner[1:] if t.startswith("-")]
    recursive = any("r" in f.lower() for f in flags) or "--recursive" in flags
    force = any("f" in f for f in flags if not f.startswith("--")) or "--force" in flags
    broad = any(t in BROAD_PATHS for t in inner[1:] if not t.startswith("-"))
    if recursive and force and broad:
        return "Blocked: recursive force-delete of a broad path. Delete specific paths explicitly."
    return None


def check_segment(toks: list[str]) -> str | None:
    inner = strip_wrappers(toks)
    if inner:
        nested = next(filter(None, map(first_verdict, nested_command(inner))), None)
        if nested:
            return nested
    sub, args, opts = git_call(toks)
    if sub:
        return check_git(sub, args, opts, leading_assignments(toks))
    if not inner:
        return None
    cmd = inner[0].rsplit("/", 1)[-1]
    return check_rm(inner) if cmd == "rm" else check_pip(cmd, inner)


# Commands that may share a call with `git commit`: none of them changes a file.
HARMLESS = {"git", "cd", "echo", "cat", "printf", "true", "sleep", "date", "pwd", "ls"}
HARMLESS |= {"head", "tail", "grep", "wc", "sort", "uniq", "cut", "test", "["}
SAFE_GIT = {"add", "stage", "commit", "status", "diff", "log", "show", "push", "fetch", "branch"}
SAFE_GIT |= {"rev-parse", "remote", "config", "tag"}


def changes_files(words: list[str]) -> bool:
    if words[0].rsplit("/", 1)[-1] not in HARMLESS:
        return True
    sub, args, _ = git_call(words)
    creates_branch = sub in {"switch", "checkout"} and args[:1] in (["-c"], ["-b"])
    safe = sub in SAFE_GIT or creates_branch or makes_a_commit(sub or "", args)
    return sub is not None and not safe


def runs_something_else(command: str) -> bool:
    """True when the call also does something that could change files after we looked."""
    # Redirecting into a file is a change too; `2>&1` and /dev/null are not.
    text = re.sub(
        r"""<<-?\s*(['"]?)([\w.-]+)\1.*?(\n\s*\2(?![\w.-])|\Z)""", " ", command, flags=re.S
    )
    text = re.sub(r""""(?:\\.|[^"\\])*"|'[^']*'""", "_", text)
    if ">" in re.sub(r"\d?>(&\d|\s*/dev/null)", " ", text):
        return True
    parts = [strip_wrappers(part) for part in plain_parts(command)]
    return any(part and changes_files(part) for part in parts)


def command_dir(command: str, start: str) -> str:
    """Where the command's git runs: the session's directory, moved by `cd X` and `git -C Y`."""
    word = r"""("[^"]+"|'[^']+'|[^\s;&|]+)"""
    for pattern in (rf"(?:^|[;&|(\n])\s*cd\s+{word}", rf"\bgit\s+-C\s*{word}"):
        found = re.search(pattern, command)
        if found:
            start = os.path.join(start, os.path.expanduser(found.group(1).strip("\"'")))
    return os.path.normpath(start)


def commit_calls(segs: list[list[str]]) -> list[tuple[str, list[str]]]:
    """(subcommand, args) of every git call, also inside `bash -c '...'` and `eval`."""
    calls = []
    for seg in segs:
        inner = strip_wrappers(seg)
        for line in nested_command(inner) if inner else []:
            calls += commit_calls(segments(lex(line)))
        sub, args, _ = git_call(seg)
        if sub:
            calls.append((sub, args))
    return calls


COMMIT_VALUE = re.compile(
    r"-[a-zA-Z]*[mFCct]|--(message|file|author|date|template|reuse-message|reedit-message"
    r"|fixup|squash|trailer|cleanup)"
)


def commit_paths(args: list[str]) -> list[str]:
    """The paths of `git commit <paths>`: taken from the working tree, staged or not."""
    end = args.index("--") if "--" in args else len(args)
    paths, skip = [], False
    for word in args[:end]:
        if not skip and not word.startswith("-"):
            paths.append(word)
        skip = not skip and bool(COMMIT_VALUE.fullmatch(word))
    return paths + args[end + 1 :]


def tree_to_commit(gate, root: str, where: str, command: str) -> str | None:
    """The content this command is about to commit: the index plus what its `git add`s stage.

    None when that cannot be worked out.
    """
    calls = [(sub, args) for sub, args, _ in map(git_call, plain_parts(command)) if sub]
    adds = [["add", *args] for sub, args in calls if sub in {"add", "stage"}]
    args = next((args for sub, args in reversed(calls) if sub == "commit"), [])
    paths = commit_paths(args)
    if not paths and any(a == "--all" or re.match(r"^-[a-z]*a", a) for a in args):
        adds.append(["add", "-u", "--", ":/"])
    only = bool(paths) and not {"-i", "--include"} & set(args)
    return gate.tree_of(root, adds, cwd=where, paths=paths, only=only)


def makes_a_commit(sub: str, args: list[str]) -> bool:
    """`git commit`, or finishing a merge, rebase or cherry-pick that stopped on a conflict."""
    continues = sub in {"merge", "rebase", "cherry-pick", "revert"} and "--continue" in args
    return sub == "commit" or continues


def judge_commit(payload: dict, command: str) -> int:
    """The commit gate for the agent: 2 refuses, a printed decision asks, 0 lets it pass."""
    import quality_gate as gate

    where = command_dir(command, payload.get("cwd") or os.getcwd())
    root = gate.find_root({**payload, "cwd": where})
    if gate.absolute(where, "--git-dir") and not gate.same_repository(where, root):
        return 0  # a commit in some other repository, which this gate says nothing about
    state = gate.State(root)
    if state.path is None:
        return 0  # not a git repository: git itself will say so
    tree = tree_to_commit(gate, root, where, command)
    if tree is None:
        sys.stderr.write(
            "Commit refused: the gate cannot tell what this command would commit. Stage the files "
            "with `git add <path>`, then run a plain `git commit -m ...`.\n"
        )
        return 2
    try:
        problems = gate.judge_tree(root, tree, state)
    except gate.NotFinished as error:
        problems = f"the checks did not finish: {error}"
    if problems:
        sys.stderr.write(
            f"Commit refused: the quality gate is red.\n\n{problems}\n\nFix the code.\n"
        )
        return 2
    taken = gate.taken_away(root, tree)
    if taken:
        reason = (
            f"This commit weakens or changes the quality gate:\n{gate.bullets(taken)}\n"
            "Approve only if you want exactly that."
        )
        decision = {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": reason,
        }
        print(json.dumps({"hookSpecificOutput": decision}))
    return 0


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0  # unparseable event: never block on our own bug
    command = (payload.get("tool_input") or {}).get("command") or ""
    found = list(all_segments(command))
    verdict = next(filter(None, map(check_segment, found)), None)
    calls = commit_calls(found)
    commits = any(makes_a_commit(sub, args) for sub, args in calls)
    if not verdict and commits and runs_something_else(command):
        verdict = (
            "Blocked: run `git commit` as its own command (with `git add` if you like). The "
            "gate checks the files before the command starts, so nothing else may change them "
            "in the same call."
        )
    if verdict:
        sys.stderr.write(verdict + "\n")
        return 2
    return judge_commit(payload, command) if commits else 0


if __name__ == "__main__":
    sys.exit(main())
