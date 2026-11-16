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


@step_logger
def field_equals(obj, field, expected) -> None:
    """Assert obj[field] == expected, for the dicts returned by api blocks"""
    if not isinstance(obj, dict):
        raise ValueError(f"cannot read field {field!r} from a {type(obj).__name__}; pass a dict saved from an api block")
    if field not in obj:
        raise LookupError(f"no field {field!r}; available fields: {', '.join(map(str, obj)) or 'none'}")
    if obj[field] != expected:
        raise AssertionError(f"field {field!r}: expected {expected!r} but got {obj[field]!r}")
