"""Root conftest: every fixture for tests_core/ and generated_tests/ lives here.

Generated tests contain no setup code; they only request these fixtures.
"""

import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import uvicorn

from demo_app.mutants import ALLOW_ENV, MUTANT_ENV, MUTANTS

# The mutation switch routes are registered at import time, so allow them before the import.
os.environ[ALLOW_ENV] = "1"

from agents.llm import setting  # noqa: E402
from demo_app.server import VALID_PASSWORD, VALID_USERNAME, app  # noqa: E402

SERVER_START_TIMEOUT_S = 10
READY_SCRIPT = "document.body.dataset.ready === 'true'"
CHROMIUM_EXE_ENV = "ZEROPOM_CHROMIUM_EXE"


def bound_socket() -> socket.socket:
    """A socket already bound to a free local port.

    The server gets the socket itself, so the port is never released in between: parallel test
    runs (e.g. the mutation check) cannot grab the same port and reach each other's app.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    return sock


def post_json(url: str, payload: dict | None = None) -> dict:
    """POST a JSON body with the standard library and return the decoded response."""
    data = json.dumps(payload or {}).encode()
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read())


def wait_until_healthy(base_url: str, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/api/health", timeout=1) as response:
                if response.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.1)
    return False


@pytest.fixture(scope="session")
def app_server():
    """Run the demo app with uvicorn in a background thread; yield its base URL."""
    sock = bound_socket()
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()

    url = f"http://127.0.0.1:{port}"
    if not wait_until_healthy(url, SERVER_START_TIMEOUT_S):
        server.should_exit = True
        thread.join(timeout=5)
        pytest.fail(f"Demo app did not become healthy at {url} within {SERVER_START_TIMEOUT_S}s")

    yield url

    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(scope="session")
def base_url(app_server):
    """Override pytest-playwright's base_url so page.goto('/') hits the demo app."""
    return app_server


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args, pytestconfig):
    """In --headed runs, launch the Chromium build named by ZEROPOM_CHROMIUM_EXE (environment or .env).

    For machines where Playwright's own headed build is blocked (e.g. by Windows Smart App Control).
    Unset, or without --headed, Playwright's default is used.
    """
    exe = setting(CHROMIUM_EXE_ENV)
    if not exe or not pytestconfig.getoption("headed"):
        return browser_type_launch_args
    if not Path(exe).is_file():
        pytest.fail(f"{CHROMIUM_EXE_ENV} points to a file that does not exist: {exe}")
    return {**browser_type_launch_args, "executable_path": exe}


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    return {**browser_context_args, "viewport": {"width": 1280, "height": 800}}


@pytest.fixture(scope="session")
def active_mutant() -> str | None:
    """The mutant named by env ZEROPOM_MUTANT for this whole run (None: the healthy app)."""
    name = os.environ.get(MUTANT_ENV) or None
    if name is not None and name not in MUTANTS:
        pytest.fail(f"{MUTANT_ENV}={name!r} is not a mutant; known: {', '.join(MUTANTS)}")
    return name


@pytest.fixture(autouse=True)
def reset_app_state(app_server, active_mutant):
    """Restore seed data before every test for full isolation; then switch on the run's mutant, if any."""
    post_json(f"{app_server}/api/reset")
    if active_mutant is not None:
        post_json(f"{app_server}/api/_mutation", {"mutant": active_mutant})


@pytest.fixture
def auth_token(app_server) -> str:
    """A fresh bearer token for the admin account."""
    body = post_json(f"{app_server}/api/login", {"username": VALID_USERNAME, "password": VALID_PASSWORD})
    return body["token"]


@pytest.fixture
def api(playwright, app_server, auth_token):
    """Playwright APIRequestContext with the Authorization header already set."""
    context = playwright.request.new_context(
        base_url=app_server,
        extra_http_headers={"Authorization": f"Bearer {auth_token}"},
    )
    yield context
    context.dispose()


@pytest.fixture
def app_page(page):
    """The app loaded at '/', cookie overlay still in place, not logged in."""
    page.goto("/")
    page.wait_for_function(READY_SCRIPT)
    return page


@pytest.fixture
def logged_in_page(page, auth_token):
    """The app loaded at '/', logged in via localStorage, cookies already accepted."""
    page.add_init_script(
        f"localStorage.setItem('zeropom_token', {json.dumps(auth_token)});"
        "localStorage.setItem('zeropom_cookies_accepted', 'true');"
    )
    page.goto("/")
    page.wait_for_function(READY_SCRIPT)
    return page
