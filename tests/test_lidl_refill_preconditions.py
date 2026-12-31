"""Vier Nachweise vor jedem Lidl-Refill; ausschließlich offline."""
import argparse
import asyncio
import copy
import hashlib
import json
import sys
import types
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

import lidl_local
from lidl_local_database import Database

PHONE = '015123456789'
KEY = hashlib.sha256(PHONE.encode('ascii')).hexdigest()


@pytest.fixture(scope='module')
def browser_session():
    loop = asyncio.new_event_loop()
    pw = loop.run_until_complete(async_playwright().start())
    if not Path(pw.chromium.executable_path).is_file():
        loop.run_until_complete(pw.stop())
        loop.close()
        pytest.skip('Chromium ist für diesen Offline-Test erforderlich')
    browser = loop.run_until_complete(pw.chromium.launch())
    try:
        yield loop, browser
    finally:
        loop.run_until_complete(browser.close())
        loop.run_until_complete(pw.stop())
        loop.close()


class Portal:
    def __init__(self, loop, page, state, config):
        self.loop, self.page, self.state, self.config = loop, page, state, config

    def run(self, coro):
        return self.loop.run_until_complete(coro)

    def save(self):
        lidl_local.write_json(lidl_local.CONFIG, self.config)

    def show(self, volume='400 MB', terms='Danach immer kostenlos aufladbar.',
             account=PHONE, button='Refill aktivieren', extra=''):
        html = f'''<div id="account">{account}</div>
        <div id="remaining">Verfügbares Gesamtvolumen {volume}</div>
        <div id="tariff">Unlimited on Demand S</div>
        <section id="offer">{volume} / 1 GB Unlimited Refill {volume} {terms}
        <button onclick="window.clicks++; document.getElementById('offer').firstChild.textContent='1 GB / 1 GB Unlimited Refill 1 GB ' ;
          document.getElementById('notification-box').hidden=false;">{button}</button></section>
        <div id="notification-box" hidden>Refill erfolgreich ausgeführt</div>{extra}'''
        self.run(self.page.set_content(html))
        self.run(self.page.evaluate('window.clicks=0'))

    def clicks(self):
        return self.run(self.page.evaluate('window.clicks'))

    def gate(self, phase='before_click'):
        return self.run(lidl_local.refill_preconditions(self.page, self.config, phase=phase))

    def book(self):
        return self.run(lidl_local.book_local_candidate(self.page, self.config))

    def db(self):
        return Database(str(self.state / 'refill-transactions.sqlite'))

    def journal(self, status):
        db = self.db()
        rid = db.begin_recharge('lidlconnect', KEY)
        if status != 'PENDING':
            db.set_recharge_status(rid, status, 'test')
        return rid

    def logs(self):
        path = self.state / 'refill-preconditions.jsonl'
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


@pytest.fixture
def portal(browser_session, tmp_path, monkeypatch):
    loop, browser = browser_session
    state = tmp_path / 'state'
    state.mkdir()
    monkeypatch.setattr(lidl_local, 'STATE', state)
    monkeypatch.setattr(lidl_local, 'CONFIG', state / 'config.json')
    monkeypatch.setattr(lidl_local, 'STATUS', state / 'status.json')
    monkeypatch.delenv(lidl_local.LIVE_REFILL_SUFFIX_ENV, raising=False)
    config = dict(
        expected_number=PHONE, expected_tariff='LIDL Connect Unlimited on Demand S',
        volume_layout='overview-v2-separated',
        selectors=dict(account='#account', remaining='#remaining', tariff='#tariff',
                       offer='#offer', button='button', refill_card='#offer'),
        enable_live_refill=True, live_refill_number_suffix='6789')
    page = loop.run_until_complete(browser.new_page())
    loop.run_until_complete(page.route('**/*', lambda route: route.fulfill(
        status=200, content_type='text/html', body='<html><body></body></html>')))
    loop.run_until_complete(page.goto(lidl_local.PORTAL))
    p = Portal(loop, page, state, config)
    p.save()
    p.show()
    try:
        yield p
    finally:
        loop.run_until_complete(page.close())


@pytest.mark.parametrize('terms', ['Danach immer kostenlos aufladbar.', 'Preis: 0,00 €'])
def test_all_four_positive_allows_exactly_one_click(portal, terms):
    portal.show(terms=terms)
    gate = portal.gate()
    assert gate['allowed'] is True, gate
    assert {k: v['status'] for k, v in gate['checks'].items()} == {
        'sim': 'OK', 'volume': 'OK', 'offer': 'OK', 'duplicate': 'OK'}
    assert portal.clicks() == 0
    assert portal.book() == 'success'
    assert portal.clicks() == 1


@pytest.mark.parametrize('failure', [
    'wrong_portal_sim', 'missing_suffix', 'wrong_suffix',
    'volume_at_threshold', 'volume_above_threshold', 'volume_unreadable',
    'paid', 'ambiguous_price', 'no_price_evidence', 'wrong_package',
    'pending', 'unknown', 'receipt_hold',
])
def test_each_missing_proof_blocks_click(portal, failure):
    if failure == 'wrong_portal_sim':
        portal.show(account='015187656789')
        failed = 'sim'
    elif failure == 'missing_suffix':
        portal.config.pop('live_refill_number_suffix')
        failed = 'sim'
    elif failure == 'wrong_suffix':
        portal.config['live_refill_number_suffix'] = '1111'
        failed = 'sim'
    elif failure == 'volume_at_threshold':
        portal.show(volume='500 MB')
        failed = 'volume'
    elif failure == 'volume_above_threshold':
        portal.show(volume='0,8 GB')
        failed = 'volume'
    elif failure == 'volume_unreadable':
        portal.run(portal.page.locator('#offer').evaluate("el => el.innerHTML = 'Unbekannt'"))
        failed = 'volume'
    elif failure == 'paid':
        portal.show(terms='Danach immer kostenlos aufladbar. 2,99 €')
        failed = 'offer'
    elif failure == 'ambiguous_price':
        portal.show(terms='Danach immer kostenlos aufladbar. € 3')
        failed = 'offer'
    elif failure == 'no_price_evidence':
        portal.show(terms='')
        failed = 'offer'
    elif failure == 'wrong_package':
        portal.show(terms='kostenlos 2 GB')
        failed = 'offer'
    elif failure in ('pending', 'unknown'):
        portal.journal(failure.upper())
        failed = 'duplicate'
    else:
        (portal.state / 'refill-receipt-hold.json').write_text('{}', encoding='utf-8')
        failed = 'duplicate'
    portal.save()

    gate = portal.gate()
    assert gate['allowed'] is False
    assert gate['checks'][failed]['status'] == 'FEHLT', gate
    assert portal.book() != 'success'
    assert portal.clicks() == 0

    for entry in portal.logs():
        assert [c['check'] for c in entry['checks']] == ['sim', 'volume', 'offer', 'duplicate']
        assert all(c['status'] in ('OK', 'FEHLT') and c['reason'] for c in entry['checks'])
        assert PHONE not in json.dumps(entry)
    if failure == 'receipt_hold':
        assert (portal.state / 'refill-receipt-hold.json').exists()


@pytest.mark.parametrize('volume,threshold,expected', [
    ('0 MB', None, True),
    ('499 MB', None, True),
    ('499,9 MB', None, True),
    ('500 MB', None, False),
    ('0,5 GB', None, False),
    ('600 MB', 700, True),
    ('700 MB', 700, False),
    ('299 MB', 300, True),
    ('400 MB', 300, False),
    ('999 MB', 1000, True),
    ('1 GB', 1000, False),
    ('400 MB', 0, False),
    ('400 MB', -1, False),
    ('400 MB', '500', False),
    ('400 MB', True, False),
    ('400 MB', 1001, False),
])
def test_remaining_volume_must_be_strictly_below_configured_threshold(portal, volume, threshold, expected):
    portal.show(volume=volume)
    if threshold is not None:
        portal.config['refill_remaining_threshold_mb'] = threshold
    portal.save()
    gate = portal.gate()
    assert (gate['checks']['volume']['status'] == 'OK') is expected, gate
    assert gate['allowed'] is expected, gate
    if not expected:
        assert portal.book() != 'success'
        assert portal.clicks() == 0


@pytest.mark.parametrize('text,problem', [
    ('kostenlos', False),
    ('1 GB 0,00 €', False),
    ('EUR 0.00', False),
    ('kostenlos 1,99 EUR', True),
    ('kostenlos EUR 1', True),
    ('kostenlos 1,99', True),
    ('kostenlos, Preis unklar', True),
    ('kostenlos - 0,00 € 3 Euro', True),
    ('kostenlos 100 Cent', True),
    ('kostenlos 2 GB', True),
    ('kostenlos 1 TB', True),
    ('kostenlos 1.000 GB', True),
])
def test_offer_text_must_be_exactly_one_free_gigabyte(text, problem):
    assert (lidl_local._free_one_gb_problem([text]) is not None) is problem


def test_price_on_button_blocks(portal):
    portal.show(button='Refill für 2,99 € aktivieren')
    # The card itself includes the button; check the separate attribute as well.
    assert portal.gate()['checks']['offer']['status'] == 'FEHLT'
    portal.show()
    portal.run(portal.page.locator('button').evaluate("el => el.setAttribute('aria-label', 'Refill 2,99 €')"))
    gate = portal.gate()
    assert gate['checks']['offer'] == {'status': 'FEHLT', 'reason': 'preis_ueber_null'}
    assert portal.book() != 'success'
    assert portal.clicks() == 0


@pytest.mark.parametrize('change', ['sim', 'volume', 'offer', 'duplicate', 'disabled'])
def test_change_immediately_before_click_blocks_without_journal(portal, monkeypatch, change):
    original = lidl_local.refill_preconditions

    async def changed(page, config, phase='before_click', legacy=None):
        if phase == 'before_click':
            if change == 'sim':
                await page.locator('#account').evaluate("el => el.textContent='015187656789'")
            elif change == 'volume':
                await page.locator('#offer').evaluate(
                    "el => el.firstChild.textContent='600 MB / 1 GB Unlimited Refill 600 MB kostenlos '")
            elif change == 'offer':
                await page.locator('#offer').evaluate(
                    "el => el.firstChild.textContent='400 MB / 1 GB Unlimited Refill 400 MB kostenlos 1,99 € '")
            elif change == 'duplicate':
                (portal.state / 'refill-receipt-hold.json').write_text('{}', encoding='utf-8')
            elif change == 'disabled':
                current = copy.deepcopy(portal.config)
                current['enable_live_refill'] = False
                lidl_local.write_json(lidl_local.CONFIG, current)
        return await original(page, config, phase=phase, legacy=legacy)

    monkeypatch.setattr(lidl_local, 'refill_preconditions', changed)
    assert portal.book() == 'refill_preconditions_failed'
    assert portal.clicks() == 0
    assert portal.db().get_unresolved_recharges() == []


@pytest.mark.parametrize('flag', [None, False, 'true'])
def test_live_refill_remains_disabled_without_explicit_true(portal, flag):
    if flag is None:
        portal.config.pop('enable_live_refill')
    else:
        portal.config['enable_live_refill'] = flag
    portal.save()
    assert portal.gate()['allowed'] is False
    assert portal.book() != 'success'
    assert portal.clicks() == 0


def test_unreadable_journal_or_log_blocks(portal, monkeypatch):
    (portal.state / 'refill-transactions.sqlite').write_bytes(b'keine datenbank')
    gate = portal.gate()
    assert gate['allowed'] is False
    assert gate['checks']['duplicate']['status'] == 'FEHLT'
    (portal.state / 'refill-transactions.sqlite').unlink()
    monkeypatch.setattr(lidl_local, '_log_refill_preconditions', lambda *a: False)
    assert portal.book() == 'refill_preconditions_failed'
    assert portal.clicks() == 0


def run_service_once(portal, monkeypatch):
    """Start a fresh service process simulation and stop after its first cycle."""
    page = portal.page

    async def noop(*args, **kwargs):
        return None

    context = types.SimpleNamespace(pages=[page], close=noop)
    async def launch(*args, **kwargs):
        return context

    class PW:
        chromium = types.SimpleNamespace(launch_persistent_context=launch)
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False

    monkeypatch.setitem(sys.modules, 'msvcrt', types.SimpleNamespace(locking=lambda *a: None, LK_NBLCK=1))
    monkeypatch.setattr(lidl_local, 'async_playwright', lambda: PW())
    monkeypatch.setattr(lidl_local, 'restore_session', noop)
    monkeypatch.setattr(lidl_local, 'save_session', noop)
    monkeypatch.setattr(lidl_local, 'wait_for_portal_view', noop)
    monkeypatch.setattr(lidl_local.LoginBackoff, 'ensure', noop)
    monkeypatch.setattr(lidl_local, 'notify', lambda *a, **k: None)

    original_sleep = asyncio.sleep
    async def observe(page, config):
        return await lidl_local.apply_booking_preview(page, await lidl_local.check(page, config))
    monkeypatch.setattr(lidl_local, 'observe_current_cycle', observe)

    # The navigation resets the page; restore the prepared DOM after navigation.
    original_observe = lidl_local.observe_current_cycle
    async def observed_with_content(page, config):
        await page.set_content(portal.prepared)
        await page.evaluate('window.clicks=0')
        return await original_observe(page, config)
    monkeypatch.setattr(lidl_local, 'observe_current_cycle', observed_with_content)
    portal.prepared = portal.run(page.content())

    async def sleep(seconds):
        if seconds > 1:
            raise KeyboardInterrupt
        await original_sleep(seconds)
    monkeypatch.setattr(lidl_local.asyncio, 'sleep', sleep)

    args = argparse.Namespace(setup=False, configured_setup=False, service=True, once=False)
    try:
        with pytest.raises(KeyboardInterrupt):
            portal.run(lidl_local.run(args))
    finally:
        monkeypatch.setattr(lidl_local.asyncio, 'sleep', original_sleep)
    return json.loads(lidl_local.STATUS.read_text(encoding='utf-8'))


@pytest.mark.parametrize('failure', [None, 'sim', 'volume', 'offer', 'unknown', 'pending', 'receipt_hold'])
def test_restart_requires_all_four_proofs(portal, monkeypatch, failure):
    portal.config['acknowledge_unknown_on_restart'] = True
    portal.save()
    if failure == 'sim':
        portal.show(account='015187656789')
    elif failure == 'volume':
        portal.show(volume='500 MB')
    elif failure == 'offer':
        portal.show(terms='kostenlos 2,99 €')
    elif failure in ('unknown', 'pending'):
        portal.journal(failure.upper())
    elif failure == 'receipt_hold':
        (portal.state / 'refill-receipt-hold.json').write_text('{}', encoding='utf-8')

    status = run_service_once(portal, monkeypatch)
    logs = portal.logs()
    assert [entry['phase'] for entry in logs[:2]] == ['start', 'restart']
    assert logs[0]['allowed'] is False
    if failure is None:
        assert logs[1]['allowed'] is True, logs
        assert logs[-1]['phase'] == 'before_click'
        assert status['booking_result'] == 'success', status
        assert portal.clicks() == 1
    else:
        assert logs[1]['allowed'] is False, logs
        assert status['booking_performed'] is False
        assert portal.clicks() == 0
        if failure in ('unknown', 'pending'):
            assert portal.db().get_blocking_recharges('lidlconnect', KEY)
