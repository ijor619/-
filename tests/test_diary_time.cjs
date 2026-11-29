/* Run with: node --test tests/test_diary_time.cjs */
const test = require("node:test");
const assert = require("node:assert/strict");
const time = require("../miniapp/time-utils.js");

test("round-trip exactly preserves Moscow wall-clock time", () => {
  const values = [
    ["2026-11-29", "21", "47"],
    ["2026-03-29", "02", "30"],
    ["2027-01-01", "00", "00"],
    ["2026-12-31", "23", "59"],
  ];
  for (const [date, hour, minute] of values) {
    const saved = time.fromMskParts(date, hour, minute);
    assert.deepEqual(time.toMskParts(saved), { date, hour, minute });
  }
});
test("Moscow time is UTC+3 regardless of client timezone", () => {
  assert.equal(time.fromMskParts("2026-11-29", "21", "47"), Date.UTC(2026,10,29,18,47)/1000);
  assert.deepEqual(time.toMskParts(Date.UTC(2026,10,29,18,47)/1000),
    {date:"2026-11-29",hour:"21",minute:"47"});
});
test("quick adjustment crosses date boundary correctly", () => {
  assert.deepEqual(time.shiftMinutes("2026-11-29","23","58",5),
    {date:"2026-11-30",hour:"00",minute:"03"});
  assert.deepEqual(time.shiftMinutes("2026-11-29","00","02",-5),
    {date:"2026-11-28",hour:"23",minute:"57"});
});
test("blank and invalid date/time are rejected without silently saving", () => {
  assert.equal(time.fromMskParts("","",""), null);
  assert.equal(time.toMskParts(null), null);
  assert.throws(()=>time.fromMskParts("2026-11-29","","47"));
  assert.throws(()=>time.fromMskParts("2026-11-29","21",""));
  assert.throws(()=>time.fromMskParts("2026-02-30","21","45"));
  assert.throws(()=>time.fromMskParts("2026-11-29","24","00"));
  assert.throws(()=>time.fromMskParts("2026-11-29","12","60"));
});
