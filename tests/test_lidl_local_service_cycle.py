"""Offline-Prüfung des Dienstablaufs: Browser nur je Prüfung, keine Anbieterzugriffe."""
import argparse
import asyncio
import json
import sys
import types
from unittest.mock import patch

import pytest

import lidl_local


class FakePage:
    def __init__(self, events):
        self.events = events

    def set_default_timeout(self, value):
        pass

    async def goto(self, url, **kwargs):
        # Nur die lokal abgefangene Adresse; es findet kein echter Netzzugriff statt.
        assert url == lidl_local.PORTAL
        self.events.append('goto')
        return None


class FakeContext:
    def __init__(self, events):
        self.events = events
        self.pages = [FakePage(events)]

    async def close(self):
        self.events.append('close')


class FakeChromium:
    def __init__(self, events):
        self.events = events

    async def launch_persistent_context(self, path, headless=True):
        self.events.append('launch')
        return FakeContext(self.events)


class FakePlaywright:
    def __init__(self, events):
        self.chromium = FakeChromium(events)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def test_service_starts_browser_per_check_and_closes_it_before_waiting(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(lidl_local, 'STATE', tmp_path)
    monkeypatch.setattr(lidl_local, 'CONFIG', tmp_path / 'config.json')
    monkeypatch.setattr(lidl_local, 'STATUS', tmp_path / 'status.json')
    monkeypatch.delenv(lidl_local.POLL_INTERVAL_ENV, raising=False)
    monkeypatch.delenv(lidl_local.LIVE_REFILL_SUFFIX_ENV, raising=False)
    lidl_local.write_json(tmp_path / 'config.json', {
        'expected_number': '015123456789',
        'expected_tariff': 'LIDL Connect Unlimited on Demand S',
        'selectors': {'account': '#a', 'remaining': '#r', 'tariff': '#t'},
        'poll_interval_seconds': 300,
    })
    monkeypatch.setitem(sys.modules, 'msvcrt', types.SimpleNamespace(
        locking=lambda *a: None, LK_NBLCK=1))
    monkeypatch.setattr(lidl_local, 'async_playwright', lambda: FakePlaywright(events))

    async def no_restore(context):
        pass

    async def no_wait(page, config):
        pass

    async def fake_login(self, page, config):
        return False

    async def observed(page, config):
        return {**lidl_local.report_base(), 'status': 'OBSERVING', 'account_verified': True,
                'tariff_matches': True, 'booking_preview': 'refill_full'}

    async def fake_preview(page, result):
        return dict(result, booking_preview='refill_full')

    async def forbidden_booking(*args, **kwargs):
        raise AssertionError('Ohne lokale Freigabe darf nicht gebucht werden.')

    async def fake_save(context, page=None):
        events.append('save')

    sleeps = []

    async def fake_sleep(seconds):
        events.append('sleep')
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(lidl_local, 'restore_session', no_restore)
    monkeypatch.setattr(lidl_local, 'wait_for_portal_view', no_wait)
    monkeypatch.setattr(lidl_local.LoginBackoff, 'ensure', fake_login)
    monkeypatch.setattr(lidl_local, 'observe_current_cycle', observed)
    monkeypatch.setattr(lidl_local, 'apply_booking_preview', fake_preview)
    monkeypatch.setattr(lidl_local, 'book_local_candidate', forbidden_booking)
    monkeypatch.setattr(lidl_local, 'save_session', fake_save)
    monkeypatch.setattr(lidl_local, 'notify', lambda *a, **k: None)
    monkeypatch.setattr(lidl_local.asyncio, 'sleep', fake_sleep)

    args = argparse.Namespace(setup=False, configured_setup=False, service=True, once=False)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(lidl_local.run(args))

    assert events == ['launch', 'goto', 'save', 'close', 'sleep',
                      'launch', 'goto', 'save', 'close', 'sleep']
    assert all(290 <= s <= 300 for s in sleeps), sleeps
    status = json.loads((tmp_path / 'status.json').read_text(encoding='utf-8'))
    assert status['poll_target_seconds'] == 300
    assert status['booking_enabled'] is False
    assert status['booking_performed'] is False
