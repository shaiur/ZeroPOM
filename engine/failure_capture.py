"""Failure capture: one structured JSON record per failing plan-based test (deterministic, no AI).

The root conftest calls capture_failure() from its pytest_runtest_makereport hook, only when env
ZEROPOM_CAPTURE_FAILURES=<dir> is set. The record is the healing agent's only view of a failure:

    {"test_id", "requirement_id", "source_plan", "step_id", "action", "phase", "error",
     "locator_args", "aria_snapshot"}

step_id/action come from the traceback object plus the test's .map.json source map (step_for_line):
the generated .py file is never opened as text. locator_args are the locator arguments (text, label,
...) of the block calls that were running, innermost first, read from the @step_logger frames.
Every text field has a hard size cap.
"""

import json
import os
import re
from pathlib import Path

from engine.catalog import LOCATOR_PARAMS
from engine.transpiler import step_for_line

CAPTURE_ENV = "ZEROPOM_CAPTURE_FAILURES"
MAX_ERROR_CHARS = 1_500
MAX_ARIA_CHARS = 4_000
MAX_LOCATOR_ARGS = 6
MAX_LOCATOR_CHARS = 200
ARIA_TIMEOUT_MS = 3_000
PAGE_FIXTURES = ("page", "logged_in_page", "app_page")
_MIN_WORD = 4  # words shorter than this are too common to anchor the ARIA excerpt on
_TRIM_MARK = "# ... (trimmed)"


def cut(text: str, limit: int) -> str:
    """text, or its first limit-3 characters plus '...'."""
    return text if len(text) <= limit else text[: limit - 3] + "..."


def failing_frame(tb, test_file) -> tuple[int | None, list[dict]]:
    """(line, block calls) for a traceback: the deepest line in test_file, and the @step_logger
    calls below it as their bound arguments, innermost first.

    Works on the traceback object only: frame code file names, line numbers and locals.
    """
    test_file = os.path.normcase(os.path.abspath(test_file))
    line, calls = None, []
    while tb is not None:
        frame = tb.tb_frame
        if os.path.normcase(os.path.abspath(frame.f_code.co_filename)) == test_file:
            line, calls = tb.tb_lineno, []  # a deeper test-file frame restarts the block list
        elif line is not None and frame.f_code.co_name == "wrapper" and isinstance(frame.f_locals.get("arguments"), dict):
            calls.append(frame.f_locals["arguments"])  # a @step_logger wrapper (blocks/telemetry.py)
        tb = tb.tb_next
    return line, list(reversed(calls))


def locator_args(calls: list[dict]) -> list[str]:
    """String locator arguments (text, label, row_text, ...) of block calls, innermost first, no repeats."""
    found = []
    for arguments in calls:
        for name in sorted(LOCATOR_PARAMS & set(arguments)):
            value = arguments[name]
            if isinstance(value, str) and value.strip() and value not in found:
                found.append(cut(value, MAX_LOCATOR_CHARS))
    return found[:MAX_LOCATOR_ARGS]


def _anchor(lines: list[str], hints: list[str]) -> int | None:
    """Index of the first line containing a hint (whole hints first, then their longer words)."""
    lowered = [line.lower() for line in lines]
    words = [word for hint in hints for word in re.findall(r"\w+", hint) if len(word) >= _MIN_WORD]
    for needle in [*hints, *sorted(words, key=len, reverse=True)]:
        needle = needle.lower()
        for index, line in enumerate(lowered):
            if needle in line:
                return index
    return None


def trim_aria_snapshot(snapshot: str | None, hints: list[str], limit: int = MAX_ARIA_CHARS) -> str | None:
    """At most `limit` characters of an ARIA snapshot (YAML lines).

    Prefers the region around the first line that mentions a hint (a locator argument of the failing
    step, or a word of it); otherwise keeps the head. Cut parts are marked with a '# ... (trimmed)' line.
    """
    if snapshot is None or len(snapshot) <= limit:
        return snapshot
    lines = [cut(line, limit // 2) for line in snapshot.splitlines()]
    budget = limit - 2 * (len(_TRIM_MARK) + 1)
    anchor = _anchor(lines, hints) or 0
    start = end = anchor  # the window is lines[start:end]
    size = 0
    grew = True
    while grew:
        grew = False
        for index in (end, start - 1):  # below first, then above: context after the anchor matters more
            if 0 <= index < len(lines) and not (start <= index < end) and size + len(lines[index]) + 1 <= budget:
                size += len(lines[index]) + 1
                start, end = min(start, index), max(end, index + 1)
                grew = True
    window = lines[start:end]
    if start > 0:
        window.insert(0, _TRIM_MARK)
    if end < len(lines):
        window.append(_TRIM_MARK)
    return "\n".join(window)


def aria_snapshot(page) -> str | None:
    """The page's ARIA snapshot, or None when there is no page or it cannot be read."""
    if page is None:
        return None
    try:
        return page.locator("body").aria_snapshot(timeout=ARIA_TIMEOUT_MS)
    except Exception:  # a closed page or a crashed browser must not break the test report
        return None


def failure_record(*, source_map: dict, test_file, requirement_id, phase: str, excinfo, page) -> dict:
    """The structured record of one failure (see the module docstring)."""
    line, calls = failing_frame(excinfo.tb, test_file) if excinfo is not None else (None, [])
    map_path = Path(test_file).with_suffix(".map.json")
    step_id = step_for_line(map_path, line) if line is not None else None
    action = source_map["lines"][str(line)]["action"] if step_id is not None else None
    hints = locator_args(calls)
    error = f"{excinfo.type.__name__}: {excinfo.value}" if excinfo is not None else "unknown error"
    return {
        "test_id": source_map["test_id"],
        "requirement_id": requirement_id,
        "source_plan": source_map["source_plan"],
        "step_id": step_id,
        "action": action,
        "phase": phase,
        "error": cut(error, MAX_ERROR_CHARS),
        "locator_args": hints,
        "aria_snapshot": trim_aria_snapshot(aria_snapshot(page), hints),
    }


def capture_failure(item, call, report, folder) -> Path | None:
    """Write <folder>/<test_id>.json for a failing plan-based test; return its path (None if skipped).

    Plan-based means: marked `generated` with a .map.json next to the test file. The first failure of a
    test wins (a teardown error after a failing call does not overwrite the call's record).
    """
    if not report.failed or item.get_closest_marker("generated") is None:
        return None
    map_path = Path(item.path).with_suffix(".map.json")
    if not map_path.is_file():
        return None
    source_map = json.loads(map_path.read_text(encoding="utf-8"))
    out = Path(folder) / f"{source_map['test_id']}.json"
    if out.exists():
        return None
    marker = item.get_closest_marker("requirement")
    page = next((item.funcargs[name] for name in PAGE_FIXTURES if name in getattr(item, "funcargs", {})), None)
    record = failure_record(
        source_map=source_map,
        test_file=item.path,
        requirement_id=marker.args[0] if marker and marker.args else None,
        phase=report.when,
        excinfo=call.excinfo,
        page=page,
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes((json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return out
