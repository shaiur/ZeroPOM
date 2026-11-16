"""Step telemetry: every public block runs inside a named, masked Allure step."""

import functools
import inspect

import allure

FIXTURE_PARAMS = ("page", "api")  # injected by the runtime, never shown in step titles
SENSITIVE_WORDS = ("password", "token", "secret")
FIELD_NAME_PARAMS = ("label", "text")  # args that name the field a `value` is typed into
MAX_VALUE_LENGTH = 40


def _is_sensitive(name) -> bool:
    return isinstance(name, str) and any(word in name.lower() for word in SENSITIVE_WORDS)


def _format_args(arguments: dict) -> str:
    """Render call arguments as 'name=value, ...' with secrets masked and long values cut."""
    # A value typed into a field labelled e.g. "Password" is a secret too.
    secret_field = any(_is_sensitive(arguments.get(param)) for param in FIELD_NAME_PARAMS)
    parts = []
    for name, value in arguments.items():
        if name in FIXTURE_PARAMS:
            continue
        if _is_sensitive(name) or (name == "value" and secret_field):
            shown = "***"
        else:
            shown = repr(value)
            if len(shown) > MAX_VALUE_LENGTH:
                shown = shown[: MAX_VALUE_LENGTH - 3] + "..."
        parts.append(f"{name}={shown}")
    return ", ".join(parts)


def _start_trace_group(page, title: str) -> bool:
    """Open a group in the Playwright trace when this Playwright version supports it."""
    tracing = getattr(getattr(page, "context", None), "tracing", None)
    if not hasattr(tracing, "group"):
        return False
    tracing.group(title)
    return True


def _attach_screenshot(page, exc: Exception, title: str) -> None:
    """Attach one PNG per failure (the innermost step takes it); never mask the real error."""
    if page is None or getattr(exc, "_zeropom_screenshot", False):
        return
    exc._zeropom_screenshot = True
    try:
        allure.attach(page.screenshot(timeout=5000), name=title, attachment_type=allure.attachment_type.PNG)
    except Exception:
        pass


def step_logger(fn):
    """Decorate a block: Allure step + trace group, and failures prefixed with the step title."""
    signature = inspect.signature(fn)
    namespace = fn.__module__.rsplit(".", 1)[-1].removesuffix("_blocks")

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        arguments = signature.bind_partial(*args, **kwargs).arguments
        title = f"{namespace}.{fn.__name__}({_format_args(arguments)})"
        page = arguments.get("page")
        with allure.step(title):
            grouped = _start_trace_group(page, title)
            try:
                return fn(*args, **kwargs)
            except Exception as exc:
                _attach_screenshot(page, exc, title)
                # Same exception object (so same type and traceback), message prefixed with the step.
                exc.args = (f"{title}: {exc}",)
                raise
            finally:
                if grouped:
                    page.context.tracing.group_end()

    wrapper._zeropom_block = True
    return wrapper
