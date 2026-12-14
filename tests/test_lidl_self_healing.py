"""Offline tests for Lidl self-healing; no real provider access."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

import lidl_local as watcher

NOW = datetime.now(timezone.utc)
BLOCK = {'reason': 'unresolved_unknown', 'recharge_id': 'fixture-id'}


def snapshot(at=NOW, **overrides):
    return dict({
        'status': 'OBSERVING', 'account_verified': True, 'tariff_matches': True,
        'booking_preview': 'refill_full', 'refill_tile_display_mb': 1000,
        'refill_fraction_numerator_mb': 1000, 'refill_fraction_denominator_mb': 1000,
        'observed_at': at.isoformat(),
    }, **overrides)


def test_recovery_requires_two_distinct_verified_reads():
    tracker = watcher.RefillRecovery()
    assert tracker.candidate(snapshot(), BLOCK, NOW) is None
    assert tracker.candidate(snapshot(), BLOCK, NOW) is None
    later = NOW + timedelta(seconds=20)
    assert tracker.candidate(snapshot(later), BLOCK, later) == 'fixture-id'


@pytest.mark.parametrize('override', [
    {'account_verified': False}, {'tariff_matches': False},
    {'status': 'BLOCKED'}, {'booking_preview': 'portal_error'},
    {'refill_tile_display_mb': 999}, {'refill_fraction_denominator_mb': 1024},
    {'observed_at': 'invalid'},
])
def test_invalid_read_resets_recovery(override):
    tracker = watcher.RefillRecovery()
    tracker.candidate(snapshot(), BLOCK, NOW)
    later = NOW + timedelta(seconds=20)
    assert tracker.candidate(snapshot(later, **override), BLOCK, later) is None
    assert tracker.candidate(snapshot(later), BLOCK, later) is None


def test_changed_blocker_and_pending_never_release():
    tracker = watcher.RefillRecovery()
    tracker.candidate(snapshot(), BLOCK, NOW)
    later = NOW + timedelta(seconds=20)
    assert tracker.candidate(snapshot(later), {**BLOCK, 'recharge_id': 'other'}, later) is None
    assert tracker.candidate(snapshot(later), {**BLOCK, 'reason': 'unresolved_pending'}, later) is None


def test_stale_and_too_far_apart_reads_do_not_release():
    tracker = watcher.RefillRecovery()
    assert tracker.candidate(snapshot(), BLOCK, NOW + timedelta(seconds=61)) is None
    tracker.candidate(snapshot(), BLOCK, NOW)
    later = NOW + timedelta(seconds=121)
    assert tracker.candidate(snapshot(later), BLOCK, later) is None


def test_restart_does_not_blanket_release():
    with patch.object(watcher, 'Database') as db:
        assert watcher.acknowledge_previous_attempts({'acknowledge_unknown_on_restart': True}) == 0
        db.assert_not_called()


def test_explicit_rate_limit_and_access_denial_override_normal_polling():
    assert watcher.poll_interval({'reason': 'portal_rate_limited', 'retry_after_seconds': 240}) == 240
    assert watcher.poll_interval({'reason': 'portal_rate_limited', 'retry_after_seconds': 10}) == 120
    assert watcher.poll_interval({'reason': 'portal_access_blocked'}) == 120
    assert watcher.poll_interval({'status': 'OBSERVING'}) == 20


def test_targeted_release_preserves_history(tmp_path):
    db = watcher.Database(str(tmp_path / 'fixture.sqlite'))
    key = 'fixture-account'
    first = db.begin_recharge('lidlconnect', key)
    db.set_recharge_status(first, 'UNKNOWN', 'confirmation_not_verified')
    config = {'acknowledge_unknown_on_restart': True, 'expected_number': 'fixture'}
    tracker = watcher.RefillRecovery()
    now = datetime.now(timezone.utc)
    blocker = dict(BLOCK, recharge_id=first)
    tracker.candidate(snapshot(now - timedelta(seconds=20)), blocker, now)
    result = snapshot(now)
    with patch.object(watcher, 'live_refill_authorized', return_value=True), \
         patch.object(watcher, 'normalize_phone', return_value='fixture'), \
         patch.object(watcher.hashlib, 'sha256') as sha, \
         patch.object(watcher, 'Database', return_value=db), \
         patch.object(watcher, 'journal_blocker', return_value=None):
        sha.return_value.hexdigest.return_value = key
        assert watcher.reconcile_full_refill(config, tracker, result, blocker) is None
    assert db.get_blocking_recharges('lidlconnect', key) == []
    assert result['recovery_event'] == 'service_restored_refill_full_origin_unverified'
    with db._connect() as conn:
        assert conn.execute('SELECT status FROM recharges WHERE recharge_id=?', (first,)).fetchone() == ('UNKNOWN',)
