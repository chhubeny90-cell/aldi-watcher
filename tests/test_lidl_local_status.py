import json
from datetime import datetime, timezone, timedelta
from lidl_local_status import report


def test_separate_displays_and_stale_status(tmp_path):
    now = datetime.now(timezone.utc)
    s = dict(status="OBSERVING", checked_at=now.isoformat(), account_verified=True,
             tariff_matches=True, booking_enabled=True, booking_preview="refill_full",
             overview_available_verified=True, overview_available_mb=0,
             refill_tile_display_mb=1000, combined_remaining_mb=1000, private="secret")
    path = tmp_path / "status.json"
    path.write_text(json.dumps(s))
    view = report(tmp_path, now)
    assert "Übersicht: 0 MB" in view and "Refill-Anzeige: 1 000 MB" in view
    assert "Gesamtvolumen: unbekannt" in view and "secret" not in view
    assert "aktiv" not in report(tmp_path, now + timedelta(seconds=91))
    for flag in ("account_verified", "tariff_matches"):
        path.write_text(json.dumps({**s, flag: False}))
        assert "MB" not in report(tmp_path, now)


def test_missing_status_and_receipt(tmp_path):
    now = datetime.now(timezone.utc)
    (tmp_path / "status.json").write_text("{")
    path = tmp_path / "last-confirmed-refill.json"
    for fresh in (False, True):
        path.write_text(json.dumps(dict(fresh_provider_receipt=fresh, refill_after_mb=1000,
                                        observed_at=now.isoformat())))
        result = report(tmp_path, now)
        assert ("mit Beleg" in result) == fresh
        assert "Keine aktuelle Messung" in result
