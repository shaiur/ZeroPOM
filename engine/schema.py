"""Pydantic constraints for AI-generated test plans.

A plan is data, not code: a list of catalog actions with user-facing arguments.
Every error names the step and field and says what to do instead, because the
messages are fed back to the AI for a retry.
"""

import keyword
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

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


class VarRef(BaseModel):
    """Reference to a value saved by an earlier step: {"var": "<name>"}."""

    model_config = ConfigDict(extra="forbid")

    var: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")


ArgValue = VarRef | bool | int | float | str | None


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
        step_id = info.data.get("step_id", "step")
        problems = []
        for name, value in args.items():
            if not isinstance(value, str):
                continue
            where = f"{step_id}.args.{name}"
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
        where = f"{info.data.get('step_id', 'step')}.save_as"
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
            action = ACTIONS[step.action]
            allowed = [*action["required"], *action["optional"]]

            if step_id in seen_ids:
                problems.append(f"{step_id}: duplicate step_id; number the steps s1, s2, s3, ... without repeats")
            seen_ids.add(step_id)

            for name, value in step.args.items():
                where = f"{step_id}.args.{name}"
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
                    problems.append(f"{step_id}.args: missing required argument {name!r} for {step.action}; add it")

            if step.save_as is not None:
                if not action["returns"]:
                    problems.append(f"{step_id}.save_as: {step.action} does not return a value; remove save_as")
                elif step.save_as in saved_by:
                    problems.append(
                        f"{step_id}.save_as: {step.save_as!r} was already saved by {saved_by[step.save_as]}; "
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
