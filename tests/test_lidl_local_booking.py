import asyncio
from unittest.mock import AsyncMock, MagicMock
import pytest
from lidl_local_database import Database
from lidl_local_booking import execute_refill


@pytest.mark.parametrize('outcome', ['confirmed', 'unchanged', 'timeout'])
def test_local_refill_journal_and_no_second_click(tmp_path, outcome):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    read = AsyncMock(return_value={'booking_preview': 'would_book_free_1gb'})
    button = MagicMock()
    async def click(**kwargs):
        assert db.get_unresolved_recharges()[0].status == 'PENDING'
        if outcome == 'timeout':
            raise TimeoutError
    button.click = AsyncMock(side_effect=click)
    locate = AsyncMock(return_value=button)
    confirm = AsyncMock(return_value=dict(
        status='OBSERVING', account_verified=True, tariff_matches=True,
        booking_preview='refill_full',
        refill_fraction_numerator_mb=1000 if outcome == 'confirmed' else 960,
        refill_fraction_denominator_mb=1000, fresh_provider_receipt=True,
    ))
    args = (db, 'fake-sim', read, locate, confirm)
    assert asyncio.run(execute_refill(*args)) == ('success' if outcome == 'confirmed' else 'unknown_no_retry')
    assert asyncio.run(execute_refill(*args)) == 'prior_transaction_or_lock'
    button.click.assert_awaited_once()


def test_no_live_action_when_confirmation_fields_are_not_ready(tmp_path):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    read = AsyncMock(return_value={'booking_preview': 'portal_error'})
    locate, confirm = AsyncMock(), AsyncMock()
    assert asyncio.run(execute_refill(db, 'fake-sim', read, locate, confirm)) == 'not_eligible'
    locate.assert_not_awaited()
    confirm.assert_not_awaited()


def test_capture_failure_never_clicks_or_repeats(tmp_path):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    button = MagicMock(click=AsyncMock())
    read = AsyncMock(return_value={'booking_preview': 'would_book_free_1gb'})
    locate = AsyncMock(return_value=button)
    prepare = AsyncMock(side_effect=RuntimeError('observer_unavailable'))
    confirm = AsyncMock()
    args = (db, 'fake-sim', read, locate, confirm)
    assert asyncio.run(execute_refill(*args, prepare=prepare)) == 'unknown_no_retry'
    assert asyncio.run(execute_refill(*args, prepare=prepare)) == 'prior_transaction_or_lock'
    button.click.assert_not_awaited()
    confirm.assert_not_awaited()
