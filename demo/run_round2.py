"""Demo round 2 (scripted): reflection -> generation -> review -> metrics, in demo/_runs/round2/.

    python -m demo.run_round2                    # outputs in demo/_runs/round2/ (git-ignored)
    python -m demo.run_round2 --update-committed # refresh the committed demo/round2/ and reports/metrics.md

Works on copies, so the real std/, candidates/, plans/, feedback/ and skills/ stay untouched:
the run folder starts from the real feedback log and the archived skill v1. Mock LLM only: the
answers are scripted, so this shows the mechanism, not real learning.
By default no tracked file is touched (git status stays clean); the metrics table (v1 vs v2) is
written to <run folder>/reports/metrics.md, and with --update-committed also to reports/metrics.md.
"""

import argparse
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMMITTED_ROUND = ROOT / "demo" / "round2"
SCRATCH_ROUND = ROOT / "demo" / "_runs" / "round2"  # git-ignored
REQUIREMENTS = ("REQ-USERS-03", "REQ-CART-01", "REQ-CART-02")


def prepare(round_dir: Path = SCRATCH_ROUND) -> dict:
    """A fresh run folder with a copy of the real feedback and skill v1; returns its paths."""
    round_dir = Path(round_dir)
    if round_dir.exists():
        shutil.rmtree(round_dir)
    paths = {
        "feedback": round_dir / "feedback" / "feedback.jsonl",
        "skill": round_dir / "skills" / "generator_skill.md",
        "history": round_dir / "skills" / "history",
        "reports": round_dir / "reports",
        "std": round_dir / "std",
        "candidates": round_dir / "candidates",
        "plans": round_dir / "plans",
    }
    paths["feedback"].parent.mkdir(parents=True)
    paths["skill"].parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "feedback" / "feedback.jsonl", paths["feedback"])
    shutil.copyfile(ROOT / "skills" / "history" / "generator_skill_v1.md", paths["skill"])
    return {name: str(path) for name, path in paths.items()}


def run_round(paths: dict, update_committed: bool = False) -> int:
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
        "--plans", paths["plans"], "--std-dir", paths["std"],
        "--feedback", paths["feedback"], "--skill", paths["skill"],
    ]):  # fmt: skip
        return 1
    print("\n== 4/4 metrics")
    outputs = [Path(paths["reports"]) / "metrics.md"]
    if update_committed:
        outputs.append(ROOT / "reports" / "metrics.md")
    for out in outputs:
        metrics.main(["--feedback", paths["feedback"], "--out", str(out)])
    run_folder = Path(paths["reports"]).parent
    print(f"\nOutputs: {run_folder.relative_to(ROOT).as_posix()}/")
    print(f"Report:  {outputs[0].relative_to(ROOT).as_posix()}")
    if update_committed:
        print(f"Committed copies refreshed: {outputs[1].relative_to(ROOT).as_posix()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m demo.run_round2", description=__doc__.splitlines()[0])
    parser.add_argument("--update-committed", action="store_true",
                        help="write to the committed demo/round2/ and reports/metrics.md instead of demo/_runs/round2/")  # fmt: skip
    options = parser.parse_args(argv)
    os.environ["ZEROPOM_LLM"] = "mock"  # scripted answers only, whatever .env says
    from agents import llm

    llm.announce_backend()
    return run_round(prepare(COMMITTED_ROUND if options.update_committed else SCRATCH_ROUND), options.update_committed)


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
