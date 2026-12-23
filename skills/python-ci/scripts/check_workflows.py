#!/usr/bin/env python3
"""Read-only hygiene checks for GitHub Actions workflow files.

Scans .github/workflows/*.yml|*.yaml (and the `uses:` pins of composite actions under
.github/actions/) and prints one finding per line:

    ERROR <file>:<line>: [E00x] <message>
    WARN  <file>:<line>: [W00x] <message>

Never modifies anything. Exit codes: 0 = no errors (warnings allowed),
1 = errors found (or warnings with --strict), 2 = usage problem (no
workflow files found).

Checks
  E001  `uses:` ref is not a 40-hex commit SHA (mutable tag/branch — repointable),
        unless .github/workflows/actions.lock locks that ref for the workflow
  E002  unquoted python-version ending in 0 (YAML parses 3.10 as the float 3.1)
  E003  aggregator-style job (all-checks-passed/…) without `if: always()` —
        it gets skipped when a dependency fails, and skipped counts as success
  E004  that job stays green although a job it needs failed, was cancelled or was
        skipped (printing the result, or testing only for 'failure', is no guard)
  W001  file sets no `permissions:` at workflow or job level (inherits repo default),
        or sets `write-all`
  W002  `pull_request_target` trigger present (secrets + untrusted fork input)
  W003  no `merge_group` trigger (only with --require-merge-group)
  W004  unquoted numeric python-version (works today, fragile — quote it)

Usage:
    python3 scripts/check_workflows.py [--repo PATH] [--require-merge-group] [--strict]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
USES_RE = re.compile(r"^\s*(?:-\s+)?(?:\{\s*)?uses:\s*(['\"]?)([^'\"#\s,}]+)\1")
JOB_KEY_RE = re.compile(r"^(\s+)([A-Za-z_][A-Za-z0-9_-]*):\s*(?:#.*)?$")
AGGREGATOR_NAME_RE = re.compile(
    r"(all[-_]?checks|checks[-_]?passed|all[-_]?green|aggregate|ci[-_]?gate|status[-_]?check)",
    re.IGNORECASE,
)
# The matrix axis is often called `python` instead of `python-version`.
PV_INLINE_RE = re.compile(r"^\s*(?:-\s+)?python(?:-version)?:\s*(\S.*?)\s*(?:#.*)?$")
BARE_VERSION_RE = re.compile(r"^\d+\.\d+$")
LIST_ITEM_RE = re.compile(r"^(\s*)-\s*(.+?)\s*(?:#.*)?$")

findings: list[tuple[str, Path, int, str, str]] = []


def add(level: str, path: Path, line: int, code: str, msg: str) -> None:
    findings.append((level, path, line, code, msg))


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def locked_refs(repo: Path, workflow: str = "") -> set[str]:
    """The `owner/action@ref` entries GitHub's workflow lockfile records for this workflow.

    An onboarded workflow runs the locked commit, so a tag there is not a mutable ref.
    Without a workflow name: every locked ref, which is how composite actions are covered.
    """
    try:
        lock = (repo / ".github/workflows/actions.lock").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return set()
    if not workflow:
        return set(re.findall(r"""(?m)^\s+['"]?([^'"\s]+@[^'"\s]+?)['"]?:\s*$""", lock))
    entry = (
        rf"""(?m)^\s+['"]?\.github/workflows/{re.escape(workflow)}['"]?:\s*\n((?:[ \t]+-.*\n?)*)"""
    )
    m = re.search(entry, lock)
    return set(re.findall(r"""-\s*['"]?([^'"\s]+)""", m.group(1))) if m else set()


def check_uses(path: Path, lineno: int, line: str, locked: set[str] = frozenset()) -> None:
    m = USES_RE.match(line)
    if not m:
        return
    ref = m.group(2)
    if ref.startswith(("./", "$/")) or ref in locked:
        return  # same-repo action/workflow, or pinned by the lockfile
    if ref.startswith("docker://"):
        if "@sha256:" not in ref:
            add(
                "ERROR",
                path,
                lineno,
                "E001",
                f"docker action {ref!r} is not pinned by digest (@sha256:...)",
            )
        return
    if "@" not in ref:
        add(
            "ERROR",
            path,
            lineno,
            "E001",
            f"action {ref!r} has no ref at all — pin to a full commit SHA",
        )
        return
    pin = ref.rsplit("@", 1)[1]
    if not SHA_RE.match(pin):
        add(
            "ERROR",
            path,
            lineno,
            "E001",
            f"action {ref!r} pinned to mutable ref {pin!r} — use the full 40-char "
            "commit SHA with a trailing `# vX.Y.Z` comment",
        )


def check_python_versions(path: Path, lines: list[str]) -> None:
    def flag(token: str, lineno: int) -> None:
        token = token.strip()
        if token.startswith(("'", '"')):
            return
        if BARE_VERSION_RE.match(token):
            if token.split(".")[1].endswith("0"):
                add(
                    "ERROR",
                    path,
                    lineno,
                    "E002",
                    f"unquoted python-version {token} is YAML for the float "
                    f"{float(token)} — quote it: '{token}'",
                )
            else:
                add(
                    "WARN",
                    path,
                    lineno,
                    "W004",
                    f"unquoted numeric python-version {token} — quote it; "
                    "trailing-zero versions (3.10) silently break",
                )

    for i, line in enumerate(lines):
        m = PV_INLINE_RE.match(line)
        if not m:
            continue
        value = m.group(1)
        if not value.startswith("["):  # scalar form: python-version: 3.10
            flag(value, i + 1)
            continue
        for at in range(i, len(lines)):  # a flow list may span lines
            text = value if at == i else re.sub(r"\s#.*$", "", lines[at])
            for token in text.strip().strip("[]").split(","):
                flag(token, at + 1)
            if "]" in text:
                break
    # block-list form: python-version:\n  - 3.10
    for idx, line in enumerate(lines):
        if re.match(r"^\s*python(?:-version)?:\s*(?:#.*)?$", line):
            base_indent = indent_of(line)
            j = idx + 1
            while j < len(lines):
                item = LIST_ITEM_RE.match(lines[j])
                if not item or indent_of(lines[j]) <= base_indent:
                    break
                flag(item.group(2), j + 1)
                j += 1


def job_blocks(lines: list[str]) -> list[tuple[str, int, list[str]]]:
    """Return (job_name, start_lineno, block_lines) for each job under `jobs:`."""
    blocks: list[tuple[str, int, list[str]]] = []
    try:
        jobs_at = next(i for i, ln in enumerate(lines) if re.match(r"^jobs:\s*(#.*)?$", ln))
    except StopIteration:
        return blocks
    job_indent = None
    current: tuple[str, int, list[str]] | None = None
    for i in range(jobs_at + 1, len(lines)):
        ln = lines[i]
        if not ln.strip() or ln.lstrip().startswith("#"):
            if current:
                current[2].append(ln)
            continue
        ind = indent_of(ln)
        if ind == 0:  # left the jobs: mapping
            break
        m = JOB_KEY_RE.match(ln)
        if m and (job_indent is None or ind == job_indent):
            job_indent = ind
            if current:
                blocks.append(current)
            current = (m.group(2), i + 1, [])
        elif current:
            current[2].append(ln)
    if current:
        blocks.append(current)
    return blocks


def props_with_values(body: list[str]) -> list[str]:
    """The job's own keys, each followed by its deeper lines, without `steps:`."""
    own = min((len(ln) - len(ln.lstrip()) for ln in body), default=0)
    out, keep = [], False
    for ln in body:
        if len(ln) - len(ln.lstrip()) == own and not ln.lstrip().startswith("- "):
            keep = not re.match(r"\s*steps\s*:", ln)
        if keep:
            out.append(ln)
    return out


FOLDED_RE = re.compile(r"\s*(?:-\s*)?(needs|if)\s*:\s*(.*)$")


def fold(body: list[str]) -> list[str]:
    """`needs:` and `if:` values that span lines, joined onto the key's line.

    Covers a block list, a flow list over several lines and `if: >-`. Nothing else is
    touched: a `run: |` script keeps its lines.
    """
    out: list[str] = []
    i = 0
    while i < len(body):
        ln = body[i]
        i += 1
        m = FOLDED_RE.match(ln)
        if m:
            ln = re.sub(r"\s#.*$", "", ln)
            value = re.sub(r"(^|\s)#.*$", "", m.group(2)).strip()
            opened = value.startswith("[") and "]" not in value
            if value in ("", ">", ">-", ">+", "|", "|-", "|+") or opened:
                depth = len(ln) - len(ln.lstrip())
                while i < len(body):
                    item = body[i]
                    own = len(item) - len(item.lstrip())
                    # A block list may sit at the key's own indent.
                    if own < depth or (own == depth and not re.match(r"\s*(-\s|\])", item)):
                        break
                    if own == depth and m.group(1) == "if":
                        break
                    ln += " " + re.sub(r"\s#.*$", "", item).strip()
                    i += 1
        out.append(ln)
    return out


def needed_jobs(body: list[str]) -> list[str]:
    """The job names in this (folded) job's `needs:`."""
    for ln in body:
        m = re.match(r"\s*needs\s*:\s*([^#]*)", ln)
        if m:
            return re.findall(r"[A-Za-z_][\w-]*", m.group(1))
    return []


def steps_of(body: list[str]) -> list[list[str]]:
    """The job's steps, each as its own lines."""
    start = next((i for i, ln in enumerate(body) if re.match(r"\s*steps\s*:", ln)), len(body))
    steps: list[list[str]] = []
    dash = None
    for ln in body[start + 1 :]:
        depth = len(ln) - len(ln.lstrip())
        if ln.lstrip().startswith("- ") and (dash is None or depth <= dash):
            dash = depth
            steps.append([])
        if steps:
            steps[-1].append(ln)
    return steps


def unguarded(body: list[str]) -> list[str]:
    """Needed jobs that can end other than `success` with this aggregator still green.

    Understood, one step at a time: `needs.x.result != 'success'` (or one test each for
    failure, cancelled and skipped) in the `if:` of a step that fails, and
    `test "$X" = success` in a script, also through an `env:` copy. `needs.*` stands for
    every job. A result that is only printed is no test, nor is a condition joined with
    `&&` or a step with `continue-on-error`. ponytail: text patterns, not an expression
    evaluator - an aggregator written some other way is reported and a person reads it.
    """
    copies = {}
    for ln in body:
        m = re.match(r"""\s*(\w+)\s*:\s*["']?\$\{\{\s*(needs[^}]*result)\s*\}\}""", ln)
        if m:
            copies[m.group(1)] = m.group(2)
    scripts, conditions = "", ""
    for step in steps_of(body):
        if any(re.search(r"continue-on-error:\s*true", ln) for ln in step):
            continue
        text = ""
        for ln in step:
            for name, expr in copies.items():
                ln = re.sub(rf"\$\{{?{name}\b\}}?|\benv\.{name}\b", expr, ln)
            text += re.sub(r"\b(echo|printf)\b[^;&|]*", "", ln) + "\n"
        scripts += text
        fails = re.search(r"\bexit\s+[1-9]|\bfalse\s*$|setFailed\(", text, re.M)
        when = " ".join(ln for ln in text.splitlines() if re.match(r"\s*(?:-\s*)?if\s*:", ln))
        if fails and "&&" not in when:
            # In a script, a line that joins two tests with `&&` needs both to go wrong.
            conditions += when or "\n".join(ln for ln in text.splitlines() if "&&" not in ln)
            conditions += "\n"

    def guarded(job: str) -> bool:
        names = [
            rf"needs\.{re.escape(job)}",
            rf"""needs\[["']{re.escape(job)}["']\]""",
            r"needs\.\*",
        ]
        ref = rf"(?:{'|'.join(names)})\.result"
        if re.search(rf"""(?:\btest|\[)\s[^|&;\n]*{ref}[^|&;\n]*\s==?\s*["']?success""", scripts):
            return True  # the command itself exits non-zero on anything but success
        if re.search(rf"""{ref}[\s}})"']*!=\s*["']?success""", conditions):
            return True
        seen = re.findall(rf"""{ref}\s*(?:==|,)\s*["'](\w+)["']""", conditions)
        return {"failure", "cancelled", "skipped"} <= set(seen)

    needed = needed_jobs(body)
    return [job for job in needed if not guarded(job)] if needed else ["(needs: not readable)"]


def delegates(body: list[str]) -> bool:
    """The job hands every result to re-actors/alls-green, which fails closed itself."""
    uses = any(re.match(r"\s*-?\s*uses:\s*re-actors/alls-green@", ln) for ln in body)
    return uses and any(re.search(r"jobs:.*toJSON\(needs\)", ln) for ln in body)


def trigger_line(code_lines: list[tuple[int, str]], event: str) -> int:
    """The line that names this event under `on:` (block, list, flow or scalar), or 0."""
    inside = False
    for n, ln in code_lines:
        if re.match(r"""["']?on["']?\s*:""", ln):
            inside = True
        elif inside and re.match(r"[^\s-]", ln):
            return 0
        if inside and re.search(rf"(?<![\w-]){event}(?![\w-])", re.sub(r"\s#.*$", "", ln)):
            return n
    return 0


def check_file(path: Path, repo: Path, require_merge_group: bool) -> None:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        add("ERROR", path, 1, "E000", f"cannot read file: {exc}")
        return
    lines = text.splitlines()
    code_lines = [(n, ln) for n, ln in enumerate(lines, 1) if not ln.lstrip().startswith("#")]

    locked = locked_refs(repo, path.name)
    for n, ln in code_lines:
        check_uses(path, n, ln, locked)
    risky = trigger_line(code_lines, "pull_request_target")
    if risky:
        add(
            "WARN",
            path,
            risky,
            "W002",
            "pull_request_target trigger — runs with base-repo secrets on "
            "untrusted fork input; audit or replace with pull_request",
        )

    check_python_versions(path, lines)

    grants = [ln for _, ln in code_lines if re.match(r"^\s*permissions\s*:", ln)]
    if any("write-all" in ln for ln in grants):
        add(
            "WARN",
            path,
            1,
            "W001",
            "`permissions: write-all` hands every scope to every step — name the scopes "
            "each job needs",
        )
    if not grants:
        add(
            "WARN",
            path,
            1,
            "W001",
            "no `permissions:` block — GITHUB_TOKEN inherits the repo default "
            "(often broad write); set `permissions: contents: read` at workflow level",
        )

    if require_merge_group and not trigger_line(code_lines, "merge_group"):
        add(
            "WARN",
            path,
            1,
            "W003",
            "no merge_group trigger — with a merge queue enabled, required checks "
            "from this workflow never report at queue time",
        )

    for name, lineno, block in job_blocks(lines):
        if AGGREGATOR_NAME_RE.search(name):
            # Job-level keys only: a step's `if: always()` does not keep the job from
            # being skipped, and a step's text is not the job's `needs:`.
            body = [ln for ln in block if ln.strip() and not ln.lstrip().startswith("#")]
            props, body = fold(props_with_values(body)), fold(body)
            has_needs = any(re.match(r"^\s*needs\s*:", ln) for ln in props)
            has_always = any(re.match(r"\s*if\s*:.*always\(\)", ln) for ln in props)
            when = " ".join(ln for ln in props if re.match(r"\s*if\s*:", ln))
            alert = "cancelled()" in when and all(
                re.search(rf"needs\.\*\.result,\s*'{end}'", when)
                for end in ("failure", "cancelled")
            )
            if alert and any(re.search(r"\bexit\s+[1-9]", ln) for ln in body):
                continue  # runs only when something went wrong, then fails
            if has_needs and not has_always:
                add(
                    "ERROR",
                    path,
                    lineno,
                    "E003",
                    f"aggregator job {name!r} has needs: but no `if: always()` — "
                    "it will be SKIPPED when a dependency fails, and a skipped "
                    "required check counts as success",
                )
            if not (has_needs and has_always) or delegates(body):
                continue
            missed = unguarded(body)
            if missed:
                add(
                    "ERROR",
                    path,
                    lineno,
                    "E004",
                    f"aggregator job {name!r} stays green when {', '.join(missed)} did not succeed — "
                    "fail the job on needs.<job>.result != 'success' for every job it needs "
                    "(covers failure, cancelled and skipped)",
                )


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--repo",
        type=Path,
        default=Path.cwd(),
        help="repo root containing .github/workflows/ (default: cwd)",
    )
    ap.add_argument(
        "--require-merge-group",
        action="store_true",
        help="warn when a workflow lacks a merge_group trigger",
    )
    ap.add_argument("--strict", action="store_true", help="treat warnings as errors")
    args = ap.parse_args()

    wf_dir = args.repo / ".github" / "workflows"
    files = sorted(p for p in wf_dir.glob("*.y*ml") if p.is_file()) if wf_dir.is_dir() else []
    if not files:
        print(f"ERROR {wf_dir}: no workflow files found", file=sys.stderr)
        return 2

    for f in files:
        check_file(f, args.repo, args.require_merge_group)
    locked = locked_refs(args.repo)
    for action in sorted((args.repo / ".github" / "actions").rglob("action.y*ml")):
        text = action.read_text(encoding="utf-8", errors="replace")
        for n, ln in enumerate(text.splitlines(), 1):
            check_uses(action, n, ln, locked)

    for level, path, line, code, msg in findings:
        stream = sys.stderr if level == "ERROR" else sys.stdout
        print(f"{level:<5} {path}:{line}: [{code}] {msg}", file=stream)

    n_err = sum(1 for f in findings if f[0] == "ERROR")
    n_warn = len(findings) - n_err
    failed = n_err + (n_warn if args.strict else 0)
    print(
        f"{'FAIL' if failed else 'OK'}: {n_err} error(s), {n_warn} warning(s) "
        f"across {len(files)} workflow file(s)"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
