import assert from "node:assert/strict";
import { test } from "node:test";
import {
  VERKLIG_RMAX_CELLER,
  VERKLIG_SIDA,
  VERKLIG_STICKPROV,
  stickprovsceller,
  syntetisktOmrade,
} from "./verkligStorlek.ts";

test("området i verklig storlek: 3 511 876 celler, mark 10–35 m, hus 6–42 m, alltid samma", () => {
  assert.equal(VERKLIG_SIDA * VERKLIG_SIDA, 3_511_876);
  assert.equal(VERKLIG_RMAX_CELLER, 686);
  const a = syntetisktOmrade(400);
  const b = syntetisktOmrade(400);
  assert.deepEqual(a, b);
  let min = Infinity;
  let max = -Infinity;
  for (const v of a) {
    assert.ok(Number.isFinite(v));
    min = Math.min(min, v);
    max = Math.max(max, v);
  }
  assert.ok(min >= 5 && min < 15, `min ${min}`);
  assert.ok(max > 40 && max < 85, `max ${max}`);
  // Gatan (rad 0–5) är mark, inte tak.
  assert.ok((a[2 * 400 + 2] as number) < 20);
});

test("stickprovet är spritt, unikt och detsamma varje gång", () => {
  const c = stickprovsceller(VERKLIG_SIDA, VERKLIG_SIDA);
  assert.equal(c.length, VERKLIG_STICKPROV);
  assert.equal(new Set(c).size, c.length);
  assert.deepEqual(c, stickprovsceller(VERKLIG_SIDA, VERKLIG_SIDA));
  assert.ok((c[0] as number) < VERKLIG_SIDA * VERKLIG_SIDA * 0.1);
  assert.ok((c[c.length - 1] as number) > VERKLIG_SIDA * VERKLIG_SIDA * 0.9);
  assert.equal(stickprovsceller(3, 3, 50).length, 9);
});
