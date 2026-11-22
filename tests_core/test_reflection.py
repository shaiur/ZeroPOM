"""Reflection agent (catalog gaps, bounded summary, skill proposal) and learning metrics.

Mock LLM only, no network. Every file output goes to tmp_path; the real feedback/, skills/,
reports/ and plans/ folders are only read.
"""

import json
import re
import shutil
import urllib.request
from pathlib import Path

import pytest

from agents import llm, metrics, reflection_agent
from agents.reflection_agent import (
    MAX_SUMMARY_CHARS,
    catalog_gaps,
    current_batch,
    gap_actions,
    gap_key,
    read_feedback,
    render_catalog_gaps,
    skill_violations,
    summarize,
)
from engine.catalog import ACTIONS

PROJECT = Path(__file__).resolve().parent.parent
REAL_FEEDBACK = PROJECT / "feedback" / "feedback.jsonl"
REAL_SKILL = PROJECT / "skills" / "generator_skill.md"
MOCK_V2 = PROJECT / "agents" / "mock_responses" / "reflection" / "skill_v1.md"


@pytest.fixture(autouse=True)
def offline_mock_mode(monkeypatch, tmp_path):
    """Mock backend, no settings from the developer's real .env, and a network that raises."""
    monkeypatch.setenv("ZEROPOM_LLM", "mock")
    monkeypatch.setattr(llm, "ENV_FILE", tmp_path / "no-such.env")

    def no_network(request, timeout=None):
        raise AssertionError("tests must never touch the network")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)


def v1_skill(folder: Path) -> Path:
    """The committed skill text under a 'skill_version: 1' header, in folder/skills/."""
    lines = REAL_SKILL.read_text(encoding="utf-8").splitlines()
    path = folder / "skills" / "generator_skill.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(["skill_version: 1", *lines[1:]]) + "\n", encoding="utf-8")
    return path


def workspace(tmp_path: Path) -> dict:
    """A copy of the real feedback and a v1 skill, with history and reports folders, all in tmp_path."""
    feedback = tmp_path / "feedback" / "feedback.jsonl"
    feedback.parent.mkdir(parents=True)
    shutil.copyfile(REAL_FEEDBACK, feedback)
    return {
        "feedback_path": feedback,
        "skill_path": v1_skill(tmp_path),
        "history_dir": tmp_path / "skills" / "history",
        "reports_dir": tmp_path / "reports",
    }


def record(number: int, decision: str, category: str | None, *, version=1, note="", diff=None, mutation=None, **extra):
    return {
        "timestamp": f"2026-11-16T12:{number // 60:02d}:{number % 60:02d}Z", "test_id": f"t{number}",
        "requirement_id": "REQ-USERS-03", "skill_version": version, "decision": decision, "category": category,
        "note": note, "generated_plan": {"steps": []}, "approved_plan": None, "diff": diff, "errors": None,
        "mutation": mutation, **extra,
    }  # fmt: skip


def big_diff(steps: int) -> dict:
    added = [{"step_id": f"s{n}", "action": "ui.expect_table_row", "args": {"row_text": "x" * 300}} for n in range(steps)]
    return {"added": added, "removed": [], "changed": [], "meta": {}, "order_changed": False}


def gap_record(number: int, action: str, requirement="REQ-CART-02") -> dict:
    error = f"steps[s2].action: unknown action '{action}'; did you mean api.get_cart? Use only actions from the catalog"
    return {**record(number, "auto_rejected", "invalid_plan"), "requirement_id": requirement, "errors": [error]}


# --- catalog gaps ----------------------------------------------------------------------


def test_the_real_feedback_has_one_gap_and_api_clear_cart_resolves_it():
    gaps = catalog_gaps(read_feedback(REAL_FEEDBACK))

    assert gaps == [{
        "key": "clear_cart", "tried": {"macro.clear_cart": 1}, "count": 1,
        "requirements": ["REQ-CART-02"], "resolved_by": "api.clear_cart",
    }]  # fmt: skip
    text = render_catalog_gaps(gaps)
    assert "suggested: add a block for clear_cart (resolved by `api.clear_cart`)" in text
    assert "| clear_cart | `macro.clear_cart` (1) | REQ-CART-02 | resolved: `api.clear_cart` exists |" in text
    assert "1 gap(s), 0 open." in text


def test_a_gap_stays_open_while_the_catalog_lacks_the_block():
    without = {name: action for name, action in ACTIONS.items() if name != "api.clear_cart"}

    (gap,) = catalog_gaps(read_feedback(REAL_FEEDBACK), actions=without)

    assert gap["resolved_by"] is None
    assert "suggested: add a block for clear_cart (open)" in render_catalog_gaps([gap])


def test_gap_names_are_grouped_by_their_normalised_verb():
    assert gap_key("macro.clear_cart") == gap_key("api.empty_cart") == gap_key("api.wipe_cart") == "clear_cart"
    assert gap_key("api.remove_user") == "delete_user"
    records = [gap_record(1, "api.empty_cart"), gap_record(2, "macro.clear_cart"), gap_record(3, "api.empty_cart", "REQ-CART-03")]

    (gap,) = catalog_gaps(records)

    assert gap["tried"] == {"api.empty_cart": 2, "macro.clear_cart": 1}
    assert gap["count"] == 3 and gap["requirements"] == ["REQ-CART-02", "REQ-CART-03"]


def unknown(action: str) -> str:
    return f"steps[s2].action: unknown action '{action}'; did you mean api.get_cart? Use only actions from the catalog"


def test_gap_extraction_uses_the_errors_of_every_attempt():
    """The last attempt names macro.clear_cart only; the earlier attempts tried two other names."""
    last_only = gap_record(1, "macro.clear_cart")
    all_attempts = {**last_only, "attempt_errors": [
        [unknown("api.clear_cart")], [unknown("api.empty_cart")], [unknown("macro.clear_cart")],
    ]}  # fmt: skip
    without = {name: action for name, action in ACTIONS.items() if name != "api.clear_cart"}

    assert gap_actions(last_only) == ["macro.clear_cart"]
    assert gap_actions(all_attempts) == ["api.clear_cart", "api.empty_cart", "macro.clear_cart"]
    (gap,) = catalog_gaps([all_attempts], actions=without)
    assert gap["tried"] == {"api.clear_cart": 1, "api.empty_cart": 1, "macro.clear_cart": 1}
    assert gap["count"] == 3 and gap["resolved_by"] is None
    assert "`api.clear_cart` (1), `api.empty_cart` (1), `macro.clear_cart` (1)" in render_catalog_gaps([gap])


def test_records_without_attempt_errors_still_work():
    old = gap_record(1, "macro.clear_cart")
    assert "attempt_errors" not in old
    assert gap_actions({**old, "attempt_errors": None}) == ["macro.clear_cart"]  # new record, no attempt data
    assert gap_actions({**old, "attempt_errors": []}) == ["macro.clear_cart"]
    (gap,) = catalog_gaps(read_feedback(REAL_FEEDBACK))  # the real log predates the field
    assert gap["tried"] == {"macro.clear_cart": 1}


def test_only_auto_rejected_invalid_plans_count_as_gaps():
    other = {**gap_record(1, "api.empty_cart"), "decision": "rejected", "category": "wrong_block"}
    assert catalog_gaps([other]) == []
    assert render_catalog_gaps([]).endswith("No catalog gaps found.\n")


# --- the bounded summary -----------------------------------------------------------------


def test_the_summary_of_the_real_feedback_leaves_out_the_gap_record():
    records = read_feedback(REAL_FEEDBACK)
    text = summarize(current_batch(records, 1), version=1, gaps=catalog_gaps(records))

    assert "Records: 12 (1 catalog-gap record(s) left out" in text
    assert "cart_clear_empties_badge" not in text and "macro.clear_cart" not in text
    assert "Decisions: approved 10, edited 1, rejected 1" in text
    assert "Categories: missing_assertion 1, wrong_data 1" in text
    assert "New catalog blocks that close earlier gaps: api.clear_cart (needed by REQ-CART-02)" in text
    assert '+ s3: ui.expect_table_row {"row_text": "Dana Mizrahi", "present": false}' in text
    assert text.index("cart_two_products_total") < text.index("delete_user_confirmation")  # most recent first


def test_the_summary_stays_within_its_cap_with_500_records():
    categories = ["missing_assertion", "wrong_data", "wrong_block", "wrong_locator", "redundant_step", "other"]
    records = []
    for n in range(500):
        kind = n % 4
        if kind == 0:
            records.append(record(n, "approved", None))
        elif kind == 1:
            records.append(record(n, "edited", categories[n % 6], note="n" * 2_000, diff=big_diff(12)))
        elif kind == 2:
            records.append(record(n, "rejected", categories[n % 6], note="r" * 2_000))
        else:
            records.append(gap_record(n, "api.empty_cart"))

    text = summarize(records, version=1, gaps=catalog_gaps(records))

    assert len(text) <= MAX_SUMMARY_CHARS
    assert "Records: 375 (125 catalog-gap record(s) left out" in text
    shown = re.findall(r"^- REQ-\S+ (t\d+) \|", text, flags=re.MULTILINE)
    assert 1 <= len(shown) <= 10
    assert shown == sorted(shown, key=lambda name: -int(name[1:]))  # most recent first
    assert "api.empty_cart" not in text


def test_the_summary_shows_one_record_per_category_before_repeats():
    records = [record(n, "edited", "missing_assertion", note=f"edit {n}") for n in range(12)]
    records += [record(20, "rejected", "wrong_data", note="old"), record(21, "approved", None, mutation={"verdict": "weak", "survived": ["delete_user_noop"]})]

    picked = reflection_agent.representative_records(records)

    assert len(picked) == 10
    labels = [reflection_agent._label(r) for r in picked]
    assert {"edited/missing_assertion", "rejected/wrong_data", "approved, mutation weak"} <= set(labels)
    text = summarize(records, version=1)
    assert "survived mutant: delete_user_noop" in text


def test_the_reflection_prompt_fits_the_llm_budget_in_the_worst_case():
    skill = "s" * reflection_agent.MAX_SKILL_CHARS
    summary = "x" * MAX_SUMMARY_CHARS
    system, user = reflection_agent.reflection_prompts(skill, summary, 2)
    assert len(system) + len(user) <= llm.MAX_INPUT_CHARS
    retry = reflection_agent.retry_prompt("p" * 50_000, ["the skill has 50000 characters; the limit is 8000"])
    assert len(system) + len(retry) <= llm.MAX_INPUT_CHARS


# --- proposal validation -----------------------------------------------------------------


def test_the_mock_proposal_is_a_valid_v2():
    text = MOCK_V2.read_text(encoding="utf-8").strip()
    assert skill_violations(text, 2) == []
    assert "after a delete, assert the row is gone" in text
    assert "Never compute, add up or guess a total" in text
    assert "api.clear_cart" in text


def test_validation_rejects_a_missing_header_and_oversize_skills():
    good = MOCK_V2.read_text(encoding="utf-8").strip()
    assert skill_violations(good.replace("skill_version: 2", "# no header", 1), 2) == [
        "the first line must be exactly 'skill_version: 2'"
    ]
    assert skill_violations(good, 3) == ["the first line must be exactly 'skill_version: 3'"]
    assert any("characters; the limit is 8000" in p for p in skill_violations(good + "\n" + "x" * 8_000, 2))
    assert any("lines; the limit is 150" in p for p in skill_violations(good + "\n-" * 100, 2))
    six = good + "\n### Example 6: one too many\n"
    assert skill_violations(six, 2) == ["the skill has 6 examples; the limit is 5"]


def write_reflection_mock(tmp_path: Path, monkeypatch, **answers) -> None:
    folder = tmp_path / "mocks" / "reflection"
    folder.mkdir(parents=True)
    for key, text in answers.items():
        (folder / f"{key.replace('__', '#')}.md").write_text(text, encoding="utf-8")
    monkeypatch.setattr(llm, "MOCK_DIR", tmp_path / "mocks")


def test_an_invalid_proposal_is_retried_once_with_its_violations(tmp_path, monkeypatch):
    good = MOCK_V2.read_text(encoding="utf-8")
    write_reflection_mock(tmp_path, monkeypatch, skill_v1="no header\n" + good, skill_v1__retry1=f"```markdown\n{good}```")
    calls = []
    real = llm.complete
    monkeypatch.setattr(llm, "complete", lambda s, u, *, purpose, key: calls.append((purpose, key, u)) or real(s, u, purpose=purpose, key=key))

    proposal, problems = reflection_agent.propose_skill("skill_version: 1\n", "## summary", 1)

    assert problems == [] and proposal.startswith("skill_version: 2\n")
    assert [(purpose, key) for purpose, key, _ in calls] == [("reflection", "skill_v1"), ("reflection", "skill_v1#retry1")]
    assert "the first line must be exactly 'skill_version: 2'" in calls[1][2]


def test_a_proposal_still_invalid_after_the_retry_aborts_and_writes_nothing(tmp_path, monkeypatch, capsys):
    write_reflection_mock(tmp_path, monkeypatch, skill_v1="bad", skill_v1__retry1="still bad")
    dirs = workspace(tmp_path)
    before = dirs["skill_path"].read_text(encoding="utf-8")

    assert reflection_agent.reflect(choice="approve", **dirs) == 1

    out = capsys.readouterr().out
    assert "ABORTED the proposed skill v2 is still invalid after one retry" in out
    assert dirs["skill_path"].read_text(encoding="utf-8") == before
    assert not dirs["history_dir"].exists()


# --- approve / reject ----------------------------------------------------------------------


def test_reject_writes_no_skill(tmp_path, capsys):
    dirs = workspace(tmp_path)
    before = dirs["skill_path"].read_bytes()

    assert reflection_agent.main(["--reject", *cli_args(dirs)]) == 0

    out = capsys.readouterr().out
    assert "+skill_version: 2" in out and "-skill_version: 1" in out  # the diff was shown
    assert "Rejected: skill v1 stays; nothing was written." in out
    assert dirs["skill_path"].read_bytes() == before
    assert not dirs["history_dir"].exists()
    assert (dirs["reports_dir"] / "catalog_gaps.md").is_file()  # the deterministic report is still written


def cli_args(dirs: dict) -> list[str]:
    return [
        "--feedback", str(dirs["feedback_path"]), "--skill", str(dirs["skill_path"]),
        "--history", str(dirs["history_dir"]), "--reports", str(dirs["reports_dir"]),
    ]  # fmt: skip


def test_approve_archives_v1_and_writes_v2(tmp_path, capsys):
    dirs = workspace(tmp_path)
    v1_text = dirs["skill_path"].read_text(encoding="utf-8")
    feedback_before = dirs["feedback_path"].read_bytes()

    assert reflection_agent.main(["--approve", *cli_args(dirs)]) == 0

    assert (dirs["history_dir"] / "generator_skill_v1.md").read_text(encoding="utf-8") == v1_text
    assert dirs["skill_path"].read_text(encoding="utf-8") == MOCK_V2.read_text(encoding="utf-8").strip() + "\n"
    assert dirs["feedback_path"].read_bytes() == feedback_before  # the log is never rewritten
    assert "Applied skill v2" in capsys.readouterr().out
    gaps = (dirs["reports_dir"] / "catalog_gaps.md").read_text(encoding="utf-8")
    assert "suggested: add a block for clear_cart" in gaps


def test_the_interactive_question_decides(tmp_path):
    dirs = workspace(tmp_path)
    asked = []
    no = reflection_agent.reflect(input_fn=lambda q: asked.append(q) or "n", print_fn=lambda line: None, **dirs)
    assert no == 0 and asked == ["Apply skill v2? (y/n) "]
    assert not dirs["history_dir"].exists()
    assert reflection_agent.reflect(input_fn=lambda q: "y", print_fn=lambda line: None, **dirs) == 0
    assert dirs["skill_path"].read_text(encoding="utf-8").startswith("skill_version: 2")


def test_an_existing_different_archive_is_never_overwritten(tmp_path):
    dirs = workspace(tmp_path)
    dirs["history_dir"].mkdir(parents=True)
    (dirs["history_dir"] / "generator_skill_v1.md").write_text("someone else's v1", encoding="utf-8")
    with pytest.raises(ValueError, match="already exists with different content"):
        reflection_agent.apply_skill("skill_version: 2\n", skill_path=dirs["skill_path"], history_dir=dirs["history_dir"])
    assert dirs["skill_path"].read_text(encoding="utf-8").startswith("skill_version: 1")


def test_nothing_to_learn_from_makes_no_llm_call(tmp_path, monkeypatch):
    dirs = workspace(tmp_path)
    dirs["feedback_path"].write_text(json.dumps(gap_record(1, "api.empty_cart")) + "\n", encoding="utf-8")
    monkeypatch.setattr(llm, "complete", lambda *a, **k: pytest.fail("the LLM must not be called"))
    lines = []
    assert reflection_agent.reflect(choice="approve", print_fn=lines.append, **dirs) == 0
    assert any("nothing to learn from" in line for line in lines)


# --- metrics ------------------------------------------------------------------------------


def test_metrics_formulas_on_a_small_log():
    diff_two = {"added": [{"step_id": "s3"}], "removed": [], "changed": [{"step_id": "s1"}], "meta": {}, "order_changed": False}
    diff_one = {"added": [], "removed": [{"step_id": "s2"}], "changed": [], "meta": {}, "order_changed": False}
    log = [
        record(1, "approved", None, mutation={"kill_rate": 1.0}),
        record(2, "approved", None, mutation={"kill_rate": 0.5}),
        record(3, "edited", "missing_assertion", diff=diff_two, mutation={"kill_rate": None}),
        record(4, "edited", "wrong_data", diff=diff_one),
        record(5, "rejected", "wrong_data"),
        record(6, "auto_rejected", "invalid_plan"),
        record(7, "auto_rejected", "no_known_mutant_killed", mutation={"kill_rate": 0.0}),
    ]

    m = metrics.version_metrics(log)

    assert m["reviewed"] == 5
    assert m["first_pass_rate"] == 2 / 5
    assert m["avg_edited_steps"] == 1.5  # (2 + 1) / 2 edits
    assert m["rejections"] == {"wrong_data": 1}
    assert m["auto_rejections"] == {"invalid_plan": 1, "no_known_mutant_killed": 1}
    assert m["avg_kill_rate"] == pytest.approx(0.5)  # (1.0 + 0.5 + 0.0) / 3; None is not measured
    assert metrics.version_metrics([])["first_pass_rate"] is None


def test_metrics_show_only_the_last_five_versions():
    log = [record(n, "approved", None, version=v) for n, v in enumerate([1, 2, 3, 4, 5, 6, 7, 10, 10])]

    rows = metrics.metrics_by_version(log)

    assert [version for version, _ in rows] == [4, 5, 6, 7, 10]  # numeric order, not text order
    assert rows[-1][1]["reviewed"] == 2


def test_the_metrics_report_states_the_mock_disclaimer_at_the_top(tmp_path):
    out = tmp_path / "metrics.md"
    log = tmp_path / "feedback.jsonl"
    log.write_text("\n".join(json.dumps(r) for r in [record(1, "approved", None), record(2, "approved", None, version=2)]), encoding="utf-8")

    assert metrics.main(["--feedback", str(log), "--out", str(out)]) == 0

    text = out.read_text(encoding="utf-8")
    assert text.startswith("# Learning metrics\n\n> " + metrics.MOCK_NOTE)
    assert "| v1 | 1 | 100% | - | - | - | - |" in text
    assert "| v2 | 1 | 100% | - | - | - | - |" in text


def test_the_disclaimer_is_left_out_in_real_llm_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROPOM_LLM", "openrouter")
    out = tmp_path / "metrics.md"
    assert metrics.main(["--feedback", str(tmp_path / "none.jsonl"), "--out", str(out)]) == 0
    assert metrics.MOCK_NOTE not in out.read_text(encoding="utf-8")
