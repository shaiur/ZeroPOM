"""Tests for the Step 4a agents: PRD split, LLM backends, generator and review gate.

Everything runs in mock mode and never touches the network or the real std/, candidates/,
plans/, generated_tests/ or feedback/ folders (all outputs go to tmp_path).
"""

import io
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from agents import generator_agent, llm

PROJECT = Path(__file__).resolve().parent.parent
PRD_PATH = PROJECT / "prd" / "zeropom_demo_prd.md"
SKILL_PATH = PROJECT / "skills" / "generator_skill.md"
FAKE_KEY = "sk-test-123"


@pytest.fixture(autouse=True)
def offline_mock_mode(monkeypatch, tmp_path):
    """Mock backend, no settings from the developer's real .env, and a network that raises."""
    monkeypatch.setenv("ZEROPOM_LLM", "mock")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("ZEROPOM_LLM_MODEL", raising=False)
    monkeypatch.setattr(llm, "ENV_FILE", tmp_path / "no-such.env")

    def no_network(request, timeout=None):
        raise AssertionError("tests must never touch the network (urlopen was not monkeypatched)")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)


def write_mock(mock_dir: Path, purpose: str, key: str, content: str, suffix: str = ".json") -> None:
    path = mock_dir / purpose / f"{key}{suffix}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# --- PRD ------------------------------------------------------------------------


def test_split_prd_finds_every_requirement_of_the_real_prd():
    requirements = generator_agent.read_prd(PRD_PATH)
    ids = [r["id"] for r in requirements]
    assert ids == [
        "REQ-AUTH-01", "REQ-AUTH-02", "REQ-USERS-01", "REQ-USERS-02", "REQ-USERS-03",
        "REQ-USERS-04", "REQ-CART-01", "REQ-CART-02", "REQ-NAV-01",
    ]  # fmt: skip
    for requirement in requirements:
        assert re.fullmatch(r"REQ-[A-Z0-9-]+", requirement["id"])
        assert requirement["title"]
        assert len(requirement["text"]) <= generator_agent.MAX_REQUIREMENT_CHARS
        assert requirement["text"].startswith(f"### {requirement['id']}: {requirement['title']}")
        assert "Given" in requirement["text"]


def test_split_prd_chunk_ends_at_the_next_section_heading():
    last = generator_agent.read_prd(PRD_PATH)[-1]
    assert last["id"] == "REQ-NAV-01"
    assert "Out of scope" not in last["text"]


def test_split_prd_rejects_an_oversize_chunk():
    big = "### REQ-BIG-01: Too long\n" + "x" * generator_agent.MAX_REQUIREMENT_CHARS
    with pytest.raises(ValueError, match=r"REQ-BIG-01 is \d+ characters; the limit is 4000"):
        generator_agent.split_prd(big)
    exactly = "### REQ-BIG-01: Fits\n" + "x" * (generator_agent.MAX_REQUIREMENT_CHARS - len("### REQ-BIG-01: Fits\n"))
    assert len(generator_agent.split_prd(exactly)[0]["text"]) == generator_agent.MAX_REQUIREMENT_CHARS


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("# Title\nno requirements here", "no requirements"),
        ("### REQ-A-01: One\n### REQ-A-01: Again", "appears twice"),
        ("### REQ-lower-01: Bad id", "malformed requirement heading"),
        ("### REQ-A-01 missing colon", "malformed requirement heading"),
    ],
)
def test_split_prd_rejects_a_malformed_prd(text, message):
    with pytest.raises(ValueError, match=message):
        generator_agent.split_prd(text)


# --- budgets --------------------------------------------------------------------


def test_llm_input_cap_raises_before_any_backend_is_called(monkeypatch):
    def backend_must_not_run(*args, **kwargs):
        raise AssertionError("a backend was called although the input is over budget")

    monkeypatch.setattr(llm, "_mock_complete", backend_must_not_run)
    monkeypatch.setattr(llm, "_openrouter_complete", backend_must_not_run)
    for backend in ("mock", "openrouter"):
        monkeypatch.setenv("ZEROPOM_LLM", backend)
        with pytest.raises(ValueError, match="16001 characters; the limit is 16000"):
            llm.complete("s" * 10_000, "u" * 6_001, purpose="plan", key="REQ-X-01")


def test_llm_input_cap_allows_exactly_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "MOCK_DIR", tmp_path)
    write_mock(tmp_path, "plan", "REQ-X-01", "[]")
    assert llm.complete("s" * 10_000, "u" * 6_000, purpose="plan", key="REQ-X-01") == "[]"


def test_skill_file_is_within_its_budget():
    text = SKILL_PATH.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "skill_version: 1"
    assert len(text.splitlines()) <= 150
    assert len(text) <= 8_000
    assert len(re.findall(r"^### Example", text, flags=re.MULTILINE)) <= 5


# --- LLM backends ---------------------------------------------------------------


def test_mock_backend_is_deterministic_and_reads_the_canned_file(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "MOCK_DIR", tmp_path)
    write_mock(tmp_path, "std", "REQ-X-01", "# STD text", suffix=".md")
    write_mock(tmp_path, "plan", "REQ-X-01#retry1", '[{"a": 1}]')
    first = llm.complete("system", "user", purpose="std", key="REQ-X-01")
    assert first == "# STD text"
    assert llm.complete("other system", "other user", purpose="std", key="REQ-X-01") == first
    assert llm.complete("s", "u", purpose="plan", key="REQ-X-01#retry1") == '[{"a": 1}]'


def test_mock_backend_names_the_missing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "MOCK_DIR", tmp_path)
    with pytest.raises(FileNotFoundError, match=r"no canned answer for plan 'REQ-NOPE-01'.*REQ-NOPE-01\.json"):
        llm.complete("s", "u", purpose="plan", key="REQ-NOPE-01")


@pytest.mark.parametrize("key", ["../secret", "a/b", "a\\b", ""])
def test_mock_backend_refuses_keys_that_are_not_file_names(key):
    with pytest.raises(ValueError, match="may only contain"):
        llm.complete("s", "u", purpose="std", key=key)


def test_unknown_purpose_and_backend_are_rejected(monkeypatch):
    with pytest.raises(ValueError, match="purpose must be one of std, plan"):
        llm.complete("s", "u", purpose="chat", key="k")
    monkeypatch.setenv("ZEROPOM_LLM", "gpt")
    with pytest.raises(ValueError, match="not a backend"):
        llm.complete("s", "u", purpose="std", key="k")


def fake_openrouter(monkeypatch, answer: dict | Exception):
    """Replace urlopen; returns the list that records (request, timeout) of every call."""
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append((request, timeout))
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(json.dumps(answer).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return calls


def use_openrouter(monkeypatch, *, key=FAKE_KEY, model="some/model"):
    monkeypatch.setenv("ZEROPOM_LLM", "openrouter")
    for name, value in (("OPENROUTER_API_KEY", key), ("ZEROPOM_LLM_MODEL", model)):
        if value:
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.delenv(name, raising=False)


def test_openrouter_sends_the_expected_request(monkeypatch):
    use_openrouter(monkeypatch, model="vendor/some-model")
    calls = fake_openrouter(monkeypatch, {"choices": [{"message": {"content": "the answer"}}]})

    assert llm.complete("SYSTEM", "USER", purpose="plan", key="REQ-X-01") == "the answer"

    (request, timeout), = calls
    assert request.full_url == "https://openrouter.ai/api/v1/chat/completions"
    assert request.get_method() == "POST"
    assert timeout == 120
    headers = {name.lower(): value for name, value in request.header_items()}
    assert headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert headers["content-type"] == "application/json"
    assert json.loads(request.data) == {
        "model": "vendor/some-model",
        "messages": [{"role": "system", "content": "SYSTEM"}, {"role": "user", "content": "USER"}],
        "temperature": 0,
    }


def test_openrouter_needs_a_key_and_a_model(monkeypatch):
    use_openrouter(monkeypatch, key=None)
    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY is not set"):
        llm.complete("s", "u", purpose="std", key="k")
    use_openrouter(monkeypatch, model=None)
    with pytest.raises(RuntimeError, match="ZEROPOM_LLM_MODEL is not set"):
        llm.complete("s", "u", purpose="std", key="k")


def http_error(status: int, body: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(llm.OPENROUTER_URL, status, "reason", {}, io.BytesIO(body.encode("utf-8")))


@pytest.mark.parametrize(
    ("status", "words"),
    [(401, "key was rejected"), (429, "rate limit"), (500, "had a problem"), (503, "had a problem")],
)
def test_openrouter_http_errors_are_clear_and_never_contain_the_key(monkeypatch, status, words):
    use_openrouter(monkeypatch)
    fake_openrouter(monkeypatch, http_error(status, f'{{"error": "bad credentials {FAKE_KEY}"}}'))
    with pytest.raises(RuntimeError) as caught:
        llm.complete("s", "u", purpose="std", key="k")
    message = str(caught.value)
    assert f"HTTP {status}" in message
    assert words in message
    assert FAKE_KEY not in message
    assert FAKE_KEY not in repr(caught.value)


def test_openrouter_network_failure_is_reported_without_the_key(monkeypatch):
    use_openrouter(monkeypatch)
    fake_openrouter(monkeypatch, urllib.error.URLError(f"unreachable via {FAKE_KEY}"))
    with pytest.raises(RuntimeError, match="could not reach OpenRouter") as caught:
        llm.complete("s", "u", purpose="std", key="k")
    assert FAKE_KEY not in str(caught.value)


@pytest.mark.parametrize(
    "answer",
    [{}, {"choices": []}, {"choices": [{"message": {}}]}, {"choices": [{"message": {"content": ""}}]},
     {"choices": [{"message": {"content": ["not", "text"]}}]}],
)  # fmt: skip
def test_openrouter_malformed_answers_raise(monkeypatch, answer):
    use_openrouter(monkeypatch)
    fake_openrouter(monkeypatch, answer)
    with pytest.raises(RuntimeError, match="malformed"):
        llm.complete("s", "u", purpose="std", key="k")


def test_env_file_parsing():
    text = "\n".join(
        [
            "# a comment",
            "",
            "OPENROUTER_API_KEY=sk-test-123",
            'ZEROPOM_LLM_MODEL = "vendor/model"',
            "export ZEROPOM_LLM='openrouter'",
            "NOT A PAIR",
            "EMPTY=",
            "WITH_EQUALS=a=b",
        ]
    )
    assert llm.parse_env_file(text) == {
        "OPENROUTER_API_KEY": "sk-test-123",
        "ZEROPOM_LLM_MODEL": "vendor/model",
        "ZEROPOM_LLM": "openrouter",
        "EMPTY": "",
        "WITH_EQUALS": "a=b",
    }


def test_settings_come_from_the_env_file_and_the_environment_wins(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(f"ZEROPOM_LLM=openrouter\nOPENROUTER_API_KEY={FAKE_KEY}\nZEROPOM_LLM_MODEL=from/file\n", encoding="utf-8")
    monkeypatch.setattr(llm, "ENV_FILE", env_file)
    monkeypatch.delenv("ZEROPOM_LLM")  # let the file decide
    calls = fake_openrouter(monkeypatch, {"choices": [{"message": {"content": "ok"}}]})

    assert llm.complete("s", "u", purpose="std", key="k") == "ok"
    assert json.loads(calls[0][0].data)["model"] == "from/file"

    monkeypatch.setenv("ZEROPOM_LLM_MODEL", "from/env")
    llm.complete("s", "u", purpose="std", key="k")
    assert json.loads(calls[1][0].data)["model"] == "from/env"


def test_the_env_file_is_git_ignored_and_anthropic_is_not_required():
    ignored = (PROJECT / ".gitignore").read_text(encoding="utf-8").split()
    assert ".env" in ignored
    assert "candidates/" in ignored
    assert "anthropic" not in (PROJECT / "requirements.txt").read_text(encoding="utf-8").lower()
