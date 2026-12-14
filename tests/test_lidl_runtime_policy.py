"""Restart and retry policy, isolated from real provider accounts."""
import sqlite3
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
def test_twenty_second_target_includes_portal_errors(report):
    assert lidl_local.poll_interval(report) == 20


@pytest.mark.parametrize('text,expected', [('999,9 MB', True), ('1.000 MB', False), ('1 GB', False)])
def test_total_volume_is_decimal_and_requires_source_label(text, expected):
    from lidl_observe import Blocked, parse_remaining
    assert parse_remaining(text, 'Verfügbares Gesamtvolumen')['below_one_gb'] is expected
    with pytest.raises(Blocked):
        parse_remaining(text, 'Unlimited Refill')


def test_cycle_log_excludes_credentials_account_identifiers_and_page_content(tmp_path):
    with patch('lidl_local.STATE', tmp_path):
        lidl_local.record_cycle(dict(checked_at='fixture-time', status='OBSERVING',
                                     booking_enabled=True, credentials='private-fixture',
                                     account='private-fixture', raw_dom='private-fixture'))
    text = (tmp_path / 'cycles.jsonl').read_text(encoding='utf-8')
    assert 'fixture-time' in text and 'OBSERVING' in text
    assert 'private-fixture' not in text
