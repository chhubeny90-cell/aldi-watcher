# aldi-watcher

Überwachung von Prepaid-Datenvolumen für ALDI TALK und Lidl Connect.
[Sicherheit und ALDI-Zugriffsgrenzen](SECURITY.md) · [Entwicklung und Konfiguration](DEVELOPERS.md)

## Was das Tool macht

Der aktuell genutzte Teil ist der **lokale Lidl-Connect-Watcher** (`lidl_local.py`). Er läuft auf einem Windows-PC als Hintergrunddienst und

- öffnet regelmäßig das Lidl-Connect-Kundenkonto im Browser,
- prüft Rufnummer, Tarif und das angezeigte Datenvolumen,
- erkennt, ob ein **kostenloser 1-GB-Refill** verfügbar ist, und meldet das lokal per Windows-Benachrichtigung,
- schreibt den letzten Stand nach `%LOCALAPPDATA%\LidlWatcher\status.json`.

Standardmäßig bucht der Watcher **nichts**. Eine automatische Nachbuchung ist nur möglich, wenn sie lokal ausdrücklich freigegeben ist (siehe [Konfiguration](#konfiguration)).

> **Hinweis vom 25.11.2026:** Lidl Connect hat mitgeteilt, dass automatische Refills nicht erwünscht sind. Die offizielle FAQ beschreibt das Nachbuchen als manuellen Schritt in App oder Kundenkonto. Empfehlung: den Watcher nur zum Beobachten nutzen und einen gewünschten Refill selbst im Kundenkonto auslösen. Siehe auch [docs/lidl-observe-only.md](docs/lidl-observe-only.md).

Die ALDI-Automatik und der Mail-Workflow sind deaktiviert bzw. pausiert und werden von dieser Anleitung nicht benötigt.

## Installation unter Windows

Voraussetzung: Windows mit PowerShell 5.1 oder neuer, Python 3.10 oder neuer und Git.

1. Repository holen und in den Ordner wechseln:

   ```powershell
   git clone https://github.com/chhubeny90-cell/aldi-watcher.git
   cd aldi-watcher
   ```

2. Virtuelle Umgebung `.venv-lidl` anlegen und Abhängigkeiten installieren (die Installationsskripte erwarten genau diesen Ordnernamen):

   ```powershell
   py -m venv .venv-lidl
   .venv-lidl\Scripts\python.exe -m pip install -r requirements.txt
   .venv-lidl\Scripts\python.exe -m playwright install chromium
   ```

3. Einrichtung und Autostart:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install-lidl-local.ps1
   ```

   Beim ersten Mal öffnet sich ein Browserfenster. Dort einmal manuell im Lidl-Kundenkonto anmelden und den Dialogen folgen (Rufnummer, Tarif und die Anzeigen für Rufnummer, Restvolumen und Tarif auswählen). Die Einrichtung speichert die Angaben in `%LOCALAPPDATA%\LidlWatcher\config.json`.

   Das Skript legt die Verknüpfung `LidlWatcher.lnk` im Windows-Autostart an und startet den Dienst `lidl_local.py --service` versteckt im Hintergrund.

   Ist die Konfiguration schon vorhanden, prüft `install-lidl-local.ps1 -Configured` sie ohne Dialoge.

Die Zugangsdaten für die automatische Neuanmeldung liegen, falls eingerichtet, DPAPI-geschützt in `%LOCALAPPDATA%\LidlWatcher\credentials.dpapi` und sind nur für dasselbe Windows-Benutzerkonto lesbar. Passwörter niemals ins Repository eintragen.

## Konfiguration

Die lokale Konfiguration liegt in `%LOCALAPPDATA%\LidlWatcher\config.json`. Diese Datei gehört nicht ins Repository. Änderungen werden erst nach einem Neustart des Dienstes wirksam.

Beispiel (Platzhalter, keine echten Daten):

```json
{
  "expected_number": "015100000000",
  "expected_tariff": "LIDL Connect Unlimited on Demand S",
  "selectors": { "account": "...", "remaining": "...", "tariff": "...", "offer": "...", "button": "..." },
  "poll_interval_seconds": 300,
  "enable_live_refill": false
}
```

| Einstellung | Bedeutung |
| --- | --- |
| `poll_interval_seconds` | Abstand zwischen zwei Prüfungen in Sekunden. Standard: `300` (5 Minuten). Erlaubt sind 20 bis 86400. Fehlt der Wert oder ist er ungültig, gelten 5 Minuten. Alternativ kann die Umgebungsvariable `LIDL_POLL_INTERVAL_SECONDS` gesetzt werden; `config.json` hat Vorrang. |
| `enable_live_refill` | Nur bei genau `true` darf der Dienst einen kostenlosen 1-GB-Refill selbst auslösen. Standard und Empfehlung: `false` bzw. Eintrag weglassen (siehe Hinweis vom 25.11.2026). |
| `live_refill_number_suffix` | Die letzten vier Ziffern der Rufnummer, für die eine Live-Freigabe gilt. Ohne diesen Wert (oder die Umgebungsvariable `LIDL_LIVE_REFILL_NUMBER_SUFFIX`) bleibt die automatische Nachbuchung gesperrt, auch wenn `enable_live_refill` auf `true` steht. Die Endung muss zur hinterlegten Rufnummer passen; zusätzlich muss der Tarif „Unlimited on Demand S“ sein. |
| `refill_remaining_threshold_mb` | Schwelle für das Restvolumen der Refill-Kachel in MB. Gebucht wird nur, wenn das Restvolumen **streng unter** diesem Wert liegt. Standard: `500`; bei genau 500 MB wird also nicht gebucht. Erlaubt sind Zahlen größer als 0 bis einschließlich 1000 (1 GB = 1000 MB). Ein ungültiger Wert sperrt die Buchung. |

**Hinweis zum Update:** War `enable_live_refill` in einer bestehenden Konfiguration bereits auf `true` gesetzt, bleibt die automatische Nachbuchung nach dem Update gesperrt, bis in `%LOCALAPPDATA%\LidlWatcher\config.json` die passende `live_refill_number_suffix` eingetragen ist (alternativ über die Umgebungsvariable `LIDL_LIVE_REFILL_NUMBER_SUFFIX`). Empfehlung: für den reinen Beobachtungsbetrieb `enable_live_refill` auf `false` setzen.

Der alte Watcher (`main.py` mit `plugins/lidl_connect.py`) nutzt dieselbe lokale Freigabe zusätzlich zu `DRY_RUN=false` und `AUTO_BOOK_ENABLED=true`. Er bucht nur, wenn Anmeldenummer, angezeigtes Konto und Tarif S zur lokalen Konfiguration passen. Fehlt die lokale Konfiguration oder ist sie ungültig, bleibt die Buchung gesperrt; die Beobachtung und der Trockenlauf bleiben möglich.

**Bestätigung ohne Volumenänderung:** Meldet das Portal „Refill erfolgreich ausgeführt“, die Refill-Kachel bleibt aber zum Beispiel bei 0,8 von 1 GB, gilt die Nachbuchung nicht als bestätigt. Ein vom Watcher ausgelöster Versuch wird als unklar gespeichert und nicht wiederholt. Wurde die Bestätigung nur beobachtet, merkt sich der Watcher das in `refill-receipt-hold.json` und löst auch dann keine weitere automatische Nachbuchung aus, wenn die Bestätigung später verschwindet und die Kachel weiter unter 1 GB steht. Die Sperre endet erst, wenn die Kachel 1000 MB anzeigt. `enable_live_refill` bleibt standardmäßig aus.

### Vier Nachweise vor jedem Lidl-Refill

Auch wenn `enable_live_refill` lokal ausdrücklich auf `true` steht, ruft der Watcher vor jedem Klick und bei jedem Start bzw. Neustart des Dienstes `refill_preconditions` auf. Erst wenn alle vier Nachweise erfüllt sind, ist ein Klick möglich:

1. **SIM bzw. Rufnummer:** Das im Portal angezeigte Konto stimmt mit dem konfigurierten Konto überein, und die Rufnummer passt zu `live_refill_number_suffix`.
2. **Restvolumen:** Die Refill-Kachel zeigt ein frisches Restvolumen streng unter `refill_remaining_threshold_mb` (Standard 500 MB).
3. **Angebot:** Das Angebot ist genau 1 GB für 0,00 €. Als kostenlos gilt ein eindeutig angezeigter Nullpreis oder das Wort „kostenlos“. Bei einem Preis über 0 oder einer unklaren Angabe wird nicht geklickt.
4. **Doppelbuchungsschutz:** Das Journal enthält keine laufende oder unklare Buchung (`PENDING`, `UNKNOWN`), und `refill-receipt-hold.json` sperrt nicht. Ein Neustart hebt ungeklärte Buchungen nicht mehr auf, auch nicht mit der früheren Einstellung `acknowledge_unknown_on_restart`.

Fehlt ein Nachweis, bleibt die Buchung gesperrt. Jeder Nachweis wird mit OK oder FEHLT und einem Grund in `refill-preconditions.jsonl` protokolliert. Beim Dienststart, bevor das Portal gelesen wurde, sind die portalabhängigen Nachweise noch nicht erfüllt; bei der ersten Prüfung werden sie erneut geprüft. Der alte Watcher verwendet dieselbe Prüfung. `enable_live_refill` bleibt standardmäßig `false`. Das Prüfintervall ist unverändert: Standard 300 Sekunden, Minimum 20 Sekunden.

**Nach einem Update:** Nach `git pull` muss der Dienst neu gestartet werden, damit die neuen Bedingungen greifen:

```powershell
powershell -ExecutionPolicy Bypass -File .\stop-lidl-local.ps1
powershell -ExecutionPolicy Bypass -File .\install-lidl-local.ps1 -Configured
```

### Weitere Betriebsinformationen

Der Browser wird nur für die Dauer einer Prüfung gestartet und danach wieder geschlossen. Zwischen den Prüfungen läuft kein Browser.

Weitere Dateien im Ordner `%LOCALAPPDATA%\LidlWatcher`:

| Datei | Inhalt |
| --- | --- |
| `status.json` | Ergebnis der letzten Prüfung |
| `cycles.jsonl` | Kurzes Protokoll der Prüfungen |
| `refill-preconditions.jsonl` | Ergebnis jedes der vier Nachweise beim Start, Neustart und vor einem Refill-Klick |
| `last-confirmed-refill.json` | Nachweis des letzten bestätigten Refills |
| `refill-transactions.sqlite` | Journal der Buchungsversuche; unklare Vorgänge sperren weitere Buchungen |
| `refill-receipt-hold.json` | Merkt eine Erfolgsmeldung, nach der die Refill-Kachel nicht auf 1 GB gestiegen ist; sperrt weitere automatische Nachbuchungen |
| `storage-state.json`, `session-storage.json`, `browser-profile\` | Gespeicherte Anmeldesitzung (privat, nicht weitergeben) |

## Starten und Stoppen

Dienst im Hintergrund starten (wie beim Autostart):

```powershell
Start-Process "$PWD\.venv-lidl\Scripts\pythonw.exe" -ArgumentList ('"' + (Join-Path $PWD 'lidl_local.py') + '" --service') -WorkingDirectory $PWD -WindowStyle Hidden
```

Einmalige Prüfung ohne Buchung, mit sichtbarer Ausgabe:

```powershell
.venv-lidl\Scripts\python.exe lidl_local.py --service --once
```

Stoppen und Autostart-Verknüpfung entfernen:

```powershell
powershell -ExecutionPolicy Bypass -File .\stop-lidl-local.ps1
```

Achtung: `stop-lidl-local.ps1` löscht auch `LidlWatcher.lnk`. Soll der Watcher beim nächsten Anmelden wieder starten, danach `install-lidl-local.ps1 -Configured` ausführen.

Es läuft immer nur ein Watcher gleichzeitig; ein zweiter Start wird durch eine Sperrdatei verhindert.

## Deinstallation

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall-lidl-local.ps1
```

Das Skript beendet den Watcher dieses Repositorys, auch wenn er mit relativem Pfad gestartet wurde, und entfernt `LidlWatcher.lnk` aus dem Autostart. Prozesse anderer Kopien bleiben unberührt. Kann ein Prozess nicht eindeutig zugeordnet werden, wird dieser nicht beendet; die Deinstallation bricht dann ab, bevor sie etwas ändert. Stoppen und Deinstallieren benötigen dafür gemeinsam `lidl-local-processes.ps1` im selben Ordner. Danach fragt es, ob `%LOCALAPPDATA%\LidlWatcher` (Konfiguration, Sitzung, Journal) gelöscht werden soll. Ohne Rückfrage: `-RemoveData` löscht den Ordner, `-KeepData` behält ihn. Der Repository-Ordner und `.venv-lidl` bleiben erhalten und können anschließend von Hand gelöscht werden.

## Tests

```powershell
.venv-lidl\Scripts\python.exe -m pytest -q
```

Die Tests laufen offline und greifen nicht auf Lidl- oder ALDI-Seiten zu. Für die Browser-Tests muss Chromium installiert sein (`playwright install chromium`).
