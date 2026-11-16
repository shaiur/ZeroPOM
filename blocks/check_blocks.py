"""Check blocks (namespace "check"): plain value assertions, no fixture needed."""

import re

from blocks.telemetry import step_logger


@step_logger
def equal(actual, expected) -> None:
    """Assert two values are equal"""
    if actual != expected:
        raise AssertionError(f"expected {expected!r} but got {actual!r}")


@step_logger
def contains(container, item) -> None:
    """Assert item is in container (substring of a text, member of a list, key of a dict)"""
    try:
        found = item in container
    except TypeError:
        raise ValueError(f"cannot look for {item!r} inside a {type(container).__name__}") from None
    if not found:
        raise AssertionError(f"{item!r} was not found in {container!r}")


@step_logger
def matches(value, pattern: str) -> None:
    """Assert the whole value matches a regex pattern, e.g. '^U-[0-9]+$'"""
    try:
        matched = re.fullmatch(pattern, str(value))
    except re.error as exc:
        raise ValueError(f"{pattern!r} is not a valid regex: {exc}") from None
    if not matched:
        raise AssertionError(f"{value!r} does not match the pattern {pattern!r}")
