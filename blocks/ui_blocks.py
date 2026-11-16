"""UI blocks (namespace "ui"): atomic browser actions.

Elements are found only by role, label, accessible name and visible text.
Failure messages carry no block name: @step_logger prefixes it together with the arguments.
"""

import re

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page, expect
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from blocks.telemetry import step_logger

DEFAULT_TIMEOUT_MS = 5000
DEFAULT_ROLE = "button"
DISMISS_NAMES = ("Accept", "Accept cookies", "OK", "Got it", "Close")

_DISMISS_NAME = re.compile("^(?:" + "|".join(map(re.escape, DISMISS_NAMES)) + ")$", re.IGNORECASE)
_INTERCEPTED = "intercepts pointer events"

# True when `button` lives inside whatever covers the centre of `target`.
# The cover is widened to its largest ancestor that does not also contain the target.
_BUTTON_IS_IN_COVER_JS = """(target, button) => {
    const box = target.getBoundingClientRect();
    let cover = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
    if (!cover || target.contains(cover) || cover.contains(target)) return false;
    while (cover.parentElement && !cover.parentElement.contains(target)) cover = cover.parentElement;
    return cover.contains(button);
}"""


def _locate(page: Page, text: str, role: str | None, exact: bool) -> Locator:
    """Visible elements matching role + accessible name, or plain text when role is None."""
    found = page.get_by_role(role, name=text, exact=exact) if role else page.get_by_text(text, exact=exact)
    return found.filter(visible=True)


def _describe(text: str, role: str | None) -> str:
    return f"{role or 'text'} {text!r}"


def _appeared(locator: Locator, timeout_ms: int) -> bool:
    """Wait until at least one match is visible."""
    try:
        locator.first.wait_for(state="visible", timeout=timeout_ms)
        return True
    except PlaywrightTimeoutError:
        return False


def _single(locator: Locator, what: str, hint: str) -> Locator:
    """Wait for the locator, then require exactly one match."""
    if not _appeared(locator, DEFAULT_TIMEOUT_MS):
        raise LookupError(f"nothing visible matches {what} after {DEFAULT_TIMEOUT_MS} ms")
    count = locator.count()
    if count > 1:
        raise LookupError(f"{count} elements match {what}; {hint}")
    return locator


def _scope_within(page: Page, target: Locator, within: str) -> Locator:
    """Narrow target to the smallest container holding both it and the `within` text."""
    containers = page.locator("*").filter(has_text=within).filter(has=target)
    smallest = containers.filter(has_not=containers)
    return smallest.locator(target)


def _rows(page: Page, row_text: str | None = None) -> Locator:
    """Table data rows (rows with cells, so not the header), optionally containing row_text."""
    rows = page.get_by_role("row").filter(has=page.get_by_role("cell"))
    return rows if row_text is None else rows.filter(has_text=row_text)


def _single_row(page: Page, row_text: str) -> Locator:
    return _single(_rows(page, row_text), f"a table row containing {row_text!r}", "use a more specific row_text")


def _dismiss_cover(page: Page, target: Locator) -> bool:
    """Click a well-known dismiss button inside the overlay covering target. True if clicked."""
    target.scroll_into_view_if_needed(timeout=DEFAULT_TIMEOUT_MS)
    for button in page.get_by_role("button", name=_DISMISS_NAME).filter(visible=True).all():
        if target.evaluate(_BUTTON_IS_IN_COVER_JS, button.element_handle()):
            button.click(timeout=DEFAULT_TIMEOUT_MS)
            return True
    return False


def _click(page: Page, target: Locator, force: bool) -> None:
    """Click one resolved element: wait while disabled, dismiss a covering overlay, retry once."""
    try:
        if force:
            # A forced mouse click would land on whatever covers the target, so send the
            # click event straight to the element.
            target.dispatch_event("click", timeout=DEFAULT_TIMEOUT_MS)
            return
        try:
            expect(target).to_be_enabled(timeout=DEFAULT_TIMEOUT_MS)
        except AssertionError:
            raise TimeoutError(
                f"the element stayed disabled for {DEFAULT_TIMEOUT_MS} ms; complete the required fields first"
            ) from None
        # An overlay that is already up is cleared right away instead of timing out on it first.
        _dismiss_cover(page, target)
        try:
            target.click(timeout=DEFAULT_TIMEOUT_MS)
            return
        except PlaywrightTimeoutError as exc:
            if _INTERCEPTED not in str(exc):
                raise
            if not _dismiss_cover(page, target):
                names = ", ".join(DISMISS_NAMES)
                raise TimeoutError(
                    f"another element covers it and offers no dismiss button ({names}); close that overlay first"
                ) from None
        target.click(timeout=DEFAULT_TIMEOUT_MS)  # the single retry
    except PlaywrightTimeoutError as exc:
        if _INTERCEPTED in str(exc):
            raise TimeoutError("another element still covers it after dismissing an overlay") from None
        raise TimeoutError(f"the element was not clickable within {DEFAULT_TIMEOUT_MS} ms") from None


@step_logger
def open_page(page: Page, path: str = "/") -> None:
    """Open an app path and wait for the page to load"""
    try:
        page.goto(path, wait_until="load")
    except PlaywrightError as exc:
        raise AssertionError(f"the page did not load: {str(exc).splitlines()[0]}") from None


@step_logger
def smart_click(
    page: Page, text: str, role: str = DEFAULT_ROLE, exact: bool = False, within: str | None = None, force: bool = False
) -> None:
    """Click a button/link by its visible name; within=<nearby text> picks one of several matches"""
    by_role = _locate(page, text, role, exact)
    by_text = _locate(page, text, None, exact)
    if within is not None:
        by_role, by_text = (_scope_within(page, found, within) for found in (by_role, by_text))
    # Visible text is a fallback only for the default role; an explicit role is taken literally.
    candidates = by_role.or_(by_text) if role == DEFAULT_ROLE else by_role
    near = f" near {within!r}" if within is not None else ""
    if not _appeared(candidates, DEFAULT_TIMEOUT_MS):
        raise LookupError(
            f"nothing visible matches {_describe(text, role)}{near} after {DEFAULT_TIMEOUT_MS} ms; "
            "check the name and role, and hover its menu first if it sits in a hover menu"
        )
    target = by_role if by_role.count() else candidates
    count = target.count()
    if count > 1 and within is None:
        raise LookupError(f"{count} elements match; pass within=<text next to the one you want> to pick one")
    if count > 1:
        raise LookupError(f"{count} elements match{near}; use a more specific within text")
    _click(page, target, force)


@step_logger
def smart_fill(
    page: Page, label: str, value: str, exact: bool = True, clear_first: bool = True, press_enter: bool = False
) -> None:
    """Type a value into the field with this label (exact label match by default)"""
    field = _single(
        page.get_by_label(label, exact=exact).filter(visible=True),
        f"label {label!r}",
        "use the full label text with exact=True",
    )
    try:
        expect(field).to_be_editable(timeout=DEFAULT_TIMEOUT_MS)
    except (AssertionError, PlaywrightError):
        raise TimeoutError(
            f"the field is not editable after {DEFAULT_TIMEOUT_MS} ms (disabled, read-only or not an input)"
        ) from None
    field.fill(str(value) if clear_first else field.input_value() + str(value))
    if press_enter:
        field.press("Enter")


@step_logger
def smart_select(page: Page, label: str, option: str) -> None:
    """Choose an option (by its text or value) in the dropdown with this label"""
    dropdown = _single(
        page.get_by_label(label, exact=True).filter(visible=True), f"label {label!r}", "use a more specific label"
    )
    try:
        dropdown.select_option(str(option), timeout=DEFAULT_TIMEOUT_MS)
    except PlaywrightError:
        choices = ", ".join(dropdown.get_by_role("option").all_inner_texts())
        raise LookupError(f"could not select it; the dropdown offers: {choices or 'no options'}") from None


@step_logger
def hover(page: Page, text: str, role: str | None = None) -> None:
    """Hover an element to open its hover menu; then smart_click the menu item"""
    target = _single(_locate(page, text, role, exact=False), _describe(text, role), "pass role=... or a longer text")
    try:
        target.hover(timeout=DEFAULT_TIMEOUT_MS)
    except PlaywrightTimeoutError:
        raise TimeoutError(f"could not hover it within {DEFAULT_TIMEOUT_MS} ms; another element may cover it") from None


@step_logger
def click_in_table_row(page: Page, row_text: str, button_text: str) -> None:
    """Click a button (exact accessible name, e.g. 'Delete') in the table row containing row_text"""
    row = _single_row(page, row_text)
    button = row.get_by_role("button", name=button_text, exact=True)
    count = button.count()
    if count != 1:
        names = ", ".join(repr(b.get_attribute("aria-label") or b.inner_text()) for b in row.get_by_role("button").all())
        raise LookupError(f"the row has {count} buttons named exactly {button_text!r}; its buttons are: {names or 'none'}")
    _click(page, button, force=False)


@step_logger
def read_table_cell(page: Page, row_text: str, column: str) -> str:
    """Return the cell text under a column header, in the table row containing row_text"""
    row = _single_row(page, row_text)
    table = page.get_by_role("table").filter(has=_rows(page, row_text))
    headers = [header.strip() for header in table.get_by_role("columnheader").all_inner_texts()]
    if column not in headers:
        raise LookupError(f"no column {column!r}; the table has columns: {', '.join(headers)}")
    return row.get_by_role("cell").nth(headers.index(column)).inner_text().strip()


@step_logger
def expect_visible(page: Page, text: str, role: str | None = None, exact: bool = False, timeout_ms: int = 5000) -> None:
    """Assert an element with this text (or role + accessible name) is visible"""
    if not _appeared(_locate(page, text, role, exact), timeout_ms):
        raise AssertionError(f"{_describe(text, role)} did not become visible within {timeout_ms} ms")


@step_logger
def expect_not_visible(
    page: Page, text: str, role: str | None = None, exact: bool = False, timeout_ms: int = 5000
) -> None:
    """Assert no element with this text (or role + accessible name) is visible"""
    try:
        expect(_locate(page, text, role, exact)).to_have_count(0, timeout=timeout_ms)
    except AssertionError:
        raise AssertionError(f"{_describe(text, role)} is still visible after {timeout_ms} ms") from None


@step_logger
def expect_toast(page: Page, text: str) -> None:
    """Assert a status/toast message containing text appears"""
    if not _appeared(page.get_by_role("status").filter(has_text=text), DEFAULT_TIMEOUT_MS):
        raise AssertionError(f"no status message containing {text!r} appeared within {DEFAULT_TIMEOUT_MS} ms")


@step_logger
def expect_table_row(page: Page, row_text: str, present: bool = True) -> None:
    """Assert a table row containing row_text is present (present=False: absent)"""
    matching = _rows(page, row_text)
    if present:
        if not _appeared(matching, DEFAULT_TIMEOUT_MS):
            raise AssertionError(f"no table row containing {row_text!r} appeared within {DEFAULT_TIMEOUT_MS} ms")
        return
    # An empty table may simply still be loading, so "absent" must hold in one snapshot
    # together with "some data row is shown".
    loaded_without_row = page.locator("body").filter(has=_rows(page)).filter(has_not=matching)
    try:
        expect(loaded_without_row).to_have_count(1, timeout=DEFAULT_TIMEOUT_MS)
    except AssertionError:
        if matching.count():
            reason = f"a table row containing {row_text!r} is still present"
        else:
            reason = "no table rows are shown at all (still loading or empty), so absence cannot be confirmed"
        raise AssertionError(f"{reason} after {DEFAULT_TIMEOUT_MS} ms") from None


@step_logger
def expect_url(page: Page, url_part: str, timeout_ms: int = 5000) -> None:
    """Assert the current page URL contains url_part, e.g. '#profile'"""
    try:
        expect(page).to_have_url(re.compile(re.escape(url_part)), timeout=timeout_ms)
    except AssertionError:
        raise AssertionError(f"the URL is {page.url!r} after {timeout_ms} ms; it does not contain {url_part!r}") from None
