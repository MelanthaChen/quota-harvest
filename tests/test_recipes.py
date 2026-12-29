"""Built-in recipes against a stub provider server, plus executor and
run --from-todo integration. No real external API calls."""
import json

import pytest

from quota_harvest import cli
from quota_harvest.clients import GroqClient, MissingKeyError
from quota_harvest.executor import Executor
from quota_harvest.ledger import Ledger
from quota_harvest.live_limits import LiveLimits
from quota_harvest.models import Task
from quota_harvest.recipes import pending_units, run_recipe_unit

GROQ_HEADERS = {
    "x-ratelimit-limit-requests": "1000",
    "x-ratelimit-remaining-requests": "999",
    "x-ratelimit-limit-tokens": "200000",
    "x-ratelimit-remaining-tokens": "199850",
}


def _stub_client(stub_api, text="STUB OUTPUT"):
    stub_api.responder = lambda path, body: (
        200, GROQ_HEADERS,
        {"choices": [{"message": {"content": text}}],
         "usage": {"prompt_tokens": 100, "completion_tokens": 50,
                   "total_tokens": 150}})
    return GroqClient(api_key="test-key", base_url=stub_api.url)


def _recipe_task(tmp_path, recipe="summarize", files=("a.txt", "b.md"),
                 **params):
    input_dir = tmp_path / "in"
    input_dir.mkdir(exist_ok=True)
    for name in files:
        (input_dir / name).write_text(f"content of {name}", encoding="utf-8")
    params.setdefault("input_dir", str(input_dir))
    return Task(id=f"{recipe}-task", title=recipe, recipe=recipe,
                providers=["groq"], params=params)


# --------------------------------------------------------------- summarize

def test_summarize_runs_one_unit_per_call_and_records_ledger(
        tmp_path, stub_api):
    task = _recipe_task(tmp_path)
    state = tmp_path / "state"
    client = _stub_client(stub_api, "A SHORT SUMMARY")

    first = run_recipe_unit(task, provider="groq", model="gpt-oss-120b",
                            state_dir=state, client=client)
    assert first.executed and first.unit_name == "a.txt"
    out = tmp_path / "in-summaries" / "a.summary.md"
    assert out.read_text(encoding="utf-8") == "A SHORT SUMMARY\n"
    # The prompt carried the file's content.
    sent = json.loads(stub_api.requests[0]["body"])
    assert "content of a.txt" in sent["messages"][-1]["content"]

    entries = Ledger(state / "ledger.jsonl").read_all()
    assert len(entries) == 1
    entry = entries[0]
    assert entry["task"] == "summarize-task" and entry["recipe"] == "summarize"
    assert entry["unit"] == "a.txt" and entry["verify"] == "pass"
    # Groq is token-denominated: calls_used is the unit's total tokens,
    # and the token breakdown rides along as extra fields.
    assert entry["calls_used"] == 150
    assert entry["tokens_total"] == 150 and entry["tokens_prompt"] == 100

    second = run_recipe_unit(task, provider="groq", model="gpt-oss-120b",
                             state_dir=state, client=client)
    assert second.executed and second.unit_name == "b.md"
    third = run_recipe_unit(task, provider="groq", model="gpt-oss-120b",
                            state_dir=state, client=client)
    assert third.executed is False and third.no_work is True
    assert len(Ledger(state / "ledger.jsonl").read_all()) == 2


def test_recipe_persists_live_limits_from_response_headers(tmp_path, stub_api):
    task = _recipe_task(tmp_path, files=("only.txt",))
    state = tmp_path / "state"
    run_recipe_unit(task, provider="groq", model="gpt-oss-120b",
                    state_dir=state, client=_stub_client(stub_api))
    reading = LiveLimits(state / "live_limits.json").get(
        "groq", "gpt-oss-120b")
    assert reading is not None
    assert reading["limits"]["requests"]["remaining"] == 999
    assert reading["limits"]["tokens"]["limit"] == 200000


def test_summarize_respects_explicit_output_dir(tmp_path, stub_api):
    out_dir = tmp_path / "elsewhere"
    task = _recipe_task(tmp_path, files=("x.txt",),
                        output_dir=str(out_dir))
    run_recipe_unit(task, provider="groq", model="m",
                    state_dir=tmp_path / "state",
                    client=_stub_client(stub_api))
    assert (out_dir / "x.summary.md").exists()


def test_missing_input_dir_is_a_clean_reason(tmp_path):
    task = Task(id="bad", title="bad", recipe="summarize",
                params={"input_dir": str(tmp_path / "nope")})
    outcome = run_recipe_unit(task, provider="groq", model="m",
                              state_dir=tmp_path / "state", client=object())
    assert outcome.executed is False and outcome.no_work is False
    assert "not a directory" in outcome.reason


# --------------------------------------------------------------- translate

def test_translate_defaults_to_zh_and_names_output_by_lang(tmp_path, stub_api):
    task = _recipe_task(tmp_path, recipe="translate", files=("doc.md",))
    run_recipe_unit(task, provider="groq", model="m",
                    state_dir=tmp_path / "state",
                    client=_stub_client(stub_api, "TRANSLATED"))
    assert (tmp_path / "in-zh" / "doc.zh.md").exists()
    sent = json.loads(stub_api.requests[0]["body"])
    assert "Chinese" in sent["messages"][-1]["content"]


def test_translate_target_lang_param(tmp_path, stub_api):
    task = _recipe_task(tmp_path, recipe="translate", files=("doc.md",),
                        target_lang="fr")
    run_recipe_unit(task, provider="groq", model="m",
                    state_dir=tmp_path / "state",
                    client=_stub_client(stub_api))
    assert (tmp_path / "in-fr" / "doc.fr.md").exists()


# ---------------------------------------------------------------- testgen

def test_testgen_writes_draft_pytest_file_and_skips_non_modules(
        tmp_path, stub_api):
    task = _recipe_task(
        tmp_path, recipe="testgen",
        files=("mod.py", "__init__.py", "test_existing.py"))
    units = pending_units(task)
    assert [u.name for u in units] == ["mod.py"]
    fenced = "```python\ndef test_mod():\n    assert True\n```"
    run_recipe_unit(task, provider="groq", model="m",
                    state_dir=tmp_path / "state",
                    client=_stub_client(stub_api, fenced))
    out = tmp_path / "in-tests" / "test_mod.py"
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# DRAFT")
    assert "def test_mod():" in text
    assert "```" not in text  # fences stripped


# ------------------------------------------------------ executor integration

def test_executor_runs_recipe_unit(tmp_path, stub_api, monkeypatch):
    task = _recipe_task(tmp_path, files=("one.txt",))
    client = _stub_client(stub_api, "VIA EXECUTOR")
    monkeypatch.setattr("quota_harvest.recipes.get_client",
                        lambda provider: client)
    ex = Executor(tmp_path / "state", dry_run=False)
    result = ex.run_unit(task, provider="groq", model="gpt-oss-120b")
    assert result.executed and result.returncode == 0
    assert result.ledger_recorded is True
    assert (tmp_path / "in-summaries" / "one.summary.md").exists()
    assert not ex.lock_path.exists()


def test_executor_recipe_dry_run_executes_nothing(tmp_path, stub_api,
                                                  monkeypatch):
    task = _recipe_task(tmp_path, files=("one.txt",))
    called = []
    monkeypatch.setattr("quota_harvest.recipes.get_client",
                        lambda provider: called.append(provider))
    ex = Executor(tmp_path / "state", dry_run=True)
    result = ex.run_unit(task, provider="groq", model="m")
    assert result.executed is False and result.reason == "dry-run"
    assert called == []  # dry-run never even builds a client
    assert not (tmp_path / "in-summaries").exists()
    assert not (tmp_path / "state" / "ledger.jsonl").exists()


def test_executor_recipe_missing_key_is_a_clean_stop(tmp_path, monkeypatch):
    task = _recipe_task(tmp_path, files=("one.txt",))

    def no_key(provider):
        raise MissingKeyError("groq", ("GROQ_API_KEY",))

    monkeypatch.setattr("quota_harvest.recipes.get_client", no_key)
    ex = Executor(tmp_path / "state", dry_run=False)
    result = ex.run_unit(task, provider="groq", model="m")
    assert result.executed is False
    assert "GROQ_API_KEY" in result.reason
    assert not (tmp_path / "state" / "ledger.jsonl").exists()


def test_executor_recipe_no_work_signal(tmp_path, stub_api, monkeypatch):
    task = _recipe_task(tmp_path, files=("one.txt",))
    out_dir = tmp_path / "in-summaries"
    out_dir.mkdir()
    (out_dir / "one.summary.md").write_text("already done",
                                            encoding="utf-8")
    monkeypatch.setattr("quota_harvest.recipes.get_client",
                        lambda provider: _stub_client(stub_api))
    ex = Executor(tmp_path / "state", dry_run=False)
    result = ex.run_unit(task, provider="groq", model="m")
    assert result.executed is False and result.no_work is True


# ------------------------------------------------- run --from-todo wiring

def test_run_from_todo_with_recipe_task(tmp_path, stub_api, monkeypatch,
                                        capsys):
    home = tmp_path / "qh"
    assert cli.main(["--home", str(home), "init"]) == 0
    # Narrow the config to one groq model so planning is deterministic.
    (home / "config.toml").write_text(
        '[providers.groq]\nenabled = true\nprovider_id = "groq"\n'
        'ledger = "state/ledger.jsonl"\n'
        'caps = { "gpt-oss-120b" = 200000 }\n', encoding="utf-8")
    task = _recipe_task(tmp_path, files=("one.txt",))
    (home / "pool" / "summarize.toml").write_text(
        'id = "summarize-task"\ntitle = "summarize"\nrecipe = "summarize"\n'
        'providers = ["groq"]\n\n[params]\n'
        f'input_dir = "{task.params["input_dir"]}"\n', encoding="utf-8")
    (home / "pool" / "example-summary.toml").unlink()
    queue = cli._todo_queue(home)
    item = queue.add("summarize the folder", task="summarize-task")
    client = _stub_client(stub_api, "TODO SUMMARY")
    monkeypatch.setattr("quota_harvest.recipes.get_client",
                        lambda provider: client)
    capsys.readouterr()
    assert cli.main(["--home", str(home), "run", "--from-todo",
                     "--execute"]) == 0
    out = capsys.readouterr().out
    assert "done" in out
    assert queue.get(item["id"])["status"] == "done"
    assert (tmp_path / "in-summaries" / "one.summary.md").exists()
    # Exactly one ledger entry: the recipe recorded it; the CLI must
    # not add a second one for the same unit.
    entries = Ledger(home / "state" / "ledger.jsonl").read_all()
    assert len(entries) == 1 and entries[0]["recipe"] == "summarize"
