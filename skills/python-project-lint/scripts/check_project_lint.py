#!/usr/bin/env python3
"""Read-only checker for project-level lint config (deptry, import-linter).

Usage:
    python3 check_project_lint.py [--root PATH]

Output, one finding per line on stderr:
    ERROR <where>: <message>
    WARN  <where>: <message>

Exit codes: 0 = clean (warnings allowed), 1 = errors,
2 = environment/usage problem (Python < 3.11, missing pyproject.toml).
"""

from __future__ import annotations

import argparse
import configparser
import re
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    print("ERROR environment: Python 3.11+ required (tomllib)", file=sys.stderr)
    sys.exit(2)

TOOLS = ("deptry", "import-linter")
findings: list[tuple[str, str, str]] = []


def dev_requirements(pyproject: dict) -> list[str]:
    """What a plain `uv sync` / `uv run` installs: dependencies and the default groups.

    An extra or another group is not installed unless it is named, so a tool declared only
    there is missing when CI runs `uv run deptry`.
    """
    project = pyproject.get("project", {})
    uv = pyproject.get("tool", {}).get("uv", {})
    groups = pyproject.get("dependency-groups") or {}
    default = uv.get("default-groups", ["dev"])
    names = list(groups) if default == "all" else [n for n in default if n in groups]
    reqs = [*(project.get("dependencies") or []), *(uv.get("dev-dependencies") or [])]
    seen: set[str] = set()
    while names:
        name = names.pop()
        if name in seen:
            continue
        seen.add(name)
        for dep in groups.get(name) or []:
            if isinstance(dep, dict):  # {include-group = "lint"}
                names.append(str(dep.get("include-group")))
            else:
                reqs.append(dep)
    return [r for r in reqs if isinstance(r, str)]


def check_pins(reqs: list[str]) -> set[str]:
    present: set[str] = set()
    for req in reqs:
        name = re.split(r"[\s\[<>=!~;]", req.strip(), maxsplit=1)[0].lower().replace("_", "-")
        if name in TOOLS:
            present.add(name)
            if not re.search(r"==\s*\d[\w.]*$", req.split(";", 1)[0].strip()):
                findings.append(
                    ("WARN ", "pyproject.toml", f"{name} is not pinned exactly ({req!r})")
                )
    return present


def check_importlinter(root: Path, cfg: dict, src_text: str) -> None:
    where = "pyproject.toml"
    if not isinstance(cfg, dict) or not isinstance(cfg.get("contracts") or [], list):
        findings.append(
            ("ERROR", where, "[tool.importlinter] is not a table with a contracts list")
        )
        return
    roots = [cfg["root_package"]] if cfg.get("root_package") else cfg.get("root_packages") or []
    if not roots:
        findings.append(("ERROR", where, "[tool.importlinter] has no root_package"))
    for pkg in roots:
        rel = Path(*str(pkg).split("."))
        if not any((root / base / rel).exists() for base in ("src", ".")):
            findings.append(
                (
                    "WARN ",
                    where,
                    f"root_package {pkg!r} not found under src/ or . - is it importable?",
                )
            )
    contracts = cfg.get("contracts") or []
    if not contracts:
        findings.append(("ERROR", where, "[tool.importlinter] defines no contracts"))
    for contract in contracts:
        if not isinstance(contract, dict):
            findings.append(("ERROR", where, f"contract {contract!r} is not a table"))
            continue
        name = contract.get("name", "<unnamed>")
        if not contract.get("type"):
            findings.append(("ERROR", where, f"contract {name!r} has no type"))
        for entry in contract.get("ignore_imports") or []:
            line = next((ln for ln in src_text.splitlines() if str(entry) in ln), "")
            if "#" not in line.split(str(entry), 1)[-1]:
                findings.append(
                    (
                        "WARN ",
                        where,
                        f"contract {name!r}: ignore_imports entry {entry!r} has no reason comment",
                    )
                )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=Path.cwd(), help="repo root (default: cwd)")
    root = ap.parse_args().root.resolve()
    path = root / "pyproject.toml"
    if not path.is_file():
        print(
            f"ERROR {path}: not found - run from (or --root to) the package repo", file=sys.stderr
        )
        return 2
    try:
        text = path.read_text(encoding="utf-8")
        pyproject = tomllib.loads(text)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        print(f"ERROR pyproject.toml: cannot parse: {exc}", file=sys.stderr)
        return 2

    tool = pyproject.get("tool", {})
    present = check_pins(dev_requirements(pyproject))
    ini = "".join(
        (root / n).read_text(encoding="utf-8", errors="replace")
        for n in (".importlinter", "setup.cfg")
        if (root / n).is_file()
    )
    has_il = "importlinter" in tool or "[importlinter" in ini

    if not present and not has_il and "deptry" not in tool:
        findings.append(
            ("ERROR", "pyproject.toml", "no project-level check: neither deptry nor import-linter")
        )
    if "deptry" in tool and "deptry" not in present:
        findings.append(
            (
                "ERROR",
                "pyproject.toml",
                "[tool.deptry] present but deptry is not in the dev group (or another default group) - `uv run deptry` will not find it",
            )
        )
    if has_il and "import-linter" not in present:
        findings.append(
            (
                "ERROR",
                "pyproject.toml",
                "contracts present but import-linter is not in the dev group (or another default group) - `uv run lint-imports` will not find it",
            )
        )
    if "importlinter" in tool:
        check_importlinter(root, tool["importlinter"], text)
    elif has_il:
        # .importlinter / setup.cfg: sections [importlinter] and [importlinter:contract:<id>].
        ini_cfg = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            ini_cfg.read_string(ini)
        except configparser.Error:
            findings.append(("ERROR", "import-linter config", "cannot parse the INI config"))
        else:
            main_sec = ini_cfg["importlinter"] if ini_cfg.has_section("importlinter") else {}
            cfg = {
                "root_package": main_sec.get("root_package"),
                "root_packages": (main_sec.get("root_packages") or "").split(),
                "contracts": [
                    {
                        "name": ini_cfg[sec].get("name", sec),
                        "type": ini_cfg[sec].get("type"),
                        "ignore_imports": [
                            ln.split("#", 1)[0].strip()
                            for ln in (ini_cfg[sec].get("ignore_imports") or "").splitlines()
                            if ln.strip()
                        ],
                    }
                    for sec in ini_cfg.sections()
                    if sec.startswith("importlinter:contract:")
                ],
            }
            check_importlinter(root, cfg, ini)
    if "import-linter" in present and not has_il:
        findings.append(("ERROR", "pyproject.toml", "import-linter installed but no contracts"))

    n_err = sum(level == "ERROR" for level, _, _ in findings)
    for level, where, msg in findings:
        print(f"{level} {where}: {msg}", file=sys.stderr)
    print(f"{'FAIL' if n_err else 'OK'}: {n_err} error(s), {len(findings) - n_err} warning(s)")
    return 1 if n_err else 0


if __name__ == "__main__":
    sys.exit(main())
