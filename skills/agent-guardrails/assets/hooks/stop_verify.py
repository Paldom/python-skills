#!/usr/bin/env python3
"""Stop hook: the turn cannot end while the repository's own gate would refuse the change.

Exit 2 means "keep working". The agent gets MAX_ROUNDS fix rounds per turn; then the hook lets
go with a visible "NOT verified", because an unfixable failure would loop forever. Letting go
is not letting in: guard_bash.py still refuses the commit. `stop_hook_active` tells a retry
from a new turn; without a git repository there is no memory, so it is one round only.

A change that weakens the gate (a suppression, a raised limit, a deleted test) is sent back
once; after that the user sees it and decides at commit time. Checks: quality_gate.py.
"""

from __future__ import annotations

import json
import sys

sys.dont_write_bytecode = True  # a __pycache__ here would show up as a changed gate file
import quality_gate as gate  # noqa: E402 - after the line above on purpose

MAX_ROUNDS = 5
FIX = (
    "Fix the code: split the function, name the parts, handle the failing path. Do not raise a "
    "limit, suppress a finding or skip a test."
)


def say(message: str) -> int:
    print(json.dumps({"systemMessage": message}))  # stderr is not shown on exit 0
    return 0


def keep_working(message: str) -> int:
    sys.stderr.write(message)
    return 2


def subagent_running(payload: dict) -> bool:
    """The tree is half done while one writes, and its result wakes this session again."""
    tasks = payload.get("background_tasks") or []
    return any(t.get("type") == "subagent" and t.get("status") == "running" for t in tasks)


def open_turn(state: gate.State, session: str, again: bool) -> None:
    """Reset the round counter and the "already said" list where they do not carry over."""
    if state.data["session"] != session:
        state.data.update(session=session, told=[], rounds=0)
    if not again:
        state.data["rounds"] = 0


def on_red(state: gate.State, problems: str, undo: str, again: bool) -> int:
    rounds = state.data["rounds"]
    more = rounds < MAX_ROUNDS if state.path else not again
    if not more:
        return say(
            f"stop-verify: still red after {rounds or 1} fix round(s), NOT verified. "
            f"The agent cannot commit it like this.\n{problems}"
        )
    state.save(rounds=rounds + 1)
    return keep_working(
        f"The quality gate is red - the work is not done.\n\n{problems}\n\n{FIX}\n{undo}"
    )


def on_weaker(root: str, state: gate.State) -> tuple[list[str], str]:
    """Everything the change took from the gate, and the message for what is new in it."""
    taken = gate.taken_away(root, gate.working_tree(root))
    fresh = [line for line in taken if line not in state.data["told"]]
    state.save(told=[*state.data["told"], *fresh])
    if not fresh:
        return taken, ""
    return taken, (
        f"You changed what the gate checks:\n{gate.bullets(fresh)}\nUndo it and fix the code "
        "instead. If the user asked for exactly this, leave it and say so: committing it needs "
        "their approval."
    )


def verify(root: str, state: gate.State, again: bool) -> int:
    problems = unfinished = ""
    try:
        problems = gate.judge(root, state)
    except gate.NotFinished as error:
        unfinished = str(error)
    taken, undo = on_weaker(root, state)
    if problems:
        return on_red(state, problems, undo, again)
    if undo:
        return keep_working(undo)
    if unfinished:
        return say(f"stop-verify: could not finish ({unfinished}) - NOT verified")
    if again and taken:
        return say(
            "stop-verify: checks pass, but the gate itself was changed. Review before you "
            f"approve a commit:\n{gate.bullets(taken)}"
        )
    return 0


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    if subagent_running(payload):
        return 0
    root = gate.find_root(payload)
    state = gate.State(root)
    again = bool(payload.get("stop_hook_active"))
    open_turn(state, payload.get("session_id", ""), again)
    tree = gate.working_tree(root)
    if tree and tree == gate.git(root, "rev-parse", "HEAD^{tree}"):
        return 0  # nothing uncommitted
    try:
        return verify(root, state, again)
    except Exception as error:  # a crash here would let the turn end without a word
        return say(f"stop-verify: the gate itself failed ({error!r}) - NOT verified")


if __name__ == "__main__":
    sys.exit(main())
