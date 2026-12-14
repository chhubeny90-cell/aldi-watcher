from datetime import datetime, timezone, timedelta
import pytest
from lidl_booking_preview import preview

NOW = datetime(2026, 12, 13, 19, 40, tzinfo=timezone.utc)
BASE = dict(status='OBSERVING', account_verified=True, tariff_matches=True,
            observed_at=NOW.isoformat(), refill_tile_display_mb=960,
            refill_fraction_numerator_mb=960, refill_fraction_denominator_mb=1000,
            refill_available=True, refill_reason='free_one_gb_button_available')


@pytest.mark.parametrize('change,flags,expected', [
    ({}, {}, 'would_book_free_1gb'),
    ({'refill_tile_display_mb': 1000, 'refill_fraction_numerator_mb': 1000}, {}, 'refill_full'),
    ({'refill_fraction_denominator_mb': 1024}, {}, 'refill_volume_unverified'),
    ({'refill_fraction_numerator_mb': 0}, {}, 'refill_volume_unverified'),
    ({'refill_available': False}, {}, 'free_offer_not_verified'),
    ({'tariff_matches': False}, {}, 'tariff_unverified'),
    ({'account_verified': False}, {}, 'account_unverified'),
    ({'observed_at': (NOW - timedelta(seconds=181)).isoformat()}, {}, 'measurement_stale'),
    ({}, {'error_visible': True}, 'portal_error'),
    ({}, {'receipt_visible': True}, 'existing_provider_receipt'),
])
def test_preview_is_fail_closed(change, flags, expected):
    assert preview({**BASE, **change}, now=NOW, **flags) == expected
