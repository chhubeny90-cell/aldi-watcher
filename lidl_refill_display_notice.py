"""Read the Lidl Refill tile without confusing the balance with the offer."""
import re
from decimal import Decimal
from core.lidl_refill import assess_refill

_QUANTITY = r"(\d+(?:[,.]\d+)?)\s*(GB|MB)"
_CARD = re.compile(
    rf"^{_QUANTITY}\s*/\s*{_QUANTITY}\s+Unlimited Refill\s+{_QUANTITY}(?:\s+(.*))?$",
    re.I,
)

def _mb(n, unit):
    return Decimal(n.replace(",", ".")) * (1000 if unit.upper() == "GB" else 1)

def refill_notice_from_card(tariff, text, button_text, enabled):
    """Call only for the unique visible Refill tile of the verified account."""
    match = _CARD.fullmatch(" ".join(text.split()))
    if match is None:
        return None, False, "refill_threshold_not_confirmed"
    left_n, left_u, size_n, size_u, label_n, label_u, terms = match.groups()
    displayed, size, repeated = _mb(left_n, left_u), _mb(size_n, size_u), _mb(label_n, label_u)
    if size != 1000 or not 0 <= displayed <= size or displayed != repeated:
        return None, False, "refill_threshold_not_confirmed"
    if displayed == size:
        return float(displayed), False, "refill_full"
    offer = "Unlimited Refill 1 GB " + (terms or "")
    decision = assess_refill(tariff, offer, button_text, enabled)
    return float(displayed), decision["refill_eligible"], decision["refill_reason"]
