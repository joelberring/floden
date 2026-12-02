import assert from "node:assert/strict";
import { test } from "node:test";
import { breKlassEtikett, filtreraFasadPunkter, hamtaVaningar } from "./fasad-filter.ts";

test("hamtaVaningar returnerar sorterade unika våningsnummer", () => {
  const vaning = Uint16Array.from([3, 1, 2, 1, 3, 0]);
  assert.deepEqual(hamtaVaningar(vaning), [1, 2, 3]);
});

test("filtreraFasadPunkter behåller 1:1 urvalsmappning för raycast", () => {
  const pos = Float32Array.from([
    1, 1.5, -2,
    3, 4.5, -4,
    5, 1.5, -6,
    7, 7.5, -8,
  ]);
  const vaning = Uint16Array.from([1, 2, 1, 3]);
  const vsc = Float32Array.from([12.0, 22.0, 14.5, 31.0]);

  const alla = filtreraFasadPunkter(pos, vaning, vsc, null);
  assert.deepEqual(Array.from(alla.urval), [0, 1, 2, 3]);
  assert.equal(alla.varden.length, 4);

  const plan1 = filtreraFasadPunkter(pos, vaning, vsc, 1);
  assert.deepEqual(Array.from(plan1.urval), [0, 2]);
  assert.deepEqual(Array.from(plan1.varden), [12.0, 14.5]);
  assert.deepEqual(Array.from(plan1.pos), [1, 1.5, -2, 5, 1.5, -6]);

  const plan2 = filtreraFasadPunkter(pos, vaning, vsc, 2);
  assert.deepEqual(Array.from(plan2.urval), [1]);
  assert.deepEqual(Array.from(plan2.varden), [22.0]);
});

test("breKlassEtikett följer BRE 209-gränserna", () => {
  assert.match(breKlassEtikett(27.0), /Grön/);
  assert.match(breKlassEtikett(26.9), /Gul/);
  assert.match(breKlassEtikett(15.0), /Gul/);
  assert.match(breKlassEtikett(14.9), /Orange/);
  assert.match(breKlassEtikett(5.0), /Orange/);
  assert.match(breKlassEtikett(4.9), /Röd/);
});
