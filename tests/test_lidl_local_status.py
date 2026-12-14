import json
from datetime import datetime, timezone, timedelta
from lidl_local_status import report


def test_separate_displays_and_stale_status(tmp_path):
    now = datetime.now(timezone.utc)
    s = dict(status="OBSERVING", checked_at=now.isoformat(), account_verified=True,
             tariff_matches=True, booking_enabled=True, booking_preview="refill_full",
             overview_available_verified=True, overview_available_mb=0,
             refill_tile_display_mb=1000, refill_fraction_numerator_mb=1000,
             refill_fraction_denominator_mb=1000, combined_remaining_mb=1000, private="secret")
    path = tmp_path / "status.json"
    path.write_text(json.dumps(s))
    view = report(tmp_path, now)
    assert "Übersicht: 0 MB" in view and "Refill: 1.000 MB von 1.000 MB · voll" in view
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


def test_exact_threshold_and_mismatched_tile(tmp_path):
    now = datetime.now(timezone.utc)
    for value, numerator, expected in [(999.9, 999.9, "999,9 MB"), (1000, 1000, "voll"),
                                       (0, 0, "unter der Schwelle"), (999, 1000, "nicht eindeutig")]:
        s = dict(status="OBSERVING", checked_at=now.isoformat(), account_verified=True,
                 tariff_matches=True, booking_enabled=True, booking_ready=True,
                 refill_tile_display_mb=value, refill_fraction_numerator_mb=numerator,
                 refill_fraction_denominator_mb=1000)
        (tmp_path / "status.json").write_text(json.dumps(s))
        view = report(tmp_path, now)
        assert expected in view.splitlines()[0]
        assert ("Refill bereit" in view) == (value == numerator and value < 1000)
