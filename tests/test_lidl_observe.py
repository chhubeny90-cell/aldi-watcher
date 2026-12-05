import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

import lidl_observe as observe
from core.database import Database


@pytest.mark.parametrize("text,mb", [
    ("Restvolumen: 2.024 MB", 2024), ("Noch 2,024 GB verfügbar", 2024),
    ("0 MB verbleibend", 0), ("Verfügbar: 512,5 MB", 512.5),
    ("Verfügbares Gesamtvolumen\n6,4 GB", 6400),
    ("Verfügbares Gesamtvolumen\n6.41 GB", 6410),
])
def test_explicit_remaining_volume(text, mb):
    result = observe.parse_remaining(text)
    assert result["remaining_mb"] == mb
    assert result["remaining_gb"] == mb / 1000


@pytest.mark.parametrize("text", ["2024 MB", "2 GB von 50 GB", "Verbraucht: 2 GB",
                                      "Restvolumen: -1 MB", "Noch NaN GB", "Noch 1 GB und 5 GB",
                                      "Gesamtvolumen 25 GB", "Verfügbares Gesamtvolumen 6,4 GB / 25 GB",
                                      "Verfügbares Gesamtvolumen 6,4 GB Datenvolumen dazubuchen",
                                      "Verfügbares Gesamtvolumen 6.4 MB"])
def test_used_total_ambiguous_and_invalid_tiles_are_not_remaining(text):
    with pytest.raises(observe.Blocked):
        observe.parse_remaining(text)


def test_exact_account_verification_does_not_accept_login_or_suffix_only():
    target = "015123456789"
    observe.verify_account("Rufnummer: +49 151 23456789", target)
    for text in ("Login erfolgreich", "Rufnummer: ***6789", "015198765432",
                 "015123456789 und 015198765432"):
        with pytest.raises(observe.Blocked):
            observe.verify_account(text, target)


def test_missing_configuration_never_opens_browser(monkeypatch):
    monkeypatch.setattr(observe, "get_credential", lambda name: None)
    for name in ["LIDL_EXPECTED_MSISDN", *observe.SELECTORS.values()]:
        monkeypatch.delenv(name, raising=False)
    reader = AsyncMock()
    result = asyncio.run(observe.observe(reader))
    assert result["status"] == "BLOCKED"
    assert result["remaining_gb"] is None
    assert "LIDL_USER" in result["missing"]
    assert not result["booking_enabled"] and not result["booking_performed"]
    reader.assert_not_awaited()


def configured(monkeypatch):
    monkeypatch.setattr(observe, "configuration", lambda: (("private", "private", "015123456789", {}), []))


def page_fixture(enabled=True, offer="Unlimited Refill 1 GB 0,00 €"):
    def element(text):
        node = MagicMock()
        node.count = AsyncMock(return_value=1)
        node.is_visible = AsyncMock(return_value=True)
        node.inner_text = AsyncMock(return_value=text)
        node.click = AsyncMock(side_effect=AssertionError("No provider clicks allowed"))
        return node
    nodes = {"account": element("Rufnummer: 015123456789"),
             "remaining": element("Restvolumen: 2.024 MB"),
             "tariff": element("Unlimited on Demand M"), "offer": element(offer),
             "button": element("Nachbuchen")}
    nodes["button"].is_enabled = AsyncMock(return_value=enabled)
    nodes["button"].get_attribute = AsyncMock(return_value=None)
    nodes["offer"].locator.return_value = nodes["button"]
    password = element("")
    password.is_visible = AsyncMock(return_value=False)
    page = MagicMock(url=observe.PORTAL)
    page.locator.side_effect = lambda selector: password if selector == "input[type='password']" else nodes[selector]
    return page, nodes


@pytest.mark.parametrize("enabled,offer,available,notice", [
    (True, "Unlimited Refill 1 GB 0,00 €", True, True),
    (False, "Unlimited Refill 1 GB 0,00 €", False, False),
    (True, "Unlimited Refill 1 GB 2,99 EUR", False, False),
    (True, "Unlimited Refill 1 GB", False, False),
])
def test_notice_requires_exact_free_enabled_offer_and_never_clicks(enabled, offer, available, notice):
    page, nodes = page_fixture(enabled, offer)
    result = asyncio.run(observe.inspect_page(page, "015123456789", {key: key for key in observe.SELECTORS}))
    assert result["remaining_gb"] == 2.024
    assert result["refill_available"] is available
    assert bool(result["notice"]) is notice
    for node in nodes.values():
        node.click.assert_not_awaited()



@pytest.mark.parametrize("remaining,expected", [
    ("1 GB", False), ("1,00 GB", False), ("0,99 GB", True),
    ("1.024 MB", False), ("1023 MB", True), ("1.000 MB", True),
    ("2 GB", False),
])
def test_manual_handoff_only_below_one_gb_with_verified_free_button(remaining, expected, tmp_path, monkeypatch):
    monkeypatch.setenv("THRESHOLD_LIDL_MB", "1024")
    path = tmp_path / "canonical.db"
    Database(str(path))
    monkeypatch.setenv("DB_PATH", str(path))
    monkeypatch.setenv("LIDL_MANUAL_JOURNAL_PATH", str(path))
    page, nodes = page_fixture()
    nodes["remaining"].inner_text.return_value = f"Restvolumen: {remaining}"
    result = asyncio.run(observe.inspect_page(
        page, "015123456789", {key: key for key in observe.SELECTORS}))
    assert result["refill_available"] is True
    assert result["below_one_gb"] is expected
    assert result["manual_refill_ready"] is expected
    assert result["manual_refill_url"] == (observe.PORTAL if expected else None)
    for node in nodes.values():
        node.click.assert_not_awaited()


@pytest.mark.parametrize("limit,remaining,expected", [
    ("500", 499, True), ("500", 500, False), ("500", 501, False),
    ("0", 0, False), ("NaN", 1, False), ("Infinity", 1, False),
    ("", 1, False), ("-2", 1, False),
])
def test_manual_handoff_respects_configured_threshold(limit, remaining, expected, tmp_path, monkeypatch):
    path = tmp_path / "canonical.db"
    Database(str(path))
    monkeypatch.setenv("DB_PATH", str(path))
    monkeypatch.setenv("LIDL_MANUAL_JOURNAL_PATH", str(path))
    monkeypatch.setenv("THRESHOLD_LIDL_MB", limit)
    page, nodes = page_fixture()
    nodes["remaining"].inner_text.return_value = f"Restvolumen: {remaining} MB"
    report = asyncio.run(observe.inspect_page(
        page, "015123456789", {key: key for key in observe.SELECTORS}))
    assert report["manual_refill_ready"] is expected
    assert report["manual_refill_url"] == (observe.PORTAL if expected else None)
    for node in nodes.values():
        node.click.assert_not_awaited()


@pytest.mark.parametrize("journal,reason", [
    ("unset", "journal_path_unverified"), ("relative", "journal_path_unverified"),
    ("missing", "journal_unavailable"), ("bad_schema", "journal_unverified"),
    ("PENDING", "unresolved_booking"), ("UNKNOWN", "unresolved_booking"),
])
def test_manual_handoff_without_proven_clear_journal(journal, reason, tmp_path, monkeypatch):
    monkeypatch.delenv("DB_PATH", raising=False)
    path = tmp_path / "canonical.db"
    monkeypatch.setenv("LIDL_MANUAL_JOURNAL_PATH", str(path))
    if journal != "unset":
        monkeypatch.setenv("DB_PATH", str(path) if journal != "relative" else path.name)
    if journal == "bad_schema":
        path.write_bytes(b"not a booking journal")
    if journal in {"PENDING", "UNKNOWN"}:
        db = Database(str(path))
        record = db.begin_recharge("lidlconnect", "old-login-alias")
        db.set_recharge_status(record, journal)
    before = path.read_bytes() if path.exists() else None
    page, nodes = page_fixture()
    nodes["remaining"].inner_text.return_value = "Restvolumen: 200 MB"
    result = asyncio.run(observe.inspect_page(
        page, "015123456789", {key: key for key in observe.SELECTORS}))
    assert result["account_verified"] and result["refill_available"]
    assert result["manual_refill_reason"] == reason
    assert not result["manual_refill_ready"] and result["manual_refill_url"] is None
    assert (path.read_bytes() if path.exists() else None) == before


@pytest.mark.parametrize("status", ["SUCCESS", "FAILED"])
def test_manual_journal_checks_exact_60_second_boundary(status, tmp_path, monkeypatch):
    path = tmp_path / "canonical.db"
    db = Database(str(path))
    monkeypatch.setenv("DB_PATH", str(path))
    monkeypatch.setenv("LIDL_MANUAL_JOURNAL_PATH", str(path))
    record = db.begin_recharge("lidlconnect", "old-login-alias")
    db.set_recharge_status(record, status)
    with db._connect() as conn:
        stamp = conn.execute("SELECT updated_at FROM recharges").fetchone()[0]
    moment = datetime.fromisoformat(stamp).astimezone(timezone.utc)
    assert observe.manual_journal_reason(moment + timedelta(seconds=59)) == "booking_cooldown"
    assert observe.manual_journal_reason(moment + timedelta(seconds=60)) == "ready_for_manual_review"


@pytest.mark.parametrize("enabled,offer", [
    (False, "Unlimited Refill 1 GB 0,00 €"),
    (True, "Unlimited Refill 1 GB 3,99 EUR"),
    (True, "Unlimited Refill 1 GB"),
])
def test_manual_handoff_blocks_disabled_paid_and_unpriced_offers(enabled, offer):
    page, nodes = page_fixture(enabled=enabled, offer=offer)
    nodes["remaining"].inner_text.return_value = "Restvolumen: 200 MB"
    result = asyncio.run(observe.inspect_page(
        page, "015123456789", {key: key for key in observe.SELECTORS}))
    assert result["manual_refill_ready"] is False
    assert result["manual_refill_url"] is None
    for node in nodes.values():
        node.click.assert_not_awaited()


def test_safari_available_volume_and_disabled_refill_are_not_a_booking_signal():
    page, nodes = page_fixture(False, "1 GB / 1 GB Unlimited Refill 1 GB. "
                              "Erster Refill automatisch. Danach kostenlos aufladbar.")
    nodes["remaining"].inner_text.return_value = "Verfügbares Gesamtvolumen\n6,4 GB"
    nodes["button"].inner_text.return_value = "Refill aktivieren"
    result = asyncio.run(observe.inspect_page(
        page, "015123456789", {key: key for key in observe.SELECTORS}))
    assert result["remaining_mb"] == 6400
    assert result["refill_available"] is False
    assert result["manual_refill_url"] is None
    nodes["button"].click.assert_not_awaited()



def test_wrong_account_never_exposes_any_volume():
    page, nodes = page_fixture()
    with pytest.raises(observe.Blocked):
        asyncio.run(observe.inspect_page(page, "015198765432", {key: key for key in observe.SELECTORS}))
    nodes["remaining"].inner_text.assert_not_awaited()


def test_raw_provider_failure_is_not_logged(monkeypatch):
    configured(monkeypatch)
    secret = "password cookie private phone"
    result = asyncio.run(observe.observe(AsyncMock(side_effect=RuntimeError(secret))))
    assert secret not in json.dumps(result)
    assert result["reason"] == "account_read_failed"
    assert result["remaining_gb"] is None


def test_maintenance_stops_before_reading_any_login_fields(monkeypatch):
    import playwright.async_api

    configured(monkeypatch)
    maintenance = MagicMock(is_visible=AsyncMock(return_value=True))
    page = MagicMock(url=observe.PORTAL, goto=AsyncMock())
    page.get_by_role.return_value = maintenance
    browser = MagicMock(new_page=AsyncMock(return_value=page), close=AsyncMock())
    chromium = MagicMock(launch=AsyncMock(return_value=browser))
    manager = AsyncMock()
    manager.__aenter__.return_value = MagicMock(chromium=chromium)
    monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: manager)
    result = asyncio.run(observe.observe())
    assert result["reason"] == "portal_maintenance"
    assert result["observed_at"] is None and not result["booking_performed"]
    page.locator.assert_not_called()
    browser.close.assert_awaited_once()


def test_workflow_only_observes_with_read_permissions():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/lidl-observe.yml").read_text()
    assert "contents: read" in workflow
    assert "AUTO_BOOK_ENABLED: 'false'" in workflow
    assert "cron: '17 * * * *'" in workflow
    assert "python lidl_observe.py" in workflow
    assert "main.py" not in workflow and "free-1gb" not in workflow
    assert "pull_request_target" not in workflow

def test_preflight_writes_non_observation_and_does_not_read_account(monkeypatch, tmp_path, capsys):
    configured(monkeypatch)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert observe.main(["--preflight"]) == 0
    report = json.loads((tmp_path / "lidl-observation.json").read_text())
    assert report["status"] == "PREFLIGHT_OK"
    assert report["observed_at"] is None
    assert report["remaining_mb"] is None
    assert report["account_verified"] is False
    assert report["booking_performed"] is False
    assert "private" not in capsys.readouterr().out


def test_preflight_missing_config_is_failure_and_preserves_report(monkeypatch, tmp_path):
    monkeypatch.setattr(observe, "configuration", lambda: (None, ["LIDL_EXPECTED_MSISDN"]))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert observe.main(["--preflight"]) == 2
    report = json.loads((tmp_path / "lidl-observation.json").read_text())
    assert report["status"] == "BLOCKED"
    assert report["reason"] == "configuration_missing"
    assert report["missing"] == ["LIDL_EXPECTED_MSISDN"]
    assert report["observed_at"] is None


def test_workflow_preflights_before_browser_install():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/lidl-observe.yml").read_text()
    assert workflow.index("python lidl_observe.py --preflight") < workflow.index("python -m playwright install")
    assert workflow.index("python -m playwright install") < workflow.index("run: python lidl_observe.py\n")
    assert "if: always()" in workflow


@pytest.mark.parametrize("ready", [False, True])
def test_github_summary_only_links_manual_booking_when_ready(monkeypatch, tmp_path, ready):
    async def fixed_report(reader=None):
        return {"status": "OBSERVING", "manual_refill_ready": ready,
                "manual_refill_url": observe.PORTAL if ready else None,
                "booking_enabled": False, "booking_performed": False}

    monkeypatch.setattr(observe, "observe", fixed_report)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    assert observe.main([]) == 0
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert ("LIDL-Kundenkonto öffnen" in summary) is ready
    assert (observe.PORTAL in summary) is ready
    report = json.loads((tmp_path / "lidl-observation.json").read_text())
    assert report["booking_performed"] is False

@pytest.mark.parametrize("offer", [
    "Unlimited Refill 1 GB kostenlos",
    "Unlimited Refill 1 GB 0 €",
    "Unlimited Refill 1 GB kostenlos 0,000 €",
    "Unlimited Refill 1 GB 0,00 € / 0,000 €",
    "Unlimited Refill 1 GB -0,00 €",
])
def test_explicit_numeric_zero_required_for_manual_handoff(offer, tmp_path, monkeypatch):
    path = tmp_path / "canonical.db"
    Database(str(path))
    monkeypatch.setenv("DB_PATH", str(path))
    monkeypatch.setenv("LIDL_MANUAL_JOURNAL_PATH", str(path))
    monkeypatch.setenv("THRESHOLD_LIDL_MB", "500")
    page, nodes = page_fixture(offer=offer)
    nodes["remaining"].inner_text.return_value = "Restvolumen: 200 MB"
    result = asyncio.run(observe.inspect_page(
        page, "015123456789", {key: key for key in observe.SELECTORS}))
    assert not result["refill_available"] and result["notice"] is None
    assert result["manual_refill_url"] is None
    assert result["refill_reason"] == "explicit_zero_price_unverified"
    nodes["button"].click.assert_not_awaited()


@pytest.mark.parametrize("status", ["PENDING", "UNKNOWN"])
def test_empty_alternate_journal_cannot_hide_open_booking(status, tmp_path, monkeypatch):
    canonical = tmp_path / "canonical.db"
    alternate = tmp_path / "empty.db"
    journal = Database(str(canonical))
    operation = journal.begin_recharge("lidlconnect", "test-user")
    journal.set_recharge_status(operation, status)
    Database(str(alternate))
    snapshots = {path: path.read_bytes() for path in (canonical, alternate)}
    monkeypatch.setenv("DB_PATH", str(alternate))
    monkeypatch.setenv("LIDL_MANUAL_JOURNAL_PATH", str(canonical))
    monkeypatch.setenv("THRESHOLD_LIDL_MB", "500")
    page, nodes = page_fixture(offer="Unlimited Refill 1 GB 0,00 €")
    nodes["remaining"].inner_text.return_value = "Restvolumen: 200 MB"
    report = asyncio.run(observe.inspect_page(
        page, "015123456789", {key: key for key in observe.SELECTORS}))
    assert report["refill_available"] and report["manual_refill_url"] is None
    assert report["manual_refill_reason"] == "journal_path_mismatch"
    monkeypatch.setenv("DB_PATH", str(canonical))
    assert observe.manual_journal_reason() == "unresolved_booking"
    assert all(path.read_bytes() == before for path, before in snapshots.items())
    nodes["button"].click.assert_not_awaited()


def test_no_manual_link_with_unpinned_journal(tmp_path, monkeypatch):
    path = tmp_path / "canonical.db"
    Database(str(path))
    monkeypatch.setenv("DB_PATH", str(path))
    monkeypatch.delenv("LIDL_MANUAL_JOURNAL_PATH", raising=False)
    assert observe.manual_journal_reason() == "journal_path_unverified"
