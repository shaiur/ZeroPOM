"""Mutation check: would this test notice if the feature it covers were broken?

A test runs once against the healthy app, then once per relevant mutant: the deliberate bugs of
demo_app/mutants.py that list the test's requirement in their "requirements".
A mutant is killed when the test fails against it, and survives when the test still passes.

    python -m engine.mutation_check [--plans plans] [--only <test_id> ...]

The CLI works from the JSON plans: each one is transpiled into a temporary folder (never into
.zeropom_cache/, which a running pytest session owns). Every run is `python -m pytest <file> -q` in a
subprocess with the current interpreter and ZEROPOM_MUTANT set (or unset for the healthy run). The
test file is copied into a scratch folder inside the project first, so the root conftest (fixtures,
mutation switch) applies to it even when the file lives elsewhere. The scratch folder is removed after.
The subprocess sets ZEROPOM_SKIP_CACHE_BUILD, so it never rebuilds the cache under a parallel run.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from demo_app.mutants import MUTANT_ENV, MUTANTS
from engine.transpiler import transpile

ROOT = Path(__file__).resolve().parent.parent
PLANS_DIR = ROOT / "plans"
REPORT_PATH = ROOT / "reports" / "mutation_report.md"

VERDICTS = ("fails_on_healthy", "no_known_mutant_killed", "weak", "strong", "not_measurable")
# "no_known_mutant_killed" is relative to the planted mutants: the test may still guard a risk none of them
# models. Records written before the rename say "empty_test" (see normalize_verdict).
LEGACY_VERDICTS = {"empty_test": "no_known_mutant_killed"}
DEFAULT_WORKERS = 3  # mutants of one test run in parallel; no requirement has more than three
RUN_TIMEOUT_S = 300
SKIP_BUILD_ENV = "ZEROPOM_SKIP_CACHE_BUILD"  # same name as in the root conftest
SCRATCH_PREFIX = ".mutation_"  # git-ignored scratch folders in the project root
MAX_EXCERPT_CHARS = 1_500  # tail of the pytest output kept when the healthy run fails

# The project's addopts (verbose, Allure, traces, screenshots) are replaced: a mutation run only
# needs the exit code, and must not write into the real allure-results/ or test-results/.
_PYTEST_ARGS = ("-q", "-o", "addopts=", "--browser", "chromium", "-p", "no:cacheprovider")


def normalize_verdict(verdict):
    """The current name of a verdict; records written before the rename say "empty_test"."""
    return LEGACY_VERDICTS.get(verdict, verdict)


def relevant_mutants(requirement_id: str) -> list[str]:
    """The mutants that list this requirement in their "requirements", in registry order."""
    return [name for name, mutant in MUTANTS.items() if requirement_id in mutant["requirements"]]


def survivor_warnings(survived: list[str]) -> list[str]:
    """One readable line per surviving mutant."""
    return [f"Survived {name}: this test would still pass if {MUTANTS[name]['description']}." for name in survived]


def _run_pytest(test_file: Path, mutant: str | None, scratch: Path, overrides: dict | None = None) -> subprocess.CompletedProcess:
    """One pytest run of one file, against the healthy app (mutant None) or one mutant."""
    env = {name: value for name, value in os.environ.items() if name != MUTANT_ENV}
    for name, value in (overrides or {}).items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    env[SKIP_BUILD_ENV] = "1"
    if mutant is not None:
        env[MUTANT_ENV] = mutant
    output_dir = scratch / f"output-{mutant or 'healthy'}"
    # Each run gets its own basetemp inside the scratch folder: the runs are parallel, and pytest empties a
    # shared basetemp at start-up. (addopts= above also drops the project's own --basetemp.)
    basetemp = scratch / f"tmp-{mutant or 'healthy'}"
    command = [sys.executable, "-m", "pytest", str(test_file), *_PYTEST_ARGS, "--output", str(output_dir), "--basetemp", str(basetemp)]
    return subprocess.run(
        command, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=RUN_TIMEOUT_S, check=False,
    )  # fmt: skip


def _outcome(run: subprocess.CompletedProcess, label: str) -> bool:
    """True if the tests passed, False if a test failed; anything else is an error of the run itself."""
    if run.returncode in (0, 1):
        return run.returncode == 0
    tail = (run.stdout + run.stderr)[-MAX_EXCERPT_CHARS:]
    raise RuntimeError(f"pytest could not run the test ({label}, exit code {run.returncode}):\n{tail}")


def _verdict(healthy_passed: bool, relevant: list, killed: list) -> str:
    if not healthy_passed:
        return "fails_on_healthy"
    if not relevant:
        return "not_measurable"
    if not killed:
        return "no_known_mutant_killed"
    return "strong" if len(killed) == len(relevant) else "weak"


def run_mutation_check(
    test_file, requirement_id: str, *, mutants=None, workers: int = DEFAULT_WORKERS, env: dict | None = None
) -> dict:
    """Run one generated test file healthy, then against each relevant mutant; return the result.

    mutants: the mutants to try instead of relevant_mutants(requirement_id).
    env: environment overrides for every run ({name: value}, a None value removes the variable),
    e.g. {"ZEROPOM_UI_CHANGE": None} to measure against the app without an intentional UI change.
    The mutant variable itself is always set by the check.
    Result keys: test_file, requirement_id, healthy_passed, relevant, killed, survived,
    kill_rate (killed / relevant, None when nothing was measured), verdict, warnings,
    failure_excerpt (tail of the healthy run's output when it failed, else None), duration_s.
    """
    started = time.monotonic()
    test_file = Path(test_file)
    if not test_file.is_file():
        raise FileNotFoundError(f"no test file at {test_file.as_posix()}")
    relevant = relevant_mutants(requirement_id) if mutants is None else list(mutants)
    unknown = [name for name in relevant if name not in MUTANTS]
    if unknown:
        raise ValueError(f"unknown mutant(s) {', '.join(unknown)}; known: {', '.join(MUTANTS)}")

    scratch = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=ROOT))
    try:
        copy = scratch / test_file.name
        shutil.copyfile(test_file, copy)

        def run_one(mutant):  # the plain 3-argument call unless overrides were given (stand-ins in tests rely on it)
            return _run_pytest(copy, mutant, scratch) if env is None else _run_pytest(copy, mutant, scratch, env)

        healthy = run_one(None)
        healthy_passed = _outcome(healthy, "healthy app")
        killed, survived = [], []
        if healthy_passed and relevant:
            with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                runs = list(pool.map(run_one, relevant))
            for name, run in zip(relevant, runs):
                (survived if _outcome(run, f"mutant {name}") else killed).append(name)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    measured = healthy_passed and bool(relevant)
    return {
        "test_file": test_file.name,
        "requirement_id": requirement_id,
        "healthy_passed": healthy_passed,
        "relevant": relevant,
        "killed": killed,
        "survived": survived,
        "kill_rate": round(len(killed) / len(relevant), 3) if measured else None,
        "verdict": _verdict(healthy_passed, relevant, killed),
        "warnings": survivor_warnings(survived),
        "failure_excerpt": None if healthy_passed else (healthy.stdout + healthy.stderr)[-MAX_EXCERPT_CHARS:],
        "duration_s": round(time.monotonic() - started, 1),
    }


def check_plan(plan: dict, *, workers: int = DEFAULT_WORKERS, env: dict | None = None) -> dict:
    """run_mutation_check for a JSON plan: transpiled into a temporary folder first (never into the cache)."""
    with tempfile.TemporaryDirectory() as folder:
        test_file = Path(folder) / f"test_{plan['test_id']}.py"
        test_file.write_bytes(transpile(plan).encode("utf-8"))
        extra = {} if env is None else {"env": env}  # stand-ins in tests may not take env
        return run_mutation_check(test_file, plan["requirement_id"], workers=workers, **extra)


def format_result(result: dict) -> str:
    """The verdict, kill rate and survivor warnings as a few console lines."""
    rate = "n/a" if result["kill_rate"] is None else f"{len(result['killed'])}/{len(result['relevant'])}"
    lines = [f"Mutation check: {result['verdict']} (killed {rate})"]
    if result["verdict"] == "not_measurable":
        lines[0] += " - no mutant breaks this requirement"
    lines += [f"  ! {warning}" for warning in result["warnings"]]
    return "\n".join(lines)


# --- suite report and CLI -----------------------------------------------------------


def overall_kill_rate(results: list[dict]) -> tuple[int, int]:
    """(killed, relevant) summed over the tests that were measured."""
    measured = [r for r in results if r["kill_rate"] is not None]
    return sum(len(r["killed"]) for r in measured), sum(len(r["relevant"]) for r in measured)


def render_report(rows: list[tuple[str, dict]]) -> str:
    """Markdown report for (test_id, result) pairs. Deterministic: no timings, no dates."""
    results = [result for _, result in rows]
    killed, relevant = overall_kill_rate(results)
    rate = f"{killed}/{relevant} ({killed / relevant:.0%})" if relevant else "n/a"
    counts = {verdict: sum(r["verdict"] == verdict for r in results) for verdict in VERDICTS}
    lines = [
        "# Mutation report",
        "",
        "Generated by `python -m engine.mutation_check`. Each test runs against the healthy demo app, then",
        "once per relevant mutant (a deliberate bug that breaks the test's requirement). A mutant is *killed*",
        "when the test fails against it. Survivors are findings about our own suite; they are reported",
        "here, not hidden.",
        "",
        f"**Overall kill rate: {rate}** over {sum(r['kill_rate'] is not None for r in results)} measurable tests.",
        "Verdicts: " + ", ".join(f"{verdict} {count}" for verdict, count in counts.items()) + ".",
        "",
        "| Test | Requirement | Verdict | Killed/relevant | Survivors |",
        "|---|---|---|---|---|",
    ]
    for test_id, r in rows:
        ratio = f"{len(r['killed'])}/{len(r['relevant'])}" if r["kill_rate"] is not None else "-"
        survivors = ", ".join(r["survived"]) or "-"
        lines.append(f"| {test_id} | {r['requirement_id']} | {r['verdict']} | {ratio} | {survivors} |")
    warnings = [(test_id, warning) for test_id, r in rows for warning in r["warnings"]]
    if warnings:
        lines += ["", "## Survivor warnings", ""]
        lines += [f"- `{test_id}`: {warning}" for test_id, warning in warnings]
    lines += ["", "## Mutants", "", "| Mutant | Breaks | The app is broken so that... |", "|---|---|---|"]
    lines += [f"| {name} | {', '.join(m['requirements'])} | {m['description']} |" for name, m in MUTANTS.items()]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m engine.mutation_check", description=__doc__.splitlines()[0])
    parser.add_argument("--plans", default=str(PLANS_DIR), help="folder with <test_id>.json plans (default: %(default)s)")
    parser.add_argument("--only", nargs="+", metavar="TEST_ID", help="check only these tests")
    parser.add_argument("--report", default=str(REPORT_PATH), help="Markdown report to write (default: %(default)s)")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="parallel mutant runs (default: %(default)s)")
    options = parser.parse_args(argv)

    plan_files = sorted(Path(options.plans).glob("*.json"))
    if options.only:
        missing = sorted(set(options.only) - {path.stem for path in plan_files})
        if missing:
            print(f"ERROR no plan for {', '.join(missing)} in {Path(options.plans).as_posix()}/")
            return 2
        plan_files = [path for path in plan_files if path.stem in options.only]
    if not plan_files:
        print(f"ERROR no plans found in {Path(options.plans).as_posix()}/")
        return 2

    started = time.monotonic()
    rows = []
    for number, plan_path in enumerate(plan_files, start=1):
        test_id = plan_path.stem
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        requirement_id = plan["requirement_id"]
        try:
            result = check_plan(plan, workers=options.workers)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            print(f"[{number}/{len(plan_files)}] {test_id}: ERROR {exc}")
            return 1
        rows.append((test_id, result))
        ratio = f"{len(result['killed'])}/{len(result['relevant'])}" if result["kill_rate"] is not None else "-"
        print(
            f"[{number:>2}/{len(plan_files)}] {test_id:<42} {requirement_id:<13} {result['verdict']:<16} "
            f"{ratio:<4} {result['duration_s']:>5.1f}s"
        )

    report_path = Path(options.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_bytes(render_report(rows).encode("utf-8"))
    killed, relevant = overall_kill_rate([result for _, result in rows])
    print(f"\nOverall kill rate: {killed}/{relevant}" + (f" ({killed / relevant:.0%})" if relevant else ""))
    print(f"Report: {report_path.as_posix()}")
    print(f"Total time: {time.monotonic() - started:.1f}s for {len(rows)} test(s)")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
