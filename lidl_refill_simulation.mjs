/* Offline-Simulation mit virtueller Uhr. Kein Browser, kein Netzwerk. */
const initial = { account: true, tariff: true, refillMB: 960, offer: { mb: 1000, cents: 0, enabled: true } };
const evidence = { account: true, tariff: true, refillMB: 1000, receiptForClick: true };
const valid = n => Number.isFinite(n) && n >= 0 && n <= 1000;
function simulate(before, samples) {
  const events = [];
  if (!(before.account === true && before.tariff === true && valid(before.refillMB)
    && before.refillMB < 1000 && before.offer?.mb === 1000
    && before.offer?.cents === 0 && before.offer?.enabled === true)) return ["SKIP"];
  events.push("WOULD_CLICK");
  const check = samples.find(s => s.second === 20);
  if (!check) return [...events, "UNCONFIRMED"];
  events.push("READ_AT_20S");
  return [...events, check.account === true && check.tariff === true && check.receiptForClick === true
    && valid(check.refillMB) && check.refillMB > before.refillMB ? "CONFIRMED" : "UNCONFIRMED"];
}
const success = { ...evidence, second: 20 };
const cases = [
  ["960 MB, neue Bestätigung, Anstieg", initial, [success], "WOULD_CLICK READ_AT_20S CONFIRMED"],
  ["Kachel voll, Übersicht 0 MB", { ...initial, refillMB: 1000, overviewMB: 0 }, [], "SKIP"],
  ["Unklare Kachel, Übersicht 0 MB", { ...initial, refillMB: null, overviewMB: 0 }, [], "SKIP"],
  ["Andere SIM", { ...initial, account: false }, [], "SKIP"],
  ["Kostenpflichtig", { ...initial, offer: { ...initial.offer, cents: 99 } }, [], "SKIP"],
  ["Button gesperrt", { ...initial, offer: { ...initial.offer, enabled: false } }, [], "SKIP"],
  ["Bestätigung, Stand unverändert", initial, [{ ...success, refillMB: 960 }, success], "WOULD_CLICK READ_AT_20S UNCONFIRMED"],
  ["Anstieg ohne neue passende Bestätigung", initial, [{ ...success, receiptForClick: false }], "WOULD_CLICK READ_AT_20S UNCONFIRMED"],
  ["Nur zu frühe Messung", initial, [{ ...success, second: 19 }], "WOULD_CLICK UNCONFIRMED"],
  ["Sitzung bei Nachkontrolle weg", initial, [{ ...success, account: false }], "WOULD_CLICK READ_AT_20S UNCONFIRMED"],
];
const results = cases.map(([name, before, samples, expected]) => {
  const actual = simulate(before, samples).join(" ");
  if (actual !== expected) throw Error(name + ": " + actual);
  return [name, actual];
});

for (const [name, result] of results) console.log(`${name}: ${result}`);
