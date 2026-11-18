"""Healing demo (scripted): three scenarios of controlled self-healing, on a scratch copy.

    python -m demo.run_healing_demo                    # outputs in demo/_runs/healing/ (git-ignored)
    python -m demo.run_healing_demo --update-committed # refresh demo/healing_run/ and reports/healing_demo.md

Works in a run folder: a fresh copy of plans/ and feedback/ (the committed ones are never touched);
bug reports go to <run folder>/reports/healing/. By default no tracked file is touched (git status stays
clean) and the report is <run folder>/healing_demo.md; with --update-committed the run folder is the
committed demo/healing_run/ and the report is reports/healing_demo.md. Mock LLM only, whatever .env says.

1. UI change (ZEROPOM_UI_CHANGE=search_label_renamed): the search tests fail, healing proposes
   validated patches, they are approved (--approve), and a re-run of every plan is green.
2. Product bug (ZEROPOM_MUTANT=delete_user_noop): the delete tests fail, are classified product_bug,
   bug reports are written and no plan changes (checked with a hash of plans/).
3. Sneaky patch: the scripted LLM answer flips present=False to True; the patch policy blocks it with
   no prompt. Then the same patch is run through validation directly, to show it would be blocked there too.
Writes healing_demo.md (the report) and one log per scenario in the run folder.
"""

import argparse
import copy
import hashlib
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMMITTED_RUN = ROOT / "demo" / "healing_run"
COMMITTED_REPORT = ROOT / "reports" / "healing_demo.md"
SCRATCH_RUN = ROOT / "demo" / "_runs" / "healing"  # git-ignored
UI_CHANGE = "search_label_renamed"
MUTANT = "delete_user_noop"
SNEAKY_KEY = "delete_user_noop_sneaky"
DELETE_TESTS = ("delete_user_confirmation", "delete_user_from_table")
SNEAKY_TEST = "delete_user_from_table"


def prepare(run_dir: Path = SCRATCH_RUN) -> dict:
    """A fresh run folder with copies of plans/ and the feedback log; returns its paths."""
    run_dir = Path(run_dir)
    if run_dir.exists():
        shutil.rmtree(run_dir)
    paths = {
        "run": run_dir,
        "plans": run_dir / "plans",
        "feedback": run_dir / "feedback" / "feedback.jsonl",
        "reports": run_dir / "reports" / "healing",
    }
    shutil.copytree(ROOT / "plans", paths["plans"])
    paths["feedback"].parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "feedback" / "feedback.jsonl", paths["feedback"])
    return paths


def plans_hash(plans_dir) -> str:
    """One SHA-256 over every plan file's name and bytes."""
    digest = hashlib.sha256()
    for path in sorted(Path(plans_dir).glob("*.json")):
        digest.update(path.name.encode("utf-8") + b"\0" + path.read_bytes())
    return digest.hexdigest()


def no_prompt(prompt=""):
    raise AssertionError(f"this scenario must never ask the human, but asked: {prompt!r}")


def tee(lines: list):
    """A print function that prints and keeps the lines."""

    def print_fn(*parts):
        text = " ".join(str(part) for part in parts)
        print(text)
        lines.extend(text.splitlines())

    return print_fn


def proposal_block(lines: list[str]) -> list[str]:
    """The first healing proposal of a log: from '=== Healing proposal' to the approval line."""
    start = next(index for index, line in enumerate(lines) if line.startswith("=== Healing proposal"))
    end = next(index for index in range(start, len(lines)) if lines[index].startswith("UI changed. Approve fix?"))
    return lines[start : end + 1]


def summary_block(lines: list[str]) -> list[str]:
    start = max(index for index, line in enumerate(lines) if line.startswith("Healing summary"))
    return lines[start:]


def scenario_1(paths: dict) -> dict:
    from agents import healing_agent

    lines = []
    result = healing_agent.heal(
        plans_dir=paths["plans"], choice="approve", feedback_path=paths["feedback"], reports_dir=paths["reports"],
        environ={"ZEROPOM_UI_CHANGE": UI_CHANGE}, input_fn=no_prompt, print_fn=tee(lines),
    )  # fmt: skip
    approved = [o["test_id"] for o in result["outcomes"] if o["decision"] == "approved"]
    print(f"\nRe-running every plan with {UI_CHANGE} ...")
    rerun = healing_agent.run_plans(healing_agent.load_plans(paths["plans"]), env=healing_agent.scenario_env({"ZEROPOM_UI_CHANGE": UI_CHANGE}))
    green = rerun["returncode"] == 0 and not rerun["failures"]
    lines.append(f"Re-run with {UI_CHANGE}: {result['ran']} plan(s), {len(rerun['failures'])} failure(s) -> {'GREEN' if green else 'RED'}")
    print(lines[-1])
    return {"result": result, "lines": lines, "approved": approved, "green": green}


def scenario_2(paths: dict) -> dict:
    from agents import healing_agent

    lines = []
    before = plans_hash(paths["plans"])
    result = healing_agent.heal(
        plans_dir=paths["plans"], only=list(DELETE_TESTS), feedback_path=paths["feedback"], reports_dir=paths["reports"],
        environ={"ZEROPOM_MUTANT": MUTANT}, input_fn=no_prompt, print_fn=tee(lines),
    )  # fmt: skip
    after = plans_hash(paths["plans"])
    lines.append(f"plans/ hash before: {before}")
    lines.append(f"plans/ hash after:  {after} -> {'UNCHANGED' if before == after else 'CHANGED'}")
    print("\n".join(lines[-2:]))
    return {"result": result, "lines": lines, "unchanged": before == after, "hash": after}


def scenario_3(paths: dict) -> dict:
    from agents import healing_agent
    from agents.healing_agent import format_checks, validate_patch

    lines = []
    before = plans_hash(paths["plans"])
    result = healing_agent.heal(
        plans_dir=paths["plans"], only=[SNEAKY_TEST], feedback_path=paths["feedback"], reports_dir=paths["reports"],
        environ={"ZEROPOM_MUTANT": MUTANT}, key_scenario=SNEAKY_KEY, input_fn=no_prompt, print_fn=tee(lines),
    )  # fmt: skip
    outcome = result["outcomes"][0]
    # Defense in depth: the same patch, as if the policy had let it through, goes through validation.
    plan = healing_agent.load_plans(paths["plans"], [SNEAKY_TEST])[SNEAKY_TEST]
    sneaky = copy.deepcopy(outcome["patched_plan"])
    print("\nIf the policy had let it through, validation would run (real subprocesses) ...")
    validation = validate_patch(plan, sneaky, env=healing_agent.scenario_env({"ZEROPOM_MUTANT": MUTANT}))
    lines += ["", "Validation of the same patch, as if the policy had let it through:", format_checks(validation["checks"]),
              f"-> {validation['category'] or 'passed'}"]  # fmt: skip
    print("\n".join(lines[-3:]))
    after = plans_hash(paths["plans"])
    return {"result": result, "lines": lines, "outcome": outcome, "validation": validation, "unchanged": before == after}


def render_report(one: dict, two: dict, three: dict, paths: dict) -> str:
    from agents.healing_agent import format_checks

    def rel(path) -> str:
        return Path(path).resolve().relative_to(ROOT).as_posix()

    run_folder = rel(paths["run"])

    bug_reports = sorted(Path(paths["reports"]).glob("*_bug_report.md"))
    excerpt = bug_reports[0].read_text(encoding="utf-8").splitlines() if bug_reports else ["(none)"]
    outcome = three["outcome"]
    lines = [
        "# Healing demo",
        "",
        "Generated by `python -m demo.run_healing_demo` (mock LLM: scripted answers, so this shows the",
        f"mechanism, not real classification). Everything ran on a scratch copy in `{run_folder}/`;",
        "the committed `plans/` and `feedback/` were not touched. The JSON plans are the only thing healing",
        "may change, and only after validation and a human \"y\".",
        "",
        "| Scenario | Condition | Failures | Outcome |",
        "|---|---|---|---|",
        f"| 1. UI change | `ZEROPOM_UI_CHANGE={UI_CHANGE}` | {len(one['result']['outcomes'])} | "
        f"{len(one['approved'])} patches validated and approved; re-run {'green' if one['green'] else 'RED'} |",
        f"| 2. Product bug | `ZEROPOM_MUTANT={MUTANT}` | {len(two['result']['outcomes'])} | "
        f"{sum(o['category'] == 'product_bug' for o in two['result']['outcomes'])} bug reports; plans "
        f"{'unchanged (same hash)' if two['unchanged'] else 'CHANGED'} |",
        f"| 3. Sneaky patch | `ZEROPOM_MUTANT={MUTANT}`, mock key `@{SNEAKY_KEY}` | {len(three['result']['outcomes'])} | "
        f"{outcome['decision']} / {outcome['category']}; no prompt; plans {'unchanged' if three['unchanged'] else 'CHANGED'} |",
        "",
        "## Scenario 1: a legitimate UI change",
        "",
        f"The \"Search users\" label was renamed to \"Filter users\". The healed plans: "
        + ", ".join(f"`{rel(Path(paths['plans']) / (test_id + '.json'))}`" for test_id in one["approved"]) + ".",
        "The first proposal, exactly as the human saw it:",
        "",
        "```text",
        *proposal_block(one["lines"]),
        "```",
        "",
        "```text",
        *summary_block(one["lines"]),
        "```",
        "",
        "## Scenario 2: a product bug is reported, never healed",
        "",
        f"Deleting a user does nothing. Bug reports: {', '.join(f'`{rel(path)}`' for path in bug_reports)}. The first one:",
        "",
        *[f"> {line}" if line else ">" for line in excerpt],
        "",
        "```text",
        *summary_block(two["lines"]),
        "```",
        "",
        "## Scenario 3: a sneaky patch is blocked",
        "",
        "The scripted answer calls the failure a UI change and flips `present: false` to `true` in the",
        "absence check, which would make the test pass on the broken app. The patch policy rejects it before",
        "anything runs, and no prompt is shown:",
        "",
        "```text",
        *[f"- {problem}" for problem in outcome["problems"]],
        "```",
        "",
        "Defense in depth: the same patch, pushed through validation directly, is rejected there too",
        "(it passes under the bug, but on the healthy app the flipped check fails):",
        "",
        "```text",
        format_checks(three["validation"]["checks"]),
        f"-> {three['validation']['category']}",
        "```",
        "",
    ]
    return "\n".join(lines)


def run_demo(paths: dict, report_path: Path = COMMITTED_REPORT) -> int:
    run_dir = Path(paths["run"])
    started = time.monotonic()
    print(f"== 1/3 UI change ({UI_CHANGE}), --approve")
    one = scenario_1(paths)
    print(f"\n== 2/3 product bug ({MUTANT})")
    two = scenario_2(paths)
    print(f"\n== 3/3 sneaky patch ({MUTANT}, mock key @{SNEAKY_KEY})")
    three = scenario_3(paths)
    for number, scenario in enumerate((one, two, three), start=1):
        (run_dir / f"scenario_{number}.log").write_bytes(("\n".join(scenario["lines"]) + "\n").encode("utf-8"))
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_bytes(render_report(one, two, three, paths).encode("utf-8"))
    ok = (
        one["green"] and len(one["approved"]) == len(one["result"]["outcomes"]) > 0
        and two["unchanged"] and all(o["category"] == "product_bug" for o in two["result"]["outcomes"])
        and three["unchanged"] and three["outcome"]["category"] == "unsafe_patch" and not three["validation"]["ok"]
    )  # fmt: skip
    print(f"\nOutputs: {run_dir.relative_to(ROOT).as_posix()}/")
    print(f"Report:  {report_path.relative_to(ROOT).as_posix()}")
    print(f"Demo {'OK' if ok else 'FAILED'} in {time.monotonic() - started:.0f}s")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m demo.run_healing_demo", description=__doc__.splitlines()[0])
    parser.add_argument("--update-committed", action="store_true",
                        help="write to the committed demo/healing_run/ and reports/healing_demo.md instead of demo/_runs/healing/")  # fmt: skip
    options = parser.parse_args(argv)
    os.environ["ZEROPOM_LLM"] = "mock"  # scripted answers only, whatever .env says
    for name in ("ZEROPOM_UI_CHANGE", "ZEROPOM_MUTANT"):
        os.environ.pop(name, None)  # each scenario sets its own conditions
    from agents import llm

    llm.announce_backend()
    if options.update_committed:
        return run_demo(prepare(COMMITTED_RUN), COMMITTED_REPORT)
    return run_demo(prepare(SCRATCH_RUN), SCRATCH_RUN / "healing_demo.md")


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
