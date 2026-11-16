"""Pydantic constraints for AI-generated test plans.

A plan is data, not code: a list of catalog actions with user-facing arguments.
Every error names the step and field and says what to do instead, because the
messages are fed back to the AI for a retry.
"""

import difflib
import keyword
import re
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from blocks.telemetry import FIXTURE_PARAMS
from engine.catalog import ACTIONS, LOCATOR_PARAMS

MAX_STEPS = 40
RESERVED_NAMES = {*FIXTURE_PARAMS, "ui_blocks", "api_blocks", "check_blocks", "macro_blocks"}
ASSERTION_PREFIXES = ("ui.expect_", "check.")

_TEMPLATE = re.compile(r"\{\{.*?\}\}|\$\{.*?\}")

# (what it looks like, pattern), checked in order on locator params only.
_SELECTOR_RULES = (
    ("an XPath", re.compile(r"^\s*\(?/|xpath=")),
    (
        "a Playwright selector engine",
        re.compile(r"(?:^|[^\w\[-])(?:text|role|data-testid|id)=|internal:|>>"),
    ),
    (
        "a CSS selector",
        re.compile(r"^\s*[#.][A-Za-z_-]|css=|\[\s*(?:data-|aria-|[A-Za-z_][\w-]*\s*[~|^$*]?=)| > "),
    ),
)
_USE_VISIBLE_TEXT = "use the visible text or accessible name of the element"
_NO_STEP_ID = "?"  # placeholder in messages when the step's own step_id is invalid or missing


class VarRef(BaseModel):
    """Reference to a value saved by an earlier step: {"var": "<name>"}."""

    model_config = ConfigDict(extra="forbid")

    var: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")


ArgValue = VarRef | bool | int | FiniteFloat | str | None


class TestStep(BaseModel):
    """One catalog action with its arguments."""

    __test__ = False  # not a pytest test class, despite the name

    model_config = ConfigDict(extra="forbid")

    step_id: str = Field(pattern=r"^s\d+$")
    action: Literal[*ACTIONS]
    args: dict[str, ArgValue] = Field(default_factory=dict)
    save_as: str | None = None

    @field_validator("args")
    @classmethod
    def _args_are_user_facing(cls, args: dict, info: ValidationInfo) -> dict:
        """No templating anywhere; no selectors in locator params."""
        step_id = info.data.get("step_id", _NO_STEP_ID)
        problems = []
        for name, value in args.items():
            if not isinstance(value, str):
                continue
            where = f"steps[{step_id}].args.{name}"
            if _TEMPLATE.search(value):
                problems.append(
                    f'{where}: templating is not supported; pass {{"var": "<name>"}} as the whole value '
                    "to use something saved by an earlier step"
                )
            elif name in LOCATOR_PARAMS:
                kind = next((kind for kind, pattern in _SELECTOR_RULES if pattern.search(value)), None)
                if kind:
                    problems.append(f"{where}: looks like {kind}; {_USE_VISIBLE_TEXT}")
        if problems:
            raise ValueError("\n".join(problems))
        return args

    @field_validator("save_as")
    @classmethod
    def _save_as_is_a_safe_name(cls, name: str | None, info: ValidationInfo) -> str | None:
        if name is None:
            return name
        where = f"steps[{info.data.get('step_id', _NO_STEP_ID)}].save_as"
        if not name.isidentifier():
            raise ValueError(f"{where}: {name!r} is not a valid variable name; use snake_case like 'user_id'")
        if keyword.iskeyword(name):
            raise ValueError(f"{where}: {name!r} is a Python keyword; use a descriptive name like 'user_id'")
        if name in RESERVED_NAMES:
            raise ValueError(f"{where}: {name!r} is reserved by the test runtime; use a descriptive name like 'user_id'")
        return name


class TestOrchestrator(BaseModel):
    """A whole test plan: metadata plus ordered steps."""

    __test__ = False  # not a pytest test class, despite the name

    model_config = ConfigDict(extra="forbid")

    test_id: str = Field(pattern=r"^[a-z0-9_]+$")
    requirement_id: str = Field(pattern=r"^REQ-[A-Z0-9-]+$")
    title: str = Field(min_length=1)
    test_case_id: str | None = Field(default=None, pattern=r"^TC-[A-Z0-9-]+-\d{2}$")  # the STD test case, if known
    start: Literal["logged_in", "anonymous"] = "logged_in"  # which page fixture the test starts from
    steps: list[TestStep] = Field(min_length=1, max_length=MAX_STEPS)

    @model_validator(mode="after")
    def _plan_is_consistent(self) -> "TestOrchestrator":
        """Cross-step rules: unique ids, args match the catalog, variables flow forward."""
        problems = []
        seen_ids = set()
        saved_by = {}  # variable name -> step_id that saved it (so far)
        saved_anywhere = {step.save_as: step.step_id for step in self.steps if step.save_as}

        for step in self.steps:
            step_id = step.step_id
            here = f"steps[{step_id}]"
            action = ACTIONS[step.action]
            allowed = [*action["required"], *action["optional"]]

            if step_id in seen_ids:
                problems.append(f"{here}: duplicate step_id; number the steps s1, s2, s3, ... without repeats")
            seen_ids.add(step_id)

            for name, value in step.args.items():
                where = f"{here}.args.{name}"
                if name in FIXTURE_PARAMS:
                    problems.append(f"{where}: do not pass {name!r}; the runtime injects it, so remove this argument")
                elif name not in allowed:
                    problems.append(
                        f"{where}: unknown argument for {step.action}; allowed arguments: {', '.join(allowed) or 'none'}"
                    )
                if isinstance(value, VarRef) and value.var not in saved_by:
                    if value.var in saved_anywhere:
                        fix = f"it is saved by {saved_anywhere[value.var]}, which does not run before this step; reorder the steps"
                    else:
                        fix = "add save_as to the earlier step that produces the value, or fix the name"
                    problems.append(f"{where}: variable {value.var!r} is not saved by an earlier step; {fix}")

            for name in action["required"]:
                if name not in step.args:
                    problems.append(f"{here}.args: missing required argument {name!r} for {step.action}; add it")

            if step.save_as is not None:
                if not action["returns"]:
                    problems.append(f"{here}.save_as: {step.action} does not return a value; remove save_as")
                elif step.save_as in saved_by:
                    problems.append(
                        f"{here}.save_as: {step.save_as!r} was already saved by {saved_by[step.save_as]}; "
                        "use a different name"
                    )
                else:
                    saved_by[step.save_as] = step_id

        if not any(step.action.startswith(ASSERTION_PREFIXES) for step in self.steps):
            problems.append("steps: the plan asserts nothing; add at least one ui.expect_* or check.* step")

        if problems:
            raise ValueError("\n".join(problems))
        return self


def validate_plan(data: dict) -> TestOrchestrator:
    """Validate raw AI output; raises pydantic.ValidationError with instructive messages."""
    return TestOrchestrator.model_validate(data)


_PATTERN_HINTS = {
    "step_id": "use 's' followed by a number, e.g. 's1', 's2'",
    "test_id": "use lowercase letters, digits and underscores, e.g. 'login_shows_welcome'",
    "requirement_id": "use 'REQ-' followed by capitals, digits or dashes, e.g. 'REQ-USERS-001'",
    "test_case_id": "use the STD test case id, 'TC-' + the requirement id + '-NN', e.g. 'TC-REQ-USERS-01-02'",
    "var": "use the plain name given in an earlier step's save_as, e.g. 'user_id'",
}


def _error_location(loc: tuple, data) -> str:
    """Dotted location, with 'steps.<i>' rewritten to 'steps[<step_id>]' when the raw step has one."""
    if not loc:
        return "plan"
    parts = [str(part) for part in loc]
    if len(loc) >= 2 and loc[0] == "steps" and isinstance(loc[1], int):
        label = loc[1]
        try:
            step_id = data["steps"][loc[1]]["step_id"]
            if isinstance(step_id, str) and step_id:
                label = step_id
        except (KeyError, IndexError, TypeError):
            pass
        parts[:2] = [f"steps[{label}]"]
    return ".".join(parts)


def _error_line(error: dict, where: str) -> str:
    """One instructive line for a built-in Pydantic error."""
    kind, value = error["type"], error["input"]
    field = error["loc"][-1] if error["loc"] else None
    if kind == "literal_error" and field == "action":
        close = difflib.get_close_matches(str(value), list(ACTIONS), n=3, cutoff=0.4)
        hint = f"did you mean {' or '.join(close)}?" if close else "no action has a similar name"
        return f"{where}: unknown action {value!r}; {hint} Use only actions from the catalog"
    if kind == "string_pattern_mismatch":
        return f"{where}: {value!r} has the wrong format; {_PATTERN_HINTS.get(field, error['msg'])}"
    if kind == "extra_forbidden":
        model = TestStep if len(error["loc"]) > 2 else TestOrchestrator
        return f"{where}: unknown field; remove it. Allowed fields: {', '.join(model.model_fields)}"
    if kind == "missing":
        return f"{where}: required field is missing; add it"
    return f"{where}: {error['msg']}"


def plan_errors(data: dict) -> list[str]:
    """All problems of a raw plan as readable lines keyed by step_id ([] if valid): AI retry feedback."""
    try:
        validate_plan(data)
        return []
    except ValidationError as exc:
        errors = exc.errors()

    lines = []
    for error in errors:
        loc = error["loc"]
        if error["type"] == "value_error":
            # Our own validators: one ready-made 'steps[<step_id>]...' line per problem.
            # (A step whose own step_id is invalid is named by its raw id or index instead.)
            placeholder = f"steps[{_NO_STEP_ID}]"
            lines.extend(
                _error_location(loc[:2], data) + line.removeprefix(placeholder) if line.startswith(placeholder) else line
                for line in str(error["ctx"]["error"]).splitlines()
            )
        elif len(loc) > 4 and loc[0] == "steps" and loc[2] == "args":
            # An arg value matched no allowed type; Pydantic reports once per type, we say it once.
            lines.append(
                f"{_error_location(loc[:4], data)}: must be a string, number, boolean, null "
                'or {"var": "<name>"}; lists and nested objects are not allowed'
            )
        else:
            lines.append(_error_line(error, _error_location(loc, data)))
    return list(dict.fromkeys(lines))
