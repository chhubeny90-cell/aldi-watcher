"""An honest owner release changes permission, never the recorded provider outcome."""
import sqlite3

import pytest

from lidl_local_database import Database, RechargeLockedError


PROVIDER = 'lidlconnect'
ACCOUNT = 'a' * 64
AUTHORIZATION = 'owner-release:fixture-20261213'


def unknown(db, provider=PROVIDER, account=ACCOUNT):
    rid = db.begin_recharge(provider, account)
    db.set_recharge_status(rid, 'UNKNOWN', 'confirmation_not_verified')
    return rid


def journal_row(db, rid):
    with sqlite3.connect(str(db.db_path)) as conn:
        return conn.execute('SELECT * FROM recharges WHERE recharge_id = ?', (rid,)).fetchone()


def releases(db):
    with sqlite3.connect(str(db.db_path)) as conn:
        return conn.execute('SELECT * FROM recharge_manual_releases').fetchall()


def test_exact_release_preserves_unknown_and_original_timestamps_across_restart(tmp_path):
    path = str(tmp_path / 'fixture.sqlite')
    db = Database(path)
    rid = unknown(db)
    before = journal_row(db, rid)
    with pytest.raises(RechargeLockedError):
        db.begin_recharge(PROVIDER, ACCOUNT)
    release = db.manually_release_unknown(rid, PROVIDER, ACCOUNT, AUTHORIZATION)
    assert release['recharge_id'] == rid and release['authorization_ref'] == AUTHORIZATION
    restarted = Database(path)
    assert journal_row(restarted, rid) == before
    assert restarted.get_unresolved_recharges(PROVIDER, ACCOUNT)[0].status == 'UNKNOWN'
    assert restarted.get_blocking_recharges(PROVIDER, ACCOUNT) == []
    assert restarted.begin_recharge(PROVIDER, ACCOUNT) != rid


def test_release_is_idempotent_only_for_same_authorization(tmp_path):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    rid = unknown(db)
    first = db.manually_release_unknown(rid, PROVIDER, ACCOUNT, AUTHORIZATION)
    assert db.manually_release_unknown(rid, PROVIDER, ACCOUNT, AUTHORIZATION) == first
    assert len(releases(db)) == 1
    with pytest.raises(ValueError, match='authorization_conflict'):
        db.manually_release_unknown(rid, PROVIDER, ACCOUNT, 'different-owner-release')
    assert db.manually_release_unknown(rid, PROVIDER, ACCOUNT, AUTHORIZATION) == first


@pytest.mark.parametrize('status', ['PENDING', 'SUCCESS', 'FAILED'])
def test_only_unknown_can_be_released(tmp_path, status):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    rid = db.begin_recharge(PROVIDER, ACCOUNT)
    if status != 'PENDING':
        db.set_recharge_status(rid, status)
    before = journal_row(db, rid)
    with pytest.raises(ValueError, match='requires_unknown'):
        db.manually_release_unknown(rid, PROVIDER, ACCOUNT, AUTHORIZATION)
    assert journal_row(db, rid) == before
    assert not releases(db)


@pytest.mark.parametrize('reference', ['', '   ', None])
def test_blank_authorization_never_releases(tmp_path, reference):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    rid = unknown(db)
    with pytest.raises(ValueError, match='authorization_required'):
        db.manually_release_unknown(rid, PROVIDER, ACCOUNT, reference)
    assert len(db.get_blocking_recharges(PROVIDER, ACCOUNT)) == 1
    assert not releases(db)


def test_wrong_account_provider_and_missing_transaction_are_rejected(tmp_path):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    rid = unknown(db)
    with pytest.raises(ValueError, match='target_mismatch'):
        db.manually_release_unknown(rid, PROVIDER, 'b' * 64, AUTHORIZATION)
    with pytest.raises(ValueError, match='provider_not_allowed'):
        db.manually_release_unknown(rid, 'aldi', ACCOUNT, AUTHORIZATION)
    with pytest.raises(KeyError, match='transaction_missing'):
        db.manually_release_unknown('missing', PROVIDER, ACCOUNT, AUTHORIZATION)
    assert not releases(db)


def test_release_does_not_cover_new_pending_or_unknown_attempt(tmp_path):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    old = unknown(db)
    db.manually_release_unknown(old, PROVIDER, ACCOUNT, AUTHORIZATION)
    new = db.begin_recharge(PROVIDER, ACCOUNT)
    assert [r.recharge_id for r in db.get_blocking_recharges(PROVIDER, ACCOUNT)] == [new]
    with pytest.raises(RechargeLockedError):
        db.begin_recharge(PROVIDER, ACCOUNT)
    db.set_recharge_status(new, 'UNKNOWN', 'new_unclear_attempt')
    with pytest.raises(RechargeLockedError):
        db.begin_recharge(PROVIDER, ACCOUNT)
    assert [r.recharge_id for r in db.get_blocking_recharges(PROVIDER, ACCOUNT)] == [new]
    assert len(db.get_unresolved_recharges(PROVIDER, ACCOUNT)) == 2


def test_other_account_and_aldi_stay_blocked(tmp_path):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    lidl = unknown(db)
    other_account = 'b' * 64
    other = unknown(db, account=other_account)
    aldi = unknown(db, provider='aldi')
    db.manually_release_unknown(lidl, PROVIDER, ACCOUNT, AUTHORIZATION)
    assert [r.recharge_id for r in db.get_blocking_recharges(PROVIDER, other_account)] == [other]
    assert [r.recharge_id for r in db.get_blocking_recharges('aldi', ACCOUNT)] == [aldi]
    with pytest.raises(RechargeLockedError):
        db.begin_recharge(PROVIDER, other_account)
    with pytest.raises(RechargeLockedError):
        db.begin_recharge('aldi', ACCOUNT)
    with pytest.raises(ValueError):
        db.manually_release_unknown(aldi, 'aldi', ACCOUNT, AUTHORIZATION)


def test_recent_success_guard_still_applies_after_old_release(tmp_path):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    old = unknown(db)
    db.manually_release_unknown(old, PROVIDER, ACCOUNT, AUTHORIZATION)
    new = db.begin_recharge(PROVIDER, ACCOUNT)
    db.set_recharge_status(new, 'SUCCESS')
    with pytest.raises(RechargeLockedError, match='recent SUCCESS'):
        db.begin_recharge(PROVIDER, ACCOUNT, recent_success_guard_seconds=60)


def test_release_uses_same_account_lock_and_never_partially_commits(tmp_path):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    rid = unknown(db)
    with db.account_lock(PROVIDER, ACCOUNT):
        with pytest.raises(RechargeLockedError):
            db.manually_release_unknown(rid, PROVIDER, ACCOUNT, AUTHORIZATION)
    assert not releases(db)
    assert len(db.get_blocking_recharges(PROVIDER, ACCOUNT)) == 1


@pytest.mark.parametrize('provider,reference', [('aldi', AUTHORIZATION), (PROVIDER, '')])
def test_release_table_rejects_other_provider_or_blank_authorization(tmp_path, provider, reference):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    rid = unknown(db)
    with sqlite3.connect(str(db.db_path)) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute('INSERT INTO recharge_manual_releases VALUES (?, ?, ?, ?, ?)',
                         (rid, provider, ACCOUNT, 'fixture-time', reference))
