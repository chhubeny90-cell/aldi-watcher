import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.database import Database, RechargeLockedError
from core.lidl_refill import assess_refill, inspect_selenium
from plugins.lidl_connect import LidlConnectWatcher


OFFER = '1 GB Unlimited Nachbuchoption / Refill kostenlos 0,00 €'
ELIGIBLE = assess_refill('Unlimited on Demand S', OFFER, '1 GB nachbuchen', True)
SELECTORS = {'active_tariff': '.active', 'refill_offer': '.offer',
             'refill_button': '.refill', 'refill_success': '.new-success'}


@pytest.mark.parametrize('tariff,offer,button,enabled,expected', [
    ('Unlimited on Demand S', OFFER, '1 GB nachbuchen', True, True),
    ('LIDL Connect Unlimited on Demand L', OFFER, 'Buchen', True, True),
    ('SMART S', OFFER, 'Buchen', True, False),
    ('Unlimited on Demand S', '1 GB Speed-Bucket 2,99 €', 'Buchen', True, False),
    ('Unlimited on Demand S', OFFER + ' 1,99 €', 'Buchen', True, False),
    ('Unlimited on Demand S', OFFER.replace('1 GB', '2 GB'), 'Buchen', True, False),
    ('Unlimited on Demand S', OFFER.replace('1 GB', '1.000 GB'), 'Buchen', True, False),
    ('Unlimited on Demand S', '1 GB Unlimited Refill', 'Buchen', True, False),
    ('Unlimited on Demand S', OFFER, 'Buchen', False, False),
    ('Unlimited on Demand S', OFFER + ' nicht kostenlos', 'Buchen', True, False),
    ('Unlimited on Demand S', OFFER + ' automatische Verlängerung', 'Buchen', True, False),
    ('Unlimited on Demand S', OFFER, 'Tarif wechseln', True, False),
    ('SMART S und Unlimited on Demand S', OFFER, 'Buchen', True, False),
])
def test_specific_free_offer_only(tariff, offer, button, enabled, expected):
    assert assess_refill(tariff, offer, button, enabled)['refill_eligible'] is expected


def locator(text='', visible=True, enabled=True, count=1):
    element = MagicMock()
    element.count = AsyncMock(return_value=count)
    element.is_visible = AsyncMock(return_value=visible)
    element.is_enabled = AsyncMock(return_value=enabled)
    element.get_attribute = AsyncMock(return_value=None)
    element.inner_text = AsyncMock(return_value=text)
    element.click = AsyncMock()
    element.wait_for = AsyncMock()
    return element


def browser_watcher(tmp_path, **kwargs):
    db = Database(str(tmp_path / 'persistent.sqlite'))
    kwargs.setdefault('expected_msisdn', '015123456789')
    kwargs.setdefault('account_selector', '.account')
    watcher = LidlConnectWatcher('fake', 'fake', 1024, dry_run=False, use_api=False,
                                 database=db, refill_selectors=SELECTORS, **kwargs)
    page = MagicMock()
    page.url = 'https://kundenkonto.lidl-connect.de/mein-lidl-connect.html'
    page.close = AsyncMock()
    page.goto = AsyncMock()
    page.text_content = AsyncMock(return_value='990 MB von 1000 MB')
    account = locator('Rufnummer: +49 151 23456789')
    tariff, offer = locator('Unlimited on Demand S'), locator(OFFER)
    button = locator('1 GB nachbuchen')
    success = locator('1 GB erfolgreich nachgebucht', visible=False)
    offer.locator.return_value = button
    page.locator.side_effect = lambda selector: {
        '.account': account, '.active': tariff, '.offer': offer, '.new-success': success,
        "input[type='password']": locator(visible=False, count=0),
    }.get(selector, locator('Abmelden'))
    watcher.page = page
    return watcher, db, page, offer, button, success


def test_read_only_eligibility_does_not_click(tmp_path):
    watcher, _, _, _, button, _ = browser_watcher(tmp_path)
    assert asyncio.run(watcher._pw_refill_evidence()) == ELIGIBLE
    button.click.assert_not_awaited()


@pytest.mark.parametrize('kind', ['ambiguous', 'hidden', 'disabled', 'aria_disabled', 'paid', 'wrong_origin'])
def test_browser_rejects_unsafe_candidate(tmp_path, kind):
    watcher, _, page, offer, button, _ = browser_watcher(tmp_path)
    if kind == 'ambiguous':
        button.count.return_value = 2
    elif kind == 'hidden':
        button.is_visible.return_value = False
    elif kind == 'disabled':
        button.is_enabled.return_value = False
    elif kind == 'aria_disabled':
        button.get_attribute.return_value = 'true'
    elif kind == 'paid':
        offer.inner_text.return_value = OFFER + ' 2,99 €'
    else:
        page.url = 'https://attacker.invalid/'
    assert not asyncio.run(watcher._pw_refill_evidence())['refill_eligible']
    assert asyncio.run(watcher._pw_trigger_recharge()) is False
    button.click.assert_not_awaited()


def test_live_run_persists_pending_before_one_click_and_confirms(tmp_path):
    watcher, db, page, _, button, success = browser_watcher(tmp_path)
    watcher.check_usage = AsyncMock(return_value={'used_mb': 1, 'total_mb': 1000, **ELIGIBLE})
    async def click(**kwargs):
        assert len(db.get_unresolved_recharges()) == 1
        assert db.get_unresolved_recharges()[0].status == 'PENDING'
        success.is_visible.return_value = True
        page.text_content.return_value = '990 MB von 2024 MB'
    button.click.side_effect = click
    result = asyncio.run(watcher.run())
    assert result.should_recharge and result.recharge_triggered
    assert result.recharge_status == 'SUCCESS'
    assert not db.get_unresolved_recharges()
    button.click.assert_awaited_once()
    assert asyncio.run(watcher.run()).recharge_status == 'BLOCKED'
    button.click.assert_awaited_once()


@pytest.mark.parametrize('notice', ['Erfolgreich', '2 GB erfolgreich gebucht', '1 GB nicht erfolgreich gebucht', '1 GB und 2 GB erfolgreich gebucht'])
def test_unspecific_confirmation_is_unknown_and_blocks_second_click(tmp_path, notice):
    watcher, db, _, _, button, success = browser_watcher(tmp_path)
    success.inner_text.return_value = notice
    watcher.check_usage = AsyncMock(return_value={'used_mb': 990, 'total_mb': 1000, **ELIGIBLE})
    first = asyncio.run(watcher.run())
    assert first.recharge_status == 'UNKNOWN'
    assert db.get_unresolved_recharges()[0].status == 'UNKNOWN'
    assert asyncio.run(watcher.run()).recharge_status == 'BLOCKED'
    button.click.assert_awaited_once()


def test_stale_success_notice_does_not_book(tmp_path):
    watcher, _, _, _, button, success = browser_watcher(tmp_path)
    success.is_visible.return_value = True
    assert not asyncio.run(watcher._pw_trigger_recharge())
    button.click.assert_not_awaited()


def test_direct_booking_cannot_bypass_dry_run_or_journal(tmp_path):
    watcher, db, _, _, button, _ = browser_watcher(tmp_path)
    assert not asyncio.run(watcher.trigger_recharge())
    assert not asyncio.run(watcher.trigger_recharge('invented'))
    pending = db.begin_recharge(watcher.provider_name, watcher.username)
    watcher.dry_run = True
    assert not asyncio.run(watcher.trigger_recharge(pending))
    button.click.assert_not_awaited()


def test_api_does_not_pick_first_data_tariff():
    watcher = LidlConnectWatcher('fake', 'fake', 100)
    watcher._get_api_session = AsyncMock()
    assert not asyncio.run(watcher._api_trigger_recharge())
    watcher._get_api_session.assert_not_awaited()


@pytest.mark.parametrize('used,total,expected', [(950, 1000, True), (800, 1000, False),
                                               (False, 1000, False), (float('nan'), 1000, False)])
def test_need_mode_uses_remaining_not_consumed(used, total, expected):
    watcher = LidlConnectWatcher('fake', 'fake', 100, refill_mode='needed')
    assert watcher.should_recharge_for_usage({'used_mb': used, 'total_mb': total, **ELIGIBLE}) is expected


def test_selenium_scopes_button_inside_offer_and_never_clicks():
    from selenium.webdriver.common.by import By
    driver = MagicMock()
    driver.current_url = 'https://kundenkonto.lidl-connect.de/'
    tariff, offer, button = MagicMock(), MagicMock(), MagicMock()
    tariff.text, offer.text, button.text = 'Unlimited on Demand S', OFFER, 'Buchen'
    button.get_attribute.return_value = None
    driver.find_elements.side_effect = lambda by, selector: [tariff] if selector == '.active' else [offer]
    offer.find_elements.return_value = [button]
    with patch('monitoring.session_visible', return_value=True):
        assert inspect_selenium(driver, SELECTORS) == ELIGIBLE
    offer.find_elements.assert_called_once_with(By.CSS_SELECTOR, '.refill')
    button.click.assert_not_called()


def test_unconfigured_selectors_do_not_inspect_or_book():
    driver = MagicMock()
    assert inspect_selenium(driver, {})['refill_reason'] == 'selectors_unconfigured'
    driver.find_elements.assert_not_called()


def test_dry_run_reports_available_refill_without_click(tmp_path):
    watcher, db, _, _, button, _ = browser_watcher(tmp_path)
    watcher.dry_run = True
    watcher.check_usage = AsyncMock(return_value={'used_mb': 1, 'total_mb': 1000, **ELIGIBLE})
    result = asyncio.run(watcher.run())
    assert result.should_recharge and not result.recharge_triggered
    button.click.assert_not_awaited()
    assert not db.get_unresolved_recharges()


def test_notice_appearing_on_fresh_usage_read_prevents_second_booking(tmp_path):
    watcher, _, _, _, button, success = browser_watcher(tmp_path)
    async def refreshed_usage():
        success.is_visible.return_value = True
        return {'used_mb': 990, 'total_mb': 1000, **ELIGIBLE}
    watcher._pw_check_usage = refreshed_usage
    assert asyncio.run(watcher._pw_trigger_recharge()) is False
    button.click.assert_not_awaited()


@pytest.mark.parametrize('kind', ['wrong', 'masked', 'multiple', 'hidden', 'ambiguous', 'missing_target', 'missing_selector'])
def test_unverified_sim_blocks_offer_and_click(tmp_path, kind):
    watcher, _, page, _, button, _ = browser_watcher(tmp_path)
    account = page.locator('.account')
    if kind == 'wrong':
        account.inner_text.return_value = 'Rufnummer: 015198765432'
    elif kind == 'masked':
        account.inner_text.return_value = 'Rufnummer: ***6789'
    elif kind == 'multiple':
        account.inner_text.return_value = '015123456789 und 015198765432'
    elif kind == 'hidden':
        account.is_visible.return_value = False
    elif kind == 'ambiguous':
        account.count.return_value = 2
    elif kind == 'missing_target':
        watcher._expected_msisdn = None
    else:
        watcher._account_selector = ''
    assert not asyncio.run(watcher._pw_refill_evidence())['refill_eligible']
    assert not asyncio.run(watcher._pw_trigger_recharge())
    button.click.assert_not_awaited()


def test_missing_identity_blocks_live_usage_before_browser(monkeypatch):
    watcher = LidlConnectWatcher('fake', 'fake', 1024, dry_run=False,
                                 expected_msisdn='', account_selector='')
    watcher._init_browser = AsyncMock()
    with pytest.raises(PermissionError, match='identity configuration missing'):
        asyncio.run(watcher.check_usage())
    watcher._init_browser.assert_not_awaited()


def test_sim_switch_during_fresh_usage_prevents_click(tmp_path):
    watcher, _, page, _, button, _ = browser_watcher(tmp_path)
    async def refresh():
        page.locator('.account').inner_text.return_value = '015198765432'
        return {'used_mb': 990, 'total_mb': 1000, **ELIGIBLE}
    watcher._pw_check_usage = refresh
    assert not asyncio.run(watcher._pw_trigger_recharge())
    button.click.assert_not_awaited()


def test_sim_switch_after_click_keeps_unknown_and_prevents_retry(tmp_path):
    watcher, db, page, _, button, _ = browser_watcher(tmp_path)
    watcher.check_usage = AsyncMock(return_value={'used_mb': 990, 'total_mb': 1000, **ELIGIBLE})
    async def click(**kwargs):
        page.locator('.account').inner_text.return_value = '015198765432'
    button.click.side_effect = click
    result = asyncio.run(watcher.run())
    assert result.recharge_status == 'UNKNOWN'
    assert db.get_unresolved_recharges()[0].status == 'UNKNOWN'
    assert asyncio.run(watcher.run()).recharge_status == 'BLOCKED'
    button.click.assert_awaited_once()


def test_lidl_success_guard_is_one_minute_and_unresolved_remains_blocking(tmp_path):
    watcher, db, _, _, button, _ = browser_watcher(tmp_path)
    assert watcher.recharge_guard_seconds == 60
    now = datetime(2026, 11, 29, 12, 0, 0)
    provider, username = watcher.provider_name, watcher.username
    with patch('core.database.datetime', wraps=datetime) as clock:
        clock.now.return_value = now
        first = db.begin_recharge(provider, username)
        assert db.set_recharge_status(first, 'SUCCESS') == 'SUCCESS'
        clock.now.return_value = now + timedelta(seconds=59)
        with pytest.raises(RechargeLockedError):
            db.begin_recharge(provider, username, watcher.recharge_guard_seconds)
        clock.now.return_value = now + timedelta(seconds=61)
        second = db.begin_recharge(provider, username, watcher.recharge_guard_seconds)
        clock.now.return_value = now + timedelta(days=1)
        with pytest.raises(RechargeLockedError):
            db.begin_recharge(provider, username, watcher.recharge_guard_seconds)
        assert db.set_recharge_status(second, 'UNKNOWN') == 'UNKNOWN'
        with pytest.raises(RechargeLockedError):
            db.begin_recharge(provider, username, watcher.recharge_guard_seconds)
    button.click.assert_not_awaited()


@pytest.mark.parametrize('after', ['990 MB von 1000 MB', '990 MB von 1500 MB',
                                    '2014 MB von 2024 MB', '990 MB von 3048 MB'])
def test_fresh_notice_without_consistent_volume_keeps_unknown(tmp_path, after):
    watcher, db, page, _, button, success = browser_watcher(tmp_path)
    watcher.check_usage = AsyncMock(return_value={'used_mb': 990, 'total_mb': 1000, **ELIGIBLE})
    async def click(**kwargs):
        success.is_visible.return_value = True
        page.text_content.return_value = after
    button.click.side_effect = click
    first = asyncio.run(watcher.run())
    assert first.recharge_status == 'UNKNOWN'
    assert db.get_unresolved_recharges()[0].status == 'UNKNOWN'
    assert asyncio.run(watcher.run()).recharge_status == 'BLOCKED'
    button.click.assert_awaited_once()


@pytest.mark.parametrize('delta', [1000, 1024])
def test_volume_reconciliation_accepts_exact_one_gb_and_increased_remaining(delta):
    before = {'used_mb': 990, 'total_mb': 1000}
    after = {'used_mb': 1000, 'total_mb': 1000 + delta}
    assert LidlConnectWatcher._volume_change_consistent_with_refill(before, after)


@pytest.mark.parametrize('after', [{}, {'used_mb': True, 'total_mb': 2024},
                                  {'used_mb': float('nan'), 'total_mb': 2024},
                                  {'used_mb': -1, 'total_mb': 2024}])
def test_volume_reconciliation_rejects_invalid_values(after):
    assert not LidlConnectWatcher._volume_change_consistent_with_refill(
        {'used_mb': 990, 'total_mb': 1000}, after)
