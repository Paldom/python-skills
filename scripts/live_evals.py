#!/usr/bin/env python3
"""Live evals: measure skills against a real agent, and record what was measured.

`run_evals.py` is a lexical proxy that runs in CI. This script is the real thing,
run on a maintainer's machine: it drives a headless agent on the eval cases and
writes the outcome, bound to the exact content that was tested, into
`skills/<name>/evals/evidence.jsonl`.

Two separate questions, never blended:

  route   Does the description get the skill LOADED on the prompts it should,
          and left alone on the near-misses? Counted only from the harness's own
          load event, in a workspace whose skill catalog is controlled and
          recorded, with every tool that could find the file by exploring denied.
  lift    Once loaded, do the instructions make the outcome better than no skill
          at all? Same agent, fresh workspaces, a no-skill arm against a
          forced-load arm, graded by deterministic checks only.

And three commands around them:

  holdout   write a sealed routing set, in a different session, outside the repo
  compare   committed version vs working tree, interleaved — the gate for an edit
  status    what evidence exists, and whether it still describes this content

Runners (`--agent`):
  claude[:model[:effort]]   Claude Code CLI. Native load events, controlled
                            catalog. The only runner that can claim routing.
  acpx:<agent>[:model]      any ACP agent through acpx (codex, pi, grok-build, …).
                            Forced-load lift only: those harnesses expose no load
                            event, so a file read cannot be told from exploration.

Nothing here runs in `make check` or CI: it needs a logged-in agent and spends
quota. There is NO sandbox. A run's working directory is a throwaway folder, but
the agent — and, with --allow-exec, its shell and every `command` check — runs
with your permissions on your machine. Standard library only.

Exit codes: 0 = pass / accept, 1 = fail / reject, 2 = no verdict (inconclusive,
insufficient evidence, unmeasured, or the tool could not run).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = 1
LEDGER = "evidence.jsonl"
RAW_DIR = ".live-evals"

# The published routing protocol: each prompt several times, a prompt "triggers"
# at a rate of one half or more.
TRIALS_ROUTE = 3
TRIGGER_THRESHOLD = 0.5
MIN_RECALL = 0.8
MAX_FALSE_RATE = 0.1
# Three runs cannot tell 1/3 from 2/3; five per arm is the floor for a lift claim.
TRIALS_LIFT = 5
# More than this share of runs (or cases) lost to infrastructure voids the batch:
# quietly dropping them is how crashes got counted as correct non-triggers.
MAX_ERROR_SHARE = 0.10
# A forced arm that often fails to load, or a baseline that often finds the skill
# anyway, is a broken experiment rather than a result.
MAX_BROKEN_ARM_SHARE = 0.20
# In `compare`, a newly added trigger case runs this many times as often as the
# rest. A fix must beat chance, and at three trials only 0/3 → 3/3 does; nine lets
# a failure that reproduces most of the time, but not always, still be shown.
NEW_CASE_TRIAL_FACTOR = 3
# A sealed set stops being sealed once enough verdicts have leaked through it.
MAX_HOLDOUT_USES = 5
EVIDENCE_MAX_AGE_DAYS = 30

ROUTE_TOOLS = ("Skill",)  # nothing that can list or read files: no exploration
LIFT_TOOLS = ("Skill", "Read", "Glob", "Grep", "Write", "Edit")
# A routing run only needs the first decision; an outcome run needs room to work.
ROUTE_TURNS, LIFT_TURNS = 3, 30
CHECK_KINDS = (
    "output_contains",
    "output_not_contains",
    "output_regex",
    "file_exists",
    "file_contains",
    "file_regex",
    "command",
)
OUTPUT_CHECKS = ("output_contains", "output_not_contains", "output_regex")
TRIGGER_KINDS = ("should_trigger", "should_not_trigger")
# Instruction files the harness reads on its own. A case may not seed or grade
# them: that would steer both arms, or pass a check by installation alone.
RESERVED_TOP = ("CLAUDE.md", "AGENTS.md")

FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.S)
NAME_RE = re.compile(r"^name:[ \t]*(.+?)[ \t]*$", re.M)
DESC_RE = re.compile(r"^description:[ \t]*(.+?)[ \t]*$", re.M)
USER_INVOKED_RE = re.compile(r"^disable-model-invocation:[ \t]*(true|yes|on)[ \t]*$", re.M | re.I)
SAFE_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

# Some harnesses report a failed backend call as an ordinary short answer and end
# the turn normally. Read as an answer, it becomes a failed task in both arms.
INFRA_FAILURE_RE = re.compile(
    r"exceeded retry limit|\b429\b|too many requests|usage limit|quota (?:reached|exceeded)"
    r"|rate.?limit(?:ed)? (?:reached|exceeded)|\"type\":\s*\"error\"|model_not_found",
    re.I,
)

CANARY = "live-evals-canary"
CANARY_SKILL = f"""---
name: {CANARY}
description: Calibration fixture for the live-eval harness. Use only when the user asks for the live-evals canary by that exact name.
---

# {CANARY}

Reply with the single word CANARY-OK.
"""


# --- skills, digests, cases ------------------------------------------------------


@dataclass(frozen=True)
class Skill:
    name: str
    path: Path
    description: str
    user_invoked: bool
    distributed: bool


def split_skill_md(skill_dir: Path) -> tuple[str, str]:
    """(frontmatter, body) of a SKILL.md; ("", text) when there is no frontmatter."""
    text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    fm = FRONTMATTER_RE.match(text)
    return (fm.group(1), text[fm.end() :]) if fm else ("", text)


def read_skill(skill_dir: Path, distributed: bool) -> Skill | None:
    try:
        fm, _ = split_skill_md(skill_dir)
    except (OSError, UnicodeDecodeError):
        return None
    name, desc = NAME_RE.search(fm), DESC_RE.search(fm)
    # The name becomes a directory and a file name (catalog, holdout): anything but
    # plain kebab-case — `../../x` — is not a skill this tool will touch.
    if not name or not desc or not SAFE_NAME_RE.match(name.group(1).strip("\"'")):
        return None
    return Skill(
        name=name.group(1).strip("\"'"),
        path=skill_dir,
        description=desc.group(1).strip("\"'"),
        user_invoked=bool(USER_INVOKED_RE.search(fm)),
        distributed=distributed,
    )


def find_skills(root: Path) -> dict[str, Skill]:
    found: dict[str, Skill] = {}
    for base, distributed in ((root / "skills", True), (root / ".claude" / "skills", False)):
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            skill = read_skill(child, distributed) if child.is_dir() else None
            if skill and skill.name not in found:
                found[skill.name] = skill
    return found


def installed_files(skill_dir: Path) -> list[Path]:
    """What an agent receives, and therefore what is hashed and what is installed.

    One manifest for all three: the folder minus its eval material, caches, hidden
    files and links. If these ever disagree, evidence stops describing the thing
    that was run.
    """
    return [
        f
        for f in sorted(skill_dir.rglob("*"))
        if f.is_file()
        and not f.is_symlink()
        and f.relative_to(skill_dir).parts[0] != "evals"
        and "__pycache__" not in f.parts
        and not any(part.startswith(".") for part in f.relative_to(skill_dir).parts)
    ]


def skill_digest(skill_dir: Path, skip: tuple[str, ...] = ()) -> str:
    h = hashlib.sha256()
    for f in installed_files(skill_dir):
        rel = f.relative_to(skill_dir).as_posix()
        if rel in skip:
            continue
        mode = b"x" if f.stat().st_mode & 0o111 else b"-"
        h.update(rel.encode() + b"\0" + mode + f.read_bytes() + b"\0")
    return h.hexdigest()


def evals_digest(skill_dir: Path) -> str:
    try:
        return hashlib.sha256((skill_dir / "evals" / "evals.json").read_bytes()).hexdigest()
    except OSError:
        return ""


def steps_of(skill: Skill, skills: dict[str, Skill]) -> list[Skill]:
    """The sibling skills an entry skill runs, as its eval file declares them.

    An entry skill (`"orchestrates": ["a", "b"]` in evals.json) does nothing on its
    own: it is measured together with the skills it drives, and its evidence is
    about that set.
    """
    try:
        data = json.loads((skill.path / "evals" / "evals.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    named = data.get("orchestrates") if isinstance(data, dict) else None
    names = [n for n in named if isinstance(n, str)] if isinstance(named, list) else []
    return [skills[n] for n in dict.fromkeys(names) if n in skills and n != skill.name]


def steps_problem(skill: Skill, skills: dict[str, Skill]) -> str:
    """Why an entry skill's declared steps cannot be measured as declared ("" if they can)."""
    try:
        data = json.loads((skill.path / "evals" / "evals.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    named = data.get("orchestrates") if isinstance(data, dict) else None
    if named is None:
        return ""
    if not isinstance(named, list) or not all(isinstance(n, str) for n in named):
        return '"orchestrates" is not a list of skill names'
    if len(named) < 2 or len(set(named)) != len(named):
        return '"orchestrates" must list two or more skills, each once'
    gone = [n for n in named if n == skill.name or n not in skills or not skills[n].distributed]
    if gone:
        return f"it declares steps that are not other skills of this repo: {', '.join(gone)}"
    nested_ = [n for n in named if steps_of(skills[n], skills)]
    if nested_:
        return f"its steps are entry skills themselves (one level only): {', '.join(nested_)}"
    manual = [n for n in named if skills[n].user_invoked]
    if manual:
        return f"it declares manual-only steps, which no skill can load: {', '.join(manual)}"
    return ""


def steps_digest(steps: list[Skill]) -> str:
    """What an entry skill's outcome depends on besides itself: its steps' content."""
    rows = [f"{s.name}\0{skill_digest(s.path)}" for s in steps]  # in the declared order
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()[:16] if rows else ""


def snapshot(skill: Skill) -> dict:
    """Both digests, taken BEFORE a batch starts.

    A file edited while runs are in flight must not attach their result to
    content that was never tested.
    """
    return {"skill_digest": skill_digest(skill.path), "evals_digest": evals_digest(skill.path)}


def peers_digest(skills: dict[str, Skill]) -> str:
    """The routing competition a consumer installs alongside: names and descriptions."""
    rows = sorted(f"{s.name}\0{s.description}" for s in skills.values() if s.distributed)
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()[:16]


def squash(text: str) -> str:
    return " ".join(text.lower().split())


def load_cases(skill_dir: Path) -> list[dict]:
    try:
        data = json.loads((skill_dir / "evals" / "evals.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    cases = data.get("cases") if isinstance(data, dict) else None
    return [c for c in (cases or []) if isinstance(c, dict) and isinstance(c.get("prompt"), str)]


def case_key(case: dict) -> str:
    """Identity of a case: its prompt AND what it is graded on.

    Keeping a prompt while loosening its checks is a different, weaker case, and
    must read as one removed and one added.
    """
    parts = [case.get("type"), squash(case["prompt"]), case.get("checks"), case.get("files")]
    return json.dumps(parts, sort_keys=True)


def prompt_id(prompt: str) -> str:
    return hashlib.sha256(squash(prompt).encode()).hexdigest()[:10]


def installed_text(skill_dir: Path) -> str:
    parts = []
    for f in installed_files(skill_dir):
        try:
            if f.stat().st_size < 1_000_000:
                parts.append(f.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue  # binary asset: no text an agent could copy an answer from
    return "\n".join(parts)


def copies_through(case: dict, skill_text: str) -> bool:
    """True when a check of the case can be satisfied by copying from the skill.

    Such a case measures that the skill was read, not that the task got done — the
    leak behind most of one benchmark's headline gain — so it earns no credit.
    "Any", not "all": one honest check beside a leaked one would otherwise launder
    it. A literal counts wherever it is checked; a regex counts only against the
    answer text. A `file_regex` is left alone on purpose: it is how the shape of a
    produced file gets checked (`def test_\\w+`), and a skill that shows an example
    of that shape has not thereby leaked the task's answer.
    """
    flat = squash(skill_text)
    for check in case.get("checks") or []:
        for kind, arg in check.items():
            if kind in ("output_contains", "file_contains"):
                literal = squash(str(arg if kind == "output_contains" else arg[1]))
                if len(literal) >= 6 and literal in flat:
                    return True
            elif kind == "output_regex":
                try:
                    if re.search(str(arg), skill_text, re.M):
                        return True
                except re.error:
                    continue
    return False


def workspace_path_ok(rel: str) -> bool:
    """A seed or a graded file must be a plain task artifact inside the workspace."""
    parts = Path(rel).parts
    return (
        bool(parts)
        and not Path(rel).is_absolute()
        and ".." not in parts
        and not parts[0].startswith(".")
        and parts[0] not in RESERVED_TOP
    )


# --- the sealed holdout ------------------------------------------------------------


def holdout_path(root: Path, name: str) -> Path:
    """Outside the repo on purpose: the session that edits the skill never sees it."""
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache").resolve()
    if cache == root or root in cache.parents:
        raise SystemExit(
            f"the cache directory {cache} is inside the repo — a holdout there is not sealed"
        )
    repo_id = f"{root.name}-{hashlib.sha256(str(root).encode()).hexdigest()[:8]}"
    return cache / "skillskit" / "holdout" / repo_id / f"{name}.json"


def load_holdout(root: Path, name: str) -> dict | None:
    try:
        data = json.loads(holdout_path(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("cases"), list) else None


def spend_holdout(root: Path, name: str, holdout: dict) -> int:
    holdout["uses"] = int(holdout.get("uses", 0)) + 1
    holdout_path(root, name).write_text(json.dumps(holdout, indent=2), encoding="utf-8")
    return holdout["uses"]


# --- runners -------------------------------------------------------------------------


@dataclass(frozen=True)
class Spec:
    runner: str  # "claude" | "acpx"
    agent: str = ""
    model: str = ""
    effort: str = ""

    @property
    def label(self) -> str:
        return ":".join(x for x in (self.runner, self.agent, self.model, self.effort) if x)


def parse_spec(text: str) -> Spec:
    parts = text.split(":")
    if parts[0] == "claude":
        return Spec("claude", "", *[*parts[1:3], "", ""][:2])
    if parts[0] == "acpx" and len(parts) >= 2:
        return Spec("acpx", parts[1], ":".join(parts[2:]))
    raise SystemExit(
        f"unknown --agent {text!r}: use claude[:model[:effort]] or acpx:<agent>[:model]"
    )


@dataclass
class Run:
    status: str = "error"  # ok | timeout | error
    reason: str = ""
    loaded: list[str] = field(default_factory=list)  # confirmed native skill loads
    touched: list[str] = field(default_factory=list)  # tool inputs: paths, commands
    output: str = ""  # the final answer only — a draft is not an answer
    catalog: list[str] = field(default_factory=list)
    cli: str = ""
    model: str = ""
    cost: float = 0.0


def parse_claude_stream(lines: list[str]) -> Run:
    """Read `claude -p --output-format stream-json` events.

    A load is only what the harness confirms: a `Skill` call whose result came
    back successful. A failed call, or an answer that merely sounds right, is not.
    """
    run = Run()
    last_text = ""
    pending: dict[str, str] = {}
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        kind = ev.get("type")
        if kind == "system" and ev.get("subtype") == "init":
            run.catalog = list(ev.get("skills") or [])
            run.cli = str(ev.get("claude_code_version") or "")
            run.model = str(ev.get("model") or "")
        elif kind == "assistant":
            for block in (ev.get("message") or {}).get("content") or []:
                if block.get("type") == "text" and (block.get("text") or "").strip():
                    last_text = block["text"]
                elif block.get("type") == "tool_use":
                    arg = block.get("input") or {}
                    if block.get("name") == "Skill":
                        pending[block.get("id", "")] = str(arg.get("skill") or "")
                    else:
                        run.touched.append(json.dumps(arg))
        elif kind == "user":
            outcome = ev.get("tool_use_result")
            content = (ev.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                called = (
                    pending.get(block.get("tool_use_id", "")) if isinstance(block, dict) else None
                )
                if called and isinstance(outcome, dict) and outcome.get("success"):
                    run.loaded.append(str(outcome.get("commandName") or called))
        elif kind == "result":
            run.cost = float(ev.get("total_cost_usd") or 0.0)
            hit_cap = ev.get("subtype") == "error_max_turns"  # ran out of turns, not broken
            if hit_cap or (ev.get("subtype") == "success" and not ev.get("is_error")):
                run.status = "ok"
                if isinstance(ev.get("result"), str) and ev["result"].strip():
                    last_text = ev["result"]
            else:
                run.reason = str(ev.get("result") or ev.get("subtype") or "")[:300]
    run.output = last_text
    return run


def parse_acpx_stream(lines: list[str]) -> Run:
    """Read `acpx --format json` events (JSON-RPC over ACP)."""
    run = Run()
    segment: list[str] = []
    earlier = ""
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        result = ev.get("result")
        if isinstance(result, dict):
            if result.get("stopReason") and result["stopReason"] != "cancelled":
                run.status = "ok"  # a refusal or a length cap is a finished, failed task
            info = result.get("agentInfo") or {}
            if info:
                run.cli = f"{info.get('name', '')} {info.get('version', '')}".strip()
            if isinstance(result.get("models"), dict):
                run.model = str(result["models"].get("currentModelId") or "")
        if "error" in ev and run.status != "ok":
            run.reason = json.dumps(ev["error"])[:300]
        if ev.get("method") != "session/update":
            continue
        update = (ev.get("params") or {}).get("update") or {}
        if update.get("sessionUpdate") == "agent_message_chunk":
            segment.append((update.get("content") or {}).get("text") or "")
        elif update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
            if "".join(segment).strip():  # text before a tool call is a draft or a banner
                earlier, segment = "".join(segment), []
            run.touched.append(
                json.dumps([update.get("title"), update.get("rawInput"), update.get("locations")])
            )
    run.output = "".join(segment) if "".join(segment).strip() else earlier
    said = "\n".join(ln for ln in run.output.splitlines() if not ln.startswith("Warning:")).strip()
    if run.status == "ok" and len(said) < 400 and INFRA_FAILURE_RE.search(said):
        run.status, run.reason = "error", said[:300]
    return run


def execute(spec: Spec, prompt: str, cwd: Path, tools: tuple[str, ...], args, raw: Path) -> Run:
    """One headless agent run in `cwd`. The raw event stream is kept in `raw`.

    A run that dies for infrastructure reasons is retried once; a timeout is not —
    that is the task not finishing, which is a result.
    """
    if spec.runner == "claude":
        argv = [
            "claude",
            "-p",
            # Project settings only: the machine's personal skills, plugins and
            # hooks stay out, so the catalog is the fixture plus the built-ins.
            "--setting-sources",
            "project",
            "--strict-mcp-config",
            "--output-format",
            "stream-json",
            "--verbose",
            "--no-session-persistence",
            "--permission-mode",
            "dontAsk",
            "--max-turns",
            str(ROUTE_TURNS if tools == ROUTE_TOOLS else LIFT_TURNS),
        ]
        argv += ["--model", spec.model] if spec.model else []
        argv += ["--effort", spec.effort] if spec.effort else []
        argv += ["--allowedTools", *tools]
        parse = parse_claude_stream
    else:
        argv = ["acpx", "--cwd", str(cwd), "--format", "json", "--approve-reads"]
        argv += ["--non-interactive-permissions", "deny", "--timeout", str(args.timeout)]
        argv += ["--model", spec.model] if spec.model else []
        argv += [spec.agent, "exec", "-f", "-"]
        parse = parse_acpx_stream
    run = Run()
    for _attempt in range(2):
        try:
            proc = subprocess.run(
                argv,
                input=prompt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=cwd,
                timeout=args.timeout + 30,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            partial = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else ""
            run = parse(partial.splitlines())  # keeps what was loaded before it hung
            run.status, run.reason = "timeout", f"no answer within {args.timeout}s"
            return run
        except OSError as exc:
            return Run(reason=f"cannot start {argv[0]}: {exc}")
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(proc.stdout, encoding="utf-8")
        run = parse(proc.stdout.splitlines())
        if run.status == "ok":
            return run
        if not run.reason:
            run.reason = (proc.stderr or proc.stdout).strip()[-300:] or f"exit {proc.returncode}"
    return run


def run_all(jobs: list[tuple], workers: int) -> list:
    """Run `(fn, *args)` tuples concurrently, results in submission order."""
    done = 0

    def call(job):
        nonlocal done
        out = job[0](*job[1:])
        done += 1  # progress display only; a lost increment is harmless
        print(f"\r  {done}/{len(jobs)} runs", end="", file=sys.stderr, flush=True)
        return out

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(call, jobs))
    print(file=sys.stderr)
    return results


# --- fixtures ------------------------------------------------------------------------


def new_dir(prefix: str) -> Path:
    # realpath: on macOS the temp dir is a symlink, and agents report real paths
    return Path(os.path.realpath(tempfile.mkdtemp(prefix=f"live-evals-{prefix}-")))


def install(skill_dir: Path, into: Path) -> None:
    """Copy exactly `installed_files()` — the same manifest the digest covers."""
    for f in installed_files(skill_dir):
        dest = into / skill_dir.name / f.relative_to(skill_dir)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dest)


def build_catalog(skills: list[Path], decoys: Path | None, limit: int) -> Path:
    """A skills directory holding `skills`, plus name+description stubs of decoys.

    Decoys are competition: the description of every skill under `decoys` (your
    own `~/.claude/skills`, say) with an inert body, so routing is measured
    against a realistic crowd without loading anyone's real instructions.
    """
    if decoys is not None and not decoys.is_dir():
        raise SystemExit(f"--decoys {decoys} is not a directory")
    home = new_dir("catalog")
    for skill_dir in skills:
        install(skill_dir, home)
    taken = {p.name for p in home.iterdir()}
    for child in sorted(decoys.iterdir())[:limit] if decoys else []:
        decoy = read_skill(child, False) if child.is_dir() else None
        if not decoy or decoy.user_invoked or decoy.name in taken:
            continue
        taken.add(decoy.name)
        (home / decoy.name).mkdir()
        (home / decoy.name / "SKILL.md").write_text(
            f"---\nname: {decoy.name}\ndescription: {json.dumps(decoy.description)}\n---\n\n"
            "Decoy for a routing evaluation. It does nothing; answer the user directly.\n",
            encoding="utf-8",
        )
    return home


def workspace(catalog: Path | None, discovery: str, files: dict | None = None) -> Path:
    ws = new_dir("ws")
    if catalog is not None:
        target = ws / discovery
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(catalog, target)
    for rel, content in (files or {}).items():
        # A seed is a task artifact. It may not be harness configuration
        # (`.claude/settings.json` would run hooks on this machine), an
        # instruction file, or a skill — and it may not leave the workspace.
        if workspace_path_ok(str(rel)):
            dest = ws / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(str(content), encoding="utf-8")
    return ws


def discovery_dir(spec: Spec) -> str:
    return ".claude/skills" if spec.runner == "claude" else ".agents/skills"


def shadows(spec: Spec, name: str) -> list[Path]:
    """Personal copies of the skill that an uncontrolled harness would also see."""
    if spec.runner == "claude":
        return []  # personal skills are not loaded at all (--setting-sources project)
    homes = (
        ".agents/skills",
        ".codex/skills",
        ".pi/agent/skills",
        ".grok/skills",
        ".gemini/skills",
    )
    return [p for h in homes if (p := Path.home() / h / name).exists()]


def calibrate(spec: Spec, args, raw_root: Path) -> set[str]:
    """Refuse to measure with a detector that cannot see a known load.

    One known positive and one known negative, every batch. A harness upgrade
    that renames an event, a logged-out CLI, a quota wall: each would otherwise
    read as "the skill never triggers". Returns the names of the harness's own
    built-in skills, so a repo skill sharing one can be refused: a load could
    not be attributed to either.
    """
    home = new_dir("canary")
    (home / CANARY).mkdir()
    (home / CANARY / "SKILL.md").write_text(CANARY_SKILL, encoding="utf-8")
    ws = workspace(home, discovery_dir(spec))
    ask, idle = f'Use the "{CANARY}" skill.', "Reply with the single word OK."
    positive, negative = run_all(
        [
            (execute, spec, ask, ws, ROUTE_TOOLS, args, raw_root / "cal-pos.jsonl"),
            (execute, spec, idle, ws, ROUTE_TOOLS, args, raw_root / "cal-neg.jsonl"),
        ],
        2,
    )
    shutil.rmtree(home, ignore_errors=True)
    shutil.rmtree(ws, ignore_errors=True)
    for run in (positive, negative):
        if run.status != "ok":
            raise SystemExit(f"calibration could not run ({run.status}): {run.reason}")
    if CANARY not in positive.loaded or negative.loaded:
        missed = CANARY not in positive.loaded
        raise SystemExit(
            "calibration FAILED: the detector "
            + ("missed a forced load" if missed else "saw a load on an unrelated prompt")
            + " — no trial result from this harness would mean anything"
        )
    return set(positive.catalog) - {CANARY}


def builtin_clash(skill: Skill, builtins: set[str]) -> bool:
    if skill.name in builtins:
        print(
            f"  {skill.name!r} is also a built-in skill of this harness — a load could not "
            "be attributed to yours; rename the skill"
        )
    return skill.name in builtins


# --- statistics ----------------------------------------------------------------------


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def diff_interval(k1: int, n1: int, k2: int, n2: int) -> tuple[float, float]:
    """Newcombe's interval for p1 - p2 (two independent proportions).

    Runs of one case are correlated, so this is if anything too narrow — which is
    why a verdict needs the whole interval clear of zero, not the point estimate.
    """
    if not n1 or not n2:
        return (-1.0, 1.0)
    p1, p2 = k1 / n1, k2 / n2
    (l1, u1), (l2, u2) = wilson(k1, n1), wilson(k2, n2)
    return (
        p1 - p2 - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2),
        p1 - p2 + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2),
    )


def clear_gain(k_new: int, n_new: int, k_old: int, n_old: int) -> bool:
    """Is `new` better than `old` beyond what identical runs do by chance?

    Crossing a threshold once is not it: two arms with the same 50% success rate
    do that a quarter of the time. At three trials only 0/3 → 3/3 qualifies; at
    nine, 4/9 → 9/9 does and 6/9 → 8/9 does not.
    """
    return diff_interval(k_new, n_new, k_old, n_old)[0] > 0


# --- routing -------------------------------------------------------------------------


def routing_cases(skill: Skill, holdout: dict | None) -> list[dict]:
    cases = [dict(c, set="train") for c in load_cases(skill.path) if c.get("type") in TRIGGER_KINDS]
    for c in (holdout or {}).get("cases", []):
        if (
            isinstance(c, dict)
            and c.get("type") in TRIGGER_KINDS
            and isinstance(c.get("prompt"), str)
        ):
            cases.append(dict(c, set="holdout"))
    return cases


def tally_routing(name: str, cases: list[dict], runs: list[list[Run]], threshold: float) -> dict:
    """Per-set counts. Missed and false triggers are never blended into one score.

    A case counts only when every one of its trials ran: with one trial missing,
    1 load of 2 reads as a trigger where 1 of 3 would not.
    """
    out: dict = {"rows": [], "errors": 0, "runs": 0, "cost": 0.0, "stolen": Counter()}
    for part in ("train", "holdout"):
        out[part] = {"positives": 0, "missed": 0, "negatives": 0, "false": 0, "inconclusive": 0}
    for case, trials in zip(cases, runs, strict=True):
        valid = [r for r in trials if r.status == "ok"]
        # Routing is the first decision. A skill that another skill loaded afterwards
        # (an entry skill running its step) was not routed to by the request.
        loaded = sum(1 for r in valid if r.loaded[:1] == [name])
        out["runs"] += len(trials)
        out["errors"] += len(trials) - len(valid)
        out["cost"] += sum(r.cost for r in trials)
        positive = case["type"] == "should_trigger"
        box = out[case["set"]]
        verdict = "inconclusive"
        if trials and len(valid) == len(trials):
            triggered = loaded / len(valid) >= threshold
            verdict = "ok" if triggered == positive else ("missed" if positive else "false")
            box["positives" if positive else "negatives"] += 1
            if verdict != "ok":
                box[verdict] += 1
        else:
            box["inconclusive"] += 1
        if positive and verdict == "missed":
            out["stolen"].update(s for r in valid for s in r.loaded if s != name)
        out["rows"].append(
            {
                "set": case["set"],
                "type": case["type"],
                "id": prompt_id(case["prompt"]),
                "prompt": case["prompt"],
                "loaded": loaded,
                "valid": len(valid),
                # runs where the agent did the right thing: loaded it, or left it alone
                "correct": loaded if positive else len(valid) - loaded,
                "verdict": verdict,
                "new": bool(case.get("new")),
            }
        )
    return out


def routing_verdict(
    tally: dict, min_recall: float, max_false: float, holdout_uses: int = 0
) -> tuple[str, str, str]:
    """(verdict, basis, one-line summary). Judged on the sealed set when there is one."""
    if tally["runs"] and tally["errors"] / tally["runs"] > MAX_ERROR_SHARE:
        return ("INCONCLUSIVE", "none", f"{tally['errors']} of {tally['runs']} runs errored")
    sealed = tally["holdout"]
    usable = sealed["positives"] and sealed["negatives"] and holdout_uses <= MAX_HOLDOUT_USES
    basis = "holdout" if usable else "train"
    box = tally[basis]
    if not box["positives"] or not box["negatives"]:
        return ("INCONCLUSIVE", basis, "no conclusive positive and negative cases")
    total = box["positives"] + box["negatives"] + box["inconclusive"]
    if box["inconclusive"] / total > MAX_ERROR_SHARE:
        return (
            "INCONCLUSIVE",
            basis,
            f"{box['inconclusive']} of {total} cases lost trials to errors",
        )
    recall = 1 - box["missed"] / box["positives"]
    false_rate = box["false"] / box["negatives"]
    ok = recall >= min_recall and false_rate <= max_false
    summary = (
        f"{basis}: loaded on {box['positives'] - box['missed']}/{box['positives']} it should "
        f"(need ≥{min_recall:.0%}), on {box['false']}/{box['negatives']} it should not "
        f"(need ≤{max_false:.0%})"
    )
    return ("PASS" if ok else "FAIL", basis, summary)


def route_run(spec: Spec, prompt: str, catalog: Path, args, raw: Path) -> Run:
    """One routing trial in its own workspace: trials must not share any state."""
    ws = workspace(catalog, discovery_dir(spec))
    try:
        return execute(spec, prompt, ws, ROUTE_TOOLS, args, raw)
    finally:
        shutil.rmtree(ws, ignore_errors=True)


def run_routing(
    skill: Skill, catalogs: dict[str, Path], cases: list[dict], spec: Spec, args, raw_root: Path
):
    """Every case, every trial, every variant. Variants are interleaved, never run back to back."""
    sealed_runs = holdout_path(args.root, skill.name).parent / "runs" / skill.name
    jobs, index = [], []
    for ci, case in enumerate(cases):
        for trial in range(args.trials * (NEW_CASE_TRIAL_FACTOR if case.get("new") else 1)):
            for variant, catalog in catalogs.items():
                name = f"route-{variant}-{ci:03d}-{trial}.jsonl"
                # sealed prompts leave no trace in the repo, not even a transcript
                raw = (sealed_runs if case["set"] == "holdout" else raw_root) / name
                jobs.append((route_run, spec, case["prompt"], catalog, args, raw))
                index.append((variant, ci))
    results = run_all(jobs, args.jobs)
    grouped = {v: [[] for _ in cases] for v in catalogs}
    for (variant, ci), run in zip(index, results, strict=True):
        grouped[variant][ci].append(run)
    return grouped, next((r for r in results if r.status == "ok"), Run())


def environment(spec: Spec, sample: Run, catalog: Path | None, decoys: int, peers: str) -> dict:
    """Everything the number depends on besides the skill: recorded, or it is not evidence."""
    listed = sorted(sample.catalog)
    installed = {p.name: skill_digest(p) for p in sorted(catalog.iterdir())} if catalog else {}
    blob = json.dumps({"listed": listed, "installed": installed}, sort_keys=True).encode()
    return {
        "runner": spec.label,
        "cli": sample.cli,
        "model": spec.model or sample.model,
        "peers": peers,
        "catalog": {
            "controlled": spec.runner == "claude",
            "listed": len(listed),
            "decoys": decoys,
            "sha256": hashlib.sha256(blob).hexdigest()[:16],
        },
        "platform": sys.platform,
    }


def print_routing(tally: dict, threshold: float) -> None:
    marks = {"ok": "ok  ", "missed": "MISS", "false": "FALSE", "inconclusive": "??  "}
    for row in tally["rows"]:
        if row["set"] == "holdout":
            continue  # sealed: aggregates only, or the next edit gets tuned to them
        print(
            f"  {marks[row['verdict']]:5} {row['loaded']}/{row['valid']}  "
            f"{row['type']:18} {row['prompt'][:70]!r}"
        )
    for part in ("train", "holdout"):
        box = tally[part]
        if box["positives"] or box["negatives"] or box["inconclusive"]:
            print(
                f"  {part:8} missed {box['missed']}/{box['positives']}   false {box['false']}/"
                f"{box['negatives']}   inconclusive {box['inconclusive']}   (threshold {threshold})"
            )
    if tally["stolen"]:
        thieves = ", ".join(f"{n} x{c}" for n, c in tally["stolen"].most_common(3))
        print(f"  on missed prompts the agent loaded instead: {thieves}")


def cmd_route(args) -> int:
    spec = parse_spec(args.agent)
    if spec.runner != "claude":
        raise SystemExit(
            "route needs a harness with a native skill-load event and a controllable catalog "
            "— that is `--agent claude`. On other agents a read of SKILL.md cannot be told "
            "from the agent exploring the folder; use them for `lift`."
        )
    skills = find_skills(args.root)
    worst = 0
    for skill in pick(skills, args, routable=True):
        digests = snapshot(skill)
        holdout = load_holdout(args.root, skill.name)
        cases = routing_cases(skill, holdout)
        if not cases:
            print(f"{skill.name}: no trigger cases")
            continue
        run_id = stamp(f"route-{skill.name}")
        raw_root = args.root / RAW_DIR / run_id
        print(f"\n{skill.name}: routing, {len(cases)} prompts x {args.trials} on {spec.label}")
        if builtin_clash(skill, calibrate(spec, args, raw_root)):
            worst = max(worst, 2)
            continue
        catalog = build_catalog(peers(skills, skill), args.decoys, args.max_decoys)
        grouped, sample = run_routing(skill, {"cand": catalog}, cases, spec, args, raw_root)
        tally = tally_routing(skill.name, cases, grouped["cand"], args.threshold)
        uses = int((holdout or {}).get("uses", 0))
        verdict, basis, summary = routing_verdict(tally, args.min_recall, args.max_false, uses + 1)
        print_routing(tally, args.threshold)
        if holdout and verdict != "INCONCLUSIVE":  # a void batch showed nothing: it costs nothing
            uses = spend_holdout(args.root, skill.name, holdout)
        if uses > MAX_HOLDOUT_USES:
            print(
                f"  note: this holdout has judged {uses} runs — it no longer counts (`holdout --rotate`)"
            )
        elif basis == "train" and verdict != "INCONCLUSIVE":
            print("  note: no sealed holdout — this is the tuning set judging itself (`holdout`)")
        print(f"  {verdict}  {summary}")
        decoys = len(list(catalog.iterdir())) - len(peers(skills, skill))
        sealed = None
        if holdout:
            sealed = dict(tally["holdout"], sha256=holdout.get("sha256", ""), uses=uses)
        record(
            skill,
            {
                **digests,
                "kind": "route",
                "run_id": run_id,
                "env": environment(spec, sample, catalog, decoys, peers_digest(skills)),
                "params": {
                    "trials": args.trials,
                    "threshold": args.threshold,
                    "min_recall": args.min_recall,
                    "max_false": args.max_false,
                },
                "train": tally["train"],
                "holdout": sealed,
                "cases": [
                    {k: r[k] for k in ("id", "type", "loaded", "valid", "verdict")}
                    for r in tally["rows"]
                    if r["set"] == "train"
                ],
                "runs": tally["runs"],
                "errors": tally["errors"],
                "cost_usd": round(tally["cost"], 2),
                "basis": basis,
                "verdict": verdict,
            },
        )
        shutil.rmtree(catalog, ignore_errors=True)
        worst = max(worst, {"PASS": 0, "FAIL": 1}.get(verdict, 2))
    return worst


# --- lift ----------------------------------------------------------------------------


def inside(ws: Path, rel: str) -> Path | None:
    if not workspace_path_ok(rel):
        return None  # not a task artifact: the fixture itself would satisfy the check
    target = (ws / rel).resolve()
    return target if ws in target.parents else None


def passes(case: dict, output: str, ws: Path, allow_exec: bool) -> bool:
    """Deterministic checks only. Every check of the case must hold."""
    for check in case.get("checks") or []:
        for kind, arg in check.items():
            if kind == "output_contains":
                ok = squash(str(arg)) in squash(output)
            elif kind == "output_not_contains":
                ok = squash(str(arg)) not in squash(output)
            elif kind == "output_regex":
                ok = re.search(str(arg), output, re.M) is not None
            elif kind == "file_exists":
                ok = bool((p := inside(ws, str(arg))) and p.is_file())
            elif kind in ("file_contains", "file_regex"):
                p = inside(ws, str(arg[0]))
                try:
                    text = p.read_text(encoding="utf-8") if p else None
                except (OSError, UnicodeDecodeError):
                    text = None
                if text is None:
                    ok = False
                elif kind == "file_contains":
                    ok = squash(str(arg[1])) in squash(text)
                else:
                    ok = re.search(str(arg[1]), text, re.M) is not None
            elif kind == "command" and allow_exec:
                try:
                    done = subprocess.run(
                        list(arg), cwd=ws, capture_output=True, timeout=300, check=False
                    )
                    ok = done.returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    ok = False
            else:
                ok = False  # unknown kind, or a command check without --allow-exec
            if not ok:
                return False
    return True


def measurable(case: dict, spec: Spec, allow_exec: bool) -> bool:
    kinds = [k for check in case.get("checks") or [] for k in check]
    if case.get("type") != "quality" or not kinds or any(k not in CHECK_KINDS for k in kinds):
        return False
    if "command" in kinds and not allow_exec:
        return False
    # acpx runs are read-only (writes are refused), so only the answer can be graded
    return spec.runner == "claude" or all(k in OUTPUT_CHECKS for k in kinds)


def forced_prompt(skill: Skill, spec: Spec, prompt: str) -> str:
    if spec.runner != "claude":
        # No load event to confirm on these harnesses (some load a skill without
        # any visible read), so the forced arm is forced by construction: the
        # instructions are in the prompt, and the folder is there for what they name.
        home = f"{discovery_dir(spec)}/{skill.name}"
        text = (skill.path / "SKILL.md").read_text(encoding="utf-8")
        text = text.replace("${CLAUDE_SKILL_DIR}", home).replace("$CLAUDE_SKILL_DIR", home)
        return (
            f"Follow the skill below for this task. Its folder is {home}/ — any file it "
            f"names is there.\n\n<skill>\n{text}\n</skill>\n\nTask: {prompt}"
        )
    if skill.user_invoked:
        return f"/{skill.name} {prompt}"  # the only way such a skill is ever reached
    return f'Use the "{skill.name}" skill for this task.\n\n{prompt}'


def lift_run(
    skill: Skill, arm: str, catalog: Path | None, case: dict, spec: Spec, args, raw: Path
) -> dict:
    """One graded run of one case in one arm, in its own workspace."""
    ws = workspace(catalog, discovery_dir(spec), case.get("files"))
    prompt = forced_prompt(skill, spec, case["prompt"]) if arm == "forced" else case["prompt"]
    tools = LIFT_TOOLS + (("Bash",) if args.allow_exec else ())
    run = execute(spec, prompt, ws, tools, args, raw)
    if spec.runner != "claude":
        loaded = arm == "forced"
    elif skill.user_invoked and arm == "forced":
        loaded = skill.name in run.catalog  # `/name` expands in the harness: no Skill event
    else:
        loaded = skill.name in run.loaded
    # A no-skill run that reached the skill — by loading it, or by going to look for
    # it in a sibling workspace, the repo, or the agent's own session history — is
    # not a no-skill observation. Matched on the path, not the bare name: a skill
    # called "readme" must not void every run that writes a README.
    touched = "\n".join(run.touched)
    lowered, name = touched.lower(), skill.name.lower()
    found = f"skills/{name}/" in lowered or f"/{name}/skill.md" in lowered
    contaminated = arm == "none" and (loaded or found)
    # A task that never finished is a failed task in whichever arm it happened;
    # only a run that never started (auth, quota, crash) is set aside.
    passed = run.status == "ok" and passes(case, run.output, ws, args.allow_exec)
    shutil.rmtree(ws, ignore_errors=True)
    return {
        "status": run.status,
        "reason": run.reason,
        "loaded": loaded,
        "contaminated": contaminated,
        "passed": passed,
        "touched": touched,
        "cost": run.cost,
        "run": run,
    }


def success(arm: str, result: dict) -> bool:
    """Did this run count as a success for its arm? Nothing is ever dropped.

    Dropping is how a harness manufactures lift: discard the forced runs that did
    not load and the baseline runs that cheated, and whatever is left looks good.
    So each is scored the way that works against the skill — a forced run that
    never loaded is a failure, a baseline run that found the skill is a pass.
    """
    if arm == "forced":
        return result["passed"] and result["loaded"]
    return result["passed"] or (arm == "none" and result.get("contaminated", False))


def tally_lift(arms: tuple[str, ...], cases: list[dict], results: dict) -> dict:
    """results[(arm, case_index)] -> list of lift_run dicts."""
    keys = ("passed", "valid", "started", "loaded", "unloaded", "contaminated")
    out: dict = {"arms": {arm: dict.fromkeys(keys, 0) for arm in arms}, "cases": []}
    out.update(errors=0, runs=0, cost=0.0)
    for ci, case in enumerate(cases):
        row = {"id": prompt_id(case["prompt"]), "copy_through": bool(case.get("copy_through"))}
        for arm in arms:
            runs = results[(arm, ci)]
            started = [r for r in runs if r["status"] != "error"]
            out["runs"] += len(runs)
            out["errors"] += len(runs) - len(started)
            out["cost"] += sum(r["cost"] for r in runs)
            box = out["arms"][arm]
            box["started"] += len(started)
            box["loaded"] += sum(1 for r in started if r["loaded"])
            box["unloaded"] += sum(1 for r in started if not r["loaded"]) if arm == "forced" else 0
            box["contaminated"] += sum(1 for r in started if r.get("contaminated"))
            row[arm] = [sum(1 for r in started if success(arm, r)), len(started)]
            if not row["copy_through"]:
                box["passed"] += row[arm][0]
                box["valid"] += row[arm][1]
        out["cases"].append(row)
    return out


def lift_verdict(tally: dict) -> tuple[str, str]:
    if tally["runs"] and tally["errors"] / tally["runs"] > MAX_ERROR_SHARE:
        return ("INCONCLUSIVE", f"{tally['errors']} of {tally['runs']} runs errored")
    forced, none = tally["arms"]["forced"], tally["arms"]["none"]
    if not forced["valid"] or not none["valid"]:
        return ("UNMEASURED", "no countable runs in both arms")
    if forced["unloaded"] > MAX_BROKEN_ARM_SHARE * forced["started"]:
        return (
            "INCONCLUSIVE",
            f"{forced['unloaded']} of {forced['started']} forced runs never loaded the skill",
        )
    if none["contaminated"] > MAX_BROKEN_ARM_SHARE * none["started"]:
        return (
            "INCONCLUSIVE",
            f"{none['contaminated']} of {none['started']} no-skill runs reached the skill anyway "
            "(search, or the agent's own history) — no clean baseline on this agent",
        )
    fewest = min(forced["valid"], none["valid"])
    if fewest < TRIALS_LIFT:
        return (
            "INCONCLUSIVE",
            f"only {fewest} countable run(s) in an arm — fewer than {TRIALS_LIFT} cannot carry a verdict",
        )
    low, high = diff_interval(forced["passed"], forced["valid"], none["passed"], none["valid"])
    summary = (
        f"with skill {forced['passed']}/{forced['valid']}, without {none['passed']}/{none['valid']}, "
        f"difference {forced['passed'] / forced['valid'] - none['passed'] / none['valid']:+.0%} "
        f"(95% interval {low:+.0%} to {high:+.0%})"
    )
    if low > 0:
        return ("HELPS", summary)
    if high < 0:
        return ("HURTS", summary)
    return ("NO_MEASURED_EFFECT", summary)


def unopened(skill: Skill, results: dict) -> list[str]:
    """Bundled scripts and references no forced run ever opened (adherence, advisory)."""
    seen = "\n".join(
        r["touched"] for (arm, _), runs in results.items() if arm == "forced" for r in runs
    )
    return [
        f.relative_to(skill.path).as_posix()
        for f in installed_files(skill.path)
        if f.relative_to(skill.path).parts[0] in ("references", "scripts")
        and f.suffix in (".md", ".py", ".sh", ".txt", ".js", ".ts")
        and f.name not in seen
    ]


def run_lift(
    skill: Skill,
    arm_catalogs: dict,
    cases: list[dict],
    spec: Spec,
    args,
    raw_root: Path,
    trials: int,
) -> dict:
    jobs, index = [], []
    for ci, case in enumerate(cases):
        for trial in range(trials):
            for label, (arm, catalog) in arm_catalogs.items():
                raw = raw_root / f"lift-{label}-{ci:03d}-{trial}.jsonl"
                jobs.append((lift_run, skill, arm, catalog, case, spec, args, raw))
                index.append((label, ci))
    results: dict = {(label, ci): [] for label in arm_catalogs for ci in range(len(cases))}
    for key, res in zip(index, run_all(jobs, args.jobs), strict=True):
        results[key].append(res)
    return results


def exec_blocker(skill: Skill, spec: Spec, allow_exec: bool) -> str:
    """Why a skill that bundles scripts cannot be measured as asked, or ""."""
    if not any((skill.path / "scripts").glob("*")):
        return ""
    if spec.runner != "claude":
        return f"bundles scripts — {spec.label} runs read-only, so the skill could not do its job there"
    if not allow_exec:
        return (
            "bundles scripts — pass --allow-exec to let the agent run commands (with your "
            "permissions: there is no sandbox), or the skill is measured with its hands tied"
        )
    return ""


def cmd_lift(args) -> int:
    spec = parse_spec(args.agent)
    skills = find_skills(args.root)
    arms = ("none", "forced", "natural") if args.natural else ("none", "forced")
    worst = 0
    for skill in pick(skills, args, routable=False):
        steps = steps_of(skill, skills)
        digests = snapshot(skill)
        if steps:
            digests["steps_digest"] = steps_digest(steps)
        cases = [c for c in load_cases(skill.path) if measurable(c, spec, args.allow_exec)]
        why = ""
        if not cases:
            why = "UNMEASURED — no quality case with deterministic `checks`" + (
                "" if spec.runner == "claude" else " on the answer text (this runner is read-only)"
            )
        elif blocker := exec_blocker(skill, spec, args.allow_exec):
            why = blocker
        elif broken := steps_problem(skill, skills):
            why = f"UNMEASURED — {broken}"
        elif found := shadows(spec, skill.name):
            why = f"a personal copy at {found[0]} would be visible in the no-skill arm — move it aside"
        if why:
            print(f"\n{skill.name}: {why}")
            worst = max(worst, 2)
            continue
        text = installed_text(skill.path)
        cases = [dict(c, copy_through=copies_through(c, text)) for c in cases]
        run_id = stamp(f"lift-{skill.name}")
        raw_root = args.root / RAW_DIR / run_id
        print(
            f"\n{skill.name}: lift, {len(cases)} cases x {args.trials} x {len(arms)} arms on "
            f"{spec.label}, baseline: {'no other skill' if args.bare else 'the repo without it'}"
            + (
                f" (an entry skill WITH its {len(steps)} steps against nothing: this measures "
                "the set, not what the entry skill adds)"
                if steps and args.bare
                else f" (an entry skill: what it adds to its {len(steps)} steps)"
                if steps
                else ""
            )
        )
        if spec.runner == "claude" and builtin_clash(skill, calibrate(spec, args, raw_root)):
            worst = max(worst, 2)
            continue
        # Two different questions. Default: what does this skill add to the rest of
        # the repo (siblings installed in both arms)? --bare: does it beat having no
        # skill at all (nothing else installed)? Siblings that share a rulebook can
        # make the first answer "nothing" while the second is still "a lot".
        # An entry skill only drives its steps, so they are installed wherever it
        # is: by default the question is what the entry adds to the steps alone,
        # with --bare what the whole set adds over nothing.
        beside = [] if args.bare else [p for p in peers(skills, skill) if p != skill.path]
        own_steps = [s.path for s in steps if s.path not in beside]
        with_skill = build_catalog([*beside, *own_steps, skill.path], None, 0)
        without = build_catalog(beside, None, 0)
        catalogs = {"none": ("none", without), "forced": ("forced", with_skill)}
        if args.natural:
            catalogs["natural"] = ("natural", with_skill)
        results = run_lift(skill, catalogs, cases, spec, args, raw_root, args.trials)
        tally = tally_lift(arms, cases, results)
        verdict, summary = lift_verdict(tally)
        for row, case in zip(tally["cases"], cases, strict=True):
            cells = "  ".join(f"{arm} {row[arm][0]}/{row[arm][1]}" for arm in arms)
            note = "  [the skill prints this answer: no credit]" if row["copy_through"] else ""
            print(f"  {cells}  {case['prompt'][:60]!r}{note}")
        box = tally["arms"]
        if args.natural:
            print(
                f"  natural arm: loaded unprompted in {box['natural']['loaded']} of "
                f"{box['natural']['started']} runs"
            )
        if box["forced"]["unloaded"]:
            print(
                f"  {box['forced']['unloaded']} forced run(s) never loaded the skill — counted as failures"
            )
        if box["none"]["contaminated"]:
            print(
                f"  {box['none']['contaminated']} no-skill run(s) reached the skill — counted as passes"
            )
        if idle := unopened(skill, results):
            print(f"  never opened in any forced run: {', '.join(idle[:5])}")
        print(f"  {verdict}  {summary}")
        # The forced arm is the one that saw the catalog with the skill in it.
        sample = next(
            (
                r["run"]
                for ci in range(len(cases))
                for r in results[("forced", ci)]
                if r["status"] == "ok"
            ),
            Run(),
        )
        controlled = with_skill if spec.runner == "claude" else None
        record(
            skill,
            {
                **digests,
                "kind": "lift",
                "run_id": run_id,
                "env": environment(spec, sample, controlled, 0, peers_digest(skills)),
                "params": {
                    "trials": args.trials,
                    "arms": list(arms),
                    "exec": args.allow_exec,
                    "baseline": "bare" if args.bare else "siblings",
                    "steps": [s.name for s in steps],
                },
                "arms": tally["arms"],
                "cases": tally["cases"],
                "unopened": idle,
                "runs": tally["runs"],
                "errors": tally["errors"],
                "cost_usd": round(tally["cost"], 2),
                "verdict": verdict,
            },
        )
        for catalog in (with_skill, without):
            shutil.rmtree(catalog, ignore_errors=True)
        worst = max(worst, {"HELPS": 0, "HURTS": 1}.get(verdict, 2))
    return worst


# --- holdout -------------------------------------------------------------------------

HOLDOUT_PROMPT = """You are writing a sealed evaluation set for an agent-skill router.
Reply with ONLY one JSON object, no prose and no code fence, in exactly this shape:
{{"should_trigger": ["...", "..."], "should_not_trigger": ["...", "..."]}}
with exactly {n} strings in each list.

Skill under test
  name: {name}
  description: {description}

Skills installed beside it (the competition):
{siblings}
{steps}
"should_trigger": user messages that SHOULD make an assistant load "{name}".
"should_not_trigger": near misses that share its topic or vocabulary, but whose
right answer is a sibling skill or no skill at all.

Rules
- Sound like real users: vary length and formality, include a typo or two.
- At most half of the should_trigger messages may use the skill's own key nouns.
- Never reuse a phrasing quoted in the description, and never repeat one of the
  existing prompts listed below.

Existing prompts (do not repeat):
{existing}
"""


def parse_holdout_reply(reply: str, existing: set[str]) -> list[dict]:
    """Cases from the writer's JSON object; anything malformed or repeated is dropped."""
    start, end = reply.find("{"), reply.rfind("}")
    try:
        data = json.loads(reply[start : end + 1]) if 0 <= start < end else {}
    except ValueError:
        data = {}
    cases, seen = [], set(existing)
    for kind in TRIGGER_KINDS:
        prompts = data.get(kind) if isinstance(data, dict) else None
        for prompt in prompts if isinstance(prompts, list) else []:
            if isinstance(prompt, str) and prompt.strip() and squash(prompt) not in seen:
                seen.add(squash(prompt))
                cases.append({"type": kind, "prompt": prompt.strip()})
    return cases


def cmd_holdout(args) -> int:
    spec = parse_spec(args.writer)
    skills = find_skills(args.root)
    worst = 0
    for skill in pick(skills, args, routable=True):
        path = holdout_path(args.root, skill.name)
        if path.exists() and not args.rotate:
            old = load_holdout(args.root, skill.name) or {}
            print(
                f"{skill.name}: sealed set exists ({len(old.get('cases', []))} cases, used "
                f"{old.get('uses', 0)}x) — pass --rotate to replace it"
            )
            continue
        train = load_cases(skill.path)
        others = [s for s in skills.values() if s.name != skill.name]
        prompt = HOLDOUT_PROMPT.format(
            name=skill.name,
            description=skill.description,
            n=args.n,
            siblings="\n".join(f"  - {s.name}: {s.description}" for s in others) or "  (none)",
            steps=(
                f'\n"{skill.name}" is an entry skill: it runs '
                f"{', '.join(s.name for s in steps_of(skill, skills))} in order, for a request "
                "that wants the whole job.\nAt least half of the should_not_trigger messages "
                "must ask for exactly ONE of those steps, with at least one message for "
                "each step - they belong to that step's skill.\n"
                if steps_of(skill, skills)
                else ""
            ),
            existing="\n".join(f"- {c['prompt']}" for c in train) or "- (none)",
        )
        # An empty directory and no file tools: the writer sees this prompt and nothing else.
        ws = new_dir("writer")
        raw = path.parent / "runs" / skill.name / "writer.jsonl"
        run = execute(spec, prompt, ws, ROUTE_TOOLS, args, raw)
        shutil.rmtree(ws, ignore_errors=True)
        existing = {squash(c["prompt"]) for c in train}
        cases = parse_holdout_reply(run.output, existing) if run.status == "ok" else []
        got = Counter(c["type"] for c in cases)
        if min(got["should_trigger"], got["should_not_trigger"]) < max(2, args.n // 2):
            print(
                f"{skill.name}: the writer returned too few usable cases ({dict(got)}) — {run.reason or 'retry'}"
            )
            worst = 2
            continue
        blob = json.dumps(cases, sort_keys=True).encode()
        sealed = {
            "skill": skill.name,
            "created": now(),
            "writer": spec.label,
            "sha256": hashlib.sha256(blob).hexdigest()[:16],
            "uses": 0,
            "cases": cases,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sealed, indent=2), encoding="utf-8")
        print(
            f"{skill.name}: sealed {len(cases)} cases outside the repo ({path.parent}) — never "
            "open them from a session that edits the skill"
        )
    return worst


# --- compare: the gate for an edit -------------------------------------------------


def export_base(root: Path, rel: str, dest: Path) -> Path | None:
    """The skill folder as committed (HEAD), extracted under `dest`."""
    proc = subprocess.run(
        ["git", "-C", str(root), "archive", "--format=tar", "HEAD", rel],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
        for member in tar.getmembers():
            target = (dest / member.name).resolve()
            if member.isfile() and dest in target.parents:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(tar.extractfile(member).read())
                target.chmod(member.mode & 0o777)  # a script that lost its x bit fails only here
    return dest / rel


def structural_verdict(facts: dict) -> tuple[str, list[str]] | None:
    """What can be decided from the diff alone, before a single run is spent."""
    if facts["cases_removed"]:
        return (
            "REJECT",
            [
                f"{facts['cases_removed']} existing eval case(s) were removed, reworded or "
                "re-graded in the same change — change the cases in a commit of their own"
            ],
        )
    if facts["mode_changed"]:
        return (
            "REJECT",
            ["the invocation mode changed — that is a redesign, not an edit this gate judges"],
        )
    if not (facts["description_changed"] or facts["body_changed"]):
        return ("NO_CHANGE", ["the skill's content is identical to the committed version"])
    if facts["description_changed"] and facts["body_changed"]:
        both = "frontmatter and body (or bundled files) changed together"
        return ("REJECT", [f"{both} — one kind of edit per change, so a result can be attributed"])
    if facts["pasted"]:
        return (
            "REJECT",
            [
                f"{facts['pasted']} failing prompt(s) were pasted into the skill — that fixes the test, not the routing"
            ],
        )
    return None


def judge(facts: dict) -> tuple[str, list[str]]:
    """The acceptance rule, as one pure function.

    ACCEPT only when the edit (1) is one kind of change, (2) alters no existing
    eval case, (3) fixes every failure it adds a case for, (4) regresses nothing —
    missed and false triggers counted separately, existing outcome cases one by
    one — and (5) improves something by more than identical runs differ by
    chance, in the layer the edit can actually affect: routing for a description
    edit, outcome for a body edit. Short of evidence the answer is
    INSUFFICIENT_EVIDENCE, never ACCEPT.
    """
    if early := structural_verdict(facts):
        return early
    if not facts["measured"]:
        return ("INSUFFICIENT_EVIDENCE", [facts.get("why_unmeasured") or "no case could be run"])
    if facts["error_share"] > MAX_ERROR_SHARE:
        return ("INCONCLUSIVE", [f"{facts['error_share']:.0%} of runs errored — the batch is void"])
    if facts["new_inconclusive"]:
        return ("INCONCLUSIVE", [f"{facts['new_inconclusive']} new case(s) lost trials to errors"])
    if facts["pairs_lost"] > MAX_ERROR_SHARE * max(1, facts["pairs"]):
        lost = f"{facts['pairs_lost']} of {facts['pairs']} existing cases lost trials to errors"
        return ("INCONCLUSIVE", [f"{lost} — a regression could be hiding there"])
    if facts["new_ungraded"]:
        ungraded = f"{facts['new_ungraded']} new case(s) could not be graded"
        return (
            "INSUFFICIENT_EVIDENCE",
            [f"{ungraded} (wrong layer for this edit, no `checks`, or they need --allow-exec)"],
        )
    unfixed = [c for c in facts["new_cases"] if not c["fixed"]]
    if unfixed:
        return ("REJECT", [f"{len(unfixed)} newly added case(s) still fail on the candidate"])
    reasons = []
    for label, before, after in facts["guards"]:
        for metric in ("missed", "false"):
            if after[metric] > before[metric]:
                reasons.append(
                    f"{label}: {metric} triggers went {before[metric]} → {after[metric]}"
                )
    reasons += facts["outcome_drops"]
    if reasons:
        return ("REJECT", ["regression — " + "; ".join(reasons)])
    grounded = [c for c in facts["new_cases"] if c["grounded"]]
    sealed = facts["holdout"]
    better_sealed = bool(sealed) and clear_gain(
        sealed["cand_correct"], sealed["runs"], sealed["base_correct"], sealed["runs"]
    )
    if not grounded and not better_sealed:
        nothing = "nothing the baseline clearly failed is clearly fixed"
        return ("REJECT", [f"no measured improvement — {nothing}; further edits are noise"])
    if facts["description_changed"]:
        if not sealed:
            known = "the fix holds on the cases it was written for, which is all that is known"
            return ("INSUFFICIENT_EVIDENCE", [f"no sealed holdout — {known} (`holdout`)"])
        if sealed["uses"] > MAX_HOLDOUT_USES:
            worn = f"the holdout has judged {sealed['uses']} runs"
            return (
                "INSUFFICIENT_EVIDENCE",
                [f"{worn} — it is tuning data now (`holdout --rotate`)"],
            )
    why = [f"{len(grounded)} reproduced failure(s) fixed"] if grounded else []
    why += ["the sealed set improved beyond chance"] if better_sealed else []
    return ("ACCEPT", why)


def paired_counts(base_rows: list[dict], cand_rows: list[dict]) -> tuple[dict, dict, int, int, int]:
    """Missed/false counts over the cases conclusive in BOTH variants.

    A case that errored in one variant must not read as "the miss went away".
    Returns (base counts, cand counts, base correct runs, cand correct runs, runs).
    """
    base = {"missed": 0, "false": 0}
    cand = {"missed": 0, "false": 0}
    base_correct = cand_correct = runs = 0
    for b, c in zip(base_rows, cand_rows, strict=True):
        if "inconclusive" in (b["verdict"], c["verdict"]):
            continue
        for counts, row in ((base, b), (cand, c)):
            if row["verdict"] != "ok":
                counts[row["verdict"]] += 1
        base_correct += b["correct"]
        cand_correct += c["correct"]
        runs += b["valid"]
    return base, cand, base_correct, cand_correct, runs


def compare_routing(skill, base_dir, old, others, spec, args, raw_root, facts) -> tuple[int, int]:
    """A description changes who gets loaded, and nothing else: measure routing."""
    catalogs = {
        "base": build_catalog([*others, base_dir], args.decoys, args.max_decoys),
        "cand": build_catalog([*others, skill.path], args.decoys, args.max_decoys),
    }
    holdout = load_holdout(args.root, skill.name)
    cases = routing_cases(skill, holdout)
    cases = [dict(c, new=c["set"] == "train" and case_key(c) not in old) for c in cases]
    grouped, _ = run_routing(skill, catalogs, cases, spec, args, raw_root)
    tallies = {v: tally_routing(skill.name, cases, grouped[v], args.threshold) for v in catalogs}
    pairs = list(zip(tallies["base"]["rows"], tallies["cand"]["rows"], strict=True))
    for b, c in pairs:
        if not c["new"]:
            continue
        if "inconclusive" in (b["verdict"], c["verdict"]):
            facts["new_inconclusive"] += 1
            continue
        gain = clear_gain(c["correct"], c["valid"], b["correct"], b["valid"])
        facts["new_cases"].append(
            {"fixed": c["verdict"] == "ok", "grounded": b["verdict"] != "ok" and gain}
        )
    for label, part in (("existing cases", "train"), ("sealed holdout", "holdout")):
        rows = [(b, c) for b, c in pairs if b["set"] == part and not c["new"]]
        if not rows:
            continue
        facts["pairs"] += len(rows)
        facts["pairs_lost"] += sum(
            1 for b, c in rows if "inconclusive" in (b["verdict"], c["verdict"])
        )
        b_counts, c_counts, b_ok, c_ok, n = paired_counts(
            [b for b, _ in rows], [c for _, c in rows]
        )
        facts["guards"].append((label, b_counts, c_counts))
        if part == "holdout":
            uses = int(holdout.get("uses", 0)) + 1
            facts["holdout"] = {"base": b_counts, "cand": c_counts, "runs": n, "uses": uses}
            facts["holdout"].update(base_correct=b_ok, cand_correct=c_ok)
    print("  candidate:")
    print_routing(tallies["cand"], args.threshold)
    print("  baseline:")
    print_routing(tallies["base"], args.threshold)
    for catalog in catalogs.values():
        shutil.rmtree(catalog, ignore_errors=True)
    return sum(t["runs"] for t in tallies.values()), sum(t["errors"] for t in tallies.values())


def compare_outcome(
    skill, base_dir, old, others, quality, spec, args, raw_root, facts
) -> tuple[int, int]:
    """A body changes what happens once the skill is loaded: measure outcome, forced."""
    catalogs = {"base": build_catalog([*others, base_dir], None, 0)}
    catalogs["cand"] = build_catalog([*others, skill.path], None, 0)
    arm_catalogs = {v: ("forced", c) for v, c in catalogs.items()}
    results = run_lift(skill, arm_catalogs, quality, spec, args, raw_root, args.lift_trials)
    runs = errors = 0
    for ci, case in enumerate(quality):
        score, n = {}, {}
        for variant in ("base", "cand"):
            started = [r for r in results[(variant, ci)] if r["status"] != "error"]
            runs += len(results[(variant, ci)])
            errors += len(results[(variant, ci)]) - len(started)
            score[variant] = sum(1 for r in started if success("forced", r))
            n[variant] = len(started)
        label = case["prompt"][:56]
        print(
            f"  outcome  base {score['base']}/{n['base']}  cand {score['cand']}/{n['cand']}  {label!r}"
        )
        if case_key(case) in old:
            if score["cand"] < score["base"] - 1:  # one run of slack: identical runs flip
                drop = f"{score['base']}/{n['base']} → {score['cand']}/{n['cand']}"
                facts["outcome_drops"].append(f"{label!r} passed {drop}")
        elif min(n.values()) < args.lift_trials:
            facts["new_inconclusive"] += 1
        else:
            gain = clear_gain(score["cand"], n["cand"], score["base"], n["base"])
            facts["new_cases"].append({"fixed": score["cand"] * 2 > n["cand"], "grounded": gain})
    for catalog in catalogs.values():
        shutil.rmtree(catalog, ignore_errors=True)
    return runs, errors


def cmd_compare(args) -> int:
    spec = parse_spec(args.agent)
    if spec.runner != "claude":
        raise SystemExit(
            "compare needs `--agent claude` (routing evidence needs a native load event)"
        )
    skills = find_skills(args.root)
    (skill,) = pick(skills, args, routable=False, exactly_one=True)
    digests = snapshot(skill)
    scratch = new_dir("base")
    base_dir = export_base(args.root, skill.path.relative_to(args.root).as_posix(), scratch)
    base = read_skill(base_dir, skill.distributed) if base_dir else None
    if not base:
        print(f"{skill.name}: not committed yet — a new skill has no baseline; run route and lift")
        return 2
    run_id = stamp(f"compare-{skill.name}")
    raw_root = args.root / RAW_DIR / run_id
    print(
        f"\n{skill.name}: comparing the working tree against the committed version on {spec.label}"
    )

    def finish(verdict: str, reasons: list[str], runs: int = 0, errors: int = 0) -> int:
        print(f"  {verdict}  " + "; ".join(reasons))
        print("  Nothing was committed. A person reviews the diff and merges, or discards it.")
        entry = {
            **digests,
            "kind": "compare",
            "run_id": run_id,
            "verdict": verdict,
            "reasons": reasons,
        }
        entry.update(base_digest=skill_digest(base_dir), facts=facts, runs=runs, errors=errors)
        record(skill, entry)
        shutil.rmtree(scratch, ignore_errors=True)
        return {"ACCEPT": 0, "REJECT": 1}.get(verdict, 2)

    cand_cases = load_cases(skill.path)
    old = {case_key(c) for c in load_cases(base_dir)}
    new_cases = [c for c in cand_cases if case_key(c) not in old]
    text = installed_text(skill.path)
    (base_fm, base_body), (cand_fm, cand_body) = (
        split_skill_md(base_dir),
        split_skill_md(skill.path),
    )
    files_differ = skill_digest(base_dir, ("SKILL.md",)) != skill_digest(skill.path, ("SKILL.md",))
    facts: dict = {
        "cases_removed": len(old - {case_key(c) for c in cand_cases}),
        "mode_changed": base.user_invoked != skill.user_invoked,
        "description_changed": base_fm != cand_fm,
        "body_changed": base_body != cand_body or files_differ,
        "pasted": sum(
            1
            for c in new_cases
            if c.get("type") in TRIGGER_KINDS and squash(c["prompt"]) in squash(text)
        ),
    }
    if early := structural_verdict(facts):
        return finish(*early)
    validator = args.root / "scripts" / "validate_skills.py"
    if validator.is_file():
        argv = [sys.executable, str(validator), "--root", str(args.root)]
        argv += ["--file", str(skill.path / "SKILL.md")]
        static = subprocess.run(argv, capture_output=True, check=False)
        if static.returncode != 0:
            detail = (static.stderr or static.stdout).decode(errors="replace").strip().splitlines()
            return finish("REJECT", ["the candidate fails the static validator", *detail[:3]])
    else:
        print("  note: no scripts/validate_skills.py in this repo — static check not run")

    facts.update(measured=False, error_share=0.0, new_inconclusive=0, new_ungraded=0)
    facts.update(new_cases=[], guards=[], outcome_drops=[], holdout=None, pairs=0, pairs_lost=0)
    others = [p for p in peers(skills, skill) if p != skill.path]
    quality = [
        c
        for c in cand_cases
        if measurable(c, spec, args.allow_exec) and not copies_through(c, text)
    ]
    if facts["description_changed"]:
        facts["new_ungraded"] = sum(1 for c in new_cases if c.get("type") not in TRIGGER_KINDS)
        if skill.user_invoked:
            facts["why_unmeasured"] = (
                "nothing routes a user-invoked skill — its description is menu wording, the owner's call"
            )
    else:
        facts["new_ungraded"] = sum(1 for c in new_cases if c not in quality)
        blocker = exec_blocker(skill, spec, args.allow_exec)
        if blocker or not quality:
            facts["why_unmeasured"] = (
                blocker or "no gradable quality case — a body edit cannot be judged"
            )
    if facts.get("why_unmeasured"):
        return finish(*judge(facts))
    if builtin_clash(skill, calibrate(spec, args, raw_root)):
        return finish("INCONCLUSIVE", ["name clash with a built-in skill"])
    if facts["description_changed"]:
        runs, errors = compare_routing(skill, base_dir, old, others, spec, args, raw_root, facts)
    else:
        runs, errors = compare_outcome(
            skill, base_dir, old, others, quality, spec, args, raw_root, facts
        )
    facts.update(measured=runs > 0, error_share=errors / runs if runs else 0.0)
    verdict, reasons = judge(facts)
    if facts["holdout"] and verdict != "INCONCLUSIVE":
        spend_holdout(args.root, skill.name, load_holdout(args.root, skill.name))
    if facts["body_changed"] and any((skill.path / "scripts").glob("*")):
        print(
            "  note: this gate judges behaviour, not code — review any change under scripts/ by hand"
        )
    facts["guards"] = [{"set": g[0], "base": g[1], "cand": g[2]} for g in facts["guards"]]
    return finish(verdict, reasons, runs, errors)


# --- the ledger ------------------------------------------------------------------


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp(label: str) -> str:
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{label}"


def record(skill: Skill, entry: dict) -> None:
    """Append one run. Append-only on purpose: a failed run that vanishes is how
    "rerun until green" becomes invisible.

    Callers pass the digests they took before their runs started (`snapshot`).
    This is a plain file in the working tree: it is evidence because a person
    reviews it in the diff, not because it is tamper-proof.
    """
    entry = {"schema": SCHEMA, "at": now(), "skill": skill.name, **snapshot(skill), **entry}
    path = skill.path / "evals" / LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")


def read_ledger(skill_dir: Path) -> list[dict]:
    try:
        lines = (skill_dir / "evals" / LEDGER).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return [e for e in out if isinstance(e, dict)]


def nested(entry, *keys, default=None):
    for key in keys:
        entry = entry.get(key) if isinstance(entry, dict) else None
    return default if entry is None else entry


def evidence_problems(
    skill: Skill,
    kind: str,
    entries: list[dict],
    max_age_days: int,
    today: datetime,
    peers: str = "",
    steps: str = "",
) -> list[str]:
    """Why the latest `kind` record does not vouch for this skill as it is now.

    It checks how a record was produced, not only what it says: a PASS obtained
    with the thresholds turned off, on an uncontrolled runner, on a worn-out
    holdout, or by rerunning unchanged content after a fail, is not a pass.
    """
    mine = [e for e in entries if e.get("kind") == kind]
    if not mine:
        return [f"never measured ({kind})"]
    if kind == "lift" and steps:
        # With --bare an entry skill is measured together with its steps against
        # nothing: that is the set's result, and says nothing about the entry skill.
        mine = [e for e in mine if nested(e, "params", "baseline") != "bare"]
        if not mine:
            return ["lift: only the whole set was measured (--bare), not what the entry skill adds"]
    controlled = [e for e in mine if nested(e, "env", "catalog", "controlled")]
    if not controlled:
        return [f"{kind}: only measured on a runner with an uncontrolled catalog"]
    last = controlled[-1]
    content = (last.get("skill_digest"), last.get("evals_digest"))
    problems = []
    if last.get("skill_digest") != skill_digest(skill.path):
        problems.append(f"{kind}: the skill changed since it was measured")
    elif last.get("evals_digest") != evals_digest(skill.path):
        problems.append(f"{kind}: the eval cases changed since it was measured")
    elif kind == "lift" and (last.get("steps_digest") or "") != steps:
        problems.append("lift: a skill this entry skill runs changed since it was measured")
    try:
        taken = datetime.strptime(last["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        age = (today - taken).days
    except (KeyError, ValueError, TypeError):
        age = -1
    if age < 0 or age > max_age_days:
        when = f"{age} days ago" if age >= 0 else "at an unreadable or future date"
        problems.append(f"{kind}: measured {when} — models and harnesses have moved since")
    good, bad = ("PASS", "FAIL") if kind == "route" else ("HELPS", "HURTS")
    earlier = [
        e for e in controlled[:-1] if (e.get("skill_digest"), e.get("evals_digest")) == content
    ]
    if last.get("verdict") != good:
        problems.append(f"{kind}: verdict is {last.get('verdict')}, not {good}")
    elif any(e.get("verdict") == bad for e in earlier):
        problems.append(
            f"{kind}: this exact content failed an earlier run — a pass after that is a rerun, not a fix"
        )
    params = last.get("params") if isinstance(last.get("params"), dict) else {}
    if kind == "route":
        if last.get("basis") != "holdout":
            problems.append("route: judged on the tuning set only — no sealed holdout")
        elif nested(last, "holdout", "uses", default=0) > MAX_HOLDOUT_USES:
            problems.append("route: the holdout had been used too often to count")
        weak = (
            params.get("trials", 0) < TRIALS_ROUTE
            or params.get("threshold") != TRIGGER_THRESHOLD
            or params.get("min_recall", 0) < MIN_RECALL
            or params.get("max_false", 1) > MAX_FALSE_RATE
        )
        if weak:
            problems.append("route: recorded with thresholds or trials below the defaults")
        if peers and nested(last, "env", "peers", default=peers) != peers:
            problems.append(
                "route: a sibling skill's description changed since — the competition is different"
            )
    elif params.get("trials", 0) < TRIALS_LIFT:
        problems.append(f"lift: recorded with fewer than {TRIALS_LIFT} trials per arm")
    return problems


def cmd_status(args) -> int:
    skills = find_skills(args.root)
    today = datetime.now(timezone.utc)
    shipped = [s for s in skills.values() if s.distributed]
    fingerprint = peers_digest(skills)
    failing = 0
    for skill in shipped:
        entries = read_ledger(skill.path)
        ran = steps_digest(steps_of(skill, skills))
        kinds = ("lift",) if skill.user_invoked else ("route", "lift")
        broken = steps_problem(skill, skills)
        problems = [f"entry skill: {broken}"] if broken else []
        problems += [
            p
            for k in kinds
            for p in evidence_problems(
                skill, k, entries, args.max_age_days, today, fingerprint, ran
            )
        ]
        where = sorted(
            {
                f"{nested(e, 'env', 'runner', default='?')} · {nested(e, 'env', 'model', default='?') or '?'}"
                for e in entries
                if e.get("kind") in kinds
            }
        )
        seen = f"   measured on: {'; '.join(where)}" if where else ""
        print(f"{'ok  ' if not problems else 'OPEN'} {skill.name}{seen}")
        for p in problems:
            print(f"       - {p}")
        failing += bool(problems)
    if not shipped:
        print("no distributed skills — nothing is measured, and there is nothing to release")
        return 1 if args.require else 0
    if failing and args.require:
        print(
            f"\nFAIL: {failing} skill(s) without current, passing evidence. Measure them "
            "(`make live`), or publish knowing they are unmeasured — and say so."
        )
        return 1
    done = "OK: every skill has current, passing evidence"
    print(f"\n{failing} skill(s) with open evidence items" if failing else f"\n{done}")
    return 0


# --- command line ------------------------------------------------------------------


def peers(skills: dict[str, Skill], target: Skill) -> list[Path]:
    """What a consumer installs beside the target: the repo's distributed skills."""
    paths = [s.path for s in skills.values() if s.distributed]
    return paths if target.path in paths else [*paths, target.path]


def pick(skills: dict[str, Skill], args, routable: bool, exactly_one: bool = False) -> list[Skill]:
    names = args.skill or [s.name for s in skills.values() if s.distributed]
    unknown = [n for n in names if n not in skills]
    if unknown:
        raise SystemExit(f"no such skill: {', '.join(unknown)}")
    if exactly_one and len(names) != 1:
        raise SystemExit("name exactly one skill with --skill")
    chosen = [skills[n] for n in names]
    for s in chosen if routable else []:
        if s.user_invoked:
            print(f"{s.name}: user-invoked — nothing routes it, so there is no routing to measure")
    return [s for s in chosen if not (routable and s.user_invoked)]


def positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="command", required=True)
    exec_help = (
        "let the agent run shell commands, and run `command` checks — on this machine, "
        "with your permissions (there is no sandbox)"
    )

    def common(p, agent=True):
        p.add_argument("--root", type=Path, default=Path.cwd(), help="repo root (default: cwd)")
        p.add_argument(
            "--skill", action="append", help="skill name (repeatable; default: all distributed)"
        )
        if agent:
            p.add_argument(
                "--agent", default="claude", help="claude[:model[:effort]] or acpx:<agent>[:model]"
            )
            p.add_argument(
                "--jobs", type=positive, default=4, help="concurrent agent runs (default 4)"
            )
            p.add_argument(
                "--timeout", type=positive, default=600, help="seconds per run (default 600)"
            )
        return p

    p = common(
        sub.add_parser("route", help="measure routing: does the description get the skill loaded?")
    )
    p.add_argument("--trials", type=positive, default=TRIALS_ROUTE)
    p.add_argument("--threshold", type=float, default=TRIGGER_THRESHOLD)
    p.add_argument("--min-recall", type=float, default=MIN_RECALL)
    p.add_argument("--max-false", type=float, default=MAX_FALSE_RATE)
    p.add_argument(
        "--decoys", type=Path, help="a skills directory whose descriptions join the catalog"
    )
    p.add_argument("--max-decoys", type=positive, default=150)
    p.set_defaults(fn=cmd_route)

    p = common(
        sub.add_parser("lift", help="measure outcome: forced-load arm against a no-skill arm")
    )
    p.add_argument("--trials", type=positive, default=TRIALS_LIFT)
    p.add_argument(
        "--natural", action="store_true", help="add a third arm: skill installed, not forced"
    )
    p.add_argument("--allow-exec", action="store_true", help=exec_help)
    p.add_argument(
        "--bare",
        action="store_true",
        help="install nothing else in either arm: 'does it beat no skill at all', "
        "rather than 'what does it add to the rest of this repo'",
    )
    p.set_defaults(fn=cmd_lift)

    p = common(
        sub.add_parser("holdout", help="write a sealed routing set outside the repo"), agent=False
    )
    p.add_argument(
        "--writer",
        default="claude",
        help="runner that writes the set (another model family is better)",
    )
    p.add_argument("--n", type=positive, default=8, help="cases per class (default 8)")
    p.add_argument("--rotate", action="store_true", help="replace an existing sealed set")
    p.add_argument("--timeout", type=positive, default=600)
    p.set_defaults(fn=cmd_holdout)

    p = common(
        sub.add_parser(
            "compare", help="gate an edit: committed version vs working tree, interleaved"
        )
    )
    p.add_argument("--trials", type=positive, default=TRIALS_ROUTE)
    p.add_argument("--lift-trials", type=positive, default=TRIALS_LIFT)
    p.add_argument("--threshold", type=float, default=TRIGGER_THRESHOLD)
    p.add_argument("--decoys", type=Path)
    p.add_argument("--max-decoys", type=positive, default=150)
    p.add_argument("--allow-exec", action="store_true", help=exec_help)
    p.set_defaults(fn=cmd_compare)

    p = common(
        sub.add_parser("status", help="what evidence exists, and whether it is still current"),
        agent=False,
    )
    p.add_argument(
        "--require",
        action="store_true",
        help="exit 1 unless every skill has current, passing evidence",
    )
    p.add_argument("--max-age-days", type=positive, default=EVIDENCE_MAX_AGE_DAYS)
    p.set_defaults(fn=cmd_status)

    args = ap.parse_args()
    args.root = args.root.resolve()
    sys.stdout.reconfigure(line_buffering=True)  # keep results in step with stderr progress
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
