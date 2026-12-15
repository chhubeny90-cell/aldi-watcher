"""Exercise receipt timing using a real browser and local fixtures only."""
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright

from lidl_local import has_exact_refill_receipt
import lidl_local
from lidl_local_booking import execute_refill
from lidl_local_database import Database
from lidl_receipt_capture import ReceiptCapture


@pytest_asyncio.fixture
async def page():
    async with async_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip('offline Chromium not installed')
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.route('**/*', lambda route: route.fulfill(status=200, body='<html></html>'))
        await page.goto('https://kundenkonto.lidl-connect.de/mein-lidl-connect.html')
        await page.set_content('<button id="refill">Refill</button><div id="notification-box"></div>')
        yield page
        await browser.close()


@pytest.mark.asyncio
async def test_transient_receipt_is_retained_and_journal_precedes_capture(page, tmp_path):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    capture = ReceiptCapture(page)
    button = page.locator('#refill')
    await page.evaluate('''() => {
      document.querySelector('button').onclick = () => {
        document.querySelector('#notification-box').innerHTML = '<span>Refill erfolgreich ausgeführt</span>';
        setTimeout(() => document.querySelector('#notification-box').replaceChildren(), 30);
      };
    }''')

    async def prepare(button):
        assert db.get_unresolved_recharges()[0].status == 'PENDING'
        await capture.arm(button)

    async def confirm():
        await page.wait_for_timeout(100)
        # The previous after-click polling approach misses this short receipt.
        assert not await has_exact_refill_receipt(page)
        observed = await capture.read()
        assert observed['receipt_observed_at']
        return dict(status='OBSERVING', account_verified=True, tariff_matches=True,
                    booking_preview='refill_full', refill_fraction_numerator_mb=1000,
                    refill_fraction_denominator_mb=1000, fresh_provider_receipt=True)

    args = (db, 'fixture-sim', AsyncMock(return_value={'booking_preview': 'would_book_free_1gb'}),
            AsyncMock(return_value=button), confirm)
    assert await execute_refill(*args, prepare=prepare) == 'success'
    assert await execute_refill(*args, prepare=prepare) == 'prior_transaction_or_lock'
    await capture.close()


@pytest.mark.asyncio
async def test_existing_receipt_cannot_be_armed(page):
    await page.locator('#notification-box').evaluate("el => el.textContent = 'Refill erfolgreich ausgeführt'")
    capture = ReceiptCapture(page)
    with pytest.raises(Exception, match='receipt_already_present'):
        await capture.arm(page.locator('button'))


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['before_click', 'hidden', 'generic', 'outside_box', 'script_click'])
async def test_unrelated_or_hidden_messages_do_not_confirm(page, kind):
    capture = ReceiptCapture(page)
    await capture.arm(page.locator('button'))
    if kind == 'hidden':
        await page.locator('#notification-box').evaluate("el => el.style.display = 'none'")
    if kind not in ('before_click', 'script_click'):
        await page.locator('button').click()
    elif kind == 'script_click':
        await page.locator('button').evaluate('el => el.click()')
    await page.evaluate('''kind => {
      const box = document.querySelector('#notification-box');
      if (kind === 'outside_box') document.body.insertAdjacentHTML('beforeend', '<p>Refill erfolgreich ausgeführt</p>');
      else box.textContent = kind === 'generic' ? 'Vielen Dank' : 'Refill erfolgreich ausgeführt';
    }''', kind)
    assert (await capture.read())['receipt_observed_at'] is None
    await capture.close()


@pytest.mark.asyncio
async def test_error_and_navigation_are_not_success(page):
    capture = ReceiptCapture(page)
    await capture.arm(page.locator('button'))
    await page.locator('button').click()
    await page.evaluate("document.body.insertAdjacentHTML('beforeend', '<p>Ein Fehler ist aufgetreten</p>')")
    assert (await capture.read())['error_observed'] is True
    await page.goto('about:blank')
    assert await capture.read() == {}
    await capture.close()


@pytest.mark.asyncio
async def test_booking_wrapper_persists_transient_receipt_and_full_balance(page, tmp_path):
    import json
    await page.evaluate('''() => {
      window.full = false;
      document.querySelector('button').onclick = () => {
        document.querySelector('#notification-box').textContent = 'Refill erfolgreich ausgeführt';
        setTimeout(() => document.querySelector('#notification-box').replaceChildren(), 30);
        setTimeout(() => {window.full = true;}, 100);
      };
    }''')

    async def check(*args):
        full = await page.evaluate('window.full')
        return dict(status='OBSERVING', account_verified=True, tariff_matches=True,
                    booking_preview='refill_full' if full else 'would_book_free_1gb',
                    refill_tile_display_mb=1000 if full else 0,
                    refill_fraction_numerator_mb=1000 if full else 0,
                    refill_fraction_denominator_mb=1000)

    async def preview(page, result):
        return result

    config = dict(expected_number='015123456789', selectors=dict(offer='body', button='#refill'))
    evidence = {}
    with patch.object(lidl_local, 'STATE', tmp_path), \
         patch.object(lidl_local, 'live_refill_authorized', return_value=True), \
         patch.object(lidl_local, 'check', side_effect=check), \
         patch.object(lidl_local, 'apply_booking_preview', side_effect=preview):
        assert await lidl_local.book_local_candidate(page, config, evidence) == 'success'
    saved = json.loads((tmp_path / 'last-refill-attempt.json').read_text())
    assert saved['fresh_provider_receipt'] is True
    assert saved['receipt_observed_at']
    assert saved['refill_after_mb'] == 1000
    assert saved['outcome'] == 'success'
