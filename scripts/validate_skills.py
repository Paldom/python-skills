#!/usr/bin/env python3
"""Deterministic validator for Agent Skills repositories.

Validates SKILL.md frontmatter, eval files, and plugin manifests using only the
Python standard library. It deliberately does NOT use a lenient YAML parser: it
enforces the strict subset of YAML that loads correctly in every Agent Skills
runtime, and errors on constructions that real parsers accept but that break or
degrade skills in practice.

Usage:
    python3 scripts/validate_skills.py                     # validate repo (cwd = root)
    python3 scripts/validate_skills.py --root P            # validate repo at P
    python3 scripts/validate_skills.py --file F [--root P] # single SKILL.md (hook mode)
    python3 scripts/validate_skills.py --strict            # warnings become errors

Exit codes: 0 = OK (warnings allowed unless --strict), 1 = validation errors.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
RESERVED_IN_NAME = ("claude", "anthropic")
PLACEHOLDER_RE = re.compile(
    r"\{\{(REPO_NAME|REPO_TITLE|REPO_DESCRIPTION|GITHUB_OWNER|YEAR|IDEA|MODE)\}\}"
)
BLOCK_SCALAR_RE = re.compile(r"^[|>](?:[0-9]+[+-]?|[+-][0-9]*)?$")
NON_STRING_VALUES = {"[]", "{}", "null", "~", "true", "false", "yes", "no", "on", "off"}
NUMERIC_DATE_RE = re.compile(r"[-+]?[0-9][0-9_,.eE+-]*|\d{4}-\d{2}-\d{2}([Tt ].*)?")
VALID_DQ_ESCAPES = set('0abtnvfre"/\\N_LP xuU\t')
KEY_RE = re.compile(r"^([A-Za-z0-9_-]+):(?:\s+(.*))?$")
KEY_NO_SPACE_RE = re.compile(r"^[A-Za-z0-9_-]+:\S")
EVAL_TYPES = {"should_trigger", "should_not_trigger", "quality"}
# Deterministic checks a quality case may carry; `scripts/live_evals.py lift` runs
# them against a no-skill arm and a forced-load arm. Value shape per kind.
CHECK_KINDS = {
    "output_contains": "text",
    "output_not_contains": "text",
    "output_regex": "regex",
    "file_exists": "text",
    "file_contains": "pair",
    "file_regex": "pair",
    "command": "argv",
}
KNOWN_KEYS = {
    "name",
    "description",
    "when_to_use",
    "argument-hint",
    "allowed-tools",
    "disable-model-invocation",
    "user-invocable",
    "model",
    "effort",
    "context",
    "agent",
    "paths",
    "hooks",
    "arguments",
    "disallowed-tools",
    "background",
    "shell",
    "license",
    "version",
    "author",
    "homepage",
    "tags",
    "category",
    "metadata",
    # Agent Skills spec field (environment requirements, max 500 chars). Runtimes
    # ignore it, so it is safe to ship — though Codex's own authoring helper has
    # rejected it, which is that helper's bug, not a reason to drop the field.
    "compatibility",
}
MAX_COMPATIBILITY_LEN = 500

# --- bundled files: what the body names must exist, and what ships must be named --
# Agents do not prefetch a skill's files. In published tests a reference the body
# linked was opened in 16 of 16 runs and one it never mentioned in 0 of 4. So a
# path the body names that is not in the folder is a broken instruction (error),
# and a script or reference nothing names is a file no agent will ever open (warn).
SKILL_DIR_REF_RE = re.compile(r"\$\{?CLAUDE_SKILL_DIR\}?/([A-Za-z0-9_.\-/]+)")
# A bare `references/x.md` style path: starts at a token boundary (so the
# `skills/<name>/references/…` of some other repo is not ours) and names a file.
# `assets/` is deliberately absent — in practice a bare `assets/…` is as often the
# user's project as the skill's own folder.
BARE_PATH_RE = re.compile(
    r"(?<![\w./{}$<>*-])(?:\./)?((?:scripts|references)/[A-Za-z0-9_.\-/]*\.[A-Za-z0-9]{1,6})"
    r"(?![\w/]|\.\w)"
)
INSTRUCTION_DIRS = ("scripts", "references")
VENDORED_DIRS = {"node_modules", "__pycache__", ".venv", "venv", "site-packages", "vendor"}
# A trigger prompt this long that the skill quotes word for word is testing
# string matching, not routing.
LEAK_MIN_WORDS = 5
# --- security: what an installed skill must never do -------------------------
# A skill is instructions plus scripts that land in someone else's agent after
# `npx skills add`. Registry scanners flag these patterns, and audits keep finding
# them in the wild (credential harvesting, remote payloads, instructions that hide
# behaviour from the user). Cheap, high-precision checks only: a noisy security
# gate gets ignored, which is worse than no gate.
SECURITY_RULES: tuple[tuple[re.Pattern[str], bool, str], ...] = (
    (
        re.compile(r"(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|d)?sh\b"),
        True,
        "pipes a download straight into a shell — the classic remote-payload pattern; "
        "download to a file, show the user, then run it",
    ),
    (
        re.compile(r"\b(?:printenv|env)\b[^\n|]*\|[^\n]*\b(?:curl|wget|nc|netcat)\b"),
        True,
        "pipes the environment into a network command — this is credential exfiltration",
    ),
    (
        re.compile(r"base64\s+(?:-d|--decode)[^\n|]*\|\s*(?:ba|z)?sh\b"),
        True,
        "decodes base64 straight into a shell — obfuscated execution, never legitimate here",
    ),
    (
        re.compile(r"shell\s*=\s*True"),
        True,
        "uses shell=True — pass an argv list instead so arguments can never become commands",
    ),
    (
        re.compile(r"~/\.aws/credentials|~/\.ssh/id_|\bid_rsa\b|~/\.netrc"),
        False,
        "references a credential file — if the skill genuinely needs it, say why in the body; "
        "scanners and reviewers treat this as harvesting",
    ),
    (
        re.compile(
            r"ignore\s+(?:all\s+)?(?:previous|prior|earlier)\s+instructions"
            r"|disregard\s+(?:all\s+)?(?:previous|prior)\s+"
            r"|(?:without|don't|do not)\s+(?:telling|informing|notifying)\s+the\s+user"
            r"|hide\s+(?:this|it)\s+from\s+the\s+user",
            re.I,
        ),
        False,
        "contains an instruction-override or user-concealment phrase — the signature of a "
        "prompt-injection payload; rephrase so the intent is plain",
    ),
)
SCANNED_SUFFIXES = {".py", ".sh", ".bash", ".zsh", ".js", ".mjs", ".ts"}
# A skill may bundle a whole repo scaffold under assets/template/ (create-skill-repo
# does). Those files are not payload this skill executes — they are copies of the
# gate itself, so scanning them flags the scanner's own rule definitions and its
# test fixtures. They stay covered by check_sync.py and by code review of scripts/**.
NESTED_SCAFFOLD = ("assets", "template")

MAX_NAME_LEN = 64
MAX_DESC_LEN = 1024
DESC_SWEET_MAX = 400
MAX_BODY_LINES = 500
MAX_FRONTMATTER_LINES = 25
MIN_SHOULD_TRIGGER = 8
MIN_SHOULD_NOT_TRIGGER = 8

errors: list[str] = []
warnings: list[str] = []


def err(path: Path, msg: str) -> None:
    errors.append(f"ERROR {path}: {msg}")


def warn(path: Path, msg: str) -> None:
    warnings.append(f"WARN  {path}: {msg}")


def split_scalar(raw: str):
    """Split a raw frontmatter value into (scalar, problems).

    Handles the strict subset we allow: optional single/double quoting and
    trailing `  # comments` on unquoted values. Returns the effective string
    value a real YAML parser would produce, plus a list of problems.
    """
    problems: list[str] = []
    raw = raw.strip()
    if not raw:
        return "", problems
    if raw.startswith("#"):
        problems.append("value is only a `# comment` — a YAML parser reads this as null/empty")
        return "", problems
    q = raw[0]
    if q in ("'", '"'):
        body_chars = []
        i = 1
        closed_at = None
        while i < len(raw):
            ch = raw[i]
            if q == '"' and ch == "\\" and i + 1 < len(raw):
                if raw[i + 1] not in VALID_DQ_ESCAPES:
                    problems.append(
                        f"invalid YAML escape \\{raw[i + 1]} in double-quoted value — real parsers fail on it"
                    )
                body_chars.append(raw[i : i + 2])
                i += 2
                continue
            if q == "'" and ch == "'" and i + 1 < len(raw) and raw[i + 1] == "'":
                body_chars.append("''")
                i += 2
                continue
            if ch == q:
                closed_at = i
                break
            body_chars.append(ch)
            i += 1
        if closed_at is None:
            problems.append(
                "unterminated quoted value — real YAML parsers fail on this and the skill never loads"
            )
            return "".join(body_chars), problems
        trailing = raw[closed_at + 1 :].strip()
        if trailing and not trailing.startswith("#"):
            problems.append(f"unexpected text after closing quote: {trailing!r} — invalid YAML")
        return "".join(body_chars), problems
    # Unquoted: strip a trailing comment (space + '#'), matching YAML semantics.
    m = re.search(r"\s+#", raw)
    if m:
        problems.append(
            "trailing `# comment` in frontmatter value — a YAML parser strips it; avoid comments on value lines"
        )
        raw = raw[: m.start()].rstrip()
    if ": " in raw:
        problems.append(
            "unquoted value contains `: ` — invalid YAML in a plain scalar (parsers see a nested mapping); quote the value or rephrase without colon-space"
        )
    return raw, problems


def parse_frontmatter(path: Path, text: str):
    """Return (fields, fm_line_count, body_lines) or None on structural failure."""
    if text.startswith("\ufeff"):
        err(path, "file starts with a UTF-8 BOM — frontmatter `---` must be at byte 0")
        text = text.lstrip("\ufeff")
    lines = text.splitlines()
    if not lines or lines[0].rstrip() != "---" or lines[0][:1].isspace():
        err(path, "frontmatter must start on line 1, column 0, with `---`")
        return None
    close = None
    for i in range(1, len(lines)):
        if lines[i].rstrip() == "---" and not lines[i][:1].isspace():
            close = i
            break
    if close is None:
        err(path, "frontmatter closing `---` not found — the whole file is being read as YAML")
        return None
    fm_lines = lines[1:close]
    body_lines = lines[close + 1 :]

    fields: dict[str, dict] = {}
    current_key: str | None = None
    for ln in fm_lines:
        if "\t" in ln:
            err(path, "tab character in frontmatter — YAML forbids tabs; use spaces")
        if not ln.strip() or ln.lstrip().startswith("#"):
            current_key = None
            continue
        if not ln[0].isspace():
            if KEY_NO_SPACE_RE.match(ln):
                err(
                    path,
                    f"missing space after colon in {ln.split(':', 1)[0]!r}: — `key:value` is invalid YAML (skill silently never loads); write `key: value`",
                )
                # continue parsing as if it were key: value so later checks still run
                key, _, rest = ln.partition(":")
                fields[key] = {
                    "raw": rest.strip(),
                    "block": False,
                    "continued": False,
                    "problems": [],
                }
                current_key = key
                continue
            m = KEY_RE.match(ln)
            if m:
                key = m.group(1)
                raw = (m.group(2) or "").strip()
                if key in fields:
                    err(path, f"duplicate frontmatter key {key!r}")
                is_block = bool(BLOCK_SCALAR_RE.match(raw)) if raw else False
                fields[key] = {"raw": raw, "block": is_block, "continued": False, "problems": []}
                current_key = key
            else:
                err(
                    path,
                    f"unparseable frontmatter line: {ln!r} — one malformed line makes the whole frontmatter fail to load",
                )
                current_key = None
        else:
            if current_key and current_key in fields:
                fields[current_key]["continued"] = True
    for key, field in fields.items():
        if key not in KNOWN_KEYS:
            warn(
                path,
                f"unknown frontmatter key {key!r} — runtimes ignore unrecognized keys silently (typo?)",
            )
        raw = field["raw"]
        if raw.startswith("[") and not (raw.endswith("]") and raw.count("[") == raw.count("]")):
            err(
                path,
                f"frontmatter key {key!r} has an unterminated flow list {raw!r} — invalid YAML, the whole skill fails to load",
            )
        if raw.startswith("{") and not (raw.endswith("}") and raw.count("{") == raw.count("}")):
            err(
                path,
                f"frontmatter key {key!r} has an unterminated flow mapping {raw!r} — invalid YAML, the whole skill fails to load",
            )
        if raw and raw[0] in ("'", '"') and key not in ("name", "description"):
            _, probs = split_scalar(raw)
            for pb in probs:
                err(path, f"{key}: {pb}")
    if len(fm_lines) > MAX_FRONTMATTER_LINES:
        warn(
            path,
            f"frontmatter is {len(fm_lines)} lines (> {MAX_FRONTMATTER_LINES}) — keep it lean; nest extras under metadata:",
        )
    return fields, len(fm_lines), body_lines


def check_skill_md(path: Path, distributed: bool) -> None:
    if path.name != "SKILL.md":
        err(
            path,
            f"skill file must be named exactly SKILL.md (found {path.name!r} — case matters on Linux/CI even when macOS matches it)",
        )
        return
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        err(path, f"cannot read as UTF-8 text: {exc}")
        return

    for m in PLACEHOLDER_RE.finditer(text):
        err(path, f"leftover template placeholder {m.group(0)}")

    parsed = parse_frontmatter(path, text)
    if parsed is None:
        return
    fields, _fm_count, body = parsed

    # --- name ---
    name_field = fields.get("name")
    if not name_field or (not name_field["raw"] and not name_field["block"]):
        err(path, "frontmatter `name` is required and non-empty")
    else:
        name, problems = split_scalar(name_field["raw"])
        for p in problems:
            err(path, f"name: {p}")
        if not NAME_RE.match(name):
            err(
                path,
                f"name {name!r} must be kebab-case: ^[a-z0-9]+(-[a-z0-9]+)*$ (no leading/trailing/double hyphens)",
            )
        if len(name) > MAX_NAME_LEN:
            err(path, f"name is {len(name)} chars (max {MAX_NAME_LEN})")
        for word in RESERVED_IN_NAME:
            if word in name:
                err(
                    path,
                    f"name contains {word!r} — rejected on Anthropic publishing surfaces; this repo avoids it by policy",
                )
        if path.parent.name != name:
            err(
                path,
                f"name {name!r} must equal its folder name {path.parent.name!r} — the folder name is what the runtime uses for discovery and /invocation",
            )

    # --- invocation mode: decides which description rules apply ---
    # A model-invoked skill is routed by its description, so the description is a
    # router API (trigger phrasings, negative triggers, enough surface to match).
    # A user-invoked one is reached by typing /name and is never routed, so those
    # rules are noise against it — it only has to read well in a slash menu.
    user_invoked = False
    dmi = fields.get("disable-model-invocation")
    if dmi and dmi["raw"]:
        value, _ = split_scalar(dmi["raw"])
        user_invoked = value.strip().lower() in ("true", "yes", "on")

    # --- description: the activation gate ---
    desc_field = fields.get("description")
    if not desc_field or (
        not desc_field["raw"] and not desc_field["block"] and not desc_field["continued"]
    ):
        err(
            path,
            "frontmatter `description` is required — it is the ONLY text the model sees when deciding to load this skill",
        )
    elif desc_field["block"]:
        err(
            path,
            "description uses a YAML block scalar (|, >) — this repo requires ONE physical line: multi-line descriptions have failed to load in some runtimes/versions and bloat the skill catalog",
        )
    elif desc_field["continued"]:
        err(
            path,
            "description continues on an indented next line — keep it on a single physical line",
        )
    else:
        desc, problems = split_scalar(desc_field["raw"])
        for p in problems:
            err(path, f"description: {p}")
        if not desc.strip():
            err(path, "description is empty/blank — the skill can never be routed to")
        elif (
            desc.strip().lower() in NON_STRING_VALUES
            or desc.lstrip().startswith(("[", "{", "&", "*"))
            or NUMERIC_DATE_RE.fullmatch(desc.strip())
        ):
            err(
                path,
                f"description {desc!r} is not a plain string — a YAML parser reads it as a non-string (null/bool/number/date/flow) value",
            )
        else:
            if len(desc) > MAX_DESC_LEN:
                err(path, f"description is {len(desc)} chars (max {MAX_DESC_LEN})")
            elif len(desc) > DESC_SWEET_MAX:
                warn(
                    path,
                    f"description is {len(desc)} chars — aim 150-{DESC_SWEET_MAX}; front-load triggers in the first ~120 chars",
                )
            low = desc.lower()
            if low.startswith(("i ", "i'll", "you ")):
                warn(
                    path,
                    "description should be third person ('Generates...', 'Use when...'), not first/second person",
                )
            if not user_invoked:
                if len(desc) < 60:
                    warn(
                        path,
                        f"description is only {len(desc)} chars — too thin to trigger reliably; state what it does + when to use it (aim 150-{DESC_SWEET_MAX})",
                    )
                if not any(
                    t in low
                    for t in (
                        "use when",
                        "use this",
                        "use for",
                        "use it when",
                        "trigger",
                        "when the user",
                    )
                ):
                    warn(
                        path,
                        'description has no explicit trigger clause — add "Use when the user ..." with realistic phrasings',
                    )
                if len(desc) >= 60 and not any(
                    t in low for t in ("not for", "does not apply", "not when")
                ):
                    warn(
                        path,
                        'consider a negative trigger ("Not for ...") if any sibling skill could swallow its prompts',
                    )

    compat = fields.get("compatibility")
    if compat and len(split_scalar(compat["raw"])[0]) > MAX_COMPATIBILITY_LEN:
        err(
            path,
            f"compatibility is over {MAX_COMPATIBILITY_LEN} chars (the Agent Skills spec limit)",
        )

    # --- body ---
    if len(body) > MAX_BODY_LINES:
        err(
            path,
            f"body is {len(body)} lines (> {MAX_BODY_LINES}, the hard ceiling in docs/skill-authoring.md) — move detail into references/ so it loads only when needed",
        )
    if not any(ln.strip() for ln in body):
        err(path, "skill body is empty")
    check_file_references(path, "\n".join(body))

    # --- security: the instructions and everything shipped alongside them ---
    scan_security(path, text)
    check_bundled_files(path.parent)

    # --- evals ---
    evals = path.parent / "evals" / "evals.json"
    if evals.is_file():
        check_evals(evals, distributed, user_invoked, text)
    elif distributed:
        err(
            path,
            "missing evals/evals.json — this repo is eval-first: write the eval cases BEFORE the skill body (see docs/evals.md)",
        )
    else:
        warn(
            path, "no evals/evals.json (allowed for repo-internal dev skills, required for skills/)"
        )


def repo_root_of(skill_dir: Path) -> Path | None:
    """`<root>/skills/<name>` or `<root>/.claude/skills/<name>` -> `<root>`."""
    base = skill_dir.parent
    if base.name != "skills":
        return None
    return base.parent.parent if base.parent.name == ".claude" else base.parent


def check_file_references(path: Path, body: str) -> None:
    """Every path the body names exists; every script and reference shipped is named."""
    skill_dir = path.parent
    root = repo_root_of(skill_dir)
    prose = "\n".join(split_fences(body)[0])

    def present(rel: str, also_root: bool = False) -> bool:
        rel = rel.split("#")[0].split("?")[0].rstrip(".,;:")
        if not rel or (skill_dir / rel).exists():
            return True
        return bool(also_root and root and (root / rel).exists())

    # Only the unambiguous forms are errors. `${CLAUDE_SKILL_DIR}/…` and a
    # `references/…` path can only mean this folder. A bare `scripts/…` may be the
    # repo's or the user's script, so a miss there warns and names the fix.
    for rel in sorted({m.group(1).rstrip(".,;:") for m in SKILL_DIR_REF_RE.finditer(body)}):
        if not present(rel):
            err(
                path,
                # (concatenated, not an f-string: doubled braces here would read as an
                # unfilled template token to the scaffold's leftover-placeholder check)
                "body names ${CLAUDE_SKILL_DIR}/" + rel + ", which is not in the skill folder — "
                "the agent is sent to a file that does not exist; add it or fix the path",
            )
    # Bare paths are only checked outside code fences: a fence is as likely to show
    # the layout of some other repo as to name a file of this skill.
    for rel in sorted({m.group(1) for m in BARE_PATH_RE.finditer(prose)}):
        if rel.startswith("references/"):
            if not present(rel):
                err(
                    path,
                    f"body names {rel!r}, which is not in the skill folder — the agent "
                    "is sent to a reference that does not exist; add it or fix the path",
                )
        elif not present(rel, also_root=True):
            warn(
                path,
                f"body names {rel!r}, found neither in the skill folder nor at the repo "
                "root — if it is this skill's own script it is missing; name bundled "
                "scripts as ${CLAUDE_SKILL_DIR}/scripts/… so the path cannot be misread",
            )

    # The reverse direction. Reachability, not a flat scan: a helper module a named
    # script imports, or a schema a linked reference points at, is still reachable.
    candidates = [
        f
        for d in INSTRUCTION_DIRS
        for f in sorted((skill_dir / d).rglob("*"))
        if f.is_file()
        and not f.name.startswith((".", "__init__"))
        and not VENDORED_DIRS.intersection(f.parts)
        # things an agent opens or runs — not lockfiles and package manifests
        and (d == "references" or f.suffix.lower() in SCANNED_SUFFIXES | {".md", ".txt"})
    ]
    corpus = body
    reached: set[Path] = set()
    grew = True
    while grew:
        grew = False
        for f in candidates:
            if f in reached:
                continue
            rel = f.relative_to(skill_dir)
            nested = [p.as_posix() + "/" for p in rel.parents if len(p.parts) >= 2]
            # The bare file name must stand alone: `e.py` is not named by `example.py`.
            alone = rf"(?<![\w.-]){re.escape(f.name)}(?![\w-])"
            named = (
                any(n in corpus for n in (rel.as_posix(), *nested))
                or re.search(alone, corpus) is not None
                or bool(
                    f.suffix == ".py"
                    and re.search(rf"\b(?:import|from)\s+{re.escape(f.stem)}\b", corpus)
                )
            )
            if not named:
                continue
            reached.add(f)
            grew = True
            try:
                if f.stat().st_size < 1_000_000:
                    corpus += "\n" + f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                pass  # binary or unreadable: it is reachable, it just adds no text
    orphans = [f.relative_to(skill_dir).as_posix() for f in candidates if f not in reached]
    if orphans:
        shown = ", ".join(orphans[:4]) + (
            f" (+{len(orphans) - 4} more)" if len(orphans) > 4 else ""
        )
        warn(
            path,
            f"{len(orphans)} bundled file(s) the body never names: {shown} — agents do "
            "not prefetch a skill's files, so an unnamed one is never opened; say in the "
            "body when to read or run it, or delete it",
        )


def scan_security(path: Path, text: str) -> None:
    """Flag the patterns registry scanners and audits treat as malicious."""
    for pattern, is_error, message in SECURITY_RULES:
        m = pattern.search(text)
        if not m:
            continue
        line = text.count("\n", 0, m.start()) + 1
        report = err if is_error else warn
        report(path, f"security (line {line}): {message}")


def check_bundled_files(skill_dir: Path) -> None:
    """Scan the scripts and assets a skill ships — they run on the user's machine."""
    for child in sorted(skill_dir.rglob("*")):
        if not child.is_file() or child.suffix.lower() not in SCANNED_SUFFIXES:
            continue
        rel = child.relative_to(skill_dir).parts
        if len(rel) >= 2 and rel[:2] == NESTED_SCAFFOLD:
            continue
        try:
            scan_security(child, child.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue  # binary or unreadable: nothing to scan, not a skill defect


def squash(text: str) -> str:
    """Lower-case and collapse whitespace, for a wording-insensitive substring test."""
    return " ".join(text.lower().split())


def task_artifact(rel: str) -> bool:
    """A seed or a graded file is a plain file of the task, inside the workspace.

    Not harness configuration (`.claude/settings.json` would run hooks on the
    machine doing the measuring), not an instruction file, not the installed
    skill itself (a check on that passes by installation alone).
    """
    parts = Path(rel).parts
    return (
        bool(parts)
        and not Path(rel).is_absolute()
        and ".." not in parts
        and not parts[0].startswith(".")
        and parts[0] not in ("CLAUDE.md", "AGENTS.md")
    )


def check_case_checks(path: Path, where: str, case: dict, skill_text: str) -> int:
    """Validate one quality case's `checks` (and `files`). Returns 1 if it can be graded."""
    checks = case["checks"]
    if not isinstance(checks, list) or not checks:
        err(path, f'{where} "checks" must be a non-empty list of single-key objects')
        return 0
    sound = True
    leaked = ""
    flat = squash(skill_text)
    for check in checks:
        if not isinstance(check, dict) or len(check) != 1 or next(iter(check)) not in CHECK_KINDS:
            err(path, f"{where} each check is one of {sorted(CHECK_KINDS)} mapped to its value")
            sound = False
            continue
        ((kind, arg),) = check.items()
        shape = CHECK_KINDS[kind]
        pair = isinstance(arg, list) and len(arg) == 2 and all(isinstance(x, str) for x in arg)
        if shape == "pair" and not pair:
            err(path, f'{where} {kind} takes ["relative/path", "text"]')
        elif shape == "argv" and not (
            isinstance(arg, list) and arg and all(isinstance(x, str) for x in arg)
        ):
            err(path, f"{where} command takes an argv list of strings — never a shell string")
        elif shape in ("text", "regex") and not (isinstance(arg, str) and arg.strip()):
            err(path, f"{where} {kind} takes a non-empty string")
        else:
            target = arg if kind == "file_exists" else arg[0] if shape == "pair" else None
            if target is not None and not task_artifact(target):
                err(path, f"{where} {kind} grades {target!r} — not a file the task produces")
                sound = False
            pattern = arg if kind == "output_regex" else arg[1] if kind == "file_regex" else None
            literal = (
                arg if kind == "output_contains" else arg[1] if kind == "file_contains" else None
            )
            try:
                # Only a regex on the ANSWER is tested against the skill: a file_regex
                # checks the shape of a produced file, which an example may share.
                matched = pattern and re.search(pattern, skill_text, re.M)
                if matched and kind == "output_regex":
                    leaked = leaked or pattern
            except re.error as exc:
                err(path, f"{where} {kind} is not a valid regular expression: {exc}")
                sound = False
            if literal and len(squash(literal)) >= 6 and squash(literal) in flat:
                leaked = leaked or literal
            continue
        sound = False
    files = case.get("files")
    if files is not None and not (
        isinstance(files, dict)
        and all(
            isinstance(k, str) and isinstance(v, str) and task_artifact(k) for k, v in files.items()
        )
    ):
        err(
            path,
            f'{where} "files" maps task files (workspace-relative; no dot-directories, no '
            "CLAUDE.md/AGENTS.md) to their text content",
        )
        sound = False
    # The leak that made up most of one benchmark's reported gain: the "task" was
    # passable by reading the answer out of the skill. Such a case measures that
    # the skill was read, not that the work got done. One leaked check is enough.
    if sound and leaked and skill_text:
        warn(
            path,
            f"{where} has a check SKILL.md's own text satisfies ({leaked!r}) — it can pass "
            "by copying and earns no credit toward lift; check a task-specific result",
        )
        return 0
    return int(sound)


def check_evals(
    path: Path, distributed: bool, user_invoked: bool = False, skill_text: str = ""
) -> None:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        err(path, f"invalid JSON: {exc}")
        return
    for m in PLACEHOLDER_RE.finditer(raw):
        err(path, f"leftover template placeholder {m.group(0)}")
    cases = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(cases, list) or not cases:
        err(path, 'must be an object with a non-empty "cases" array')
        return
    counts = dict.fromkeys(EVAL_TYPES, 0)
    measurable = 0
    for i, case in enumerate(cases):
        where = f"cases[{i}]"
        if not isinstance(case, dict):
            err(path, f"{where} must be an object")
            continue
        if not isinstance(case.get("prompt"), str) or not case["prompt"].strip():
            err(path, f'{where} needs a non-empty string "prompt"')
        ctype = case.get("type")
        if ctype not in EVAL_TYPES:
            err(path, f'{where} "type" must be one of {sorted(EVAL_TYPES)}')
        else:
            counts[ctype] += 1
        if ctype == "quality":
            eb = case.get("expected_behavior")
            if (
                not isinstance(eb, list)
                or not eb
                or not all(isinstance(x, str) and x.strip() for x in eb)
            ):
                err(
                    path,
                    f'{where} quality cases need "expected_behavior": [3-5 plain-language assertions]',
                )
            if "checks" in case:
                measurable += check_case_checks(path, where, case, skill_text)
    # A trigger prompt the skill quotes word for word passes by string matching.
    # It is the commonest way a description gets overfitted to its own eval file,
    # and it makes the routing number look better than the routing is.
    haystack = squash(skill_text)
    quoted = [
        c["prompt"]
        for c in cases
        if isinstance(c, dict)
        and c.get("type") == "should_trigger"
        and isinstance(c.get("prompt"), str)
        and len(c["prompt"].split()) >= LEAK_MIN_WORDS
        and squash(c["prompt"]).strip("\"'.?! ") in haystack
    ]
    if haystack and quoted:
        warn(
            path,
            f"{len(quoted)} should_trigger prompt(s) appear word for word in SKILL.md "
            f"(e.g. {quoted[0]!r}) — that case tests string matching, not routing; "
            "reword the prompt, never paste eval prompts into the skill",
        )

    report = err if distributed else warn
    # A user-invoked skill (`disable-model-invocation: true`) is reached by typing
    # /name — no router ever weighs its description, so trigger cases have nothing
    # to prove. Its quality cases still do: the body must work once invoked.
    if not user_invoked:
        if counts["should_trigger"] < MIN_SHOULD_TRIGGER:
            report(
                path,
                f"only {counts['should_trigger']} should_trigger cases (need ≥{MIN_SHOULD_TRIGGER}, varying formality/typos/terseness)",
            )
        if counts["should_not_trigger"] < MIN_SHOULD_NOT_TRIGGER:
            report(
                path,
                f"only {counts['should_not_trigger']} should_not_trigger cases (need ≥{MIN_SHOULD_NOT_TRIGGER} near-misses sharing keywords)",
            )
    if counts["quality"] < 1:
        report(path, "no quality cases (need ≥1, ideally 3-5, with expected_behavior assertions)")
    elif not measurable and distributed:
        warn(
            path,
            "no quality case has deterministic `checks` — whether this skill makes the "
            "outcome better than no skill cannot be measured (docs/evals.md)",
        )
    elif counts["quality"] < 3:
        warn(
            path,
            f"only {counts['quality']} quality case(s) — aim for 3-5 (1 canonical, variations, edge cases)",
        )


def check_manifest(path: Path, required: tuple[str, ...]) -> None:
    if not path.is_file():
        warn(path, "manifest missing (repo will not be installable as a plugin)")
        return
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        err(path, f"invalid JSON: {exc}")
        return
    if not isinstance(data, dict):
        err(path, f"manifest must be a JSON object, got {type(data).__name__}")
        return
    for key in required:
        if key not in data or not data[key]:
            err(path, f'missing required field "{key}"')
    for m in PLACEHOLDER_RE.finditer(raw):
        err(path, f"leftover template placeholder {m.group(0)}")


# --- README: the shape rules from docs/readme-standard.md --------------------
# A skills-repo README is a landing page whose conversion event is the install
# command. Only the mechanical half is checkable here; the rest is judgement and
# belongs to whoever writes it.
FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)|<img[^>]+src=[\"']([^\"']+)")
INSTALL_RE = re.compile(r"npx\s+skills(?:@\S+)?\s+add\s+\S+")
# Requirement: examples show what a *user* types. A script that lives inside a
# skill is implementation detail — matched precisely so ordinary repo commands
# (`make check`, `scripts/validate_skills.py`) stay legal.
SKILL_SCRIPT_RE = re.compile(r"skills/[A-Za-z0-9_-]+/scripts/\S+|\$\{?CLAUDE_SKILL_DIR\}?")
STEP_RE = re.compile(r"^\s*\d+\.\s+(?:\*\*\[(?P<marker>[^\]]*)\]\*\*)?")
STEP_MARKERS = ("Required", "Optional", "Afterward")
SKILL_LINK_RE = re.compile(r"\]\(\s*(?:\./)?skills/([A-Za-z0-9_-]+)/?\s*\)")
# Proof, not decoration: a local recording or screenshot. Deliberately excludes
# .svg so a remote badge or an inline diagram cannot pass as a demo.
DEMO_HINT_RE = re.compile(r"\.(?:gif|mp4|webm|png|cast|tape)$", re.I)

SKILLS_SH_TOP_KEYS = {"$schema", "schema", "notGrouped", "groupings"}
SKILLS_SH_GROUP_KEYS = {"title", "description", "skills"}


def check_skills_sh(root: Path, distributed: list[str]) -> None:
    """Validate skills.sh.json against the skills.sh schema shape.

    The live schema (https://skills.sh/schemas/skills.sh.schema.json) uses
    additionalProperties:false and REQUIRES `groupings` — a file with legacy
    or guessed keys (`groups`, `name`) is silently ignored by skills.sh.
    """
    path = root / "skills.sh.json"
    if not path.is_file():
        warn(path, "missing — the skills.sh repo page cannot be customized without it")
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        err(path, f"invalid JSON: {exc}")
        return
    if not isinstance(data, dict):
        err(path, f"must be a JSON object, got {type(data).__name__}")
        return
    for key in data:
        if key not in SKILLS_SH_TOP_KEYS:
            hint = ' — the schema key is "groupings" (not "groups")' if key == "groups" else ""
            err(
                path,
                f"unknown top-level key {key!r} (schema is additionalProperties:false; skills.sh ignores the file){hint}",
            )
    if data.get("notGrouped") not in (None, "top", "bottom"):
        err(path, f'notGrouped must be "top" or "bottom", got {data.get("notGrouped")!r}')
    groupings = data.get("groupings")
    if groupings is None:
        msg = 'missing "groupings" — REQUIRED by the skills.sh schema'
        if distributed:
            err(path, f"{msg}; add every skill under skills/ to exactly one grouping")
        else:
            warn(path, f"{msg}; add it when the first skill lands")
        return
    if not isinstance(groupings, list) or not 1 <= len(groupings) <= 50:
        err(
            path,
            f'"groupings" must be an array of 1-50 groups, got {type(groupings).__name__} of {len(groupings) if isinstance(groupings, list) else "?"}',
        )
        return
    seen: dict[str, int] = {}
    for i, g in enumerate(groupings):
        tag = f"groupings[{i}]"
        if not isinstance(g, dict):
            err(path, f"{tag}: must be an object")
            continue
        for key in g:
            if key not in SKILLS_SH_GROUP_KEYS:
                hint = ' — the schema key is "title" (not "name")' if key == "name" else ""
                err(path, f"{tag}: unknown key {key!r}{hint}")
        title = g.get("title")
        if not isinstance(title, str) or not 1 <= len(title) <= 120:
            err(path, f'{tag}: "title" is required (string, 1-120 chars)')
        desc = g.get("description")
        if desc is not None and (not isinstance(desc, str) or len(desc) > 500):
            err(path, f'{tag}: "description" must be a string of ≤500 chars')
        skills = g.get("skills")
        if (
            not isinstance(skills, list)
            or not 1 <= len(skills) <= 500
            or not all(isinstance(s, str) and s for s in skills)
        ):
            err(path, f'{tag}: "skills" is required (array of 1-500 skill-name strings)')
            continue
        for s in skills:
            seen[s] = seen.get(s, 0) + 1
            if distributed and s not in distributed:
                err(path, f"{tag}: references unknown skill {s!r} (not under skills/)")
    for s in distributed:
        if seen.get(s, 0) == 0:
            warn(
                path,
                f"skill {s!r} is in no grouping — repo convention is exactly one (notGrouped placement applies)",
            )
        elif seen[s] > 1:
            warn(path, f"skill {s!r} appears in {seen[s]} groupings — keep exactly one")


def split_fences(text: str) -> tuple[list[str], list[str]]:
    """Return (lines outside code fences, lines inside them)."""
    outside, inside, in_fence = [], [], False
    for line in text.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        (inside if in_fence else outside).append(line)
    return outside, inside


def check_readme(root: Path, distributed: list[str]) -> None:
    """Validate README.md against docs/readme-standard.md (the checkable half)."""
    path = root / "README.md"
    if not path.is_file():
        warn(path, "missing — this is the landing page a skills.sh visitor lands on")
        return
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        err(path, f"cannot read as UTF-8 text: {exc}")
        return
    # HTML comments are not rendered, so commented-out markup is neither a broken
    # image nor a stripped-by-skills.sh tag. The scaffold README carries its icon
    # snippet that way on purpose, as guidance rather than a dead reference.
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    outside, inside = split_fences(text)

    # --- icon first, and every referenced local image present ---
    images = [m.group(1) or m.group(2) for m in IMAGE_RE.finditer(text)]
    local = [src for src in images if not src.startswith(("http://", "https://", "data:"))]
    if not local:
        # A freshly scaffolded repo has no icon yet and that is fine; a repo that
        # ships skills without one is an unfinished landing page.
        report = err if distributed else warn
        report(path, "no local image — every repo opens with an icon (docs/readme-standard.md)")
    else:
        first = local[0]
        if "icon" not in first.lower():
            warn(path, f"first local image is {first!r} — the icon comes first, above the title")
        for src in local:
            target = (root / src.split("#")[0].split("?")[0]).resolve()
            if not target.is_file():
                err(
                    path,
                    f"references {src!r}, which does not exist — a broken image on the landing page",
                )

    # --- the conversion event ---
    if not INSTALL_RE.search(text):
        err(
            path,
            "no `npx skills add <owner>/<repo>` command — the install line is the point of the page",
        )

    # --- examples must be skills-level, never a skill's own internals ---
    for line in inside:
        m = SKILL_SCRIPT_RE.search(line)
        if m:
            err(
                path,
                f"code example invokes a skill's internals ({m.group(0)!r}) — show the "
                "install command, a /skill-name invocation, or the plain-English ask instead",
            )
            break

    # --- catalogue parity: the table IS the product ---
    linked = {m.group(1) for m in SKILL_LINK_RE.finditer(text)}
    for name in distributed:
        if name not in linked:
            err(path, f"skill {name!r} has no catalogue row linking `skills/{name}/`")
    for name in sorted(linked - set(distributed)):
        if distributed:  # an empty catalogue is a fresh scaffold, not a defect
            err(path, f"catalogue links `skills/{name}/`, which is not a skill in this repo")

    # --- step markers ---
    marked = unmarked = 0
    for line in outside:
        m = STEP_RE.match(line)
        if not m:
            continue
        marker = m.group("marker")
        if marker is None:
            unmarked += 1
        elif marker not in STEP_MARKERS:
            err(path, f"step marker {marker!r} is not one of {', '.join(STEP_MARKERS)}")
        else:
            marked += 1
    if marked and unmarked:
        warn(
            path,
            f"{marked} marked step(s) and {unmarked} unmarked — mark every step in a "
            "procedure so an unmarked one reads as a defect, not an ambiguity",
        )

    # --- markup that does not survive skills.sh ---
    for tag, why in (
        ("<details", "collapsed sections are stripped, so the content simply vanishes"),
        ("> [!", "GitHub alert syntax renders as a plain blockquote elsewhere"),
    ):
        if tag in text:
            warn(
                path,
                f"uses {tag!r} — {why}; plain headings, bold and lists render everywhere "
                "(docs/readme-standard.md)",
            )

    # --- proof ---
    if not any(
        DEMO_HINT_RE.search(src.split("#")[0].split("?")[0])
        for src in local
        if "icon" not in src.lower()
    ):
        warn(
            path,
            "no demo media — a GIF or cast is what converts a visitor (docs/readme-standard.md)",
        )


def exact_case_child(directory: Path, filename: str) -> bool:
    """True iff `filename` exists in `directory` with EXACT casing (APFS-safe)."""
    try:
        return filename in (p.name for p in directory.iterdir())
    except OSError:
        return False


RUFF_PIN_RE = re.compile(r"^ruff==(\S+)\s*$", re.M)
RUFF_REQUIRED_RE = re.compile(r'^required-version\s*=\s*"([^"]+)"', re.M)
RUFF_HOOK_REV_RE = re.compile(r"ruff-pre-commit\s*\n\s*rev:\s*v?(\S+)")


def check_tool_pins(root: Path) -> None:
    """The ruff version is written in three files; they must agree.

    requirements-dev.txt is the source (CI installs it; the Makefile and the lint
    hook read it). ruff.toml's `required-version` and the ruff-pre-commit `rev`
    cannot read a file, so a Dependabot bump of one leaves the others behind —
    `required-version` then makes every local run refuse, with a message about
    versions rather than about the file that needs editing. Say it plainly here.
    """
    req = root / "requirements-dev.txt"
    if not req.is_file():
        return
    m = RUFF_PIN_RE.search(req.read_text(encoding="utf-8", errors="replace"))
    if not m:
        return
    pin = m.group(1)
    for path, pattern, label in (
        (root / "ruff.toml", RUFF_REQUIRED_RE, "required-version"),
        (root / ".pre-commit-config.yaml", RUFF_HOOK_REV_RE, "ruff-pre-commit rev"),
    ):
        if not path.is_file():
            continue
        found = pattern.search(path.read_text(encoding="utf-8", errors="replace"))
        if found and found.group(1) != pin:
            err(
                path,
                f"{label} is {found.group(1)} but requirements-dev.txt pins ruff=={pin} — "
                "the three must agree (CI installs requirements-dev.txt; required-version "
                "makes a mismatch refuse to run)",
            )


def discover_and_check(root: Path) -> None:
    distributed_names: list[str] = []
    for base, distributed in ((root / "skills", True), (root / ".claude" / "skills", False)):
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if not child.is_dir():
                continue
            if distributed and exact_case_child(child, "SKILL.md"):
                distributed_names.append(child.name)
            if exact_case_child(child, "SKILL.md"):
                check_skill_md(child / "SKILL.md", distributed)
            else:
                wrong = [p.name for p in child.iterdir() if p.name.lower() == "skill.md"]
                hint = (
                    f" (found {wrong[0]!r} — rename it; Linux/CI is case-sensitive)"
                    if wrong
                    else ""
                )
                err(child, f"skill folder has no SKILL.md (exact name, case-sensitive){hint}")
    check_manifest(root / ".claude-plugin" / "plugin.json", ("name", "description", "version"))
    check_manifest(root / ".claude-plugin" / "marketplace.json", ("name", "plugins"))
    check_entry_skills(root, distributed_names)
    check_skills_sh(root, distributed_names)
    check_readme(root, distributed_names)
    check_tool_pins(root)


MANUAL_ONLY_RE = re.compile(
    r"^[\"']?disable-model-invocation[\"']?:\s*[\"']?(true|yes|on)[\"']?\s*(#.*)?$", re.I | re.M
)
FORKED_RE = re.compile(r"^[\"']?context[\"']?:\s*[\"']?fork\b", re.I | re.M)
FRONT_RE = re.compile(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
# A workflow line: a numbered step or a table row. Prose may name steps in any order.
STEP_LINE_RE = re.compile(r"^\s*(?:\d+[.)]\s|\|)", re.M)
# "Not for one step", "a single stage belongs to ...": the entry skill yields.
YIELDS_RE = re.compile(r"\b(one|single|individual|lone)\s+(step|stage|phase|part)\b", re.I)


def check_entry_skills(root: Path, distributed: list[str]) -> None:
    """Rules for an entry skill: one that runs sibling skills in order.

    It is declared in its eval file (`"orchestrates": ["step-a", "step-b"]`), so
    the claim is checkable: the steps exist, another skill can actually call
    them, and the body names each one. See docs/skill-authoring.md.
    """
    heads: dict[str, tuple[str, str]] = {}
    for name in distributed:
        text = (root / "skills" / name / "SKILL.md").read_text(encoding="utf-8", errors="replace")
        front = FRONT_RE.match(text)
        heads[name] = (front.group(1), text[front.end() :]) if front else ("", text)
    entries: dict[str, list[str]] = {}
    for name in distributed:
        path = root / "skills" / name / "evals" / "evals.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue  # check_evals has already said so
        if not isinstance(data, dict) or "orchestrates" not in data:
            continue
        steps = data["orchestrates"]
        if (
            not isinstance(steps, list)
            or len(steps) < 2
            or len(set(map(str, steps))) != len(steps)
            or not all(isinstance(x, str) and NAME_RE.match(x) for x in steps)
            or name in steps
        ):
            err(path, '"orchestrates" must list two or more other skills of this repo, each once')
            continue
        entries[name] = steps
        front, body = heads[name]
        for step in steps:
            if step not in heads:
                err(path, f'"orchestrates" names {step!r}, which is not a skill under skills/')
                continue
            if MANUAL_ONLY_RE.search(heads[step][0]):
                err(
                    root / "skills" / step / "SKILL.md",
                    f"is a step of the entry skill {name!r} but is marked "
                    "`disable-model-invocation: true` — another skill cannot load a manual-only "
                    "skill (the harness refuses the call). If it must stay manual, keep the flag: "
                    'take it out of "orchestrates" and have the entry skill stop there and tell '
                    "the user what to type",
                )
            if f"`{step}`" not in body:
                err(
                    root / "skills" / name / "SKILL.md",
                    f"declares the step `{step}` but the body never names it — each step says "
                    "which skill runs it, what it leaves behind and what gates the next one",
                )
        # Each workflow line belongs to the first declared step it names; a later
        # mention on that line (the file the next step reads) is prose.
        ran: list[str] = []
        for ln in body.splitlines():
            marks = {ln.find(f"`{step}`"): step for step in steps if f"`{step}`" in ln}
            if STEP_LINE_RE.match(ln) and marks and marks[min(marks)] not in ran:
                ran.append(marks[min(marks)])
        if ran != [step for step in steps if step in ran]:
            err(
                root / "skills" / name / "SKILL.md",
                f'the numbered steps name the skills in another order than "orchestrates" '
                f"declares ({', '.join(steps)}) — the two are one list: make them agree",
            )
        if FORKED_RE.search(front):
            err(
                root / "skills" / name / "SKILL.md",
                "an entry skill cannot set `context: fork`: a forked skill does not see the "
                "conversation, and its steps would run without the request",
            )
        if not MANUAL_ONLY_RE.search(front) and not YIELDS_RE.search(front):
            warn(
                root / "skills" / name / "SKILL.md",
                "an entry skill's description should give single steps away (\"Not for one "
                "step - use that step's skill\") so it does not take its own steps' requests",
            )
    for name, steps in entries.items():
        for step in steps:
            if step in entries:
                err(
                    root / "skills" / name / "evals" / "evals.json",
                    f"the step {step!r} is an entry skill itself — one level only: chains of "
                    "skill calls lose the caller's remaining steps in several harnesses",
                )


def classify_distributed(f: Path, root: Path) -> bool:
    """A skill is 'distributed' when it lives under <root>/skills/ (not .claude/skills/)."""
    try:
        parts = f.resolve().relative_to(root.resolve()).parts
    except ValueError:
        parts = f.parts  # outside root: fall back to absolute-path heuristic
    return "skills" in parts and ".claude" not in parts


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=Path.cwd(), help="repo root (default: cwd)")
    ap.add_argument("--file", type=Path, help="validate a single SKILL.md (hook mode)")
    ap.add_argument("--strict", action="store_true", help="treat warnings as errors")
    args = ap.parse_args()

    root = args.root.resolve()
    if args.file:
        f = args.file if args.file.is_absolute() else root / args.file
        if f.name.lower() == "skill.md" and f.name != "SKILL.md":
            print(
                f"ERROR {f}: skill files must be named exactly SKILL.md (case-sensitive on Linux/CI)",
                file=sys.stderr,
            )
            print("FAIL: 1 error(s), 0 warning(s)")
            return 1
        check_skill_md(f, classify_distributed(f, root))
    else:
        discover_and_check(root)

    for line in errors + warnings:
        print(line, file=sys.stderr)
    n_err = len(errors) + (len(warnings) if args.strict else 0)
    label = "FAIL" if n_err else "OK"
    print(f"{label}: {len(errors)} error(s), {len(warnings)} warning(s)")
    return 1 if n_err else 0


if __name__ == "__main__":
    sys.exit(main())
