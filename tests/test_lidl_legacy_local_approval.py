import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import lidl_local
import main
from tests.lidl_legacy_approval import PHONE
from tests.test_lidl_refill_availability import ELIGIBLE, approved_browser, approved_watcher  # noqa: F401


def update(path, **changes):
    config = json.loads(path.read_text(encoding="utf-8"))
    for key, value in changes.items():
        if key == "remove_suffix":
            config.pop("live_refill_number_suffix", None)
        else:
            config[key] = value
    path.write_text(json.dumps(config), encoding="utf-8")


@pytest.mark.parametrize("changes", [
    {"remove_suffix": True},
    {"live_refill_number_suffix": ""},
    {"live_refill_number_suffix": None},
    {"live_refill_number_suffix": "123"},
    {"live_refill_number_suffix": "1111"},
    {"live_refill_number_suffix": True},
    {"enable_live_refill": False},
    {"enable_live_refill": None},
    {"enable_live_refill": "true"},
    {"expected_tariff": "LIDL Connect Unlimited on Demand M"},
    {"expected_number": "015187656789"},
])
def test_legacy_live_booking_requires_same_local_approval(tmp_path, approved_browser, changes):
    update(approved_browser, **changes)
    watcher, db, _, _, button, _ = approved_watcher(tmp_path)
    watcher.check_usage = AsyncMock(return_value={"used_mb": 1, "total_mb": 1000, **ELIGIBLE})
    result = asyncio.run(watcher.run())
    assert not result.recharge_triggered
    assert result.recharge_status == "BLOCKED"
    assert result.error_message == "local_refill_authorization_required"
    assert not db.get_unresolved_recharges()

    pending = db.begin_recharge(watcher.provider_name, watcher.username)
    assert asyncio.run(watcher.trigger_recharge(pending)) is False
    assert asyncio.run(watcher._pw_trigger_recharge()) is False
    button.click.assert_not_awaited()


@pytest.mark.parametrize("content", [None, "not json", "[]", "{}"])
def test_legacy_missing_or_invalid_config_blocks(tmp_path, approved_browser, content):
    if content is None:
        approved_browser.unlink()
    else:
        approved_browser.write_text(content, encoding="utf-8")
    watcher, _, _, _, button, _ = approved_watcher(tmp_path)
    assert watcher.local_refill_authorization() is None
    assert asyncio.run(watcher._pw_trigger_recharge()) is False
    button.click.assert_not_awaited()


@pytest.mark.parametrize("selector", ["#local-account", "#local-tariff"])
def test_legacy_requires_verified_portal_account_and_tariff(tmp_path, approved_browser, selector):
    watcher, _, page, _, button, _ = approved_watcher(tmp_path)
    page.locator(selector).inner_text.return_value = (
        "015187656789" if selector == "#local-account" else "Unlimited on Demand M")
    assert asyncio.run(watcher._pw_trigger_recharge()) is False
    button.click.assert_not_awaited()


def test_legacy_rechecks_approval_before_click(tmp_path, approved_browser):
    watcher, _, _, _, button, _ = approved_watcher(tmp_path)
    original = watcher._pw_refill_evidence

    async def revoke():
        evidence = await original()
        update(approved_browser, enable_live_refill=False)
        return evidence

    watcher._pw_refill_evidence = revoke
    assert asyncio.run(watcher._pw_trigger_recharge()) is False
    button.click.assert_not_awaited()


def test_legacy_env_suffix_does_not_override_disabled_flag(tmp_path, approved_browser, monkeypatch):
    watcher, _, _, _, button, success = approved_watcher(tmp_path)
    update(approved_browser, remove_suffix=True, enable_live_refill=False)
    monkeypatch.setenv(lidl_local.LIVE_REFILL_SUFFIX_ENV, "6789")
    assert asyncio.run(watcher._pw_trigger_recharge()) is False
    button.click.assert_not_awaited()

    update(approved_browser, enable_live_refill=True)
    async def click(**kwargs):
        success.is_visible.return_value = True
    button.click.side_effect = click
    watcher.check_usage = AsyncMock(return_value={"used_mb": 1, "total_mb": 1000, **ELIGIBLE})
    result = asyncio.run(watcher.run())
    assert result.recharge_triggered
    button.click.assert_awaited_once()


@pytest.mark.parametrize("enabled", [False, True])
def test_main_legacy_watcher_uses_local_approval(tmp_path, approved_browser, monkeypatch, capsys, enabled):
    update(approved_browser, enable_live_refill=enabled)
    watcher, db, _, _, button, success = approved_watcher(tmp_path)
    # Supply the already prepared offline watcher through the constructor used by main.
    monkeypatch.setattr(main, "Database", lambda path: db)
    monkeypatch.setattr(main, "LidlConnectWatcher", lambda *args, **kwargs: watcher)
    config = SimpleNamespace(
        db_path=str(tmp_path / "main.sqlite"), aldi_user=None, aldi_pass=None,
        lidl_user=PHONE, lidl_pass="fake", threshold_lidl_mb=100, dry_run=False,
        lidl_use_api=False, lidl_refill_selectors={}, lidl_refill_mode="available")
    watcher.check_usage = AsyncMock(return_value={"used_mb": 1, "total_mb": 1000, **ELIGIBLE})

    async def click(**kwargs):
        success.is_visible.return_value = True
    button.click.side_effect = click

    orchestrator = main.AlDiWatcher(config)
    monkeypatch.setattr(orchestrator, "_process_watcher_result", AsyncMock())
    asyncio.run(orchestrator.run_once())
    output = capsys.readouterr().out
    if enabled:
        button.click.assert_awaited_once()
        assert "gesperrt" not in output
    else:
        button.click.assert_not_awaited()
        assert "gesperrt" in output
