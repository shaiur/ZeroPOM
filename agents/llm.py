"""LLM access for the agents: one function, two backends.

    complete(system, user, *, purpose, key) -> str

Backend (env ZEROPOM_LLM): "mock" (default; canned answers, fully offline) or "openrouter".
Context budget: system + user may not exceed MAX_INPUT_CHARS; the check runs before any backend.

Secrets: the API key comes only from the environment or a git-ignored .env file. It is used
for the Authorization header and nowhere else: never printed, logged or put in an error message.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

MAX_INPUT_CHARS = 16_000
PURPOSES = ("std", "plan", "reflection", "healing")

MOCK_DIR = Path(__file__).parent / "mock_responses"
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
REQUEST_TIMEOUT_S = 120
MAX_RESPONSE_BYTES = 1_000_000

_KEY_NAME = re.compile(r"^[A-Za-z0-9_.#@-]+$")  # mock keys become file names: nothing else gets through
_ERROR_EXCERPT_CHARS = 200


def parse_env_file(text: str) -> dict[str, str]:
    """Parse KEY=VALUE lines. Blank lines and #-comments are skipped; one pair of quotes is removed."""
    values = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ").lstrip()
        name, separator, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if not separator or not name:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name] = value
    return values


def setting(name: str) -> str | None:
    """A setting from the environment, else from the .env file; None if unset or empty."""
    value = os.environ.get(name)
    if value is None and ENV_FILE.is_file():
        value = parse_env_file(ENV_FILE.read_text(encoding="utf-8")).get(name)
    return value.strip() if value and value.strip() else None


def backend_line() -> str:
    """The one line that names the active backend: 'LLM backend: mock' or '... openrouter (model <name>)'.

    Only the model name is shown; the API key is never part of it.
    """
    backend = setting("ZEROPOM_LLM") or "mock"
    if backend == "openrouter":
        return f"LLM backend: openrouter (model {setting('ZEROPOM_LLM_MODEL') or 'not set'})"
    return f"LLM backend: {backend}"


def announce_backend() -> None:
    """Print backend_line() to stdout; every agent CLI calls this first, so a run never hides which LLM it uses.

    Stdout, not stderr: PowerShell 5.1 shows a native command's stderr in red as a NativeCommandError.
    """
    print(backend_line())


def complete(system: str, user: str, *, purpose: str, key: str) -> str:
    """Ask the configured LLM backend and return its text answer.

    purpose: "std", "plan", "reflection" or "healing". key: identifies the request for mock lookup, e.g. "REQ-USERS-04";
    a version suffix like "REQ-USERS-04@v2" falls back to the unversioned mock file when there is no versioned one.
    Raises ValueError when the input exceeds the budget, before any backend is called.
    """
    if purpose not in PURPOSES:
        raise ValueError(f"purpose must be one of {', '.join(PURPOSES)}, not {purpose!r}")
    size = len(system) + len(user)
    if size > MAX_INPUT_CHARS:
        raise ValueError(f"LLM input is {size} characters; the limit is {MAX_INPUT_CHARS}. Shorten the input")

    backend = setting("ZEROPOM_LLM") or "mock"
    if backend == "mock":
        return _mock_complete(purpose, key)
    if backend == "openrouter":
        return _openrouter_complete(system, user)
    raise ValueError(f"ZEROPOM_LLM={backend!r} is not a backend; use 'mock' or 'openrouter'")


# --- mock backend ----------------------------------------------------------------


def _mock_complete(purpose: str, key: str) -> str:
    """The canned answer in mock_responses/<purpose>/<key>.md (or .json).

    A key with a version suffix ("<key>@v2") uses that versioned file if it exists, else "<key>".
    """
    if not _KEY_NAME.match(key):
        raise ValueError(f"mock key {key!r} may only contain letters, digits and _ . # @ -")
    keys = [key, key.split("@", 1)[0]] if "@" in key else [key]
    candidates = [MOCK_DIR / purpose / f"{name}{suffix}" for name in keys for suffix in (".md", ".json")]
    for path in candidates:
        if path.is_file():
            return path.read_text(encoding="utf-8")
    expected = " or ".join(path.as_posix() for path in candidates)
    raise FileNotFoundError(f"mock LLM has no canned answer for {purpose} {key!r}; expected {expected}")


# --- openrouter backend ----------------------------------------------------------


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


def _http_error_message(status: int, body: str, api_key: str) -> str:
    reasons = {
        401: "the API key was rejected; check OPENROUTER_API_KEY",
        402: "the account has no credit left",
        429: "rate limit reached; wait and try again",
    }
    reason = reasons.get(status) or ("the service had a problem; try again later" if status >= 500 else "request refused")
    excerpt = _redact(" ".join(body.split()), api_key)[:_ERROR_EXCERPT_CHARS]
    return f"OpenRouter returned HTTP {status}: {reason}" + (f" ({excerpt})" if excerpt else "")


def _openrouter_complete(system: str, user: str) -> str:
    api_key = setting("OPENROUTER_API_KEY")
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY is not set; put it in the environment or in a .env file")
    model = setting("ZEROPOM_LLM_MODEL")
    if not model:
        raise RuntimeError("ZEROPOM_LLM_MODEL is not set; name the OpenRouter model to use")

    body = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0,
    }
    request = urllib.request.Request(
        OPENROUTER_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read(2000).decode("utf-8", errors="replace")
        except Exception:  # an unreadable error body must not hide the status code
            detail = ""
        raise RuntimeError(_http_error_message(exc.code, detail, api_key)) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise RuntimeError(f"could not reach OpenRouter: {_redact(str(reason), api_key)}") from None

    if len(raw) > MAX_RESPONSE_BYTES:
        raise RuntimeError(f"OpenRouter answer is larger than {MAX_RESPONSE_BYTES} bytes")
    try:
        content = json.loads(raw)["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise RuntimeError("OpenRouter answer is malformed: expected choices[0].message.content") from None
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("OpenRouter answer is malformed: choices[0].message.content is empty or not text")
    return content
