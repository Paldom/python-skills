"""What a change takes away from the quality gate: a suppression, a raised limit, a skipped or
deleted test, an edited hook. A person decides about those. Used by quality_gate.py.

`git` is a function: git(*args, env=None) -> stdout, or None when git failed. Stdlib only.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import tempfile
import tokenize
from collections import Counter

GATE_FILE = re.compile(
    r"(^|/)(\.?ruff\.toml|\.?mypy\.ini|pyrightconfig\.json|ty\.toml|pyrefly\.toml|\.?pytest\.(ini|toml)"
    r"|tox\.ini|noxfile\.py|setup\.cfg|\.coveragerc|\.flake8|\.?pylintrc[^/]*|\.importlinter"
    r"|\.?complexipy\.toml|complexipy-snapshot\.json|\.pre-commit-config\.yaml)$"
    r"|(^|/)(\.claude/(settings\.json|hooks/.*)|\.githooks/.*|\.github/workflows/.*)$"
)
# Sections of pyproject.toml that configure a check.
GATE_TABLE = re.compile(
    r"^\[+\s*tool\.(ruff|mypy|(based)?pyright|ty|pyrefly|pytest|coverage|complexipy|pylint"
    r"|flake8|importlinter|deptry|vulture|bandit|tox|nox|mutmut|hypothesis)\b"
)
TEST_FILE = re.compile(r"(^|/)(test_[^/]*|[^/]*_test)\.py$")
# Installed skills and agent tooling: not project code, and full of examples.
TOOLING = re.compile(r"(^|/)\.(claude|agents|codex|cursor)/")
PYTHON = (".py", ".pyi", ".ipynb")
TEST_CASE = re.compile(r"^(?:async\s+)?def\s+(test_\w+)")
COMMENT_ESCAPE = re.compile(
    r"#\s*(noqa|type:\s*ignore|(pyright|mypy|ty|pyrefly):|ruff:\s*(noqa|ignore|disable)"
    r"|flake8:\s*noqa|pylint:\s*disable|fmt:\s*(off|skip)|isort:\s*skip|nosec|nosemgrep"
    r"|complexipy:\s*ignore|pragma:\s*no\s*(cover|branch|mutate))",
    re.I,
)
SKIPPED_TEST = re.compile(
    r"\bpytest\.(mark\.)?(skip|skipif|xfail|importorskip)\b"
    r"|^\s*@(\w+\.)*(skip|skipif|skipIf|skipUnless|xfail|expectedFailure)\b"
    r"|\.skipTest\(|^collect_ignore"
)


def version(text: str | None) -> str:
    """A short id of a file's content: approving one version does not approve the next."""
    return hashlib.sha256((text or "").encode()).hexdigest()[:7]


def gate_tables(text: str) -> dict[str, str]:
    """The [tool.x] sections of a pyproject.toml that configure a check, by header.

    A repeated header ([[tool.mypy.overrides]]) keeps all its sections, in order.
    """
    tables: dict[str, str] = {}
    for part in re.split(r"(?m)^(?=\[)", text):
        if GATE_TABLE.match(part):
            header = part.splitlines()[0].strip()
            tables[header] = tables.get(header, "") + part.strip() + "\n"
    return tables


def changed_files(names: str) -> list[tuple[str, str, str]]:
    """(status, old path, new path) from `git diff --name-status -z`."""
    parts = iter(p for p in names.split("\0") if p)
    out = []
    for status in parts:
        old = next(parts)
        out.append((status[0], old, next(parts) if status[0] in "RC" else old))
    return out


def called_files(config: str) -> set[str]:
    """Repository files that .pre-commit-config.yaml runs: `entry: sh scripts/tests.sh`."""
    words = {re.sub(r"^\./", "", word) for word in re.split(r"[\s\"',\[\]=]+", config)}
    return words | ({"Makefile", "GNUmakefile"} if "make" in words else set())


def file_findings(status: str, old: str, new: str, called: set[str], read) -> list[str]:
    found = []
    if any(GATE_FILE.search(path) or path in called for path in (old, new)):
        verb = {"A": "added", "D": "deleted"}.get(status, "changed")
        found.append(
            f"gate file {verb}: {new}" + ("" if status == "D" else f" ({version(read(new))})")
        )
    if TEST_FILE.search(old) and status == "D":
        found.append(f"test file deleted: {old}")
    if TEST_FILE.search(old) and status == "R" and not TEST_FILE.search(new):
        found.append(f"test file moved out of the tests: {old} -> {new}")
    return found


def table_findings(before: str, after: str, path: str) -> list[str]:
    old, new = gate_tables(before), gate_tables(after)
    headers = [h for h in sorted({*old, *new}) if old.get(h) != new.get(h)]
    return [f"{header} changed: {path} ({version(new.get(header))})" for header in headers]


def changed_lines(diff: str) -> list[tuple[str, str, int, str]]:
    """(sign, path, line number, text) of every added and removed line of a -U0 diff."""
    path, number, out = "", 0, []
    for line in diff.split("\n"):
        hunk = re.match(r"@@ -\S+ \+(\d+)", line)
        if hunk:
            number = int(hunk.group(1))
        elif line.startswith("+++ "):
            path = re.sub(r'^"?b/', "", line[4:]).rstrip('"\t')
        elif line.startswith("+"):
            out.append(("+", path, number, line[1:].strip()))
            number += 1
        elif line.startswith("-") and not line.startswith("--- "):
            out.append(("-", path, 0, line[1:].strip()))
    return out


def split_lines(source: str) -> dict[int, tuple[str, str]] | None:
    """Line number -> (code without its strings, comment). None when the file does not parse."""
    code: dict[int, str] = {}
    comments: dict[int, str] = {}
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            row, kind = token.start[0], tokenize.tok_name[token.type]
            if kind == "COMMENT":
                comments[row] = token.string
            elif kind in {"NAME", "OP", "NUMBER"}:
                code[row] = code.get(row, "") + token.string
    except (tokenize.TokenError, SyntaxError, ValueError):
        return None
    return {row: (code.get(row, ""), comments.get(row, "")) for row in {*code, *comments}}


def is_escape(number: int, text: str, lines: dict[int, tuple[str, str]] | None) -> bool:
    # A directive inside a string changes nothing.
    code, comment = (text, text) if lines is None else lines.get(number, ("", ""))
    return bool(COMMENT_ESCAPE.search(comment) or SKIPPED_TEST.search(code))


def line_findings(diff: str, read) -> list[str]:
    lines = [ln for ln in changed_lines(diff) if not TOOLING.search(ln[1])]
    maybe = [ln for ln in lines if COMMENT_ESCAPE.search(ln[3]) or SKIPPED_TEST.search(ln[3])]
    removed = Counter(text for sign, _, _, text in maybe if sign == "-")
    parsed = {path: split_lines(read(path)) for sign, path, _, _ in maybe if sign == "+"}
    found = []
    for sign, path, number, text in maybe:
        if sign == "-" or GATE_FILE.search(path) or not is_escape(number, text, parsed[path]):
            continue
        if removed[text] > 0:  # the same line removed elsewhere: moved, not new
            removed[text] -= 1
        else:
            found.append(f"suppression added: {path}: {text[:160]}")
    return found + lost_tests(diff)


def lost_tests(diff: str) -> list[str]:
    """Tests that are gone by name. A test that only got another name is still there."""
    gone, there = {}, set()
    for hunk in re.split(r"(?m)^(?=@@ |diff --git )", diff):
        changed = [line for line in hunk.split("\n") if re.match(r"[+-](?!-- |\+\+ )", line)]
        names = [(line[0], TEST_CASE.match(line[1:].strip())) for line in changed]
        renamed = len(changed) == 2 and all(match for _, match in names)
        for sign, match in names:
            if match and sign == "+":
                there.add(match.group(1))
            elif match and not renamed:
                gone[match.group(1)] = True
    return [f"test removed: {name}" for name in gone if name not in there]


def hidden(git, tree: str) -> set[str]:
    """Tracked Python files that the .gitignore files of `tree` (not of the checkout) exclude."""
    with tempfile.TemporaryDirectory() as folder:
        index = os.path.join(folder, "index")
        env = {**os.environ, "GIT_INDEX_FILE": index, "GIT_WORK_TREE": folder}
        env["GIT_DIR"] = git("rev-parse", "--absolute-git-dir") or ""
        git("read-tree", tree, env=env)
        rules = git("ls-files", "-z", "--", ":(top,glob)**/.gitignore", env=env) or ""
        names = [name for name in rules.split("\0") if name]
        if names:
            git("checkout-index", "-q", "--", *names, env=env)
        listed = git("ls-files", "-z", "-c", "-i", "--exclude-standard", env=env) or ""
    return {name for name in listed.split("\0") if name.endswith(PYTHON)}


def weakened(git, base: str, tree: str) -> list[str]:
    """What `tree` takes away from the gate compared with `base`: one line each, for people."""
    python = [f":(top,glob)**/*{suffix}" for suffix in PYTHON]
    plain = ("--no-color", "--no-ext-diff", "--no-textconv")
    names = git("diff", "--name-status", "-M", "-z", base, tree)
    diff = git("-c", "core.quotePath=false", "diff", "-M", "--unified=0", *plain, base, tree, "--", *python)  # fmt: skip
    if names is None or diff is None:
        return ["the change could not be read (git diff failed)"]

    def read(path: str, revision: str = tree) -> str:
        return git("show", f"{revision}:{path}") or ""

    config = ".pre-commit-config.yaml"
    called = called_files(read(config, base)) | called_files(read(config))
    found = []
    for status, old, new in changed_files(names):
        found += file_findings(status, old, new, called, read)
        name = new.rsplit("/", 1)[-1]
        if name == "pyproject.toml":
            found += table_findings(read(old, base), read(new), new)
        if name == ".gitignore":
            news = sorted(hidden(git, tree) - hidden(git, base))
            found += [f"tracked file hidden from Ruff by .gitignore: {path}" for path in news]
    return found + line_findings(diff, read)
