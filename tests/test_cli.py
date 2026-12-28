from datetime import datetime

from quota_harvest.cli import build_providers, load_config, main


def test_init_status_dry_run(tmp_path, capsys):
    home = str(tmp_path / "qh")
    assert main(["--home", home, "init"]) == 0
    assert main(["--home", home, "init"]) == 0  # idempotent
    assert main(["--home", home, "status"]) == 0
    out = capsys.readouterr().out
    assert "fake" in out and "gemini-api" in out and "groq" in out

    assert main(["--home", home, "run", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "NORMAL" in out           # fake weekly window: 62% vs 15% reserve
    assert "example-summary" in out
    assert "dry-run" in out
    # Dry-run must not write ledger entries.
    ledger = tmp_path / "qh" / "state" / "ledger.jsonl"
    assert not ledger.exists()


def test_template_builds_all_five_ledger_providers(tmp_path):
    home = tmp_path / "qh"
    assert main(["--home", str(home), "init"]) == 0
    providers = build_providers(home, load_config(home),
                                datetime.now().astimezone())
    ids = {p.id for p in providers}
    assert ids == {"fake", "gemini-api", "groq",
                   "openrouter", "sambanova", "cloudflare"}
    tz_by_id = {p.id: str(p.reset_tz) for p in providers
                if hasattr(p, "reset_tz")}
    assert tz_by_id["openrouter"] == "UTC"
    assert tz_by_id["cloudflare"] == "UTC"
    assert tz_by_id["sambanova"] == "America/Los_Angeles"
    assert tz_by_id["gemini-api"] == "America/Los_Angeles"
    assert tz_by_id["groq"] == "America/Los_Angeles"


def test_status_lists_all_five_providers(tmp_path, capsys):
    home = str(tmp_path / "qh")
    assert main(["--home", home, "init"]) == 0
    capsys.readouterr()
    assert main(["--home", home, "status"]) == 0
    out = capsys.readouterr().out
    for provider_id in ("fake", "gemini-api", "groq",
                        "openrouter", "sambanova", "cloudflare"):
        assert provider_id in out
