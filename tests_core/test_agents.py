"""Tests for the Step 4a agents: PRD split, LLM backends, generator and review gate.

Everything runs in mock mode and never touches the network or the real std/, candidates/,
plans/ or feedback/ folders (all outputs go to tmp_path).
"""

import hashlib
import io
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from agents import generator_agent, healing_agent, llm, metrics, reflection_agent
from engine import mutation_check

PROJECT = Path(__file__).resolve().parent.parent
PRD_PATH = PROJECT / "prd" / "zeropom_demo_prd.md"
SKILL_PATH = PROJECT / "skills" / "generator_skill.md"
FAKE_KEY = "sk-test-123"
STEP3_PLAN_IDS = {
    "account_menu_profile", "api_user_visible_in_table", "cart_totals_ui_and_api",
    "delete_user_from_table", "login_through_cookie_overlay", "ui_user_readable_via_api",
}  # fmt: skip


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
    # These tests are about generation and review; the real mutation check (subprocess runs of the
    # browser tests) is exercised in test_mutation.py. Here it answers instantly.
    monkeypatch.setattr(mutation_check, "run_mutation_check", unmeasured_mutation_check)


def unmeasured_mutation_check(test_file, requirement_id, *, mutants=None, workers=None) -> dict:
    """Stand-in for run_mutation_check: a passing test that no mutant can measure."""
    return {
        "test_file": Path(test_file).name, "requirement_id": requirement_id, "healthy_passed": True,
        "relevant": [], "killed": [], "survived": [], "kill_rate": None, "verdict": "not_measurable",
        "warnings": [], "failure_excerpt": None, "duration_s": 0.0,
    }  # fmt: skip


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


def test_a_versioned_mock_key_falls_back_to_the_unversioned_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "MOCK_DIR", tmp_path)
    write_mock(tmp_path, "plan", "REQ-X-01", "[1]")
    write_mock(tmp_path, "plan", "REQ-X-01@v2", "[2]")
    assert llm.complete("s", "u", purpose="plan", key="REQ-X-01@v2") == "[2]"
    assert llm.complete("s", "u", purpose="plan", key="REQ-X-01@v3") == "[1]"
    with pytest.raises(FileNotFoundError, match="REQ-Y-01@v2.md or .*REQ-Y-01.json"):
        llm.complete("s", "u", purpose="plan", key="REQ-Y-01@v2")


@pytest.mark.parametrize(
    ("path", "version"),
    [(SKILL_PATH, 2), (PROJECT / "skills" / "history" / "generator_skill_v1.md", 1)],
    ids=["current", "archived_v1"],
)
def test_skill_file_is_within_its_budget(path, version):
    text = path.read_text(encoding="utf-8")
    assert text.splitlines()[0] == f"skill_version: {version}"
    assert len(text.splitlines()) <= 150
    assert len(text) <= 8_000
    assert len(re.findall(r"^### Example", text, flags=re.MULTILINE)) <= 5


def test_skill_v2_uses_the_versioned_mock_answers_and_falls_back_for_the_rest(tmp_path, monkeypatch):
    calls = spy_on_llm(monkeypatch)
    dirs = {**work_dirs(tmp_path), "skill_path": SKILL_PATH}  # the committed skill, now v2

    summary = generator_agent.run(PRD_PATH, ["REQ-USERS-03", "REQ-CART-02", "REQ-AUTH-02"], std_dir=tmp_path / "std",
                                  report=lambda line: None, **dirs)  # fmt: skip

    assert summary["staged"] == 4 and summary["auto_rejected"] == 0
    assert [call["key"] for call in calls if call["purpose"] == "plan"] == ["REQ-AUTH-02@v2", "REQ-USERS-03@v2", "REQ-CART-02@v2"]
    staged = {path.stem for path in review_gate.list_candidates(dirs["candidates_dir"])}
    assert staged == {
        "delete_user_removes_row", "cart_clear_resets_badge",  # from the @v2 answers
        "login_wrong_password_shows_error", "login_unknown_user_shows_error",  # unversioned fallback
    }  # fmt: skip
    delete = load(dirs["candidates_dir"] / "delete_user_removes_row.json")
    assert {"step_id": "s3", "action": "ui.expect_table_row", "args": {"row_text": "Dana Mizrahi", "present": False}} in delete["steps"]
    clear = load(dirs["candidates_dir"] / "cart_clear_resets_badge.json")
    assert "api.clear_cart" in [step["action"] for step in clear["steps"]]
    assert all(record["skill_version"] == 2 for record in read_feedback(dirs["feedback_path"]))


def test_the_v2_cart_answer_asserts_the_badge_instead_of_a_guessed_total():
    (plan,) = json.loads((PROJECT / "agents" / "mock_responses" / "plan" / "REQ-CART-01@v2.json").read_text(encoding="utf-8"))
    assert {"action": "ui.expect_visible", "args": {"text": "Cart (2)"}, "step_id": "s4"} in plan["steps"]
    assert all(step["action"] != "check.field_equals" for step in plan["steps"])


def test_the_committed_demo_round_2_is_consistent():
    round2 = PROJECT / "demo" / "round2"
    assert (round2 / "skills" / "generator_skill.md").read_text(encoding="utf-8") == SKILL_PATH.read_text(encoding="utf-8")
    real = read_feedback(PROJECT / "feedback" / "feedback.jsonl")
    demo = read_feedback(round2 / "feedback" / "feedback.jsonl")
    assert demo[: len(real)] == real  # a copy of the real log, then only appended
    added = demo[len(real):]
    assert [(r["test_id"], r["skill_version"], r["decision"]) for r in added] == [
        ("delete_user_removes_row", 2, "approved"),
        ("cart_two_products_counted", 2, "edited"),
        ("cart_clear_resets_badge", 2, "approved"),
    ]
    # delete kills its one mutant; the cart tests kill the add/clear mutant but not cart_total_wrong
    assert [r["mutation"]["verdict"] for r in added] == ["strong", "weak", "weak"]
    assert added[2]["mutation"]["killed"] == ["cart_clear_ignored"]  # the badge shows "Cart (…)" until the cart has loaded
    for name in ("delete_user_removes_row", "cart_two_products_counted", "cart_clear_resets_badge"):
        plan = round2 / "plans" / f"{name}.json"
        assert transpiler.transpile(load(plan))  # the plan is the only artifact; its test code is build output
    assert not (round2 / "generated_tests").exists()
    metrics_text = (PROJECT / "reports" / "metrics.md").read_text(encoding="utf-8")
    assert metrics_text.startswith(
        "# Learning metrics\n\n> Round 2 uses scripted mock answers. It demonstrates the mechanism, not real learning. "
        "Real improvement requires real-LLM mode."
    )
    assert "| v1 | 12 |" in metrics_text and "| v2 | 3 |" in metrics_text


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


def v1_skill(folder: Path) -> Path:
    """The current skill text under a 'skill_version: 1' header: these tests replay the v1 mock answers."""
    path = folder / "skill_v1.md"
    if not path.exists():
        lines = SKILL_PATH.read_text(encoding="utf-8").splitlines()
        folder.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(["skill_version: 1", *lines[1:]]) + "\n", encoding="utf-8")
    return path


def work_dirs(tmp_path: Path) -> dict:
    """Every output folder of the generator, inside tmp_path, and a v1 skill."""
    (tmp_path / "plans").mkdir(parents=True, exist_ok=True)
    return {
        "plans_dir": tmp_path / "plans",
        "candidates_dir": tmp_path / "candidates",
        "feedback_path": tmp_path / "feedback" / "feedback.jsonl",
        "skill_path": v1_skill(tmp_path),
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
    for test_id in STEP3_PLAN_IDS:  # the folder of existing plans, as it was after Step 3
        (dirs["plans_dir"] / f"{test_id}.json").write_text("{}", encoding="utf-8")
    report = []
    summary = generator_agent.run(PRD_PATH, std_dir=tmp_path / "std", report=report.append, **dirs)

    # REQ-CART-02 needed api.clear_cart; since that block exists, its first answer is valid.
    assert summary == {"requirements": 9, "std_written": 9, "staged": 13, "auto_rejected": 0, "retries": 1, "failed": 0}
    assert len([line for line in report if not line.startswith(" ")]) == 9  # one summary line per requirement
    assert sum("mutation check" in line for line in report) == 13  # plus one line per checked candidate
    assert sorted(path.stem for path in (tmp_path / "std").glob("*.md")) == sorted(
        r["id"] for r in generator_agent.read_prd(PRD_PATH)
    )

    staged = review_gate.list_candidates(dirs["candidates_dir"])
    assert len(staged) == 13
    assert len(list(dirs["candidates_dir"].glob("*.mutation.json"))) == 13  # one mutation result per candidate
    for path in staged:
        plan = json.loads(path.read_text(encoding="utf-8"))
        validate_plan(plan)  # raises if invalid
        assert path.stem == plan["test_id"]
        assert plan["test_id"] not in STEP3_PLAN_IDS  # new ids, no collision with the Step 3 plans
    assert read_feedback(dirs["feedback_path"]) == []  # no auto-rejection, and no candidate is a decision yet


def test_mock_generation_can_be_limited_to_chosen_requirements(tmp_path):
    summary = generator_agent.run(
        PRD_PATH, ["REQ-AUTH-02"], std_dir=tmp_path / "std", report=lambda line: None, **work_dirs(tmp_path)
    )
    assert (summary["requirements"], summary["staged"]) == (1, 2)
    with pytest.raises(ValueError, match="unknown requirement"):
        generator_agent.run(PRD_PATH, ["REQ-NOPE-01"], std_dir=tmp_path / "std", **work_dirs(tmp_path))


def std_run_args(tmp_path: Path, *flags: str) -> list[str]:
    return [
        "--prd", str(PRD_PATH), "--req", "REQ-USERS-04", "--std-dir", str(tmp_path / "std"),
        "--candidates", str(tmp_path / "c"), "--plans", str(tmp_path / "p"), "--feedback", str(tmp_path / "f.jsonl"),
        *flags,
    ]  # fmt: skip


def test_std_only_writes_only_the_std(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ZEROPOM_LLM", "mock")
    calls = spy_on_llm(monkeypatch)
    assert generator_agent.main(std_run_args(tmp_path, "--std-only")) == 0
    out = capsys.readouterr().out
    assert (tmp_path / "std" / "REQ-USERS-04.md").is_file()
    assert [call["purpose"] for call in calls] == ["std"]  # no plan call
    assert not (tmp_path / "c").exists()
    assert not (tmp_path / "f.jsonl").exists()
    assert "REQ-USERS-04.md" in out and "--from-std" in out


def test_from_std_uses_the_edited_std_and_leaves_it_untouched(tmp_path, monkeypatch):
    monkeypatch.setenv("ZEROPOM_LLM", "mock")
    assert generator_agent.main(std_run_args(tmp_path, "--std-only")) == 0
    std_file = tmp_path / "std" / "REQ-USERS-04.md"
    std_file.write_text(std_file.read_text(encoding="utf-8") + "\nHUMAN EDIT: distinctive line\n", encoding="utf-8")
    before = hashlib.sha256(std_file.read_bytes()).hexdigest()
    calls = spy_on_llm(monkeypatch)
    assert generator_agent.main(std_run_args(tmp_path, "--from-std", "--skip-mutation")) == 0
    assert [call["purpose"] for call in calls] == ["plan"]  # no std call
    assert "HUMAN EDIT: distinctive line" in calls[0]["user"]
    assert hashlib.sha256(std_file.read_bytes()).hexdigest() == before
    assert list((tmp_path / "c").glob("*.json"))


def test_from_std_with_a_missing_std_is_a_clear_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ZEROPOM_LLM", "mock")
    assert generator_agent.main(std_run_args(tmp_path, "--from-std")) == 1
    out = capsys.readouterr().out
    assert "FAILED  REQ-USERS-04" in out and "REQ-USERS-04.md" in out and "--std-only" in out
    assert not (tmp_path / "c").exists()


def test_from_std_with_an_oversize_std_is_a_clear_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ZEROPOM_LLM", "mock")
    (tmp_path / "std").mkdir()
    (tmp_path / "std" / "REQ-USERS-04.md").write_text("x" * (generator_agent.MAX_STD_CHARS + 25), encoding="utf-8")
    assert generator_agent.main(std_run_args(tmp_path, "--from-std")) == 1
    out = capsys.readouterr().out
    assert "FAILED  REQ-USERS-04" in out and "Shorten it by 25" in out and "limit is 4000" in out


def test_std_only_and_from_std_together_is_an_argparse_error(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        generator_agent.main(std_run_args(tmp_path, "--std-only", "--from-std"))
    assert exc.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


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
    assert [call["key"] for call in calls] == ["REQ-NAV-01@v1", "REQ-NAV-01#account_menu_settings_link#retry1@v1"]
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


def cart_plan_using(action: str) -> dict:
    """The REQ-CART-02 plan as the model wrote it before api.clear_cart existed, emptying the cart with `action`."""
    plan = json.loads((PROJECT / "agents" / "mock_responses" / "plan" / "REQ-CART-02.json").read_text(encoding="utf-8"))[0]
    plan["steps"][1]["action"] = action
    return plan


def test_auto_rejection_after_two_failed_retries(tmp_path, monkeypatch):
    use_mock_answers(
        monkeypatch, tmp_path,
        **{
            "REQ-CART-02": [cart_plan_using("api.empty_cart")],
            "REQ-CART-02__cart_clear_empties_badge__retry1": cart_plan_using("api.wipe_cart"),
            "REQ-CART-02__cart_clear_empties_badge__retry2": cart_plan_using("macro.clear_cart"),
        },
    )  # fmt: skip
    calls = spy_on_llm(monkeypatch)
    dirs = work_dirs(tmp_path)

    staged = generator_agent.generate_plans("REQ-CART-02", real_std("REQ-CART-02"), **dirs)

    assert staged == []
    assert not dirs["candidates_dir"].exists() or list(dirs["candidates_dir"].glob("*.json")) == []
    assert [call["key"] for call in calls] == [
        "REQ-CART-02@v1",
        "REQ-CART-02#cart_clear_empties_badge#retry1@v1",
        "REQ-CART-02#cart_clear_empties_badge#retry2@v1",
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
    # attempt_errors keeps the lines of EVERY attempt, so the names tried before the last one are not lost.
    assert len(record["attempt_errors"]) == 3
    tried = [re.search(r"unknown action '([^']+)'", attempt[0])[1] for attempt in record["attempt_errors"]]
    assert tried == ["api.empty_cart", "api.wipe_cart", "macro.clear_cart"]
    assert record["attempt_errors"][-1] == record["errors"]
    gap_names = reflection_agent.gap_actions(record)
    assert gap_names == ["api.empty_cart", "api.wipe_cart", "macro.clear_cart"]


def test_the_real_clear_cart_answer_is_staged_now_that_the_block_exists(tmp_path, monkeypatch):
    calls = spy_on_llm(monkeypatch)
    dirs = work_dirs(tmp_path)

    staged = generator_agent.generate_plans("REQ-CART-02", real_std("REQ-CART-02"), **dirs)

    assert [plan["test_id"] for plan in staged] == ["cart_clear_empties_badge"]
    assert staged[0]["steps"][1]["action"] == "api.clear_cart"
    assert len(calls) == 1  # no retry needed any more
    assert read_feedback(dirs["feedback_path"]) == []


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
    assert [call["key"] for call in calls] == ["REQ-X-01@v1", "REQ-X-01#taken_id#retry1@v1"]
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


# --- review gate ----------------------------------------------------------------

from agents import review_gate  # noqa: E402  (grouped with the review gate tests on purpose)
from engine import transpiler  # noqa: E402


def gate_dirs(tmp_path: Path) -> dict:
    """Output folders of the review gate (keyword arguments of decide/apply_decisions)."""
    return {
        "plans_dir": tmp_path / "plans",
        "feedback_path": tmp_path / "feedback" / "feedback.jsonl",
        "skill_path": v1_skill(tmp_path),
    }


def stage(tmp_path: Path, *req_ids: str) -> Path:
    """Run the mock generator for some requirements into tmp_path; returns the candidates folder."""
    dirs = work_dirs(tmp_path)
    generator_agent.run(PRD_PATH, list(req_ids), std_dir=tmp_path / "std", report=lambda line: None, **dirs)
    return dirs["candidates_dir"]


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def fixed_delete_plan(generated: dict) -> dict:
    """The reviewer's fix for the weak delete plan: also prove that the row is gone and the others remain."""
    fixed = json.loads(json.dumps(generated))
    fixed["title"] = "Deleting a user shows a confirmation and removes the row"
    fixed["steps"] += [
        {"step_id": "s3", "action": "ui.expect_table_row", "args": {"row_text": "Dana Mizrahi", "present": False}},
        {"step_id": "s4", "action": "ui.expect_table_row", "args": {"row_text": "Alice Cohen"}},
    ]
    return fixed


def test_step_diff_detects_added_removed_and_changed_steps():
    generated = good_plan("p")
    approved = json.loads(json.dumps(generated))
    approved["steps"][1]["args"]["text"] = "Welcome, someone"  # changed args
    approved["steps"][0]["action"] = "ui.expect_url"  # changed action...
    approved["steps"][0]["args"] = {"url_part": "/"}  # ...and args
    approved["steps"].append({"step_id": "s3", "action": "ui.expect_toast", "args": {"text": "hi"}})  # added
    approved["title"] = "A new title"

    diff = review_gate.step_diff(generated, approved)

    assert [step["step_id"] for step in diff["added"]] == ["s3"]
    assert diff["removed"] == []
    assert [item["step_id"] for item in diff["changed"]] == ["s1", "s2"]
    s1, s2 = diff["changed"]
    assert s1["changes"]["action"] == {"from": "ui.open_page", "to": "ui.expect_url"}
    assert s1["changes"]["args"] == {"from": {"path": "/"}, "to": {"url_part": "/"}}
    assert "save_as" not in s1["changes"]
    assert list(s2["changes"]) == ["args"]
    assert diff["meta"] == {"title": {"from": "A small valid plan", "to": "A new title"}}
    assert diff["order_changed"] is False

    removed = json.loads(json.dumps(generated))
    del removed["steps"][0]
    diff = review_gate.step_diff(generated, removed)
    assert [step["step_id"] for step in diff["removed"]] == ["s1"]
    assert diff["added"] == diff["changed"] == []

    saved = json.loads(json.dumps(generated))
    saved["steps"][0]["save_as"] = "page_result"
    assert review_gate.step_diff(generated, saved)["changed"][0]["changes"] == {"save_as": {"from": None, "to": "page_result"}}


def test_step_diff_of_identical_plans_is_empty_and_notices_a_reorder():
    plan = good_plan("p")
    diff = review_gate.step_diff(plan, json.loads(json.dumps(plan)))
    assert diff == {"added": [], "removed": [], "changed": [], "meta": {}, "order_changed": False}
    swapped = json.loads(json.dumps(plan))
    swapped["steps"].reverse()
    assert review_gate.step_diff(plan, swapped)["order_changed"] is True
    assert review_gate.format_diff(diff) == "  (no differences)"


def test_approve_writes_only_the_plan_removes_the_candidate_and_the_plan_transpiles(tmp_path):
    candidates = tmp_path / "candidates"
    candidates.mkdir()
    plan = good_plan("approved_plan")
    candidate = candidates / "approved_plan.json"
    candidate.write_text(json.dumps(plan), encoding="utf-8")
    dirs = gate_dirs(tmp_path)

    plan_path = review_gate.approve(candidate, plan, plans_dir=dirs["plans_dir"])

    assert plan_path == tmp_path / "plans" / "approved_plan.json"
    assert load(plan_path) == plan
    assert not candidate.exists()
    # Nothing but the plan is written: no test code, no cache.
    assert [path.name for path in dirs["plans_dir"].iterdir()] == ["approved_plan.json"]
    assert not list(tmp_path.rglob("test_*"))
    source = transpiler.transpile(load(plan_path))
    assert transpiler.guard_generated_source(source) == []
    assert "def test_approved_plan(logged_in_page):" in source
    assert transpiler.main(["--plans", str(dirs["plans_dir"]), "--check"]) == 0


def test_approve_refuses_an_invalid_plan_a_renamed_plan_and_an_existing_plan(tmp_path):
    candidates = tmp_path / "candidates"
    candidates.mkdir()
    dirs = gate_dirs(tmp_path)
    candidate = candidates / "some_plan.json"
    candidate.write_text(json.dumps(good_plan("some_plan")), encoding="utf-8")

    broken = good_plan("some_plan")
    broken["steps"][0]["action"] = "ui.nope"
    with pytest.raises(ValueError, match="unknown action 'ui.nope'"):
        review_gate.approve(candidate, broken, plans_dir=dirs["plans_dir"])
    with pytest.raises(ValueError, match="must stay 'some_plan'"):
        review_gate.approve(candidate, good_plan("renamed"), plans_dir=dirs["plans_dir"])
    assert candidate.exists()
    assert not dirs["plans_dir"].exists() or list(dirs["plans_dir"].glob("*.json")) == []  # nothing half-written

    review_gate.approve(candidate, good_plan("some_plan"), plans_dir=dirs["plans_dir"])
    candidate.write_text(json.dumps(good_plan("some_plan")), encoding="utf-8")
    with pytest.raises(ValueError, match="already exists"):
        review_gate.approve(candidate, good_plan("some_plan"), plans_dir=dirs["plans_dir"])


def test_preview_shows_the_std_and_the_transpiled_python(tmp_path):
    candidates = stage(tmp_path, "REQ-AUTH-02")
    text = review_gate.preview(candidates / "login_wrong_password_shows_error.json", std_dir=tmp_path / "std")
    assert "TC-REQ-AUTH-02-01: A wrong password is rejected" in text
    assert "def test_login_wrong_password_shows_error(app_page):" in text
    assert "ui_blocks.expect_visible(app_page, text='Invalid username or password')" in text
    assert [path.stem for path in review_gate.list_candidates(candidates)] == [
        "login_unknown_user_shows_error",
        "login_wrong_password_shows_error",
    ]
    assert "no STD file" in review_gate.preview(candidates / "login_wrong_password_shows_error.json", std_dir=tmp_path / "nope")


STD_TWO_CASES = (
    "## TC-REQ-AUTH-02-01: A wrong password is rejected\n**Steps:**\n1. Type a wrong password.\n\n"
    "## TC-REQ-AUTH-02-02: An unknown user is rejected\n**Steps:**\n1. Type an unknown user.\n"
)


def staged_by_hand(tmp_path: Path, *, test_case_id, verdict=None) -> Path:
    """One candidate for REQ-AUTH-02 with a two-case STD (and a mutation result when a verdict is given)."""
    (tmp_path / "std").mkdir(exist_ok=True)
    (tmp_path / "std" / "REQ-AUTH-02.md").write_text(STD_TWO_CASES, encoding="utf-8")
    plan = good_plan("hand_staged", "REQ-AUTH-02")
    if test_case_id:
        plan["test_case_id"] = test_case_id
    candidate = tmp_path / "candidates" / "hand_staged.json"
    candidate.parent.mkdir(exist_ok=True)
    candidate.write_text(json.dumps(plan), encoding="utf-8")
    if verdict:
        result = {"verdict": verdict, "relevant": ["auth_error_hidden"], "killed": [], "survived": ["auth_error_hidden"],
                  "kill_rate": 0.0, "warnings": []}  # fmt: skip
        review_gate.mutation_path(candidate).write_text(json.dumps(result), encoding="utf-8")
    return candidate


def test_preview_shows_only_the_plans_own_std_case(tmp_path):
    candidate = staged_by_hand(tmp_path, test_case_id="TC-REQ-AUTH-02-02")
    text = review_gate.preview(candidate, std_dir=tmp_path / "std")
    assert "TC-REQ-AUTH-02-02: An unknown user is rejected" in text and "Type an unknown user." in text
    assert "TC-REQ-AUTH-02-01" not in text and "Type a wrong password." not in text


def test_preview_falls_back_to_the_whole_std_without_a_usable_test_case_id(tmp_path):
    for test_case_id in (None, "TC-REQ-AUTH-02-09"):  # no id / an id the STD does not have
        candidate = staged_by_hand(tmp_path, test_case_id=test_case_id)
        text = review_gate.preview(candidate, std_dir=tmp_path / "std")
        assert "TC-REQ-AUTH-02-01: A wrong password" in text and "TC-REQ-AUTH-02-02: An unknown user" in text


def test_preview_warns_when_no_known_mutant_is_killed_and_not_otherwise(tmp_path):
    warning = "WARNING: this test kills none of the known mutants for REQ-AUTH-02. Approve only if it guards a different risk; say which in the note."
    candidate = staged_by_hand(tmp_path, test_case_id=None, verdict="no_known_mutant_killed")
    assert warning in review_gate.preview(candidate, std_dir=tmp_path / "std")
    for verdict in ("weak", "strong"):
        candidate = staged_by_hand(tmp_path, test_case_id=None, verdict=verdict)
        assert "WARNING" not in review_gate.preview(candidate, std_dir=tmp_path / "std")


def test_approving_a_no_known_mutant_killed_test_needs_a_note_and_keeps_the_verdict(tmp_path):
    candidate = staged_by_hand(tmp_path, test_case_id=None, verdict="no_known_mutant_killed")
    dirs = gate_dirs(tmp_path)
    with pytest.raises(ValueError, match="note must say which other risk"):
        review_gate.decide(candidate, "approved", note="  ", **dirs)
    assert candidate.is_file() and read_feedback(dirs["feedback_path"]) == []  # nothing happened

    asked, shown = [], []
    counts = review_gate.review_interactive(
        candidates_dir=candidate.parent, std_dir=tmp_path / "std", print_fn=shown.append,
        input_fn=scripted(["a", "", "  ", "guards search on special characters"], asked), **dirs,
    )  # fmt: skip

    assert counts["approved"] == 1
    assert sum("Note (required" in prompt for prompt in asked) == 3  # asked again until it was given
    (record,) = read_feedback(dirs["feedback_path"])
    assert (record["decision"], record["note"]) == ("approved", "guards search on special characters")
    assert record["mutation"]["verdict"] == "no_known_mutant_killed"  # the verdict stays on the record


def test_a_weak_candidate_still_needs_no_note(tmp_path):
    candidate = staged_by_hand(tmp_path, test_case_id=None, verdict="weak")
    assert review_gate.decide(candidate, "approved", **gate_dirs(tmp_path))["decision"] == "approved"


def test_old_records_and_results_that_say_empty_test_read_as_no_known_mutant_killed(tmp_path):
    old = {"test_id": "t", "decision": "auto_rejected", "category": "empty_test", "mutation": {"verdict": "empty_test", "kill_rate": 0.0}}
    log = tmp_path / "feedback.jsonl"
    log.write_text(json.dumps(old) + "\n", encoding="utf-8")
    for read in (reflection_agent.read_feedback, metrics.load_records):
        (record,) = read(log)
        assert (record["category"], record["mutation"]["verdict"]) == ("no_known_mutant_killed", "no_known_mutant_killed")
    assert log.read_text(encoding="utf-8") == json.dumps(old) + "\n"  # the log is never rewritten
    assert metrics.version_metrics(metrics.load_records(log))["auto_rejections"] == {"no_known_mutant_killed": 1}

    candidate = staged_by_hand(tmp_path, test_case_id=None, verdict="empty_test")  # staged before the rename
    assert review_gate.load_mutation(candidate)["verdict"] == "no_known_mutant_killed"
    assert "no_known_mutant_killed" in review_gate.CATEGORIES and "empty_test" not in review_gate.CATEGORIES


def test_record_decision_validates_and_appends_json_lines(tmp_path):
    path = tmp_path / "feedback.jsonl"
    common = {"test_id": "t", "requirement_id": "REQ-X-01", "generated_plan": good_plan("t"), "feedback_path": path}
    first = review_gate.record_decision(decision="approved", **common)
    second = review_gate.record_decision(decision="rejected", category="other", note="why", **common)

    lines = path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in lines] == [first, second]
    assert list(first) == [
        "timestamp", "test_id", "requirement_id", "skill_version", "decision", "category", "note",
        "generated_plan", "approved_plan", "diff", "errors", "attempt_errors", "mutation",
    ]  # fmt: skip
    assert first["category"] is None
    assert first["skill_version"] == 2  # the committed skill (default skill_path)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", first["timestamp"])

    with pytest.raises(ValueError, match="needs a category"):
        review_gate.record_decision(decision="edited", **common)
    with pytest.raises(ValueError, match="no category"):
        review_gate.record_decision(decision="approved", category="other", **common)
    with pytest.raises(ValueError, match="category must be one of"):
        review_gate.record_decision(decision="rejected", category="boring", **common)
    with pytest.raises(ValueError, match="decision must be one of"):
        review_gate.record_decision(decision="maybe", **common)
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2  # refused decisions leave no trace


def test_skill_version_is_read_from_the_header(tmp_path):
    skill = tmp_path / "skill.md"
    skill.write_text("skill_version: 7\n\n# text", encoding="utf-8")
    assert review_gate.skill_version(skill) == 7
    skill.write_text("# no header", encoding="utf-8")
    with pytest.raises(ValueError, match="skill_version"):
        review_gate.skill_version(skill)


def test_decisions_mode_approve_edit_and_reject_make_three_correct_records(tmp_path):
    candidates = stage(tmp_path, "REQ-AUTH-02", "REQ-USERS-03")
    dirs = gate_dirs(tmp_path)
    generated_delete = load(candidates / "delete_user_confirmation.json")
    edited_delete = fixed_delete_plan(generated_delete)
    decisions = tmp_path / "decisions.json"
    decisions.write_text(
        json.dumps(
            [
                {"test_id": "login_wrong_password_shows_error", "decision": "approve", "category": None, "note": ""},
                {"test_id": "delete_user_confirmation", "decision": "edit", "category": "missing_assertion",
                 "note": "Only the toast was checked", "edited_plan": edited_delete},
                {"test_id": "login_unknown_user_shows_error", "decision": "reject", "category": "other", "note": "not needed"},
            ]
        ),
        encoding="utf-8",
    )  # fmt: skip
    lines = []

    counts = review_gate.apply_decisions(decisions, candidates_dir=candidates, report=lines.append, **dirs)

    assert counts == {"approved": 1, "edited": 1, "rejected": 1, "failed": 0}
    approved_record, edited_record, rejected_record = read_feedback(dirs["feedback_path"])

    assert (approved_record["test_id"], approved_record["decision"], approved_record["category"]) == (
        "login_wrong_password_shows_error", "approved", None,
    )  # fmt: skip
    assert approved_record["approved_plan"] == approved_record["generated_plan"]
    assert approved_record["diff"] is None

    assert (edited_record["decision"], edited_record["category"]) == ("edited", "missing_assertion")
    assert edited_record["note"] == "Only the toast was checked"
    assert edited_record["generated_plan"] == generated_delete
    assert edited_record["approved_plan"] == edited_delete
    assert [step["step_id"] for step in edited_record["diff"]["added"]] == ["s3", "s4"]
    assert edited_record["diff"]["meta"]["title"]["to"] == "Deleting a user shows a confirmation and removes the row"

    assert (rejected_record["decision"], rejected_record["category"], rejected_record["note"]) == ("rejected", "other", "not needed")
    assert rejected_record["approved_plan"] is None
    assert rejected_record["diff"] is None

    for record in (approved_record, edited_record, rejected_record):
        assert record["skill_version"] == 1
        assert record["requirement_id"] in ("REQ-AUTH-02", "REQ-USERS-03")
        assert record["timestamp"].endswith("Z")
        assert record["errors"] is None
    # Files: approved + edited are in plans/ (and nowhere else), the rejected one is parked.
    assert sorted(path.stem for path in dirs["plans_dir"].glob("*.json")) == ["delete_user_confirmation", "login_wrong_password_shows_error"]
    assert load(dirs["plans_dir"] / "delete_user_confirmation.json") == edited_delete
    assert not list(tmp_path.rglob("test_*.py"))  # the review gate never writes test code
    assert (candidates / "rejected" / "login_unknown_user_shows_error.json").is_file()
    assert review_gate.list_candidates(candidates) == []
    assert transpiler.main(["--plans", str(dirs["plans_dir"]), "--check"]) == 0
    assert len(lines) == 3


def test_decisions_mode_reports_bad_decisions_and_carries_on(tmp_path, capsys):
    candidates = stage(tmp_path, "REQ-AUTH-02")
    dirs = gate_dirs(tmp_path)
    decisions = tmp_path / "decisions.json"
    decisions.write_text(
        json.dumps(
            [
                {"test_id": "no_such_candidate", "decision": "approve"},
                {"test_id": "../escape", "decision": "approve"},
                {"test_id": "login_wrong_password_shows_error", "decision": "edit", "category": "other"},  # no edited_plan
                {"test_id": "login_wrong_password_shows_error", "decision": "reject"},  # no category
                {"test_id": "login_wrong_password_shows_error", "decision": "shrug"},
                {"test_id": "login_unknown_user_shows_error", "decision": "approve"},
            ]
        ),
        encoding="utf-8",
    )
    exit_code = review_gate.main(
        ["--decisions", str(decisions), "--candidates", str(candidates), "--plans", str(dirs["plans_dir"]),
         "--feedback", str(dirs["feedback_path"])]
    )  # fmt: skip
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "no candidate no_such_candidate" in out
    assert "test_id must be lowercase" in out
    assert "needs the edited plan" in out
    assert "needs a category" in out
    assert "decision must be one of" in out
    assert "Done: 1 approved, 0 edited, 0 rejected, 5 failed" in out
    # The failed decisions touched nothing; the one good decision went through.
    assert (candidates / "login_wrong_password_shows_error.json").exists()
    assert [record["test_id"] for record in read_feedback(dirs["feedback_path"])] == ["login_unknown_user_shows_error"]


def test_an_edit_that_changes_nothing_or_is_invalid_is_refused(tmp_path):
    candidates = stage(tmp_path, "REQ-AUTH-02")
    dirs = gate_dirs(tmp_path)
    candidate = candidates / "login_wrong_password_shows_error.json"
    generated = load(candidate)
    with pytest.raises(ValueError, match="identical"):
        review_gate.decide(candidate, "edited", category="other", edited_plan=generated, **dirs)
    broken = json.loads(json.dumps(generated))
    broken["steps"][0]["args"]["label"] = "//input[@id='username']"
    with pytest.raises(ValueError, match="looks like an XPath"):
        review_gate.decide(candidate, "edited", category="wrong_locator", edited_plan=broken, **dirs)
    assert candidate.exists()
    assert read_feedback(dirs["feedback_path"]) == []


def scripted(answers: list[str], asked: list[str] | None = None):
    """An input() stand-in that returns the answers in order and raises EOFError when they run out."""
    remaining = list(answers)

    def input_fn(prompt=""):
        if asked is not None:
            asked.append(prompt)
        if not remaining:
            raise EOFError
        return remaining.pop(0)

    return input_fn


def test_interactive_review_approve_edit_reject_skip(tmp_path):
    candidates = stage(tmp_path, "REQ-AUTH-02", "REQ-USERS-03")  # three candidates, sorted by name:
    # delete_user_confirmation, login_unknown_user_shows_error, login_wrong_password_shows_error
    dirs = gate_dirs(tmp_path)
    shown = []

    def editor(text, test_id):  # the "human" fixes the weak plan
        assert test_id == "delete_user_confirmation"
        return json.dumps(fixed_delete_plan(json.loads(text)))

    counts = review_gate.review_interactive(
        candidates_dir=candidates, std_dir=tmp_path / "std", print_fn=shown.append, edit_fn=editor,
        input_fn=scripted(["e", "2", "added the row check", "r", "5", "duplicate", "s"]), **dirs,
    )  # fmt: skip

    assert counts == {"approved": 0, "edited": 1, "rejected": 1, "skipped": 1, "failed": 0}
    edited, rejected = read_feedback(dirs["feedback_path"])
    assert (edited["decision"], edited["category"], edited["note"]) == ("edited", "missing_assertion", "added the row check")
    assert (rejected["decision"], rejected["category"], rejected["note"]) == ("rejected", "wrong_data", "duplicate")
    assert [path.stem for path in review_gate.list_candidates(candidates)] == ["login_wrong_password_shows_error"]
    text = "\n".join(shown)
    assert "TC-REQ-USERS-03-01" in text  # the preview showed the STD
    assert "+ s3: ui.expect_table_row" in text  # and the reviewer saw their own diff


def test_interactive_review_approves_and_quits(tmp_path):
    candidates = stage(tmp_path, "REQ-AUTH-02")
    dirs = gate_dirs(tmp_path)
    counts = review_gate.review_interactive(
        candidates_dir=candidates, std_dir=tmp_path / "std", print_fn=lambda line: None,
        input_fn=scripted(["x", "a", "looks right", "q"]), **dirs,
    )  # fmt: skip
    assert counts["approved"] == 1
    (record,) = read_feedback(dirs["feedback_path"])
    assert (record["decision"], record["category"], record["note"]) == ("approved", None, "looks right")
    assert len(review_gate.list_candidates(candidates)) == 1  # quit left the second one alone


def test_interactive_edit_with_errors_can_be_fixed_or_cancelled(tmp_path):
    candidates = stage(tmp_path, "REQ-USERS-03")
    dirs = gate_dirs(tmp_path)
    candidate = candidates / "delete_user_confirmation.json"
    generated = load(candidate)
    shown, drafts = [], []

    def editor(text, test_id):
        drafts.append(text)
        if len(drafts) == 1:
            return "{ this is not json"
        if len(drafts) == 2:
            bad = json.loads(json.dumps(generated))
            bad["steps"][0]["args"]["row_text"] = "//tr[1]"
            return json.dumps(bad)
        return json.dumps(fixed_delete_plan(generated))

    counts = review_gate.review_interactive(
        candidates_dir=candidates, std_dir=tmp_path / "std", print_fn=shown.append, edit_fn=editor,
        input_fn=scripted(["e", "e", "e", "1", "", ]), **dirs,
    )  # fmt: skip
    assert counts["edited"] == 1
    text = "\n".join(shown)
    assert "not valid JSON" in text
    assert "looks like an XPath" in text

    # Cancelling leaves the candidate and the feedback untouched.
    candidates = stage(tmp_path / "again", "REQ-USERS-03")
    counts = review_gate.review_interactive(
        candidates_dir=candidates, std_dir=tmp_path / "again" / "std", print_fn=lambda line: None,
        edit_fn=lambda text, test_id: "not json", input_fn=scripted(["e", "c", "s"]),
        **gate_dirs(tmp_path / "again"),
    )  # fmt: skip
    assert counts["skipped"] == 1
    assert len(review_gate.list_candidates(candidates)) == 1


def test_interactive_edit_without_changes_offers_a_plain_approval(tmp_path):
    candidates = stage(tmp_path, "REQ-USERS-03")
    dirs = gate_dirs(tmp_path)
    counts = review_gate.review_interactive(
        candidates_dir=candidates, std_dir=tmp_path / "std", print_fn=lambda line: None,
        edit_fn=lambda text, test_id: text, input_fn=scripted(["e", "y"]), **dirs,
    )  # fmt: skip
    assert counts["approved"] == 1
    (record,) = read_feedback(dirs["feedback_path"])
    assert (record["decision"], record["category"], record["diff"]) == ("approved", None, None)


def test_the_review_gate_with_no_candidates_says_so(tmp_path):
    shown = []
    counts = review_gate.review_interactive(
        candidates_dir=tmp_path / "none", print_fn=shown.append, input_fn=scripted([]), **gate_dirs(tmp_path)
    )
    assert counts["approved"] == 0
    assert "No candidates" in shown[0]


# --- the active backend is always visible -------------------------------------------------


def test_backend_line_names_mock_or_openrouter_with_its_model_but_never_the_key(monkeypatch):
    assert llm.backend_line() == "LLM backend: mock"
    monkeypatch.delenv("ZEROPOM_LLM")
    assert llm.backend_line() == "LLM backend: mock"  # unset means mock

    monkeypatch.setenv("ZEROPOM_LLM", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", FAKE_KEY)
    assert llm.backend_line() == "LLM backend: openrouter (model not set)"
    monkeypatch.setenv("ZEROPOM_LLM_MODEL", "vendor/model-x")
    assert llm.backend_line() == "LLM backend: openrouter (model vendor/model-x)"
    assert FAKE_KEY not in llm.backend_line()


def cli_runs(tmp_path: Path, monkeypatch) -> dict:
    """Every agent CLI as a callable that finishes without any LLM call or network."""
    nothing = tmp_path / "nothing.json"
    nothing.write_text("[]", encoding="utf-8")
    skill = tmp_path / "skill_v7.md"
    skill.write_text("skill_version: 7\n", encoding="utf-8")
    from demo import run_round2

    monkeypatch.setattr(run_round2, "prepare", lambda *args: {})  # the real round would rebuild its run folder
    monkeypatch.setattr(run_round2, "run_round", lambda *args: 0)
    from demo import run_healing_demo

    monkeypatch.setattr(run_healing_demo, "prepare", lambda *args: {})  # the real demo would rebuild its run folder
    monkeypatch.setattr(run_healing_demo, "run_demo", lambda *args: 0)
    return {
        "generator": lambda: generator_agent.main(["--prd", str(PRD_PATH), "--req", "REQ-NOPE-99"]),  # unknown id: stops early
        "review gate": lambda: review_gate.main(["--decisions", str(nothing), "--candidates", str(tmp_path / "c"),
                                                 "--feedback", str(tmp_path / "f.jsonl"), "--skill", str(skill)]),  # fmt: skip
        "reflection": lambda: reflection_agent.main(["--reject", "--feedback", str(tmp_path / "f.jsonl"), "--skill", str(skill),
                                                     "--reports", str(tmp_path / "reports")]),  # fmt: skip
        "round 2": lambda: run_round2.main([]),
        "healing demo": lambda: run_healing_demo.main([]),
        "healing": lambda: healing_agent.main(["--only", "no_such_test", "--feedback", str(tmp_path / "f.jsonl")]),  # unknown id: stops early
    }


@pytest.mark.parametrize("cli", ["generator", "review gate", "reflection", "round 2", "healing", "healing demo"])
@pytest.mark.parametrize("backend", ["mock", "openrouter"])
def test_every_agent_cli_prints_the_backend_line_to_stdout_first(cli, backend, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ZEROPOM_LLM", backend)
    monkeypatch.setenv("OPENROUTER_API_KEY", FAKE_KEY)
    monkeypatch.setenv("ZEROPOM_LLM_MODEL", "vendor/model-x")
    # The demo runners always force the mock backend, whatever the environment says.
    expected = "LLM backend: mock" if cli in ("round 2", "healing demo") or backend == "mock" else "LLM backend: openrouter (model vendor/model-x)"

    cli_runs(tmp_path, monkeypatch)[cli]()

    captured = capsys.readouterr()
    assert captured.out.splitlines()[0] == expected
    assert "LLM backend" not in captured.err  # stderr shows red in PowerShell 5.1
    assert FAKE_KEY not in captured.out + captured.err


# --- polish: mock re-run message, clean demo runs ---------------------------------


def test_a_taken_id_with_no_canned_retry_in_mock_mode_says_how_to_re_run(tmp_path, monkeypatch):
    dirs = work_dirs(tmp_path)
    (dirs["plans_dir"] / "taken_id.json").write_text(json.dumps(good_plan("taken_id")), encoding="utf-8")
    use_mock_answers(monkeypatch, tmp_path, **{"REQ-X-01": [good_plan("taken_id")]})  # no ...#retry1 file
    monkeypatch.setenv("ZEROPOM_LLM", "mock")

    with pytest.raises(ValueError) as caught:
        generator_agent.generate_plans("REQ-X-01", "## TC-REQ-X-01-01: t", **dirs)

    message = str(caught.value)
    assert "plan id `taken_id` already exists in" in message and str(dirs["plans_dir"]) in message
    assert "--plans <tmp> --candidates <tmp>" in message
    assert "no canned answer" not in message


def test_a_missing_canned_retry_for_another_reason_keeps_the_plain_error(tmp_path, monkeypatch):
    dirs = work_dirs(tmp_path)
    use_mock_answers(monkeypatch, tmp_path, **{"REQ-X-01": [good_plan("p", "REQ-OTHER-09")]})  # invalid, but id is free
    monkeypatch.setenv("ZEROPOM_LLM", "mock")
    with pytest.raises(FileNotFoundError, match="no canned answer"):
        generator_agent.generate_plans("REQ-X-01", "std", **dirs)


def test_the_cli_reports_a_mock_re_run_collision_as_a_failed_requirement(tmp_path, monkeypatch, capsys):
    dirs = work_dirs(tmp_path)
    (dirs["plans_dir"] / "taken_id.json").write_text(json.dumps(good_plan("taken_id")), encoding="utf-8")
    use_mock_answers(monkeypatch, tmp_path, **{"REQ-X-01": [good_plan("taken_id")]})
    monkeypatch.setenv("ZEROPOM_LLM", "mock")
    monkeypatch.setattr(generator_agent, "generate_std", lambda requirement, std_dir: "## TC-REQ-X-01-01: t")
    monkeypatch.setattr(generator_agent, "read_prd", lambda path: [{"id": "REQ-X-01", "text": "t"}])

    summary = generator_agent.run("prd.md", plans_dir=dirs["plans_dir"], candidates_dir=dirs["candidates_dir"],
                                  feedback_path=dirs["feedback_path"], skill_path=dirs["skill_path"], std_dir=tmp_path / "std")  # fmt: skip

    assert summary["failed"] == 1
    assert "plan id `taken_id` already exists" in capsys.readouterr().out


def test_the_demos_write_to_a_git_ignored_run_folder_unless_told_to_update_the_committed_copies(monkeypatch):
    import subprocess

    from demo import run_healing_demo, run_round2

    seen = []
    monkeypatch.setattr(run_round2, "prepare", lambda folder: seen.append(("round2", folder)) or {})
    monkeypatch.setattr(run_round2, "run_round", lambda paths, update: seen.append(("round2 update", update)) or 0)
    monkeypatch.setattr(run_healing_demo, "prepare", lambda folder: seen.append(("healing", folder)) or {})
    monkeypatch.setattr(run_healing_demo, "run_demo", lambda paths, report: seen.append(("healing report", report)) or 0)

    run_round2.main([])
    run_healing_demo.main([])
    assert seen == [
        ("round2", run_round2.SCRATCH_ROUND), ("round2 update", False),
        ("healing", run_healing_demo.SCRATCH_RUN), ("healing report", run_healing_demo.SCRATCH_RUN / "healing_demo.md"),
    ]  # fmt: skip
    for folder in (run_round2.SCRATCH_ROUND, run_healing_demo.SCRATCH_RUN):
        ignored = subprocess.run(["git", "check-ignore", "-q", str(folder / "x.txt")], cwd=PROJECT)
        assert ignored.returncode == 0, f"{folder} must be git-ignored"

    seen.clear()
    run_round2.main(["--update-committed"])
    run_healing_demo.main(["--update-committed"])
    assert seen == [
        ("round2", run_round2.COMMITTED_ROUND), ("round2 update", True),
        ("healing", run_healing_demo.COMMITTED_RUN), ("healing report", run_healing_demo.COMMITTED_REPORT),
    ]  # fmt: skip


def git_status() -> str:
    import subprocess

    return subprocess.run(["git", "status", "--porcelain"], cwd=PROJECT, capture_output=True, text=True, check=True).stdout


@pytest.mark.slow
@pytest.mark.parametrize("module", ["demo.run_round2", "demo.run_healing_demo"])
def test_a_default_demo_run_leaves_git_status_unchanged(module):
    """The real demo, run for real (mock LLM): no tracked file may change."""
    import subprocess
    import sys

    before = git_status()
    result = subprocess.run([sys.executable, "-m", module], cwd=PROJECT, capture_output=True, text=True,
                            env={**__import__("os").environ, "ZEROPOM_LLM": "mock"})  # fmt: skip
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert "Outputs: demo/_runs/" in result.stdout
    assert git_status() == before
