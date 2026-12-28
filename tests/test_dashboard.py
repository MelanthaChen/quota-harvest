from datetime import datetime
from pathlib import Path

from quota_harvest.cli import main
from quota_harvest.dashboard import render_dashboard, write_dashboard
from quota_harvest.ledger import Ledger

ALL_PROVIDERS = ("Fake", "Gemini API", "Groq",
                 "OpenRouter", "SambaNova", "Cloudflare")


def _seeded_home(tmp_path) -> Path:
    home = tmp_path / "qh"
    assert main(["--home", str(home), "init"]) == 0
    now = datetime.now().astimezone()
    ledger = Ledger(home / "state" / "ledger.jsonl")
    ledger.record_run(task="seed-summary", provider="gemini-api",
                      model="gemini-example-model", calls_used=120,
                      verify="pass", ts=now)
    ledger.record_run(task="seed-corpus", provider="groq",
                      model="example-groq-model", calls_used=45000,
                      verify="pass", ts=now)
    return home


def test_dashboard_renders_everything(tmp_path):
    home = _seeded_home(tmp_path)
    page = render_dashboard(home, datetime.now().astimezone())

    # Every provider (fake + all five ledger-backed adapters) appears.
    for name in ALL_PROVIDERS:
        assert name in page
    # Remaining bars with percentage widths are rendered.
    assert "bar-fill" in page
    assert 'style="width:' in page
    assert "62.0%" in page                 # fake weekly window
    assert "380 calls left" in page        # 500 cap - 120 seeded calls
    assert "155,000" in page               # 200,000 - 45,000 groq tokens
    # The waste forecast line exists and talks about expiry.
    assert 'class="forecast"' in page
    assert "expire" in page
    # The current-plan section is present.
    assert "Current plan" in page
    # Recent ledger activity renders with its entries.
    assert "Recent activity" in page
    assert "seed-summary" in page
    assert "seed-corpus" in page
    assert "gemini-example-model" in page
    assert "45,000" in page
    # Ledger-backed numbers are labelled as local estimates (honesty rule).
    assert "Estimate from the local ledger" in page
    # Fully self-contained: no external asset references anywhere.
    assert "http://" not in page
    assert "https://" not in page


def test_dashboard_cli_writes_file(tmp_path, capsys):
    home = tmp_path / "qh"
    assert main(["--home", str(home), "init"]) == 0
    capsys.readouterr()
    assert main(["--home", str(home), "dashboard"]) == 0
    out = capsys.readouterr().out
    target = home / "dashboard.html"
    assert target.exists()
    assert str(target) in out
    assert "quota-harvest" in target.read_text(encoding="utf-8")


def test_write_dashboard_returns_path(tmp_path):
    home = _seeded_home(tmp_path)
    path = write_dashboard(home)
    assert path == home / "dashboard.html"
    assert path.exists()


def test_run_regenerates_dashboard(tmp_path):
    home = tmp_path / "qh"
    assert main(["--home", str(home), "init"]) == 0
    target = home / "dashboard.html"
    assert not target.exists()
    assert main(["--home", str(home), "run", "--dry-run"]) == 0
    assert target.exists()
    # And it is refreshed (not just created once) on the next run.
    target.unlink()
    assert main(["--home", str(home), "run", "--dry-run"]) == 0
    assert target.exists()


def test_dashboard_shows_skip_reason_with_stop_file(tmp_path):
    home = _seeded_home(tmp_path)
    (home / "STOP").write_text("", encoding="utf-8")
    page = render_dashboard(home, datetime.now().astimezone())
    assert "SKIP" in page
    assert "STOP" in page
