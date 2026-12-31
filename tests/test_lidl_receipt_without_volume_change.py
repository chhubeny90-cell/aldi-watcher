"""Receipt 'Refill erfolgreich ausgeführt' while the tile stays at 0.8 of 1 GB."""
import asyncio
import json
from datetime import datetime, timezone

import pytest

import lidl_local
from lidl_booking_preview import preview
from lidl_local_booking import execute_refill
from lidl_local_database import Database


NOW = datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc)


def tile(mb, **extra):
    return dict(
        status='OBSERVING', account_verified=True, tariff_matches=True,
        observed_at=NOW.isoformat(), checked_at=NOW.isoformat(),
        refill_tile_display_mb=mb, refill_fraction_numerator_mb=mb,
        refill_fraction_denominator_mb=1000, refill_available=mb < 1000,
        refill_reason='free_one_gb_button_available' if mb < 1000 else 'refill_full',
        **extra,
    )


def test_visible_receipt_with_unchanged_080_gb_is_not_bookable():
    result = tile(800)
    assert preview(result, now=NOW, receipt_visible=True) == 'existing_provider_receipt'
    assert preview(result, now=NOW, receipt_visible=False) == 'would_book_free_1gb'


def test_confirmation_stays_unknown_when_receipt_does_not_fill_tile(tmp_path):
    db = Database(str(tmp_path / 'fixture.sqlite'))
    read = pytest.importorskip('unittest.mock').AsyncMock(return_value={'booking_preview': 'would_book_free_1gb'})
    from unittest.mock import AsyncMock, MagicMock
    button = MagicMock()
    button.click = AsyncMock()
    confirm = AsyncMock(return_value=tile(800, booking_preview='existing_provider_receipt',
                                          fresh_provider_receipt=True))
    args = (db, 'fake-sim', read, AsyncMock(return_value=button), confirm)
    assert asyncio.run(execute_refill(*args)) == 'unknown_no_retry'
    assert asyncio.run(execute_refill(*args)) == 'prior_transaction_or_lock'
    button.click.assert_awaited_once()
    assert db.get_blocking_recharges('lidlconnect', 'fake-sim')[0].status == 'UNKNOWN'


def test_receipt_hold_blocks_later_cycle_after_receipt_disappears(tmp_path, monkeypatch):
    monkeypatch.setattr(lidl_local, 'STATE', tmp_path)
    first = tile(800)
    assert lidl_local.update_receipt_hold(first, receipt_seen=True) is True
    saved = json.loads((tmp_path / 'refill-receipt-hold.json').read_text(encoding='utf-8'))
    assert saved['reason'] == 'refill_receipt_without_volume_change'
    assert saved['refill_tile_display_mb'] == 800

    # Second observation: receipt gone, tile still 0.8 of 1 GB.
    second = tile(800)
    assert lidl_local.update_receipt_hold(second, receipt_seen=False) is True

    # Only a full refill tile clears the hold.
    assert lidl_local.update_receipt_hold(tile(1000), receipt_seen=False) is False
    assert not (tmp_path / 'refill-receipt-hold.json').exists()


def test_receipt_hold_is_not_created_without_the_exact_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(lidl_local, 'STATE', tmp_path)
    assert lidl_local.update_receipt_hold(tile(800), receipt_seen=False) is False
    assert not (tmp_path / 'refill-receipt-hold.json').exists()
