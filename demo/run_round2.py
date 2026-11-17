"""Demo round 2 (scripted): reflection -> generation -> review -> metrics, in demo/round2/.

    python -m demo.run_round2

Works on copies, so the real std/, candidates/, plans/, feedback/ and skills/ stay untouched:
demo/round2/ starts from the real feedback log and the archived skill v1. Mock LLM only: the
answers are scripted, so this shows the mechanism, not real learning.
Writes demo/round2/reports/metrics.md and reports/metrics.md (the v1 vs v2 table).
"""

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ROUND = ROOT / "demo" / "round2"
REQUIREMENTS = ("REQ-USERS-03", "REQ-CART-01", "REQ-CART-02")


def prepare() -> dict:
    """A fresh demo/round2/ with a copy of the real feedback and skill v1; returns its paths."""
    if ROUND.exists():
        shutil.rmtree(ROUND)
    paths = {
        "feedback": ROUND / "feedback" / "feedback.jsonl",
        "skill": ROUND / "skills" / "generator_skill.md",
        "history": ROUND / "skills" / "history",
        "reports": ROUND / "reports",
        "std": ROUND / "std",
        "candidates": ROUND / "candidates",
        "plans": ROUND / "plans",
        "tests": ROUND / "generated_tests",
    }
    paths["feedback"].parent.mkdir(parents=True)
    paths["skill"].parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "feedback" / "feedback.jsonl", paths["feedback"])
    shutil.copyfile(ROOT / "skills" / "history" / "generator_skill_v1.md", paths["skill"])
    return {name: str(path) for name, path in paths.items()}


def run_round(paths: dict) -> int:
    from agents import generator_agent, metrics, reflection_agent, review_gate

    print("== 1/4 reflection (skill v1 -> v2, approved)")
    if reflection_agent.main([
        "--approve", "--feedback", paths["feedback"], "--skill", paths["skill"],
        "--history", paths["history"], "--reports", paths["reports"],
    ]):  # fmt: skip
        return 1
    print("\n== 2/4 generation with skill v2 (mutation check on)")
    generate = ["--prd", str(ROOT / "prd" / "zeropom_demo_prd.md")]
    for requirement in REQUIREMENTS:
        generate += ["--req", requirement]
    generate += [
        "--std-dir", paths["std"], "--candidates", paths["candidates"], "--plans", paths["plans"],
        "--feedback", paths["feedback"], "--skill", paths["skill"],
    ]  # fmt: skip
    if generator_agent.main(generate):
        return 1
    print("\n== 3/4 review (demo/review_decisions_v2.json)")
    if review_gate.main([
        "--decisions", str(ROOT / "demo" / "review_decisions_v2.json"), "--candidates", paths["candidates"],
        "--plans", paths["plans"], "--tests", paths["tests"], "--std-dir", paths["std"],
        "--feedback", paths["feedback"], "--skill", paths["skill"],
    ]):  # fmt: skip
        return 1
    print("\n== 4/4 metrics")
    for out in (Path(paths["reports"]) / "metrics.md", ROOT / "reports" / "metrics.md"):
        metrics.main(["--feedback", paths["feedback"], "--out", str(out)])
    return 0


def main() -> int:
    os.environ["ZEROPOM_LLM"] = "mock"  # scripted answers only, whatever .env says
    from agents import llm

    llm.announce_backend()
    return run_round(prepare())


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
