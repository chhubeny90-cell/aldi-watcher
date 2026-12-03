"""Offline-only acceptance runner for synthetic ALDI/Lidl refill decisions.

Run from repository root: python -m scripts.refill_offline --input ... --report ...
The runner has no provider, account, notification or production-journal adapter.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import tempfile

from core.completion_contract import CompletionEvidence, classify_completion
from core.database import ACTIVE_RECHARGE_STATUSES


PROVIDERS = {"ALDI_TALK", "LIDL_CONNECT"}
CHECKS = (
    "synthetic_identity", "event_replay", "remaining_volume", "offer_fields",
    "unique_free_offer", "previous_bookings", "synthetic_completion_receipt",
)
LIMITS = [
    "Nur künstliche Daten und ein künstlicher Abschlussbeleg, keine Anbieterbestätigung.",
    "Kein Login, kein Provider- oder Mailzugriff, kein Klick und keine echte Buchung.",
    "Replay-Sperre im privaten Testjournal dieses Durchlaufs, einschließlich erneut geöffneter Datenbankverbindung.",
    "Ein neuer, bewusst gestarteter Testlauf nutzt ein neues Testjournal. Kein produktionsübergreifender Schutz.",
]


def synthetic_id(value, prefix):
    return isinstance(value, str) and re.fullmatch(prefix + r"[A-Z0-9-]{1,48}", value) is not None


def number(value):
    if type(value) not in (str, int, float) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", str(value)):
        return None
    return Decimal(str(value))


def unique_json_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"Widersprüchliche oder wiederholte JSON-Eigenschaft: {key}")
        out[key] = value
    return out


def evaluate(event, journal_path):
    checks = dict.fromkeys(CHECKS, "NOT_CHECKED")

    def result(code, check=None, message=None, action=None):
        if check:
            checks[check] = "BLOCKED"
        return {
            "simulation_only": True, "checks": dict(checks), "reason_code": code,
            "reason": message, "decision": "ZULÄSSIG" if action else "BLOCKIERT",
            "simulated_action": action, "live_booking_performed": False,
        }

    if not isinstance(event, dict):
        return result("invalid_identity", "synthetic_identity", "Testereignis fehlt oder ist ungültig.")
    provider, sim, event_id = (event.get(k) for k in ("provider", "sim_id", "event_id"))
    if (
        event.get("synthetic") is not True or not isinstance(provider, str)
        or provider not in PROVIDERS or not synthetic_id(sim, "SIM-")
        or not synthetic_id(event_id, "EVT-")
    ):
        return result("invalid_identity", "synthetic_identity", "Künstliches Ereignis, Anbieter oder SIM fehlt bzw. ist ungültig.")
    checks["synthetic_identity"] = "PASS"

    with closing(sqlite3.connect(journal_path)) as db, db:
        claimed = db.execute(
            "INSERT INTO offline_processed (event_id) VALUES (?) ON CONFLICT(event_id) DO NOTHING",
            (event_id,),
        ).rowcount
    if claimed != 1:
        return result("already_processed", "event_replay", "Ereignis-ID wurde in diesem Testjournal bereits verarbeitet.")
    checks["event_replay"] = "PASS"

    remaining = number(event.get("remaining_mb"))
    if remaining is None or remaining >= 1024:
        return result("remaining_not_below_1024" if remaining is not None else "invalid_remaining",
                      "remaining_volume", "Restvolumen muss eindeutig und strikt unter 1024 MB liegen.")
    checks["remaining_volume"] = "PASS"

    offers, eligible, ids = event.get("offers"), [], set()
    if not isinstance(offers, list) or not offers:
        return result("missing_offers", "offer_fields", "Es fehlt eine eindeutige Angebotsliste.")
    for offer in offers:
        if not isinstance(offer, dict) or not synthetic_id(offer.get("offer_id"), "OFFER-"):
            return result("invalid_offer", "offer_fields", "Mindestens ein Angebot ist nicht eindeutig gekennzeichnet.")
        offer_id = offer["offer_id"]
        if offer_id in ids:
            return result("contradictory_offer_id", "offer_fields", "Dieselbe Angebots-ID kommt mehrfach vor.")
        ids.add(offer_id)
        if offer.get("sim_id") != sim or offer.get("provider") != provider:
            return result("offer_binding_mismatch", "offer_fields", "Das Angebot ist nicht der richtigen SIM und dem richtigen Anbieter zugeordnet.")
        unit, volume = offer.get("unit"), number(offer.get("volume"))
        if unit not in ("GB", "MB") or volume is None or volume <= 0:
            return result("invalid_offer_volume", "offer_fields", "Die Angebotsmenge oder Einheit ist nicht eindeutig.")
        price = number(offer.get("price"))
        if offer.get("currency") != "EUR" or price is None:
            return result("missing_or_invalid_price", "offer_fields", "Ein ausdrücklicher gültiger EUR-Preis fehlt.")
        if price == 0 and ((unit == "GB" and volume == 1) or (unit == "MB" and volume == 1024)):
            eligible.append(offer_id)
    checks["offer_fields"] = "PASS"
    if len(eligible) != 1:
        return result("ambiguous_free_offer" if eligible else "no_free_offer", "unique_free_offer",
                      "Genau ein kostenloses Angebot über 1 GB bzw. 1024 MB ist erforderlich.")
    checks["unique_free_offer"] = "PASS"

    previous = event.get("previous_statuses")
    if not isinstance(previous, list) or any(
        status not in (*ACTIVE_RECHARGE_STATUSES, "SUCCESS", "FAILED") for status in previous
    ):
        return result("invalid_previous_statuses", "previous_bookings", "Die frühere Buchungslage ist nicht eindeutig.")
    if any(status in ACTIVE_RECHARGE_STATUSES for status in previous):
        return result("previous_booking_unresolved", "previous_bookings", "Eine frühere Buchung ist PENDING oder UNKNOWN.")
    checks["previous_bookings"] = "PASS"

    receipt = event.get("receipt")
    op = event.get("operation_id")
    if not isinstance(receipt, dict) or receipt.get("synthetic") is not True:
        return result("missing_synthetic_receipt", "synthetic_completion_receipt",
                      "Kein künstlicher Abschlussbeleg; Klick, Bestätigungsseite und Volumenzuwachs werden nicht gewertet.")
    evidence = CompletionEvidence(
        account_binding_verified=receipt.get("sim_id") == sim and receipt.get("provider") == provider,
        offer_binding_verified=receipt.get("offer_id") == eligible[0],
        provider_operation_bound=synthetic_id(op, "OP-") and receipt.get("operation_id") == op
        and receipt.get("event_id") == event_id,
        provider_terminal_status=receipt.get("terminal_status"),
    )
    if classify_completion(evidence) != "SUCCESS":
        return result("invalid_completion_binding", "synthetic_completion_receipt",
                      "Der künstliche Beleg ist nicht eindeutig an SIM, Angebot und Vorgang gebunden oder nicht abgeschlossen.")
    checks["synthetic_completion_receipt"] = "PASS"
    return result("simulation_allowed", message="Alle Voraussetzungen sind mit künstlichen Daten erfüllt.",
                  action={"kind": "SIMULATED_REFILL", "offer_id": eligible[0], "event_id": event_id,
                          "sim_id": sim, "volume_mb": 1024, "price_eur": "0.00"})


def run_suite(suite):
    if not isinstance(suite, dict) or suite.get("synthetic") is not True or not suite.get("cases"):
        raise ValueError("Keine gekennzeichnete künstliche Testsuite.")
    results = []
    with tempfile.NamedTemporaryFile(prefix="refill-offline-", suffix=".sqlite3") as journal:
        with closing(sqlite3.connect(journal.name)) as db, db:
            db.execute("CREATE TABLE offline_processed (event_id TEXT PRIMARY KEY NOT NULL)")
        for case in suite["cases"]:
            if not case.get("attempts"):
                raise ValueError("Testfall ohne Prüfschritt.")
            attempts = []
            for item in case["attempts"]:
                expected = item["expected"]
                actual = evaluate(item["event"], journal.name)
                matches = (actual["decision"], actual["reason_code"], actual["simulated_action"] is not None) == (
                    expected["decision"], expected["reason_code"], expected["simulated_action"]
                )
                attempts.append({"input": item["event"], "expected": expected, "actual": actual,
                                 "executed": True, "passed": matches})
            results.append({"case": case["case"], "description": case["description"],
                            "executed": True, "passed": all(x["passed"] for x in attempts),
                            "attempts": attempts})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--base-commit", required=True, help="SHA des lokal geprüften Basiskommits")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.base_commit):
        parser.error("--base-commit benötigt den vollständigen SHA.")
    raw = args.input.read_bytes()
    suite = json.loads(raw, object_pairs_hook=unique_json_object)
    with args.report.open("x", encoding="utf-8") as output:
        results = run_suite(suite)
        passed = sum(case["passed"] for case in results)
        report = {"mode": "OFFLINE_SIMULATION", "live_use_verified": False,
                  "base_commit": args.base_commit, "completed_at_utc": datetime.now(timezone.utc).isoformat(),
                  "fixture_sha256": hashlib.sha256(raw).hexdigest(),
                  "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  "summary": {"executed": len(results), "passed": passed, "failed": len(results) - passed},
                  "limits": LIMITS, "results": results}
        json.dump(report, output, ensure_ascii=False, indent=2, allow_nan=False)
        output.write("\n")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
