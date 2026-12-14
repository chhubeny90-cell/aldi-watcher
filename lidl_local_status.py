"""Read-only local Lidl status display. No browser, login or transaction access."""
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def stamp(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else None
    except ValueError:
        return None


def amount(value):
    if type(value) in (float, int) and 0 <= value < math.inf:
        number = int(value) if value == int(value) else value
        return f"{number:,} MB".translate(str.maketrans(",.", ".,"))
    return "unbekannt"


def report(folder, now):
    s = read(folder / "status.json")
    receipt = read(folder / "last-confirmed-refill.json")
    dt = stamp(s.get("checked_at"))
    booked = stamp(receipt.get("observed_at"))
    lines = []
    if (booked and booked <= now and receipt.get("fresh_provider_receipt") is True
            and receipt.get("refill_after_mb") == 1000):
        lines.append("Letzter Refill mit Beleg: " + booked.astimezone().strftime("%d.%m.%Y %H:%M"))
    if not dt or not 0 <= (now - dt).total_seconds() <= 90:
        return "\n".join(["Keine aktuelle Messung (fehlt, ungültig oder älter als 90 s)."] + lines)
    lines.insert(0, "Prüfung: " + dt.astimezone().strftime("%d.%m.%Y %H:%M:%S"))
    if s.get("booking_blocker"):
        lines.append("Buchung gesperrt: letzte Transaktion prüfen.")
    if (s.get("status") != "OBSERVING" or s.get("account_verified") is not True
            or s.get("tariff_matches") is not True or s.get("booking_preview") == "portal_error"):
        return "\n".join(lines + ["Portal, SIM oder Tarif nicht sicher geprüft."])
    tile = s.get("refill_tile_display_mb")
    valid = (type(tile) in (float, int) and 0 <= tile <= 1000
             and tile == s.get("refill_fraction_numerator_mb")
             and s.get("refill_fraction_denominator_mb") == 1000)
    if valid:
        state = "voll" if tile == 1000 else "unter der Schwelle"
        lines.insert(0, f"Refill: {amount(tile)} von 1.000 MB · {state}")
    else:
        lines.insert(0, "Refill-Stand nicht eindeutig")
    lines.append("Automatik: " + ("aktiv" if s.get("booking_enabled") is True else "nicht aktiv"))
    lines.append("Übersicht: " + amount(s.get("overview_available_mb")
                                        if s.get("overview_available_verified") is True else None))

    lines.append("Nutzbares Gesamtvolumen: " + amount(s.get("combined_remaining_mb")
                                                     if s.get("combined_remaining_verified") is True else None))
    if s.get("booking_performed") is True and s.get("booking_result") == "success":
        lines.append("Kostenloser Refill bestätigt.")
    elif (valid and tile < 1000 and s.get("booking_enabled") is True
          and s.get("booking_ready") is True and not s.get("booking_blocker")):
        lines.append("Refill bereit. Bestätigung steht noch aus.")
    elif valid and tile == 1000:
        lines.append("Keine Nachbuchung erforderlich.")
    elif valid and not s.get("booking_blocker") and s.get("booking_enabled") is True:
        lines.append("Warte auf ein bestätigtes kostenloses Angebot.")
    else:
        lines.append("Keine bestätigte Buchung in dieser Prüfung.")
    return "\n".join(lines)


if __name__ == "__main__":
    folder = Path(os.environ["LOCALAPPDATA"]) / "LidlWatcher"
    if "--once" in sys.argv:
        print(report(folder, datetime.now(timezone.utc)))
    else:
        import tkinter as tk
        root = tk.Tk()
        root.title("Lidl Watcher – Status")
        label = tk.Label(root, justify="left", font=("Segoe UI", 13), padx=22, pady=20,
                         bg="#181a1b", fg="#edf4f7")
        label.pack(fill="both", expand=True)

        def refresh():
            view = report(folder, datetime.now(timezone.utc))
            if label.cget("text") != view:
                label.configure(text=view)
            root.after(5000, refresh)

        refresh()
        root.mainloop()
