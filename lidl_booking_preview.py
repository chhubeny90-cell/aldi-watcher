'''Pure read-only booking preview. Never sends a provider request.'''
from datetime import datetime
import math


def preview(result, *, now, error_visible=False, receipt_visible=False):
    if error_visible:
        return 'portal_error'
    if result.get('status') != 'OBSERVING':
        return 'read_not_verified'
    if result.get('account_verified') is not True:
        return 'account_unverified'
    if result.get('tariff_matches') is not True:
        return 'tariff_unverified'
    try:
        measured = datetime.fromisoformat(result['observed_at'])
        age = (now - measured).total_seconds()
    except (KeyError, TypeError, ValueError):
        return 'measurement_unverified'
    if not 0 <= age <= 180:
        return 'measurement_stale'
    if result.get('refill_reason') == 'refill_volume_conflicting':
        return 'refill_volume_unverified'
    volume = result.get('refill_tile_display_mb')
    if volume is None and result.get('refill_reason') == 'refill_full':
        volume = result.get('refill_fraction_numerator_mb')
    if type(volume) not in (int, float) or not math.isfinite(volume) or not 0 <= volume <= 1000:
        return 'refill_volume_unverified'
    if result.get('refill_fraction_denominator_mb') != 1000 or result.get('refill_fraction_numerator_mb') != volume:
        return 'refill_volume_unverified'
    if volume == 1000:
        return 'refill_full'
    if receipt_visible:
        return 'existing_provider_receipt'
    if result.get('refill_available') is not True or result.get('refill_reason') != 'free_one_gb_button_available':
        return 'free_offer_not_verified'
    return 'would_book_free_1gb'
