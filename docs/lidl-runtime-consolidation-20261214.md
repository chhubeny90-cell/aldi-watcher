# Lidl runtime consolidation, 14 December 2026

The existing booking-enabled watcher on Schleppi is the operational baseline.
Its last retained confirmed refill was 720 MB to 1,000 MB on 13 December at
23:21 MEZ, with a fresh provider receipt. This is historical evidence, not a
new refill by this change. ALDI TALK is outside this change.

## Compared sources

| Source | Result incorporated |
| --- | --- |
| `main` at `dc39e8d` | Current repository base and provider-free hosted workflow; no hosted Lidl login |
| Local running `lidl_local.py`, booking adapter, preview and Windows journal | Preserve local authorization, exact account/tariff checks, single-instance lock, persistent receipt/transaction evidence and restart task |
| `fix/lidl-volume-threshold-1000mb` at `adbe8e3` | Strict decimal comparison: 999.9 MB qualifies, 1,000 MB does not; a bare amount requires the available-total article label |
| `lidl-observe-live-20261211` at `71ae6b4` | Historical selector/live-run evidence only; do not restore hosted login or replace the private local configuration with defaults |
| `lidl-post-refill-check-20261211` at `da90c06` | Separate overview/refill displays, field diagnosis, read-only post-refill evaluator and offline simulation |
| `fix/lidl-live-field-diagnostics` at `56a734f` | Field-specific errors with no customer page data in logs |
| `maintenance/lidl-observe-safety-20261208` at `91e5d3b` | Keep preflight separate from actual live account/tariff/volume evidence |
| `feature/lidl-manual-refill-handoff-20261126` at `e843dc2` | Preserve conditional manual handoff in the read-only CLI, independent of explicitly authorized local booking |
| `feature/lidl-free-refill-availability` at `f57f10f` and `fix/lidl-below-1gb-default-20261106` at `baec679` | Compared older plugin policies; their implicit/plugin booking paths are not activated. Reuse the current exact free-offer policy rather than restoring divergent historical drivers |

This is a source consolidation on a review branch, not a merge of old branches
into main or a deletion of their history. Existing non-runtime diagnostics remain
available; only one configured local service is active. The two observed Python
processes are its virtual-environment parent and interpreter child.

## Authorized operation

- The existing private `enable_live_refill` remains enabled for SIM ending 9349,
  with exact full-number verification in the official portal and the S tariff.
- Target cycle: 20 seconds for healthy reads and portal errors. One navigation
  per cycle, no overlapping checks and no second immediate reload. Slow network,
  login or provider confirmation can make a cycle longer; no availability promise.
- Read the refill card independently of `Verfügbares Gesamtvolumen`. A 0-GB
  overview alongside a full 1-GB refill must not trigger another booking.
- Book only a unique visible enabled button inside the verified free 1-GB offer.
  The observed accessible name is `Datenvolumen per Refill wieder auffüllen`.
  `Datenvolumen dazubuchen` is not that button.
- Journal before clicking. A current unclear outcome is not automatically replayed
  in the same service lifetime. A restart may acknowledge earlier attempts under
  the owner's explicit policy (`acknowledge_unknown_on_restart`). Keep the original
  UNKNOWN and timestamps; audit an abandoned PENDING before changing it to UNKNOWN.
  Do not invent SUCCESS, delete history or affect another SIM or ALDI.
- Credential/session state stays on Schleppi. No secrets, full phone numbers or
  reusable session data belong in GitHub or this report.

Windows account locking and acknowledgement support are isolated in
`lidl_local_database.py`; the shared `core/database.py` and ALDI workflows remain
unchanged. Deployment retains source rollback copies and private config/journal
backups. Only the same local watcher service is restarted, not Windows.

## UI mapping: the free 1 GB Refill button

- In the Lidl Connect overview, the target is **„Refill aktivieren“** inside the
  **„Unlimited Refill“** card. A portal variant displayed the accessible name
  **„Datenvolumen per Refill wieder auffüllen“**. Do not select by blue color
  or screen position.
- On 16 December, the local configuration used
  `app-consumptions-refill-v2 section > div:nth-of-type(1)` for the offer and
  `:scope > button` within it. These are observed selectors, not a guarantee
  about future portal layouts. An ambiguous, hidden or disabled match is not a
  booking target. **„Guthaben aufladen“**, **„Datenvolumen dazubuchen“** and
  **„Stornieren“** are not substitutes.
- Visibility does not imply eligibility. Preserve verified account and tariff,
  an unambiguous active free **1 GB** offer, and a Refill-card balance strictly
  below **1,000 MB**. Do not use the general volume overview or bypass an
  unresolved or concurrent attempt. Count success only with a fresh provider
  receipt and matching post-booking evidence.
- At 02:18 MEZ on 16 December the Watcher read **1,000 / 1,000 MB** and recorded
  `refill_full`. This confirms card recognition, not live button activation
  or a new successful booking.

## Notifications

The watcher emits a local Windows notice and a private `data-warning.json` on a
transition to portal failure, zero displayed refill or unconfirmed booking. It
does not send an email or claim delivery to the iPhone. No external credentials
are needed for this local notice.

Targeted Gmail searches included Spam/Trash: no consumption-warning email was
found; the recent Lidl service emails found were in Inbox. Initial searches for
Lidl-owned sender domains missed the actual Vodafone service sender, so the
search was broadened before drawing that conclusion. No mailbox messages changed.
This is not a complete historical mail audit, proof of sender settings, or an
inspection of iOS notification, blocked-sender or unknown-sender settings.

## Verification

Follow-up on 14 December at 16:58 MEZ: the existing local source additionally
waits for the asynchronously mounted login/account view before checking login,
and writes an allowlisted, size-bounded cycle log. These running changes are
preserved and synchronized here without replacing or restarting the service.
The saved receipt from 07:23:30–07:23:33 MEZ records 930 MB to 1,000 MB,
a fresh provider receipt and SUCCESS in the journal for the configured Lidl
account. This verifies one local booking after deployment, not a hosted run or
continuous availability. Later reads again show a portal error and missing
tariff data. A later old UNKNOWN is acknowledged under the owner's existing
release policy, preserving its history rather than inventing SUCCESS.

- Linux full suite: 1,978 passed, 3 skipped, 12 subtests passed.
- Focused Lidl Linux suite: 159 passed, 2 platform-specific skips.
- Windows staged suite: 120 passed in total, including DPAPI and cross-process
  locking. Two workflow-fixture checks were rerun successfully after adding the
  missing workflow file to the staging directory; no runtime test failure.
- Read-only post-refill evaluator: 10 built-in checks passed; offline JavaScript
  simulation also passed.
- These are code checks, not a successful live refill or live-provider GitHub run.
  Live deployment evidence is recorded separately in the existing knowledge hub.
