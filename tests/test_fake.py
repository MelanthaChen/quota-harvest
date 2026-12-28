from datetime import datetime, timedelta, timezone

from quota_harvest.providers.fake import FakeProvider, FakeWindowSpec

NOW = datetime(2026, 12, 19, 18, 0, tzinfo=timezone.utc)


def test_fake_snapshot_values():
    p = FakeProvider("fake", [FakeWindowSpec(initial_pct=62.0,
                                             resets_at=NOW + timedelta(hours=48))])
    [w] = p.snapshot(NOW)
    assert w.provider == "fake" and w.remaining_pct == 62.0 and w.confidence == "A"


def test_fake_depletes_per_call():
    p = FakeProvider("fake", [FakeWindowSpec(initial_pct=50.0,
                                             resets_at=NOW + timedelta(hours=48),
                                             deplete_per_call=10.0)])
    assert p.snapshot(NOW)[0].remaining_pct == 50.0
    assert p.snapshot(NOW)[0].remaining_pct == 40.0


def test_fake_refills_after_reset():
    spec = FakeWindowSpec(initial_pct=50.0, resets_at=NOW + timedelta(hours=1),
                          period_hours=24.0, deplete_per_call=10.0)
    p = FakeProvider("fake", [spec])
    assert p.snapshot(NOW)[0].remaining_pct == 50.0
    after = NOW + timedelta(hours=2)  # past the reset
    w = p.snapshot(after)[0]
    assert w.remaining_pct == 50.0
    assert w.resets_at == NOW + timedelta(hours=25)
