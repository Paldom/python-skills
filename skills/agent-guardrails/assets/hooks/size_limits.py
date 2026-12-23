"""Length limits for Python files and functions, in lines. Ruff counts statements, not lines.

Only what is new or grew is reported, so an old long function may stay, or shrink. Used by
quality_gate.py and lint_edited_file.py. Stdlib only.
"""

from __future__ import annotations

import ast
import re

MAX_FILE_LINES = 500
MAX_FUNCTION_LINES = 60  # without blank lines and the docstring; tests are not limited
TEST = re.compile(r"(^|/)(tests?/|test_[^/]*$|[^/]*_test\.py$|conftest\.py$)")


def function_lengths(source: str) -> dict[str, int]:
    """Qualified name -> lines of code, for every function in the file."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}  # Ruff reports that
    lines = source.splitlines()
    found: dict[str, int] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            scope = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            name = f"{prefix}{child.name}" if scope else ""
            if scope and not isinstance(child, ast.ClassDef):
                text = lines[child.lineno - 1 : child.end_lineno]
                doc = len((ast.get_docstring(child, clean=False) or "").splitlines())
                found[name] = sum(1 for line in text if line.strip()) - doc
            visit(child, f"{name}." if scope else prefix)

    visit(tree, "")
    return found


def too_long(path: str, now: str, before: str) -> list[str]:
    """What in `now` is over a limit and longer than it was `before`."""
    out = []
    lines = len(now.splitlines())
    if lines > max(MAX_FILE_LINES, len(before.splitlines())):
        out.append(f"{path}: {lines} lines (limit {MAX_FILE_LINES}). Split it by topic.")
    if TEST.search(path):
        return out
    old = function_lengths(before)
    for name, length in function_lengths(now).items():
        if length > max(MAX_FUNCTION_LINES, old.get(name, 0)):
            out.append(
                f"{path}: {name}() has {length} lines (limit {MAX_FUNCTION_LINES}). Split it; move "
                "tables of data out of it."
            )
    return out
