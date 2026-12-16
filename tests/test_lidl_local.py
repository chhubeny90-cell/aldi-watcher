"""Offline DOM checks; no real customer data or provider network traffic."""
import copy
import asyncio
import tempfile
import unittest
from unittest.mock import patch, AsyncMock
from pathlib import Path
from playwright.async_api import async_playwright
from lidl_local import (check, write_json, PICKER, setup, login_once,
                        LoginBackoff, Blocked, save_session, restore_session,
                        load_credentials, wait_account_ready)


class LocalWatcherTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        if not Path(self.pw.chromium.executable_path).is_file():
            await self.pw.stop()
            self.skipTest('Chromium is installed by the dedicated Lidl offline workflow')
        self.browser = await self.pw.chromium.launch()
        self.page = await self.browser.new_page()
        self.html = '''<div id="account">015123456789</div>
        <div id="remaining">Restvolumen: 999 MB</div>
        <div id="tariff">LIDL Connect Unlimited on Demand S</div>
        <section id="offer">Unlimited Refill 1 GB kostenlos <button>Nachbuchen</button></section>'''
        await self.page.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body=self.html))
        await self.page.goto('https://kundenkonto.lidl-connect.de/mein-lidl-connect.html')
        self.config = dict(expected_number='015123456789', expected_tariff='LIDL Connect Unlimited on Demand S',
                           selectors=dict(account='#account', remaining='#remaining', tariff='#tariff', offer='#offer', button='button'))

    async def asyncTearDown(self):
        await self.browser.close()
        await self.pw.stop()

    async def test_free_offer_does_not_click(self):
        await self.page.evaluate("() => {window.clicked=false;document.querySelector('button').onclick=()=>{window.clicked=true;};}")
        result = await check(self.page, self.config)
        self.assertEqual(result['status'], 'OBSERVING')
        self.assertTrue(result['refill_available'], result)
        self.assertTrue(result['below_one_gb'])
        self.assertFalse(result['booking_performed'])
        self.assertFalse(await self.page.evaluate('window.clicked'))

    async def test_wrong_number_does_not_report_volume(self):
        config = copy.deepcopy(self.config); config['expected_number'] = '015123456788'
        result = await check(self.page, config)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertIsNone(result['remaining_gb'])

    async def test_exact_tariff_required(self):
        config = copy.deepcopy(self.config); config['expected_tariff'] = 'LIDL Connect Unlimited on Demand M'
        result = await check(self.page, config)
        self.assertFalse(result['tariff_matches'])
        self.assertIsNone(result['refill_available'])

    async def test_threshold_and_paid_offer(self):
        await self.page.locator('#remaining').evaluate("el=>el.textContent='Restvolumen: 1 GB'")
        await self.page.locator('#offer').evaluate("el=>el.firstChild.textContent='Unlimited Refill 1 GB 4,99 EUR'")
        result = await check(self.page, self.config)
        self.assertFalse(result['below_one_gb'])
        self.assertFalse(result['refill_available'])

    async def test_lost_session_clears_previous_result(self):
        await self.page.set_content('<input type="password">')
        result = await check(self.page, self.config)
        self.assertEqual(result['reason'], 'session_unverified')
        self.assertIsNone(result['observed_at'])
        self.assertIsNone(result['remaining_gb'])

    async def test_missing_offer_stays_unknown(self):
        config = copy.deepcopy(self.config); config['selectors']['offer'] = ''
        result = await check(self.page, config)
        self.assertIsNone(result['refill_available'])

    async def test_observed_overview_keeps_refill_fraction_separate(self):
        await self.page.locator('#remaining').evaluate("el=>el.textContent='Verfügbares Gesamtvolumen 0 GB'")
        await self.page.locator('#tariff').evaluate("el=>el.textContent='Unlimited on Demand S'")
        await self.page.locator('#offer').evaluate("el=>el.insertAdjacentHTML('afterbegin','<article id=refillcard>1 GB / 1 GB Unlimited Refill 1 GB Danach immer kostenlos aufladbar.</article>')")
        config = copy.deepcopy(self.config)
        config['volume_layout'] = 'overview-v2-separated'
        config['selectors']['refill_card'] = '#refillcard'
        result = await check(self.page, config)
        self.assertEqual(result['status'], 'OBSERVING')
        self.assertEqual(result['overview_available_gb'], 0)
        # A full Refill tile does not signal demand, even if the portal button is active.
        self.assertFalse(result['below_one_gb'])
        self.assertFalse(result['refill_available'])
        self.assertEqual(result['refill_reason'], 'refill_full')
        self.assertEqual(result['refill_fraction_numerator_mb'], 1000)
        self.assertIsNone(result['combined_remaining_gb'])

    async def test_separate_refill_survives_missing_overview_but_not_portal_error(self):
        from lidl_local import apply_booking_preview
        config = copy.deepcopy(self.config)
        config['volume_layout'] = 'overview-v2-separated'
        config['selectors']['refill_card'] = '#offer'
        await self.page.set_content('''<div id="account">015123456789</div>
          <div id="tariff">Unlimited on Demand S</div>
          <section id="offer">0,96 GB / 1 GB Unlimited Refill 0,96 GB
          Danach immer kostenlos aufladbar. <button>Refill aktivieren</button></section>''')
        result = await apply_booking_preview(self.page, await check(self.page, config))
        self.assertEqual(result['booking_preview'], 'would_book_free_1gb', result)
        self.assertFalse(result['overview_available_verified'])
        self.assertIsNone(result['remaining_mb'])
        self.assertFalse(result['booking_performed'])
        await self.page.locator('#offer').evaluate("el=>el.insertAdjacentHTML('beforebegin','<div>Ein Fehler ist aufgetreten</div>')")
        result = await apply_booking_preview(self.page, await check(self.page, config))
        self.assertEqual(result['booking_preview'], 'portal_error')
        self.assertFalse(result['refill_available'])

    async def test_picker_does_not_activate_selected_button(self):
        await self.page.evaluate("() => {window.clicked=false;document.querySelector('button').onclick=()=>{window.clicked=true;};}")
        selection = asyncio.create_task(self.page.evaluate(PICKER, {'label': 'Testangebot'}))
        await self.page.locator('[data-lidl-picker]').wait_for()
        await self.page.locator('#offer button').click(force=True)
        selector = await selection
        self.assertEqual(await self.page.locator(selector).inner_text(), 'Nachbuchen')
        self.assertFalse(await self.page.evaluate('window.clicked'))

    async def test_setup_waits_for_actual_login(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'status.json'
            with patch('lidl_local.STATUS', path):
                pending = asyncio.create_task(setup(self.page))
                try:
                    for _ in range(20):
                        if path.exists():
                            break
                        await asyncio.sleep(.05)
                    self.assertIn('waiting_for_manual_login', path.read_text())
                    self.assertFalse(pending.done())
                finally:
                    pending.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await pending

    async def test_login_submits_only_once_and_confirms_account(self):
        await self.page.set_content('''<form><input type="tel"><input type="password"><button type="submit">Einloggen</button></form>''')
        await self.page.evaluate('''html => {
          window.loginClicks=0;
          document.querySelector('form').onsubmit=event=>{
            event.preventDefault();window.loginClicks++;document.body.innerHTML=html;
          };
        }''', self.html)
        with patch('lidl_local.load_credentials', return_value={'username': '015123456789', 'password': 'offline-test-only'}):
            self.assertTrue(await login_once(self.page, self.config))
        self.assertEqual(await self.page.evaluate('window.loginClicks'), 1)

    async def test_delayed_spa_login_is_visible_before_authentication_check(self):
        from lidl_local import wait_for_portal_view
        await self.page.set_content('<div>Loading</div>')
        await self.page.evaluate('''() => setTimeout(() => {
          document.body.innerHTML='<input type="tel"><input type="password">';
        }, 150)''')
        self.assertFalse(await self.page.locator('input[type=password]').is_visible())
        await wait_for_portal_view(self.page, self.config)
        self.assertTrue(await self.page.locator('input[type=password]').is_visible())

    async def test_waits_until_visible_spa_components_contain_real_account_data(self):
        await self.page.set_content('<div id="account" style="min-height:20px"></div><div id="remaining">Laden</div><div id="tariff"></div>')
        self.assertTrue(await self.page.locator('#account').is_visible())
        await self.page.evaluate('''() => setTimeout(() => {
          document.querySelector('#account').textContent='+49 151 23456789';
          document.querySelector('#remaining').textContent='Restvolumen: 999 MB';
          document.querySelector('#tariff').textContent='Unlimited on Demand S';
        }, 150)''')
        result = await wait_account_ready(self.page, self.config, timeout=3, poll_interval=.02)
        self.assertEqual(result['status'], 'OBSERVING')
        self.assertTrue(result['tariff_matches'])
        self.assertEqual(result['remaining_mb'], 999)

    async def test_account_ready_timeout_does_not_accept_other_number(self):
        await self.page.locator('#account').evaluate("el=>el.textContent='015123456788'")
        with self.assertRaisesRegex(Blocked, 'account_mismatch_or_ambiguous'):
            await wait_account_ready(self.page, self.config, timeout=.1, poll_interval=.02)

    async def test_login_rejects_wrong_target_before_typing(self):
        await self.page.set_content('<input type="tel"><input type="password"><button type="submit">Einloggen</button>')
        with patch('lidl_local.load_credentials', return_value={'username': '015123456788', 'password': 'offline-test-only'}):
            with self.assertRaisesRegex(Blocked, 'credential_target_mismatch'):
                await login_once(self.page, self.config)
        self.assertEqual(await self.page.locator("input[type='tel']").input_value(), '')
        self.assertEqual(await self.page.locator("input[type='password']").input_value(), '')

    async def test_saved_session_restores_session_cookie_and_local_storage(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'session.json'
            await self.page.context.add_cookies([dict(name='offline_session', value='test-cookie', domain='kundenkonto.lidl-connect.de', path='/', secure=True)])
            await self.page.evaluate("localStorage.setItem('offline_session', 'test-local-storage')")
            with patch('lidl_local.SESSION', path), patch('lidl_local.SESSION_STORAGE', Path(directory) / 'session-storage.json'):
                await save_session(self.page.context)
                context = await self.browser.new_context()
                try:
                    await restore_session(context)
                    page = await context.new_page()
                    await page.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body='Offline fixture'))
                    await page.goto('https://kundenkonto.lidl-connect.de/')
                    cookies = await context.cookies()
                    self.assertTrue(any(cookie['name'] == 'offline_session' and cookie['value'] == 'test-cookie' for cookie in cookies))
                    self.assertEqual(await page.evaluate("localStorage.getItem('offline_session')"), 'test-local-storage')
                    await page.evaluate("localStorage.setItem('offline_session', 'renewed-test-token')")
                    await page.reload()
                    self.assertEqual(await page.evaluate("localStorage.getItem('offline_session')"), 'renewed-test-token')
                finally:
                    await context.close()

    async def test_session_storage_survives_context_restart_without_overwriting_rotation(self):
        with tempfile.TemporaryDirectory() as directory:
            await self.page.evaluate("sessionStorage.setItem('offline_auth', 'test-session-token')")
            with patch('lidl_local.SESSION', Path(directory) / 'state.json'), \
                 patch('lidl_local.SESSION_STORAGE', Path(directory) / 'session-storage.json'):
                await save_session(self.page.context, page=self.page)
                context = await self.browser.new_context()
                try:
                    await restore_session(context)
                    page = await context.new_page()
                    await page.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body='Offline fixture'))
                    await page.goto('https://kundenkonto.lidl-connect.de/')
                    self.assertEqual(await page.evaluate("sessionStorage.getItem('offline_auth')"), 'test-session-token')
                    await page.evaluate("sessionStorage.setItem('offline_auth', 'rotated-session-token')")
                    await page.reload()
                    self.assertEqual(await page.evaluate("sessionStorage.getItem('offline_auth')"), 'rotated-session-token')
                    await page.evaluate("sessionStorage.removeItem('offline_auth')")
                    await page.reload()
                    self.assertIsNone(await page.evaluate("sessionStorage.getItem('offline_auth')"))
                    await page.goto('https://example.test/')
                    self.assertIsNone(await page.evaluate("sessionStorage.getItem('offline_auth')"))
                finally:
                    await context.close()


class AuthenticationPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_login_has_backoff_before_second_submit(self):
        policy = LoginBackoff()
        with patch('lidl_local.login_form_visible', new=AsyncMock(return_value=True)), \
             patch('lidl_local.login_once', new=AsyncMock(side_effect=Blocked('login_not_confirmed'))) as login, \
             patch('lidl_local.time.monotonic', return_value=100):
            with self.assertRaisesRegex(Blocked, 'login_not_confirmed'):
                await policy.ensure(None, {})
            with self.assertRaisesRegex(Blocked, 'login_backoff'):
                await policy.ensure(None, {})
            login.assert_awaited_once()

    async def test_missing_credential_does_not_expose_details(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(Blocked, '^credentials_unavailable$'):
                load_credentials(Path(directory) / 'missing.dpapi')

    async def test_windows_dpapi_credential_roundtrip(self):
        import os
        import subprocess
        if os.name != 'nt':
            self.skipTest('Windows user-bound DPAPI')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'credentials.dpapi'
            environment = os.environ.copy()
            environment.pop('PSModulePath', None)
            environment.pop('PSMODULEPATH', None)
            environment['LIDL_TEST_CREDENTIAL_FILE'] = str(path)
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', r'''
              $ErrorActionPreference = 'Stop'
              $secure = ConvertTo-SecureString 'offline-test-only' -AsPlainText -Force
              $credential = New-Object -TypeName System.Management.Automation.PSCredential -ArgumentList @('015123456789', $secure)
              $credential | Export-Clixml -LiteralPath $env:LIDL_TEST_CREDENTIAL_FILE
            '''], capture_output=True, timeout=30, env=environment,
                creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertNotIn('offline-test-only', path.read_text())
            self.assertEqual(load_credentials(path), {'username': '015123456789', 'password': 'offline-test-only'})


if __name__ == '__main__':
    unittest.main()
