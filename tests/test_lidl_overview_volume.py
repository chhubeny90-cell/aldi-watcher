"""Balance evidence from the observed portal; no network or customer data."""

import pytest

from lidl_overview_volume import VolumeEvidenceError, parse_overview_volume


OBSERVED_REFILL = (
    '1 GB / 1 GB Unlimited Refill 1 GB '
    'Erster Refill automatisch, sobald dein Datenvolumen aufgebraucht ist. '
    'Danach immer kostenlos aufladbar. Refill aktivieren'
)


def test_observed_card_keeps_nominal_refill_separate_from_available_volume():
    report = parse_overview_volume('Verfügbares Gesamtvolumen 0 GB', OBSERVED_REFILL)
    assert report['overview_available_mb'] == 0
    assert report['refill_fraction_numerator_mb'] == 1000
    assert report['refill_fraction_denominator_mb'] == 1000
    assert report['refill_remaining_mb'] is None
    assert report['combined_remaining_mb'] is None
    assert report['combined_below_one_gb'] is None
    assert report['volume_reason'] == 'refill_fraction_semantics_unverified'


@pytest.mark.parametrize('text', [
    '0 GB / 25 GB',
    '0 GB / 25 GB Verfügbares Gesamtvolumen 0 GB',
    'Verbraucht 25 GB',
    'Unlimited on Demand S 25 GB',
    'Verfügbares Gesamtvolumen -1 GB',
    'Verfügbares Gesamtvolumen 1.5 GB',
    'Verfügbares Gesamtvolumen NaN GB',
    'Verfügbares Gesamtvolumen 1 GB 2 GB',
])
def test_only_exact_explicit_overview_balance_is_accepted(text):
    with pytest.raises(VolumeEvidenceError, match='overview_available_volume_unverified'):
        parse_overview_volume(text, OBSERVED_REFILL)


@pytest.mark.parametrize('text,mb', [
    ('Verfügbares Gesamtvolumen 1,25 GB', 1250),
    ('Verfügbares Gesamtvolumen: 999 MB', 999),
    ('Verfügbares Gesamtvolumen 1.024 MB', 1024),
    ('Verfügbares\nGesamtvolumen\u00a01 GB', 1000),
])
def test_explicit_overview_balance_uses_decimal_gigabytes(text, mb):
    report = parse_overview_volume(text)
    assert report['overview_available_mb'] == mb
    assert report['combined_remaining_mb'] is None


def test_explicit_refill_balance_still_needs_scope_before_adding_to_total():
    report = parse_overview_volume(
        'Verfügbares Gesamtvolumen 0 GB',
        'Unlimited Refill Restvolumen: 500 MB',
    )
    assert report['refill_remaining_mb'] == 500
    assert report['refill_remaining_verified']
    assert report['combined_remaining_mb'] is None
    assert report['volume_reason'] == 'combined_scope_unverified'


def test_used_fraction_does_not_become_remaining_volume():
    report = parse_overview_volume('Verfügbares Gesamtvolumen 0 GB',
                                   'Unlimited Refill Verbrauch: 1 GB / 1 GB')
    assert report['refill_fraction_numerator_mb'] == 1000
    assert report['refill_remaining_mb'] is None
    assert report['volume_reason'] == 'refill_usage_is_not_remaining'


@pytest.mark.parametrize('text,reason', [
    ('2 GB / 1 GB Unlimited Refill', 'refill_fraction_invalid'),
    ('0 GB / 0 GB Unlimited Refill', 'refill_fraction_invalid'),
    ('1 GB / 1 GB und 0 GB / 1 GB', 'refill_fraction_ambiguous'),
    ('Restvolumen 1 GB Restvolumen 0 GB', 'refill_remaining_ambiguous'),
])
def test_invalid_or_multiple_refill_values_do_not_authorize_sum(text, reason):
    report = parse_overview_volume('Verfügbares Gesamtvolumen 0 GB', text)
    assert report['combined_remaining_mb'] is None
    assert report['volume_reason'] == reason


def test_missing_refill_is_unknown_instead_of_assumed_zero():
    report = parse_overview_volume('Verfügbares Gesamtvolumen 0 GB')
    assert not report['refill_display_present']
    assert report['refill_remaining_mb'] is None
    assert report['volume_reason'] == 'refill_card_not_observed'


@pytest.mark.parametrize('card', [
    'Restvolumen 500 MB / 1 GB',
    'Restvolumen 500 MB/1 GB',
    'Restvolumen 500 MB von 1 GB',
    'Verbleibend 500 MB ⁄ 1 GB',
    'Noch verfügbar 500 MB∕1 GB',
    'Restvolumen 500 MB\u00a0/\u00a01 GB',
    'KeinRestvolumen 500 MB',
    'Verbrauchtes Volumen 1 GB Restvolumen 500 MB',
    'Genutztes Volumen 1 GB Restvolumen 500 MB',
])
def test_ambiguous_refill_does_not_verify_balance(card):
    report = parse_overview_volume('Verfügbares Gesamtvolumen 2 GB', card)
    assert report['overview_available_mb'] == 2000
    assert report['refill_remaining_mb'] is None
    assert not report['refill_remaining_verified']
    assert report['combined_remaining_mb'] is None
