"""Restart and retry policy, isolated from real provider accounts."""
import re
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

import lidl_local
from lidl_local_database import Database, RechargeLockedError


@pytest.mark.parametrize('status', ['PENDING', 'UNKNOWN'])
def test_restart_acknowledges_history_without_fabricating_success(tmp_path, status):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    rid = db.begin_recharge('lidlconnect', 'fake-sim')
    if status == 'UNKNOWN':
        db.set_recharge_status(rid, status, 'confirmation_not_verified')
    # Other SIMs and ALDI must remain unchanged.
    other = db.begin_recharge('lidlconnect', 'other-sim')
    aldi = db.begin_recharge('aldi', 'fake-sim')
    assert db.acknowledge_at_restart('fake-sim', 'owner-fixture') == 1
    assert db.acknowledge_at_restart('fake-sim', 'owner-fixture') == 0
    assert db.get_blocking_recharges('lidlconnect', 'fake-sim') == []
    with sqlite3.connect(db.db_path) as conn:
        assert conn.execute('SELECT status FROM recharges WHERE recharge_id=?', (rid,)).fetchone() == ('UNKNOWN',)
        assert conn.execute('SELECT original_status FROM lidl_restart_acknowledgements').fetchone() == (status,)
    assert db.get_blocking_recharges('lidlconnect', 'other-sim')[0].recharge_id == other
    assert db.get_blocking_recharges('aldi', 'fake-sim')[0].recharge_id == aldi
    new = db.begin_recharge('lidlconnect', 'fake-sim')
    db.set_recharge_status(new, 'UNKNOWN')
    with pytest.raises(RechargeLockedError):
        db.begin_recharge('lidlconnect', 'fake-sim')


def test_live_operation_prevents_restart_acknowledgement(tmp_path):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    db.begin_recharge('lidlconnect', 'fake-sim')
    with db.account_lock('lidlconnect', 'fake-sim'):
        with pytest.raises(RechargeLockedError):
            db.acknowledge_at_restart('fake-sim', 'owner-fixture')
    assert len(db.get_blocking_recharges('lidlconnect', 'fake-sim')) == 1


def test_restart_policy_requires_explicit_live_configuration():
    for config in ({}, {'enable_live_refill': False}, {'acknowledge_unknown_on_restart': True}):
        with patch('lidl_local.Database') as db:
            assert lidl_local.acknowledge_previous_attempts(config) == 0
            db.assert_not_called()


@pytest.mark.parametrize('report', [
    {'status': 'OBSERVING', 'booking_preview': 'refill_full'},
    {'status': 'BLOCKED', 'booking_preview': 'portal_error'},
    {'status': 'BLOCKED', 'reason': 'session_or_portal_unavailable'},
])
def test_default_poll_interval_is_five_minutes(monkeypatch, report):
    monkeypatch.delenv(lidl_local.POLL_INTERVAL_ENV, raising=False)
    assert lidl_local.poll_interval(report) == 300
    assert lidl_local.poll_interval(report, {}) == 300


def test_poll_interval_comes_from_local_config_or_environment(monkeypatch):
    monkeypatch.delenv(lidl_local.POLL_INTERVAL_ENV, raising=False)
    report = {'status': 'OBSERVING'}
    assert lidl_local.poll_interval(report, {'poll_interval_seconds': 120}) == 120
    assert lidl_local.poll_interval(report, {'poll_interval_seconds': '600'}) == 600
    monkeypatch.setenv(lidl_local.POLL_INTERVAL_ENV, '900')
    assert lidl_local.poll_interval(report, {}) == 900
    # Die lokale Konfiguration hat Vorrang vor der Umgebungsvariable.
    assert lidl_local.poll_interval(report, {'poll_interval_seconds': 60}) == 60


@pytest.mark.parametrize('value', [0, 5, 19, -300, 'abc', True, 12.5, 90000, [300]])
def test_invalid_poll_interval_falls_back_to_default(monkeypatch, value):
    monkeypatch.delenv(lidl_local.POLL_INTERVAL_ENV, raising=False)
    assert lidl_local.poll_interval({'status': 'OBSERVING'}, {'poll_interval_seconds': value}) == 300


def _authorized(**extra):
    return dict({'enable_live_refill': True, 'expected_number': '015123456789',
                 'expected_tariff': 'LIDL Connect Unlimited on Demand S'}, **extra)


def test_live_refill_suffix_is_only_taken_from_local_configuration(monkeypatch):
    monkeypatch.delenv(lidl_local.LIVE_REFILL_SUFFIX_ENV, raising=False)
    # Ohne lokal hinterlegte Endung bleibt die Live-Freigabe gesperrt.
    assert lidl_local.live_refill_authorized(_authorized()) is False
    assert lidl_local.live_refill_authorized(_authorized(live_refill_number_suffix='6789')) is True
    assert lidl_local.live_refill_authorized(_authorized(live_refill_number_suffix=6789)) is True
    assert lidl_local.live_refill_authorized(_authorized(live_refill_number_suffix='6788')) is False
    for bad in ('789', '67890', 'abcd', True, ['6789']):
        assert lidl_local.live_refill_authorized(_authorized(live_refill_number_suffix=bad)) is False
    monkeypatch.setenv(lidl_local.LIVE_REFILL_SUFFIX_ENV, '6789')
    assert lidl_local.live_refill_authorized(_authorized()) is True


def test_live_refill_still_requires_flag_and_s_tariff(monkeypatch):
    monkeypatch.delenv(lidl_local.LIVE_REFILL_SUFFIX_ENV, raising=False)
    assert lidl_local.live_refill_authorized(
        _authorized(live_refill_number_suffix='6789', enable_live_refill=False)) is False
    assert lidl_local.live_refill_authorized(
        _authorized(live_refill_number_suffix='6789', enable_live_refill='true')) is False
    assert lidl_local.live_refill_authorized(
        _authorized(live_refill_number_suffix='6789', expected_tariff='Unlimited on Demand M')) is False
    assert lidl_local.acknowledge_previous_attempts(
        _authorized(acknowledge_unknown_on_restart=True)) == 0


def test_source_contains_no_hardcoded_phone_suffix():
    source = Path(lidl_local.__file__).read_text(encoding='utf-8')
    assert "endswith('" not in source and 'endswith("' not in source
    assert 'HEALTHY_POLL_SECONDS' not in source


@pytest.mark.parametrize('text,expected', [('999,9 MB', True), ('1.000 MB', False), ('1 GB', False)])
def test_total_volume_is_decimal_and_requires_source_label(text, expected):
    from lidl_observe import Blocked, parse_remaining
    assert parse_remaining(text, 'Verfügbares Gesamtvolumen')['below_one_gb'] is expected
    with pytest.raises(Blocked):
        parse_remaining(text, 'Unlimited Refill')


@pytest.mark.parametrize('value', [
    10 ** 400, -(10 ** 400), float('nan'), float('inf'), float('-inf'),
    [], {}, {'seconds': 300}, b'\xff',
])
def test_unconvertible_poll_interval_falls_back_to_default(monkeypatch, value):
    monkeypatch.delenv(lidl_local.POLL_INTERVAL_ENV, raising=False)
    assert lidl_local.poll_interval({}, {'poll_interval_seconds': value}) == 300


def test_huge_json_poll_interval_falls_back_to_default(monkeypatch):
    import json
    monkeypatch.delenv(lidl_local.POLL_INTERVAL_ENV, raising=False)
    config = json.loads('{"poll_interval_seconds": 1' + '0' * 400 + '}')
    assert lidl_local.configured_poll_seconds(config) == 300
    monkeypatch.setenv(lidl_local.POLL_INTERVAL_ENV, '9' * 400)
    assert lidl_local.configured_poll_seconds({}) == 300
    for boundary in (20, 86400):
        assert lidl_local.configured_poll_seconds({'poll_interval_seconds': boundary}) == boundary
