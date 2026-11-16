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


# --- generator ------------------------------------------------------------------


def work_dirs(tmp_path: Path) -> dict:
    """Every output folder of the generator, inside tmp_path."""
    (tmp_path / "plans").mkdir(exist_ok=True)
    return {
        "plans_dir": tmp_path / "plans",
        "candidates_dir": tmp_path / "candidates",
        "feedback_path": tmp_path / "feedback" / "feedback.jsonl",
    }


def read_feedback(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def spy_on_llm(monkeypatch) -> list[dict]:
    """Record every llm.complete call (and still answer it)."""
    calls = []
    real = llm.complete

    def spy(system, user, *, purpose, key):
        calls.append({"purpose": purpose, "key": key, "system": system, "user": user})
        return real(system, user, purpose=purpose, key=key)

    monkeypatch.setattr(llm, "complete", spy)
    return calls


def good_plan(test_id: str, requirement_id: str = "REQ-X-01") -> dict:
    return {
        "test_id": test_id,
        "requirement_id": requirement_id,
        "title": "A small valid plan",
        "start": "logged_in",
        "steps": [
            {"step_id": "s1", "action": "ui.open_page", "args": {"path": "/"}},
            {"step_id": "s2", "action": "ui.expect_visible", "args": {"text": "Welcome, admin"}},
        ],
    }


def use_mock_answers(monkeypatch, tmp_path: Path, **answers) -> None:
    """Point the mock backend at tmp_path/mocks. Keys use '__' for '#': {"REQ-X-01": ..., "REQ-X-01__t__retry1": ...}."""
    mock_dir = tmp_path / "mocks"
    monkeypatch.setattr(llm, "MOCK_DIR", mock_dir)
    for key, content in answers.items():
        text = content if isinstance(content, str) else json.dumps(content)
        write_mock(mock_dir, "plan", key.replace("__", "#"), text)


def real_std(req_id: str) -> str:
    return (PROJECT / "agents" / "mock_responses" / "std" / f"{req_id}.md").read_text(encoding="utf-8")


def test_generate_std_writes_the_file_and_checks_the_format(tmp_path, monkeypatch):
    requirement = generator_agent.read_prd(PRD_PATH)[1]
    std_text = generator_agent.generate_std(requirement, std_dir=tmp_path / "std")
    written = (tmp_path / "std" / f"{requirement['id']}.md").read_text(encoding="utf-8")
    assert written.strip() == std_text
    assert f"## TC-{requirement['id']}-01:" in std_text

    mock_dir = tmp_path / "mocks"
    monkeypatch.setattr(llm, "MOCK_DIR", mock_dir)
    write_mock(mock_dir, "std", "REQ-X-01", "no test cases here", suffix=".md")
    with pytest.raises(ValueError, match="no test case heading"):
        generator_agent.generate_std({"id": "REQ-X-01", "title": "t", "text": "r"}, std_dir=tmp_path / "std")
    write_mock(mock_dir, "std", "REQ-X-01", "## TC-REQ-X-01-01: t\n" + "x" * generator_agent.MAX_STD_CHARS, suffix=".md")
    with pytest.raises(ValueError, match="the limit is 4000"):
        generator_agent.generate_std({"id": "REQ-X-01", "title": "t", "text": "r"}, std_dir=tmp_path / "std")


def test_generate_std_sends_only_the_requirement_chunk(tmp_path, monkeypatch):
    calls = spy_on_llm(monkeypatch)
    requirement = generator_agent.read_prd(PRD_PATH)[0]
    generator_agent.generate_std(requirement, std_dir=tmp_path)
    (call,) = calls
    assert call["purpose"] == "std"
    assert call["user"] == requirement["text"]
    assert "QA engineer" in call["system"]


def test_mock_generation_end_to_end(tmp_path):
    from engine.schema import validate_plan

    dirs = work_dirs(tmp_path)
    report = []
    summary = generator_agent.run(PRD_PATH, std_dir=tmp_path / "std", report=report.append, **dirs)

    assert summary == {"requirements": 9, "std_written": 9, "staged": 12, "auto_rejected": 1, "retries": 3, "failed": 0}
    assert len(report) == 9
    assert sorted(path.stem for path in (tmp_path / "std").glob("*.md")) == sorted(
        r["id"] for r in generator_agent.read_prd(PRD_PATH)
    )

    staged = sorted(dirs["candidates_dir"].glob("*.json"))
    assert len(staged) == 12
    real_plan_ids = {path.stem for path in (PROJECT / "plans").glob("*.json")}
    for path in staged:
        plan = json.loads(path.read_text(encoding="utf-8"))
        validate_plan(plan)  # raises if invalid
        assert path.stem == plan["test_id"]
        assert plan["test_id"] not in real_plan_ids  # new ids, no collision with the Step 3 plans
    assert len(read_feedback(dirs["feedback_path"])) == 1  # only the auto-rejection; no candidate is a decision yet


def test_mock_generation_can_be_limited_to_chosen_requirements(tmp_path):
    summary = generator_agent.run(
        PRD_PATH, ["REQ-AUTH-02"], std_dir=tmp_path / "std", report=lambda line: None, **work_dirs(tmp_path)
    )
    assert (summary["requirements"], summary["staged"]) == (1, 2)
    with pytest.raises(ValueError, match="unknown requirement"):
        generator_agent.run(PRD_PATH, ["REQ-NOPE-01"], std_dir=tmp_path / "std", **work_dirs(tmp_path))


def test_the_cli_prints_a_summary(tmp_path, capsys):
    exit_code = generator_agent.main(
        [
            "--prd", str(PRD_PATH), "--req", "REQ-USERS-04", "--std-dir", str(tmp_path / "std"),
            "--candidates", str(tmp_path / "c"), "--plans", str(tmp_path / "p"), "--feedback", str(tmp_path / "f.jsonl"),
        ]
    )  # fmt: skip
    out = capsys.readouterr().out
    assert exit_code == 0
    assert "Requirements processed: 1" in out
    assert "Candidates staged:      3" in out


def test_retry_story_one_invalid_answer_is_fixed_with_exactly_one_retry(tmp_path, monkeypatch):
    calls = spy_on_llm(monkeypatch)
    dirs = work_dirs(tmp_path)

    staged = generator_agent.generate_plans("REQ-NAV-01", real_std("REQ-NAV-01"), **dirs)

    assert [plan["test_id"] for plan in staged] == ["account_menu_settings_link", "account_menu_logout_shows_login_form"]
    assert [call["key"] for call in calls] == ["REQ-NAV-01", "REQ-NAV-01#account_menu_settings_link#retry1"]
    fixed = next(plan for plan in staged if plan["test_id"] == "account_menu_settings_link")
    assert all("//" not in str(step["args"]) for step in fixed["steps"])
    assert read_feedback(dirs["feedback_path"]) == []  # a fixed plan is not a rejection


def test_the_retry_prompt_holds_only_the_plan_and_its_error_lines(tmp_path, monkeypatch):
    calls = spy_on_llm(monkeypatch)
    generator_agent.generate_plans("REQ-NAV-01", real_std("REQ-NAV-01"), **work_dirs(tmp_path))

    first, retry = calls
    assert "## STD" in first["user"]
    assert "## STD" not in retry["user"]
    assert "Existing test ids" not in retry["user"]
    assert "steps[s3].args.text: looks like an XPath" in retry["user"]
    assert "//a[text()='Settings']" in retry["user"]  # the failing plan itself
    assert retry["system"] == first["system"]
    assert len(retry["user"]) < 1_500


def test_auto_rejection_after_two_failed_retries(tmp_path, monkeypatch):
    calls = spy_on_llm(monkeypatch)
    dirs = work_dirs(tmp_path)

    staged = generator_agent.generate_plans("REQ-CART-02", real_std("REQ-CART-02"), **dirs)

    assert staged == []
    assert not dirs["candidates_dir"].exists() or list(dirs["candidates_dir"].glob("*.json")) == []
    assert [call["key"] for call in calls] == [
        "REQ-CART-02",
        "REQ-CART-02#cart_clear_empties_badge#retry1",
        "REQ-CART-02#cart_clear_empties_badge#retry2",
    ]  # two retries, never a third
    (record,) = read_feedback(dirs["feedback_path"])
    assert record["decision"] == "auto_rejected"
    assert record["category"] == "invalid_plan"
    assert record["test_id"] == "cart_clear_empties_badge"
    assert record["requirement_id"] == "REQ-CART-02"
    assert record["skill_version"] == 1
    assert record["approved_plan"] is None
    assert record["diff"] is None
    assert any("unknown action 'macro.clear_cart'" in line for line in record["errors"])  # the LAST attempt's errors
    assert record["generated_plan"]["steps"][1]["action"] == "macro.clear_cart"


def test_a_taken_test_id_triggers_a_retry(tmp_path, monkeypatch):
    dirs = work_dirs(tmp_path)
    (dirs["plans_dir"] / "taken_id.json").write_text(json.dumps(good_plan("taken_id")), encoding="utf-8")
    use_mock_answers(
        monkeypatch, tmp_path,
        **{"REQ-X-01": [good_plan("taken_id")], "REQ-X-01__taken_id__retry1": good_plan("fresh_id")},
    )  # fmt: skip
    calls = spy_on_llm(monkeypatch)

    staged = generator_agent.generate_plans("REQ-X-01", "## TC-REQ-X-01-01: t", **dirs)

    assert [plan["test_id"] for plan in staged] == ["fresh_id"]
    assert [call["key"] for call in calls] == ["REQ-X-01", "REQ-X-01#taken_id#retry1"]
    assert "already used by an existing plan or candidate" in calls[1]["user"]
    assert "taken_id" in calls[0]["user"]  # the first prompt lists the existing ids
    assert (dirs["candidates_dir"] / "fresh_id.json").exists()
    assert not (dirs["candidates_dir"] / "taken_id.json").exists()


def test_two_plans_with_the_same_id_in_one_answer_collide_on_the_staged_candidate(tmp_path, monkeypatch):
    dirs = work_dirs(tmp_path)
    use_mock_answers(
        monkeypatch, tmp_path,
        **{"REQ-X-01": [good_plan("same_id"), good_plan("same_id")], "REQ-X-01__same_id__retry1": good_plan("other_id")},
    )  # fmt: skip
    staged = generator_agent.generate_plans("REQ-X-01", "## TC-REQ-X-01-01: t", **dirs)
    assert [plan["test_id"] for plan in staged] == ["same_id", "other_id"]


def test_a_plan_for_the_wrong_requirement_is_sent_back(tmp_path, monkeypatch):
    use_mock_answers(
        monkeypatch, tmp_path,
        **{"REQ-X-01": [good_plan("p", "REQ-OTHER-09")], "REQ-X-01__p__retry1": good_plan("p", "REQ-X-01")},
    )  # fmt: skip
    staged = generator_agent.generate_plans("REQ-X-01", "std", **work_dirs(tmp_path))
    assert staged[0]["requirement_id"] == "REQ-X-01"


def test_a_retry_answer_that_is_not_json_counts_as_a_failed_retry(tmp_path, monkeypatch):
    dirs = work_dirs(tmp_path)
    broken = good_plan("broken")
    broken["steps"][0]["action"] = "ui.nope"
    use_mock_answers(
        monkeypatch, tmp_path,
        **{
            "REQ-X-01": [broken],
            "REQ-X-01__broken__retry1": "Sorry, here is some prose",
            "REQ-X-01__broken__retry2": good_plan("broken"),
        },
    )  # fmt: skip
    # The prose answer wastes retry 1; the plan it failed to fix is sent again as retry 2.
    staged = generator_agent.generate_plans("REQ-X-01", "std", **dirs)
    assert [plan["test_id"] for plan in staged] == ["broken"]
    assert read_feedback(dirs["feedback_path"]) == []


def test_a_code_fenced_answer_is_accepted_and_prose_is_rejected(tmp_path, monkeypatch):
    fenced = "Here you go:\n```json\n" + json.dumps([good_plan("fenced_plan")]) + "\n```\nHope it helps."
    use_mock_answers(monkeypatch, tmp_path, **{"REQ-X-01": fenced, "REQ-Y-01": "I could not write any plans."})
    staged = generator_agent.generate_plans("REQ-X-01", "std", **work_dirs(tmp_path))
    assert [plan["test_id"] for plan in staged] == ["fenced_plan"]
    with pytest.raises(ValueError, match="not valid JSON"):
        generator_agent.generate_plans("REQ-Y-01", "std", **work_dirs(tmp_path))


def test_a_plan_that_is_too_large_to_retry_is_rejected_without_a_retry(tmp_path, monkeypatch):
    dirs = work_dirs(tmp_path)
    huge = good_plan("huge_plan")
    huge["title"] = "x" * generator_agent.MAX_PLAN_CHARS
    huge["steps"][0]["action"] = "ui.nope"
    use_mock_answers(monkeypatch, tmp_path, **{"REQ-X-01": [huge]})
    calls = spy_on_llm(monkeypatch)

    assert generator_agent.generate_plans("REQ-X-01", "std", **dirs) == []

    assert len(calls) == 1  # no retry: the plan would not fit the context budget
    (record,) = read_feedback(dirs["feedback_path"])
    assert record["decision"] == "auto_rejected"
    assert any("larger than 4500 characters" in line for line in record["errors"])
    assert len(json.dumps(record["generated_plan"])) < 6_000


def test_too_many_plans_in_one_answer_raise(tmp_path, monkeypatch):
    many = [good_plan(f"plan_{i}") for i in range(generator_agent.MAX_PLANS_PER_REQUIREMENT + 1)]
    use_mock_answers(monkeypatch, tmp_path, **{"REQ-X-01": many})
    with pytest.raises(ValueError, match="the limit is 8"):
        generator_agent.generate_plans("REQ-X-01", "std", **work_dirs(tmp_path))


def test_the_existing_id_list_is_capped():
    many = [f"test_number_{i:04d}" for i in range(1000)]
    listed = generator_agent.capped_id_list(many).split(", ")
    assert 0 < len(listed) <= generator_agent.MAX_EXISTING_IDS
    assert len(", ".join(listed)) <= generator_agent.MAX_EXISTING_IDS_CHARS
    assert generator_agent.capped_id_list([]) == "(none)"
    long_names = [f"{'n' * 80}_{i:03d}" for i in range(200)]
    assert len(generator_agent.capped_id_list(long_names)) <= generator_agent.MAX_EXISTING_IDS_CHARS


def test_the_worst_case_prompts_fit_the_llm_budget():
    """Every cap together must stay under the 16,000 character input cap, for the real skill and catalog."""
    system = generator_agent.plan_system_prompt()
    worst_ids = [f"{'n' * 90}_{i:03d}" for i in range(1000)]
    first = generator_agent.plan_user_prompt("REQ-LONG-NAME-99", "s" * generator_agent.MAX_STD_CHARS, worst_ids)
    assert len(system) + len(first) <= llm.MAX_INPUT_CHARS

    worst_errors = [f"steps[s{i}].args.text: {'e' * 120}" for i in range(100)]
    retry = generator_agent.retry_user_prompt({"p": "x" * generator_agent.MAX_PLAN_CHARS}, worst_errors)
    assert len(system) + len(retry) <= llm.MAX_INPUT_CHARS
    assert "more problem(s)" in retry
