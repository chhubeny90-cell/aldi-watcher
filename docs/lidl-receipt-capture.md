# Lidl refill confirmation

The December 15 refill attempt was journaled before its click and ended UNKNOWN
with `confirmation_not_verified`. Subsequent authenticated reads showed the refill
tile change from 0 to 1,000 MB. The available-total overview still showed 0 MB.
No retained official receipt establishes that attempt as SUCCESS; a balance
increase alone must not rewrite its journal state.

The former confirmation loop first inspected the notification after awaiting the
click, then polled every half second. Offline browser fixtures reproduce a missed
30-ms success message with that approach. This demonstrates a timing gap, not
proof of which notification the historical live attempt displayed.

The booking path now installs a DOM observer under the account lock after its
PENDING journal reservation, before the click. It activates only on the reserved
button's trusted browser click. It retains the exact observed official message
`Refill erfolgreich ausgeführt` from the unique visible `#notification-box`,
including a message that disappears before the next poll. Existing, hidden,
unrelated and pre-click messages cannot establish success. A captured portal error
prevents confirmation. Navigation invalidates capture rather than inventing proof.

Success still requires a verified account, matching tariff, and full 1,000/1,000-MB
refill tile in addition to the fresh receipt. `last-refill-attempt.json` preserves
the reservation, capture method, click completion, receipt timestamp when seen,
and final outcome; `last-confirmed-refill.json` remains reserved for SUCCESS.
UNKNOWN outcomes are never retried during the service lifetime. The existing
explicit owner restart acknowledgement policy remains unchanged and retains the
original UNKNOWN history. A full refill tile prevents another click even when
the separate overview shows zero.

Validation: the Lidl suite passed 247 tests on Linux (one platform-specific skip),
and the 14 new/affected booking and receipt tests passed on Windows. The tests
use local HTML fixtures, not a provider booking. Deployment backs up code, config,
status and the journal on Schleppi before restarting the single existing service.
