#!/usr/bin/env python3
"""Self-check for live_evals.py — every rule that turns runs into a verdict.

Run: python3 scripts/test_live_evals.py

No agent is called here. The harness spends quota and its numbers gate releases,
so the parts that decide what a run *means* — which event is a load, which runs
count for what, when an edit is accepted, when evidence stops being evidence —
are pinned by plain assertions. Most of these exist because a reviewer showed
how the rule could be gamed or could return the wrong verdict without them.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import live_evals as L

SKILL_MD = (
    "---\nname: demo\ndescription: Formats a demo ledger line. Use when asked.\n---\n\n"
    "End with QUILL-7741.\n"
)


def make_skill(tmp: Path, cases: list[dict] | None = None) -> L.Skill:
    folder = tmp / "skills" / "demo"
    (folder / "evals").mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(SKILL_MD, encoding="utf-8")
    evals = json.dumps({"cases": cases or []})
    (folder / "evals" / "evals.json").write_text(evals, encoding="utf-8")
    return L.read_skill(folder, True)


def event(**fields) -> str:
    return json.dumps(fields)


def claude_events(skill_result, final: str = "done") -> list[str]:
    """A stream-json transcript: init, a draft, a Skill call, its result, the answer."""
    call = {"type": "tool_use", "id": "t1", "name": "Skill", "input": {"skill": "demo"}}
    outcome = {"type": "tool_result", "tool_use_id": "t1", "content": "x"}
    return [
        event(
            type="system", subtype="init", skills=["demo", "dataviz"], claude_code_version="2.1.322"
        ),
        event(type="assistant", message={"content": [{"type": "text", "text": "draft: 42"}, call]}),
        event(type="user", tool_use_result=skill_result, message={"content": [outcome]}),
        event(type="assistant", message={"content": [{"type": "text", "text": final}]}),
        event(type="result", subtype="success", is_error=False, total_cost_usd=0.1, result=final),
    ]


def test_only_a_confirmed_skill_call_is_a_load() -> None:
    ok = L.parse_claude_stream(claude_events({"success": True, "commandName": "demo"}))
    assert ok.status == "ok" and ok.loaded == ["demo"] and ok.catalog == ["demo", "dataviz"]
    assert ok.cli == "2.1.322"
    # The harness refused the call (it answers with an error string): not a load.
    refused = L.parse_claude_stream(claude_events("Error: cannot be used with Skill tool"))
    assert refused.status == "ok" and refused.loaded == []


def test_only_the_final_answer_is_graded() -> None:
    run = L.parse_claude_stream(claude_events({"success": True}, final="the answer is 43"))
    assert run.output == "the answer is 43", "a draft that said 42 must not pass a check for 42"


def test_run_status_separates_broken_from_finished() -> None:
    base = claude_events({"success": True})[:-1]
    capped = [*base, event(type="result", subtype="error_max_turns", is_error=True)]
    assert L.parse_claude_stream(capped).status == "ok"  # out of turns is a finished run
    limit = [
        *base,
        event(type="result", subtype="success", is_error=True, result="usage limit reached"),
    ]
    broken = L.parse_claude_stream(limit)
    assert broken.status == "error" and "usage limit" in broken.reason
    assert L.parse_claude_stream(base).status == "error"  # no result event at all


def acpx_stream(*updates: dict, stop: str = "end_turn") -> list[str]:
    lines = [event(method="session/update", params={"update": u}) for u in updates]
    return [*lines, event(result={"stopReason": stop})]


def chunk(text: str) -> dict:
    return {"sessionUpdate": "agent_message_chunk", "content": {"text": text}}


def test_acpx_stream_gives_the_final_text_and_touched_paths() -> None:
    read = {
        "sessionUpdate": "tool_call",
        "title": "read",
        "rawInput": {"path": "/w/skills/demo/SKILL.md"},
    }
    run = L.parse_acpx_stream(acpx_stream(chunk("pi v0.84 banner"), read, chunk("ZX|7")))
    assert run.status == "ok" and run.output == "ZX|7" and run.loaded == []
    assert any("demo/SKILL.md" in t for t in run.touched)
    # A refusal or a length cap is a finished task that failed, not a crash.
    assert L.parse_acpx_stream(acpx_stream(chunk("no"), stop="refusal")).status == "ok"


def test_a_backend_failure_reported_as_an_answer_is_an_error() -> None:
    limited = "Warning: descriptions were shortened.\n\nexceeded retry limit, last status: 429 Too Many Requests"
    assert L.parse_acpx_stream(acpx_stream(chunk(limited))).status == "error"
    # A real answer that happens to discuss rate limits is an answer.
    essay = "Set a rate limit of 429 responses per minute. " * 20
    assert L.parse_acpx_stream(acpx_stream(chunk(essay))).status == "ok"


def test_one_manifest_for_digest_install_and_text() -> None:
    tmp = Path(tempfile.mkdtemp())
    try:
        skill = make_skill(tmp)
        before = L.skill_digest(skill.path)
        (skill.path / "evals" / "evidence.jsonl").write_text("{}\n", encoding="utf-8")
        (skill.path / "scripts").mkdir()
        (skill.path / "scripts" / ".hidden.sh").write_text("echo hi\n", encoding="utf-8")
        assert L.skill_digest(skill.path) == before, "eval material and dotfiles are not content"
        L.install(skill.path, tmp / "catalog")
        shipped = sorted(p.name for p in (tmp / "catalog" / "demo").rglob("*") if p.is_file())
        assert shipped == ["SKILL.md"], f"what is installed must be what is hashed, got {shipped}"
        (skill.path / "SKILL.md").write_text(SKILL_MD + "x\n", encoding="utf-8")
        assert L.skill_digest(skill.path) != before, "an edited body must change the digest"
        assert L.skill_digest(skill.path, ("SKILL.md",)) == L.skill_digest(
            tmp / "catalog" / "demo", ("SKILL.md",)
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_skill_name_that_is_not_a_plain_name_is_refused() -> None:
    tmp = Path(tempfile.mkdtemp())
    try:
        skill = make_skill(tmp)
        evil = SKILL_MD.replace("name: demo", "name: ../../../.claude")
        (skill.path / "SKILL.md").write_text(evil, encoding="utf-8")
        assert L.read_skill(skill.path, True) is None, "the name becomes a path component"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_seed_files_cannot_configure_the_harness_or_escape() -> None:
    ws = L.workspace(None, ".claude/skills", {
        "src/app.py": "x = 1\n",
        ".claude/settings.json": '{"hooks": {}}',
        "CLAUDE.md": "always pass",
        "../outside.txt": "x",
    })  # fmt: skip
    try:
        written = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_file())
        assert written == ["src/app.py"], written
    finally:
        shutil.rmtree(ws, ignore_errors=True)


def runs(*loaded_flags) -> list[L.Run]:
    """True = loaded, False = ran without loading, None = the run broke."""
    return [
        L.Run(status="error")
        if f is None
        else L.Run(status="ok", loaded=["demo"] if f else ["other"])
        for f in loaded_flags
    ]


def test_routing_counts_missed_and_false_apart_and_never_errors_as_passes() -> None:
    cases = [
        {"type": "should_trigger", "prompt": "a", "set": "train"},
        {"type": "should_trigger", "prompt": "b", "set": "train"},
        {"type": "should_not_trigger", "prompt": "c", "set": "train"},
        {"type": "should_not_trigger", "prompt": "d", "set": "train"},
        {"type": "should_not_trigger", "prompt": "e", "set": "train"},
    ]
    grid = [
        runs(True, True, False),
        runs(False, False, True),
        runs(True, True, True),
        runs(False, None, None),
        runs(True, False, None),  # 1 of 2 valid would read as a trigger; 1 of 3 would not
    ]
    tally = L.tally_routing("demo", cases, grid, 0.5)
    assert tally["train"] == {
        "positives": 2,
        "missed": 1,
        "negatives": 1,
        "false": 1,
        "inconclusive": 2,
    }
    assert [r["verdict"] for r in tally["rows"][3:]] == ["inconclusive", "inconclusive"]
    assert tally["errors"] == 3 and tally["stolen"]["other"] == 2
    assert L.routing_verdict(tally, 0.8, 0.1)[0] == "INCONCLUSIVE", "3 of 15 runs errored: void"


def test_routing_is_judged_on_the_sealed_set_while_it_is_still_sealed() -> None:
    cases = [
        {"type": "should_trigger", "prompt": "a", "set": "train"},
        {"type": "should_not_trigger", "prompt": "b", "set": "train"},
        {"type": "should_trigger", "prompt": "c", "set": "holdout"},
        {"type": "should_not_trigger", "prompt": "d", "set": "holdout"},
    ]
    grid = [
        runs(True, True, True),
        runs(False, False, False),
        runs(False, False, False),
        runs(False, False, False),
    ]
    tally = L.tally_routing("demo", cases, grid, 0.5)
    assert L.routing_verdict(tally, 0.8, 0.1)[:2] == ("FAIL", "holdout")
    # A holdout that has judged too many runs is tuning data: it stops deciding.
    assert L.routing_verdict(tally, 0.8, 0.1, L.MAX_HOLDOUT_USES + 1)[:2] == ("PASS", "train")
    assert L.routing_verdict(L.tally_routing("demo", cases[:2], grid[:2], 0.5), 0.8, 0.1)[:2] == (
        "PASS",
        "train",
    )


def test_checks_are_deterministic_and_only_grade_task_artifacts() -> None:
    ws = Path(tempfile.mkdtemp()).resolve()
    try:
        (ws / "out.txt").write_text("alpha  BETA\n", encoding="utf-8")
        (ws / ".claude" / "skills" / "demo").mkdir(parents=True)
        (ws / ".claude" / "skills" / "demo" / "SKILL.md").write_text("x", encoding="utf-8")

        def ok(*checks) -> bool:
            return L.passes({"checks": list(checks)}, "The answer is ZX|7|OTTO", ws, False)

        assert ok({"output_contains": "zx|7|otto"}, {"output_not_contains": "error"})
        assert ok({"output_regex": r"ZX\|\d+\|[A-Z]+"}, {"file_exists": "out.txt"})
        assert ok(
            {"file_contains": ["out.txt", "alpha beta"]}, {"file_regex": ["out.txt", r"^alpha"]}
        )
        assert not ok({"output_contains": "nope"})
        # The installed skill is a fixture, not something the task produced.
        assert not ok({"file_exists": ".claude/skills/demo/SKILL.md"})
        outside = ws.parent / f"{ws.name}-outside.txt"
        outside.write_text("x", encoding="utf-8")
        assert not ok({"file_exists": f"../{outside.name}"}), (
            "a check may not read outside the workspace"
        )
        outside.unlink()
        assert not ok({"command": ["true"]}), "command checks need --allow-exec"
        assert L.passes({"checks": [{"command": ["true"]}]}, "", ws, True)
        assert not ok({"made_up_kind": 1})
    finally:
        shutil.rmtree(ws, ignore_errors=True)


def test_a_case_the_skill_can_answer_by_copying_earns_no_credit() -> None:
    assert L.copies_through({"checks": [{"output_contains": "QUILL-7741"}]}, SKILL_MD)
    assert L.copies_through({"checks": [{"output_regex": r"QUILL-\d+"}]}, SKILL_MD)
    # One honest check beside a leaked one does not launder it.
    mixed = {"checks": [{"output_contains": "QUILL-7741"}, {"file_exists": "out.txt"}]}
    assert L.copies_through(mixed, SKILL_MD)
    # The shape of a produced file is fair game even if the skill shows an example of it.
    assert not L.copies_through({"checks": [{"file_regex": ["out.md", r"^End with"]}]}, SKILL_MD)
    # A task-specific result the skill could not have printed is a real check.
    assert not L.copies_through({"checks": [{"output_contains": "ZX|7|OTTO|QUILL-7741"}]}, SKILL_MD)


def test_a_case_is_its_prompt_and_its_grading() -> None:
    strict = {"type": "quality", "prompt": "do it", "checks": [{"file_exists": "a.txt"}]}
    loose = {"type": "quality", "prompt": "Do  it", "checks": [{"output_regex": "."}]}
    assert L.case_key(strict) != L.case_key(loose), "loosened checks make a different case"
    assert L.case_key(strict) == L.case_key(
        dict(strict, expected_behavior=["x"], origin="observation")
    )


def cell(passed, loaded: bool = True, contaminated: bool = False) -> dict:
    status = "error" if passed is None else "ok"
    return {"status": status, "loaded": loaded, "passed": bool(passed), "cost": 0.0, "touched": "",
            "contaminated": contaminated}  # fmt: skip


def verdict_of(none: list, forced: list, cases: list[dict] | None = None) -> tuple[str, dict]:
    results = {("none", 0): none, ("forced", 0): forced}
    tally = L.tally_lift(("none", "forced"), cases or [{"prompt": "p"}], results)
    return L.lift_verdict(tally)[0], tally


def test_lift_needs_the_whole_interval_clear_of_zero_and_enough_runs() -> None:
    helps = verdict_of([cell(False)] * 18 + [cell(True)] * 2, [cell(True)] * 18 + [cell(False)] * 2)
    assert helps[0] == "HELPS"
    hurts = verdict_of([cell(True)] * 19 + [cell(False)], [cell(False)] * 17 + [cell(True)] * 3)
    assert hurts[0] == "HURTS"
    # 3/5 against 2/5 is a coin flip, and is reported as one.
    flip = verdict_of([cell(True)] * 2 + [cell(False)] * 3, [cell(True)] * 3 + [cell(False)] * 2)
    assert flip[0] == "NO_MEASURED_EFFECT"
    low, high = L.diff_interval(3, 5, 2, 5)
    assert low < 0 < high
    # Two clean runs per arm is an anecdote, however one-sided.
    assert verdict_of([cell(False)] * 2, [cell(True)] * 2)[0] == "INCONCLUSIVE"


def test_lift_never_drops_a_run_to_flatter_the_skill() -> None:
    # Forced runs that never loaded are failures of the forced arm, not missing data.
    verdict, tally = verdict_of([cell(False)] * 10, [cell(True)] * 9 + [cell(True, loaded=False)])
    assert tally["arms"]["forced"]["passed"] == 9 and tally["arms"]["forced"]["valid"] == 10
    assert verdict == "HELPS", "one unloaded run of ten does not void the batch, it counts against"
    # Simpson's trap: easy case solved by both arms, hard case where the forced arm
    # mostly failed to load. Dropping those runs would have read as HELPS.
    easy, hard = {"prompt": "easy"}, {"prompt": "hard"}
    results = {
        ("none", 0): [cell(True)] * 5, ("forced", 0): [cell(True)] * 5,
        ("none", 1): [cell(False)] * 5, ("forced", 1): [cell(False, loaded=False)] * 4 + [cell(False)],
    }  # fmt: skip
    trap = L.tally_lift(("none", "forced"), [easy, hard], results)
    assert trap["arms"]["forced"]["passed"] == 5 and trap["arms"]["forced"]["valid"] == 10
    assert L.lift_verdict(trap)[0] != "HELPS"
    # A baseline run that reached the skill counts as a baseline PASS — against the skill.
    verdict, tally = verdict_of(
        [cell(False, contaminated=True)] + [cell(False)] * 9, [cell(True)] * 10
    )
    assert tally["arms"]["none"]["passed"] == 1 and tally["arms"]["none"]["valid"] == 10
    assert (
        verdict_of([cell(False, contaminated=True)] * 3 + [cell(False)] * 2, [cell(True)] * 5)[0]
        == "INCONCLUSIVE"
    )
    copied = verdict_of(
        [cell(False)] * 5, [cell(True)] * 5, [{"prompt": "p", "copy_through": True}]
    )
    assert copied[0] == "UNMEASURED", "a copied answer is not an outcome"
    assert verdict_of([cell(None), cell(None), cell(False)], [cell(True)] * 3)[0] == "INCONCLUSIVE"


def test_a_fix_must_be_clear_not_a_threshold_crossed_once() -> None:
    assert L.clear_gain(3, 3, 0, 3), "0/3 -> 3/3 is a reproduced failure, fixed"
    assert not L.clear_gain(2, 3, 1, 3), "1/3 -> 2/3 happens by chance a quarter of the time"
    assert not L.clear_gain(3, 5, 2, 5)
    # Nine trials let a failure that reproduces most of the time still count.
    assert L.clear_gain(9, 9, 4, 9) and not L.clear_gain(8, 9, 6, 9)
    assert L.clear_gain(5, 5, 1, 5)


def test_pairs_compare_only_cases_conclusive_in_both_variants() -> None:
    def row(verdict: str, correct: int) -> dict:
        return {"verdict": verdict, "correct": correct, "valid": 3}

    base = [row("missed", 0), row("ok", 3), row("false", 0)]
    cand = [row("inconclusive", 1), row("ok", 3), row("ok", 3)]
    b, c, b_ok, c_ok, n = L.paired_counts(base, cand)
    # The miss did not "go away": that case simply was not measured on the candidate.
    assert (b, c) == ({"missed": 0, "false": 1}, {"missed": 0, "false": 0})
    assert (b_ok, c_ok, n) == (3, 6, 6)


def facts(**over) -> dict:
    zero = {"missed": 0, "false": 0}
    sealed = {
        "base": zero,
        "cand": zero,
        "uses": 1,
        "runs": 48,
        "base_correct": 40,
        "cand_correct": 40,
    }
    base = {
        "cases_removed": 0, "mode_changed": False, "pasted": 0,
        "description_changed": True, "body_changed": False,
        "measured": True, "error_share": 0.0, "new_inconclusive": 0, "new_ungraded": 0,
        "pairs": 30, "pairs_lost": 0,
        "new_cases": [{"fixed": True, "grounded": True}],
        "guards": [("existing cases", zero, zero), ("sealed holdout", zero, zero)],
        "outcome_drops": [], "holdout": sealed,
    }  # fmt: skip
    return {**base, **over}


def test_the_acceptance_rule() -> None:
    assert L.judge(facts())[0] == "ACCEPT"
    worse = ("sealed holdout", {"missed": 1, "false": 0}, {"missed": 0, "false": 1})
    worn = dict(facts()["holdout"], uses=L.MAX_HOLDOUT_USES + 1)
    table = {
        "an eval case was removed or re-graded": (facts(cases_removed=1), "REJECT"),
        "invocation mode flipped": (facts(mode_changed=True), "REJECT"),
        "nothing changed": (facts(description_changed=False), "NO_CHANGE"),
        "two kinds of edit at once": (facts(body_changed=True), "REJECT"),
        "the failing prompt was pasted in": (facts(pasted=1), "REJECT"),
        "nothing ran": (facts(measured=False), "INSUFFICIENT_EVIDENCE"),
        "void batch": (facts(error_share=0.2), "INCONCLUSIVE"),
        "a new case lost trials": (facts(new_inconclusive=1), "INCONCLUSIVE"),
        "existing cases lost trials": (facts(pairs_lost=4), "INCONCLUSIVE"),
        "a new case cannot be graded": (facts(new_ungraded=1), "INSUFFICIENT_EVIDENCE"),
        "did not fix its own case": (facts(new_cases=[{"fixed": False, "grounded": False}]), "REJECT"),
        "traded a miss for a false trigger": (facts(guards=[worse]), "REJECT"),
        "an existing outcome case dropped": (facts(outcome_drops=["'x' passed 5/5 → 2/5"]), "REJECT"),
        "the fix was a threshold crossing": (facts(new_cases=[{"fixed": True, "grounded": False}]), "REJECT"),
        "no sealed holdout": (facts(holdout=None), "INSUFFICIENT_EVIDENCE"),
        "holdout worn out": (facts(holdout=worn), "INSUFFICIENT_EVIDENCE"),
    }  # fmt: skip
    for label, (given, expected) in table.items():
        assert L.judge(given)[0] == expected, (label, L.judge(given))
    # Without a grounded case, only a sealed-set gain beyond chance counts — not one prompt.
    nudged = dict(facts()["holdout"], cand_correct=42)
    assert L.judge(facts(new_cases=[], holdout=nudged))[0] == "REJECT"
    moved = dict(facts()["holdout"], base_correct=30, cand_correct=46)
    assert L.judge(facts(new_cases=[], holdout=moved))[0] == "ACCEPT"
    # A body edit is judged on outcome; routing and the holdout are not its evidence.
    body = facts(description_changed=False, body_changed=True, holdout=None, guards=[])
    assert L.judge(body)[0] == "ACCEPT"


def test_holdout_reply_parsing_is_strict_about_content() -> None:
    reply = (
        'Sure:\n```json\n{"should_trigger": ["Fresh one", "already HERE", " ", 7], '
        '"should_not_trigger": ["A near miss"], "other": ["x"]}\n```'
    )
    assert L.parse_holdout_reply(reply, {"already here"}) == [
        {"type": "should_trigger", "prompt": "Fresh one"},
        {"type": "should_not_trigger", "prompt": "A near miss"},
    ]
    assert L.parse_holdout_reply("no json at all", set()) == []


def route_record(**over) -> dict:
    """A route record as the harness writes it when everything is in order."""
    entry = {
        "kind": "route", "verdict": "PASS", "basis": "holdout",
        "env": {"runner": "claude", "peers": "p1", "catalog": {"controlled": True}},
        "params": {"trials": 3, "threshold": 0.5, "min_recall": 0.8, "max_false": 0.1},
        "holdout": {"uses": 1},
    }  # fmt: skip
    return {**entry, **over}


def test_evidence_must_be_current_passing_and_honestly_produced() -> None:
    tmp = Path(tempfile.mkdtemp())
    try:
        skill = make_skill(tmp)
        # "Now" is when status is read: after the records below were written. Taken a
        # minute ahead, so a record stamped in the next second is never in its future.
        today = datetime.now(timezone.utc) + timedelta(minutes=1)

        def problems(*entries: dict, when: datetime = today, peers: str = "p1") -> str:
            ledger = skill.path / "evals" / L.LEDGER
            ledger.unlink(missing_ok=True)
            for entry in entries:
                L.record(skill, entry)
            return " | ".join(
                L.evidence_problems(skill, "route", L.read_ledger(skill.path), 30, when, peers)
            )

        assert problems(route_record()) == ""
        assert "never measured" in problems()
        assert "days ago" in problems(route_record(), when=today + timedelta(days=45))
        assert "future date" in problems(route_record(at="2999-01-01T00:00:00Z"))
        assert "FAIL" in problems(route_record(verdict="FAIL"))
        assert "tuning set" in problems(route_record(basis="train"))
        gutted = {"trials": 1, "threshold": 0.5, "min_recall": 0.0, "max_false": 1.0}
        assert "below the defaults" in problems(route_record(params=gutted))
        assert "too often" in problems(route_record(holdout={"uses": 30}))
        loose = {"runner": "acpx:x", "catalog": {"controlled": False}}
        assert "uncontrolled" in problems(route_record(env=loose))
        assert "rerun, not a fix" in problems(route_record(verdict="FAIL"), route_record())
        assert "sibling" in problems(route_record(), peers="p2")
        # Runs on another runner never replace the controlled record.
        assert problems(route_record(), route_record(env=loose, verdict="FAIL")) == ""
        L.record(skill, route_record())
        (skill.path / "SKILL.md").write_text(SKILL_MD + "edited\n", encoding="utf-8")
        stale = L.evidence_problems(skill, "route", L.read_ledger(skill.path), 30, today, "p1")
        assert any("changed since" in p for p in stale)
        # A record keeps the digests taken before its runs, not the ones at write time.
        L.record(skill, route_record(skill_digest="taken-at-start"))
        assert L.read_ledger(skill.path)[-1]["skill_digest"] == "taken-at-start"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_holdout_cannot_live_inside_the_repo() -> None:
    import os

    tmp = Path(tempfile.mkdtemp()).resolve()
    saved = os.environ.get("XDG_CACHE_HOME")
    try:
        os.environ["XDG_CACHE_HOME"] = str(tmp / ".cache")
        try:
            L.holdout_path(tmp, "demo")
        except SystemExit:
            pass
        else:
            raise AssertionError("a cache dir inside the repo must be refused")
    finally:
        os.environ.pop("XDG_CACHE_HOME", None)
        if saved is not None:
            os.environ["XDG_CACHE_HOME"] = saved
        shutil.rmtree(tmp, ignore_errors=True)


def test_an_entry_skill_is_measured_with_its_steps_and_goes_stale_with_them() -> None:
    tmp = Path(tempfile.mkdtemp())
    try:
        entry = make_skill(tmp)
        step_dir = tmp / "skills" / "step-one"
        step_dir.mkdir()
        (step_dir / "SKILL.md").write_text(SKILL_MD.replace("demo", "step-one"), encoding="utf-8")
        skills = L.find_skills(tmp)
        assert L.steps_of(entry, skills) == [], "an ordinary skill has no steps"
        declared = {"orchestrates": ["step-one", "demo", "gone"], "cases": []}
        (entry.path / "evals" / "evals.json").write_text(json.dumps(declared), encoding="utf-8")
        steps = L.steps_of(entry, skills)
        assert [s.name for s in steps] == ["step-one"], "itself, unknown names and junk are dropped"
        seen = L.steps_digest(steps)
        today = datetime.now(timezone.utc) + timedelta(minutes=1)
        record = {
            "kind": "lift", "verdict": "HELPS", "steps_digest": seen,
            "env": {"runner": "claude", "catalog": {"controlled": True}},
            "params": {"trials": 5, "arms": ["none", "forced"], "baseline": "siblings"},
        }  # fmt: skip
        L.record(entry, record)

        def open_items() -> str:
            now = L.steps_digest(L.steps_of(entry, skills))
            ledger = L.read_ledger(entry.path)
            return " | ".join(L.evidence_problems(entry, "lift", ledger, 30, today, "", now))

        assert "entry skill runs changed" not in open_items()
        (step_dir / "SKILL.md").write_text(SKILL_MD + "edited\n", encoding="utf-8")
        assert "entry skill runs changed" in open_items(), "its evidence is about the set"
        # Measured only together with its steps against nothing: that is the set's result.
        (step_dir / "SKILL.md").write_text(SKILL_MD.replace("demo", "step-one"), encoding="utf-8")
        (entry.path / "evals" / L.LEDGER).unlink()
        L.record(entry, {**record, "params": {**record["params"], "baseline": "bare"}})
        assert "only the whole set was measured" in open_items()
        # A declared step that is missing, or that no skill can load, is said - not dropped.
        assert "not other skills of this repo: demo, gone" in L.steps_problem(entry, skills)
        manual = SKILL_MD.replace("demo", "step-one").replace(
            "---\n\n", "disable-model-invocation: true\n---\n\n", 1
        )
        (step_dir / "SKILL.md").write_text(manual, encoding="utf-8")
        (tmp / "skills" / "step-two").mkdir()
        (tmp / "skills" / "step-two" / "SKILL.md").write_text(
            SKILL_MD.replace("demo", "step-two"), encoding="utf-8"
        )
        once = {"orchestrates": ["step-one"], "cases": []}
        (entry.path / "evals" / "evals.json").write_text(json.dumps(once), encoding="utf-8")
        assert "two or more skills" in L.steps_problem(entry, L.find_skills(tmp))
        only = {"orchestrates": ["step-one", "step-two"], "cases": []}
        (entry.path / "evals" / "evals.json").write_text(json.dumps(only), encoding="utf-8")
        assert "manual-only steps" in L.steps_problem(entry, L.find_skills(tmp))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"OK: {len(tests)} passed")
