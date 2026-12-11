"""Evaluate the result of one MANUAL Lidl refill. This module cannot book."""
from asyncio import sleep
from dataclasses import dataclass
from decimal import Decimal
from time import monotonic

CHECK_DELAY_SECONDS = 20

@dataclass(frozen=True)
class Snapshot:
    observed_at: float  # from the same monotonic clock as clicked_at
    account_verified: bool
    refill_mb: Decimal | None  # verified remaining balance in Unlimited Refill only
    fresh_receipt_at: float | None = None  # newly appeared receipt, bound to this click

def valid_mb(value):
    return isinstance(value, Decimal) and value.is_finite() and 0 <= value <= 1000

def evaluate(before: Snapshot, clicked_at: float, after: Snapshot) -> str:
    if not (before.observed_at <= clicked_at and after.observed_at >= clicked_at + CHECK_DELAY_SECONDS):
        return "UNCONFIRMED"
    if not (before.account_verified and after.account_verified):
        return "UNCONFIRMED"
    if not (valid_mb(before.refill_mb) and valid_mb(after.refill_mb)):
        return "UNCONFIRMED"
    if after.fresh_receipt_at is None or not clicked_at < after.fresh_receipt_at <= after.observed_at:
        return "UNCONFIRMED"
    return "CONFIRMED" if after.refill_mb > before.refill_mb else "UNCONFIRMED"

async def check_manual_refill(before, clicked_at, read_snapshot, clock=monotonic, wait=sleep):
    """Reuse the authorized page; read_snapshot must be read-only and use clock."""
    await wait(max(0, clicked_at + CHECK_DELAY_SECONDS - clock()))
    try:
        after = await read_snapshot()
    except (TimeoutError, ConnectionError):
        return "UNCONFIRMED"
    return evaluate(before, clicked_at, after)

if __name__ == "__main__":
    from asyncio import run
    D = Decimal
    base = Snapshot(5, True, D("470"))
    full = Snapshot(5, True, D("1000"))
    cases = (
        (base, Snapshot(30, True, D("1000"), 12), "CONFIRMED"),
        (base, Snapshot(29.9, True, D("1000"), 12), "UNCONFIRMED"),
        (base, Snapshot(30, True, D("1000"), 9), "UNCONFIRMED"),
        (base, Snapshot(30, True, D("1000")), "UNCONFIRMED"),
        (base, Snapshot(30, True, None, 12), "UNCONFIRMED"),
        (base, Snapshot(30, False, D("1000"), 12), "UNCONFIRMED"),
        (full, Snapshot(30, True, D("1000"), 12), "UNCONFIRMED"),
        (base, Snapshot(30, True, D("NaN"), 12), "UNCONFIRMED"),
    )
    for before, after, expected in cases:
        assert evaluate(before, 10, after) == expected
    steps = []
    async def wait(seconds): steps.append(("wait", seconds))
    async def read(): 
        steps.append(("read", None))
        return cases[0][1]
    assert run(check_manual_refill(base, 10, read, lambda: 10, wait)) == "CONFIRMED"
    assert steps == [("wait", 20), ("read", None)]
    async def timeout(): raise TimeoutError
    assert run(check_manual_refill(base, 10, timeout, lambda: 10, wait)) == "UNCONFIRMED"
    print("10 checks passed")
