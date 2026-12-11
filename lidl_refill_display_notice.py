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

if __name__ == "__main__":
    terms="Erster Refill automatisch, sobald dein Datenvolumen aufgebraucht ist. Danach immer kostenlos aufladbar. Refill aktivieren"
    t="Unlimited on Demand S"
    b="Refill aktivieren"
    cases=[
    ("0,99 GB / 1 GB Unlimited Refill 0,99 GB "+terms,t,True,(990.0,True,"free_one_gb_button_available")),
    ("1 GB / 1 GB Unlimited Refill 1 GB "+terms,t,True,(1000.0,False,"refill_full")),
    ("0,99 GB / 1 GB Unlimited Refill 0,96 GB "+terms,t,True,(None,False,"refill_threshold_not_confirmed")),
    ("0 GB / 25 GB Verfügbares Gesamtvolumen 0 GB "+terms,t,True,(None,False,"refill_threshold_not_confirmed")),
    ("0,99 GB / 1 GB Unlimited Refill 0,99 GB "+terms+" 1,99 EUR",t,True,(990.0,False,"paid_option")),
    ("0,99 GB / 1 GB Unlimited Refill 0,99 GB "+terms,t,False,(990.0,False,"button_disabled")),
    ("0,99 GB / 1 GB Unlimited Refill 0,99 GB "+terms,"Anderer Tarif",True,(990.0,False,"active_tariff_unverified")),
    ("990 MB / 1000 MB Unlimited Refill 990 MB Refill aktivieren",t,True,(990.0,False,"price_unverified")),
    ]
    for card,tariff,is_enabled,expected in cases:
        assert refill_notice_from_card(tariff,card,b,is_enabled) == expected
    print("8 read-only tests passed")
