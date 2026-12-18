"""Conservative parsing of the observed Lidl overview and separate refill card.

This module reads no network or files. Callers must provide text from unique,
visible elements in an already verified customer account. A fraction without a
remaining/used label is preserved as an observation, never interpreted as an
available balance. The overview's "Gesamtvolumen" is also never added to another
card: its scope must first be verified to avoid counting the same pool twice.
"""

from decimal import Decimal
import math
import re


class VolumeEvidenceError(ValueError):
    """Fixed reason codes only; never include customer text in the exception."""


_NUMBER = r"(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?"
_QUANTITY = rf"(?P<value>{_NUMBER})\s*(?P<unit>GB|MB)"
_OVERVIEW = re.compile(rf"Verfügbares\s+Gesamtvolumen\s*:?\s*{_QUANTITY}", re.I)
_FRACTION = re.compile(
    rf"(?<![\d.,+\-])(?P<numerator>{_NUMBER})\s*(?P<nunit>GB|MB)"
    rf"\s*/\s*(?P<denominator>{_NUMBER})\s*(?P<dunit>GB|MB)(?!\w)",
    re.I,
)
_LABELLED_REFILL = re.compile(
    rf"\b(?:Restvolumen|Verbleibend(?:es\s+Volumen)?|Noch\s+verfügbar)\s*:?\s*{_QUANTITY}"
    r"(?!\w|\s*(?:[/⁄∕]|von\b))",
    re.I,
)


def _normalize(text):
    if not isinstance(text, str):
        raise VolumeEvidenceError('volume_text_invalid')
    return ' '.join(text.split())


def _mb(value, unit):
    amount = Decimal(value.replace('.', '').replace(',', '.'))
    result = amount * (1000 if unit.upper() == 'GB' else 1)
    if not result.is_finite() or not math.isfinite(float(result)):
        raise VolumeEvidenceError('volume_amount_invalid')
    return result


def parse_overview_volume(overview_text, refill_text=None):
    """Return independently evidenced fields, without inventing a total.

``overview_text`` must be exactly the observed labelled balance element, e.g.
``Verfügbares Gesamtvolumen 0 GB``. A whole tariff tile, unlabelled fraction or
an advertising quantity is not a valid replacement. Pass None when the
optional overview is missing or unverified.

``refill_text`` may be the separate visible refill card. For the observed
``1 GB / 1 GB Unlimited Refill 1 GB ...`` its fraction is reported separately
and ``refill_remaining_*`` remains unknown. Even an explicitly labelled refill
balance is not added to a field already labelled Gesamtvolumen.
    """
    available = None
    if overview_text is not None:
        overview = _OVERVIEW.fullmatch(_normalize(overview_text))
        if not overview:
            raise VolumeEvidenceError('overview_available_volume_unverified')
        available = _mb(overview['value'], overview['unit'])
    report = {
        'overview_available_mb': float(available) if available is not None else None,
        'overview_available_gb': float(available / 1000) if available is not None else None,
        'overview_available_verified': available is not None,
        'refill_display_present': bool(refill_text),
        'refill_fraction_numerator_mb': None,
        'refill_fraction_denominator_mb': None,
        'refill_fraction_semantics': 'unverified',
        'refill_remaining_mb': None,
        'refill_remaining_gb': None,
        'refill_remaining_verified': False,
        'combined_remaining_mb': None,
        'combined_remaining_gb': None,
        'combined_remaining_verified': False,
        'combined_below_one_gb': None,
        'volume_reason': 'refill_card_not_observed',
    }
    if not refill_text:
        return report

    refill = _normalize(refill_text)
    fractions = list(_FRACTION.finditer(refill))
    if len(fractions) == 1:
        fraction = fractions[0]
        numerator = _mb(fraction['numerator'], fraction['nunit'])
        denominator = _mb(fraction['denominator'], fraction['dunit'])
        if denominator > 0 and numerator <= denominator:
            report.update(refill_fraction_numerator_mb=float(numerator),
                          refill_fraction_denominator_mb=float(denominator))
        else:
            report['volume_reason'] = 'refill_fraction_invalid'
            return report
    elif len(fractions) > 1:
        report['volume_reason'] = 'refill_fraction_ambiguous'
        return report

    # A used-volume label cannot be turned into remaining volume by subtracting
    # from a nominal offer quantity. Conflicting labels also remain unknown.
    if re.search(r'\b(?:verbraucht(?:es|e|er|en|em)?|Verbrauch|genutzt(?:es|e|er|en|em)?)\b', refill, re.I):
        report['refill_fraction_semantics'] = 'usage_label_present'
        report['volume_reason'] = 'refill_usage_is_not_remaining'
        return report

    labelled = list(_LABELLED_REFILL.finditer(refill))
    if len(labelled) == 1:
        balance = _mb(labelled[0]['value'], labelled[0]['unit'])
        report.update(refill_remaining_mb=float(balance),
                      refill_remaining_gb=float(balance / 1000),
                      refill_remaining_verified=True,
                      volume_reason='combined_scope_unverified')
    elif len(labelled) > 1:
        report['volume_reason'] = 'refill_remaining_ambiguous'
    else:
        report['volume_reason'] = 'refill_fraction_semantics_unverified'
    return report
