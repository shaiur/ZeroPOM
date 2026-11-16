"""Unit tests (no browser): the schema rejects bad AI output, the catalog stays small,
macros stay one layer deep and telemetry keeps failures readable."""

import ast
import inspect
import re

import pytest
from pydantic import ValidationError

from blocks import macro_blocks
from blocks.telemetry import _format_args, step_logger
from engine import catalog, schema
from engine.schema import plan_errors, validate_plan


def step(step_id: str, action: str, save_as: str | None = None, **args) -> dict:
    data = {"step_id": step_id, "action": action, "args": args}
    if save_as is not None:
        data["save_as"] = save_as
    return data


def plan(*steps: dict, **overrides) -> dict:
    return {
        "test_id": "new_user_is_listed",
        "requirement_id": "REQ-USERS-001",
        "title": "A user created through the API is listed in the users table",
        "steps": list(steps),
        **overrides,
    }


ASSERTION = step("s99", "ui.expect_visible", text="Welcome, admin")
CREATE_USER = step("s1", "api.create_user", save_as="user_id", name="Noa Peretz", email="noa@example.com")


# --- Valid plans ---------------------------------------------------------------


def test_accepts_api_to_ui_state_passing():
    validated = validate_plan(
        plan(
            CREATE_USER,
            step("s2", "ui.open_page", path="/"),
            step("s3", "ui.read_table_cell", save_as="shown_id", row_text="Noa Peretz", column="ID"),
            step("s4", "check.equal", actual={"var": "shown_id"}, expected={"var": "user_id"}),
            step("s5", "api.delete_user", user_id={"var": "user_id"}),
        )
    )

    assert [s.step_id for s in validated.steps] == ["s1", "s2", "s3", "s4", "s5"]
    assert validated.steps[0].save_as == "user_id"
    assert validated.steps[3].args["expected"] == schema.VarRef(var="user_id")


def test_value_params_are_not_locator_checked():
    validated = validate_plan(
        plan(
            step("s1", "api.create_user", name="//Weird <Name>", email="#hash.tag@example.com", role=".admin"),
            step("s2", "ui.smart_fill", label="Email", value="div > span >> text=x"),
            step("s3", "ui.open_page", path="/"),
            ASSERTION,
        )
    )

    assert validated.steps[0].args["email"] == "#hash.tag@example.com"


def test_scalar_args_keep_their_json_type():
    validated = validate_plan(
        plan(
            step("s1", "api.add_to_cart", product_name="Wireless Mouse", quantity=2),
            step("s2", "ui.smart_click", text="Create", exact=True, within=None),
            step("s3", "check.equal", actual=1.5, expected="2"),
        )
    )

    assert validated.steps[0].args["quantity"] == 2 and type(validated.steps[0].args["quantity"]) is int
    assert validated.steps[1].args == {"text": "Create", "exact": True, "within": None}
    assert validated.steps[2].args == {"actual": 1.5, "expected": "2"}


# --- Rejected plans ------------------------------------------------------------

USE_TEXT = "use the visible text or accessible name"

SELECTOR_CASES = {
    "xpath_double_slash": ("//button[@id='save']", "steps[s1].args.text: looks like an XPath"),
    "xpath_absolute": ("/html/body/div[2]/button", "steps[s1].args.text: looks like an XPath"),
    "xpath_grouped": ("(//button)[1]", "steps[s1].args.text: looks like an XPath"),
    "xpath_engine": ("xpath=//button", "steps[s1].args.text: looks like an XPath"),
    "css_id": ("#create-user-button", "steps[s1].args.text: looks like a CSS selector"),
    "css_class": (".product-card", "steps[s1].args.text: looks like a CSS selector"),
    "css_engine": ("css=button", "steps[s1].args.text: looks like a CSS selector"),
    "css_attribute": ("button[data-test='save']", "steps[s1].args.text: looks like a CSS selector"),
    "css_attribute_equals": ("input[name=email]", "steps[s1].args.text: looks like a CSS selector"),
    "css_child": ("form > button", "steps[s1].args.text: looks like a CSS selector"),
    "engine_text": ("text=Log in", "steps[s1].args.text: looks like a Playwright selector engine"),
    "engine_role": ("role=button[name='Log in']", "steps[s1].args.text: looks like a Playwright selector engine"),
    "engine_testid": ("data-testid=submit", "steps[s1].args.text: looks like a Playwright selector engine"),
    "engine_internal": ("internal:label=Email", "steps[s1].args.text: looks like a Playwright selector engine"),
    "engine_chain": ("Users >> Delete", "steps[s1].args.text: looks like a Playwright selector engine"),
}


@pytest.mark.parametrize("selector, fragment", SELECTOR_CASES.values(), ids=SELECTOR_CASES.keys())
def test_rejects_selectors_in_locator_params(selector, fragment):
    with pytest.raises(ValidationError) as error:
        validate_plan(plan(step("s1", "ui.smart_click", text=selector), ASSERTION))

    assert fragment in str(error.value)
    assert USE_TEXT in str(error.value)


@pytest.mark.parametrize("param", sorted(catalog.LOCATOR_PARAMS))
def test_every_locator_param_is_checked(param):
    actions = {
        "text": ("ui.smart_click", {}),
        "within": ("ui.smart_click", {"text": "Add to cart"}),
        "label": ("ui.smart_fill", {"value": "x"}),
        "option": ("ui.smart_select", {"label": "Role"}),
        "row_text": ("ui.expect_table_row", {}),
        "button_text": ("ui.click_in_table_row", {"row_text": "Bob Levi"}),
        "column": ("ui.read_table_cell", {"row_text": "Bob Levi"}),
    }
    action, other_args = actions[param]

    with pytest.raises(ValidationError, match=re.escape(f"steps[s1].args.{param}: looks like a CSS selector")):
        validate_plan(plan(step("s1", action, **other_args, **{param: "#users-body"}), ASSERTION))


@pytest.mark.parametrize("value", ["{{user_id}}", "${user_id}", "Hello {{ name }}!", "id-${id}"])
def test_rejects_templating_in_any_arg(value):
    with pytest.raises(ValidationError) as error:
        validate_plan(plan(step("s1", "ui.smart_fill", label="Name", value=value), ASSERTION))

    assert "steps[s1].args.value: templating is not supported" in str(error.value)
    assert '{"var": "<name>"}' in str(error.value)


REJECTED_PLANS = {
    "unknown_action": (
        plan(step("s1", "ui.click_css", text="Save"), ASSERTION),
        "Input should be 'ui.open_page'",
    ),
    "unknown_arg": (
        plan(step("s1", "ui.smart_click", text="Save", selector="Save"), ASSERTION),
        "steps[s1].args.selector: unknown argument for ui.smart_click; allowed arguments: text, role, exact, within, force",
    ),
    "missing_required_arg": (
        plan(step("s1", "ui.smart_fill", label="Name"), ASSERTION),
        "steps[s1].args: missing required argument 'value' for ui.smart_fill",
    ),
    "page_in_args": (
        plan(step("s1", "ui.smart_click", page="page", text="Save"), ASSERTION),
        "steps[s1].args.page: do not pass 'page'",
    ),
    "api_in_args": (
        plan(step("s1", "api.list_users", api="api"), ASSERTION),
        "steps[s1].args.api: do not pass 'api'",
    ),
    "undefined_var": (
        plan(step("s1", "api.get_user", user_id={"var": "user_id"}), ASSERTION),
        "steps[s1].args.user_id: variable 'user_id' is not saved by an earlier step; add save_as",
    ),
    "var_used_before_it_is_saved": (
        plan(step("s2", "api.get_user", user_id={"var": "user_id"}), CREATE_USER, ASSERTION),
        "steps[s2].args.user_id: variable 'user_id' is not saved by an earlier step; it is saved by s1",
    ),
    "var_with_extra_keys": (
        plan(CREATE_USER, step("s2", "api.get_user", user_id={"var": "user_id", "default": "U-1"}), ASSERTION),
        "Extra inputs are not permitted",
    ),
    "non_scalar_arg": (
        plan(step("s1", "check.equal", actual=["a"], expected=["a"])),
        "steps.0.args.actual",
    ),
    "duplicate_step_id": (
        plan(step("s1", "ui.open_page"), step("s1", "ui.expect_visible", text="Users")),
        "steps[s1]: duplicate step_id",
    ),
    "bad_step_id": (
        plan(step("step-1", "ui.open_page"), ASSERTION),
        "steps.0.step_id",
    ),
    "duplicate_save_as": (
        plan(CREATE_USER, step("s2", "api.list_users", save_as="user_id"), ASSERTION),
        "steps[s2].save_as: 'user_id' was already saved by s1",
    ),
    "save_as_on_non_returning_action": (
        plan(step("s1", "ui.smart_click", save_as="result", text="Create"), ASSERTION),
        "steps[s1].save_as: ui.smart_click does not return a value; remove save_as",
    ),
    "save_as_not_an_identifier": (
        plan(step("s1", "api.list_users", save_as="user-id"), ASSERTION),
        "steps[s1].save_as: 'user-id' is not a valid variable name",
    ),
    "save_as_keyword": (
        plan(step("s1", "api.list_users", save_as="class"), ASSERTION),
        "steps[s1].save_as: 'class' is a Python keyword",
    ),
    "save_as_reserved_fixture": (
        plan(step("s1", "api.list_users", save_as="page"), ASSERTION),
        "steps[s1].save_as: 'page' is reserved",
    ),
    "save_as_reserved_module": (
        plan(step("s1", "api.list_users", save_as="ui_blocks"), ASSERTION),
        "steps[s1].save_as: 'ui_blocks' is reserved",
    ),
    "no_assertion_step": (
        plan(step("s1", "ui.open_page"), step("s2", "ui.smart_click", text="Log in")),
        "steps: the plan asserts nothing; add at least one ui.expect_* or check.* step",
    ),
    "no_steps": (plan(), "steps"),
    "more_than_40_steps": (
        plan(*[step(f"s{n}", "ui.expect_visible", text="Users") for n in range(1, 42)]),
        "List should have at most 40 items",
    ),
    "extra_plan_field": (plan(ASSERTION, author="AI"), "author"),
    "extra_step_field": (plan({**ASSERTION, "comment": "check login"}), "steps.0.comment"),
    "bad_test_id": (plan(ASSERTION, test_id="New User"), "test_id"),
    "bad_requirement_id": (plan(ASSERTION, requirement_id="JIRA-12"), "requirement_id"),
    "empty_title": (plan(ASSERTION, title=""), "title"),
}


@pytest.mark.parametrize("bad_plan, fragment", REJECTED_PLANS.values(), ids=REJECTED_PLANS.keys())
def test_rejects_bad_plan(bad_plan, fragment):
    with pytest.raises(ValidationError) as error:
        validate_plan(bad_plan)

    assert fragment in str(error.value)


def test_exactly_40_steps_are_accepted():
    steps = [step(f"s{n}", "ui.expect_visible", text="Users") for n in range(1, 41)]

    assert len(validate_plan(plan(*steps)).steps) == 40


def test_start_defaults_to_logged_in_and_accepts_anonymous():
    assert validate_plan(plan(ASSERTION)).start == "logged_in"
    assert validate_plan(plan(ASSERTION, start="anonymous")).start == "anonymous"
    assert any(line.startswith("start: ") for line in plan_errors(plan(ASSERTION, start="admin")))


def test_non_finite_numbers_are_rejected():
    lines = plan_errors(plan(step("s1", "check.equal", actual=float("inf"), expected=1)))

    assert len(lines) == 1 and lines[0].startswith("steps[s1].args.actual: must be a string, number")


def test_plan_errors_names_steps_with_an_invalid_step_id_by_their_raw_id():
    lines = plan_errors(plan(step("step2", "ui.smart_fill", save_as="class", label="#username", value="admin")))

    assert "steps[step2].args.label: looks like a CSS selector; use the visible text or accessible name of the element" in lines
    assert any(line.startswith("steps[step2].save_as: 'class' is a Python keyword") for line in lines)
    assert not any("?" in line for line in lines)


# --- plan_errors: retry feedback keyed by step_id ---------------------------------


def test_plan_errors_is_empty_for_a_valid_plan():
    assert plan_errors(plan(CREATE_USER, ASSERTION)) == []


def test_plan_errors_names_the_step_id_for_builtin_errors():
    lines = plan_errors(
        plan(
            step("s1", "ui.open_page"),
            step("s2", "ui.click", text="Log in"),
            {**step("s3", "ui.expect_visible", text="Users"), "comment": "check"},
            step("step-4", "ui.expect_visible", text="Users"),
        )
    )

    assert len(lines) == 3
    unknown_action, extra_field, bad_step_id = lines
    assert unknown_action.startswith("steps[s2].action: unknown action 'ui.click'; did you mean ui.smart_click")
    assert extra_field == "steps[s3].comment: unknown field; remove it. Allowed fields: step_id, action, args, save_as"
    assert bad_step_id.startswith("steps[step-4].step_id: 'step-4' has the wrong format; use 's' followed by a number")


def test_plan_errors_falls_back_to_the_index_without_a_step_id():
    lines = plan_errors(plan({"action": "ui.expect_visible", "args": {"text": "#users"}}))

    assert "steps[0].step_id: required field is missing; add it" in lines
    assert any(line.startswith("steps[0].args.text: looks like a CSS selector") for line in lines)


def test_plan_errors_custom_messages_use_the_same_step_form():
    lines = plan_errors(plan(step("s1", "ui.smart_click", save_as="result", selector="Save")))

    assert lines == [
        "steps[s1].args.selector: unknown argument for ui.smart_click; allowed arguments: text, role, exact, within, force",
        "steps[s1].args: missing required argument 'text' for ui.smart_click; add it",
        "steps[s1].save_as: ui.smart_click does not return a value; remove save_as",
        "steps: the plan asserts nothing; add at least one ui.expect_* or check.* step",
    ]


def test_plan_errors_reports_a_non_scalar_arg_once():
    lines = plan_errors(plan(step("s1", "check.equal", actual=["a"], expected="a")))

    assert len(lines) == 1 and lines[0].startswith("steps[s1].args.actual: must be a string, number, boolean, null")


def test_plan_errors_handles_top_level_problems():
    lines = plan_errors(plan(ASSERTION, test_id="New User", author="AI"))

    assert lines[0].startswith("test_id: 'New User' has the wrong format; use lowercase letters")
    assert lines[1] == "author: unknown field; remove it. Allowed fields: test_id, requirement_id, title, test_case_id, start, steps"
    assert len(plan_errors("not a plan")) == 1


# --- Catalog and block rules ---------------------------------------------------


def test_catalog_fits_the_context_budget():
    assert 0 < len(catalog.ACTIONS) < 50
    text = catalog.catalog_text()
    assert len(text) <= 4000
    assert text.count("\n") + 1 == len(catalog.ACTIONS)
    assert "ui.smart_click(text, role='button', exact=False, within=None, force=False) — " in text


def test_catalog_describes_fixtures_args_and_returns():
    click = catalog.ACTIONS["ui.smart_click"]
    assert click["module"] == "ui_blocks" and click["fixture"] == "page"
    assert click["required"] == ["text"]
    assert click["optional"] == {"role": "button", "exact": False, "within": None, "force": False}
    assert click["returns"] is False

    create = catalog.ACTIONS["api.create_user"]
    assert create["fixture"] == "api" and create["returns"] is True
    assert create["required"] == ["name", "email"] and create["optional"] == {"role": "viewer"}

    assert catalog.ACTIONS["check.equal"]["fixture"] is None
    assert catalog.ACTIONS["macro.create_user_via_ui"]["returns"] is True


def test_every_public_block_is_decorated_and_in_the_catalog():
    for namespace, module in catalog.BLOCK_MODULES.items():
        public = [
            name
            for name, fn in inspect.getmembers(module, inspect.isfunction)
            if fn.__module__ == module.__name__ and not name.startswith("_")
        ]
        assert public, f"{module.__name__} defines no public blocks"
        for name in public:
            assert getattr(getattr(module, name), "_zeropom_block", False), f"{namespace}.{name} lacks @step_logger"
            assert f"{namespace}.{name}" in catalog.ACTIONS

    for action in catalog.ACTIONS:
        namespace, name = action.split(".")
        assert getattr(catalog.BLOCK_MODULES[namespace], name)._zeropom_block is True


def test_locator_params_exist_in_the_catalog():
    used = {arg for action in catalog.ACTIONS.values() for arg in [*action["required"], *action["optional"]]}

    assert catalog.LOCATOR_PARAMS <= used


def test_macros_never_call_another_macro():
    tree = ast.parse(inspect.getsource(macro_blocks))
    defined = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    assert {"add_product_to_cart", "create_user_via_ui", "login_via_ui"} <= defined

    for function in (node for node in tree.body if isinstance(node, ast.FunctionDef)):
        for call in (node for node in ast.walk(function) if isinstance(node, ast.Call)):
            target = call.func
            called = target.id if isinstance(target, ast.Name) else getattr(target, "attr", None)
            via_other_module = isinstance(target, ast.Attribute) and not (
                isinstance(target.value, ast.Name) and target.value.id == "macro_blocks"
            )
            if called in defined and not via_other_module:
                pytest.fail(f"macro {function.name} calls {called}, which is defined in macro_blocks")


# --- Telemetry -----------------------------------------------------------------


@step_logger
def _failing_block(page, text, password=None, api_token=None, client_secret=None):
    """A stand-in block that always fails."""
    raise LookupError("nothing matches")


def test_step_logger_keeps_exception_type_and_prefixes_the_step_title():
    with pytest.raises(LookupError) as error:
        _failing_block(None, "Checkout")

    assert str(error.value) == "test_schema._failing_block(text='Checkout'): nothing matches"


def test_step_logger_masks_sensitive_arguments():
    with pytest.raises(LookupError) as error:
        _failing_block(None, "Log in", password="admin123", api_token="tok-1", client_secret="s3cr3t")

    message = str(error.value)
    assert "password=***, api_token=***, client_secret=***" in message
    for secret in ("admin123", "tok-1", "s3cr3t"):
        assert secret not in message


def test_step_logger_truncates_long_values_and_hides_fixtures():
    with pytest.raises(LookupError) as error:
        _failing_block("PAGE-OBJECT", "x" * 200)

    title = str(error.value).split(": ")[0]
    assert "PAGE-OBJECT" not in title and "page=" not in title
    assert title.endswith("...)") and len(title) < 80


def test_step_logger_preserves_signature_and_marks_blocks():
    assert list(inspect.signature(_failing_block).parameters) == ["page", "text", "password", "api_token", "client_secret"]
    assert _failing_block._zeropom_block is True
    assert _failing_block.__doc__ == "A stand-in block that always fails."


def test_title_masks_a_value_typed_into_a_sensitive_field():
    assert _format_args({"page": object(), "label": "Password", "value": "x"}) == "label='Password', value=***"
    assert _format_args({"label": "API token", "value": "abc"}) == "label='API token', value=***"
    assert _format_args({"text": "Client SECRET", "value": "abc"}) == "text='Client SECRET', value=***"


def test_title_shows_a_value_typed_into_an_ordinary_field():
    assert _format_args({"page": object(), "label": "Name", "value": "Dana"}) == "label='Name', value='Dana'"
    assert _format_args({"label": "Password", "exact": True}) == "label='Password', exact=True"


def test_smart_fill_step_title_masks_the_password_value():
    @step_logger
    def smart_fill(page, label, value):
        raise LookupError("no such field")

    with pytest.raises(LookupError) as masked:
        smart_fill(None, label="Password", value="admin123")
    with pytest.raises(LookupError) as shown:
        smart_fill(None, "Name", "Dana")

    assert str(masked.value) == "test_schema.smart_fill(label='Password', value=***): no such field"
    assert str(shown.value) == "test_schema.smart_fill(label='Name', value='Dana'): no such field"
