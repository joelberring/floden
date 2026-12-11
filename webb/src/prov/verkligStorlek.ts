/*
 * Provet i verklig storlek på `#/prov/webgpu`: ett påhittat område på 1 874 × 1 874 m med 1 m-celler
 * (3 511 876 celler, samma cellantal som `bench/verklig_storlek` och serverns nekade soljobb), byggt
 * här i klienten. Inga projektdata och inget nytt API: solbanan tas från provfallet
 * `dagsljus-kvarter300`. Rena funktioner, testbara med `node --test`.
 *
 * Det finns inget serverfacit för den här storleken (servern behöver minuter). Avvikelsen mäts i
 * stället i ett stickprov av celler mot samma algoritm i f64 på processorn (`dagsljusReferens`).
 */

export const VERKLIG_ID = "dagsljus-verklig-1874";
export const VERKLIG_SIDA = 1874;
/** Stockholms förval: hojd_max_m 60 och h_min_grader 5 ger 60 / tan 5° ≈ 686 m. */
export const VERKLIG_RMAX_CELLER = Math.round(60 / Math.tan((5 * Math.PI) / 180));
export const VERKLIG_RIKTNINGAR = 64;
export const VERKLIG_STICKPROV = 256;

/** Deterministisk 32-bitars blandning (för hushöjder och stickprov utan slump). */
export function blanda(a: number): number {
  let x = (a ^ 0x9e3779b9) >>> 0;
  x = Math.imul(x ^ (x >>> 16), 0x85ebca6b) >>> 0;
  x = Math.imul(x ^ (x >>> 13), 0xc2b2ae35) >>> 0;
  return (x ^ (x >>> 16)) >>> 0;
}

/** Markhöjd (m) i en cell: lutning och mjuka kullar, ungefär 10–35 m. */
export function markhojd(r: number, c: number): number {
  return 10 + 0.006 * c + 0.004 * r + 3 * Math.sin(c / 170) * Math.cos(r / 230) + 2 * Math.sin((r + c) / 410);
}

/**
 * Höjdfältet (mark + platta tak), rad 0 = norr. Kvarter på 144 m med 12 m gator. Ungefär vart
 * femte kvarter är obebyggt; övriga har fyra lameller (12 m djupa) runt en gård, 6–42 m höga.
 */
export function syntetisktOmrade(sida = VERKLIG_SIDA): Float32Array {
  const z = new Float32Array(sida * sida);
  for (let r = 0; r < sida; r += 1) {
    for (let c = 0; c < sida; c += 1) z[r * sida + c] = markhojd(r, c);
  }
  const steg = 156;
  const kvarter = 144;
  const djup = 12;
  for (let bi = 0; bi * steg < sida; bi += 1) {
    for (let bj = 0; bj * steg < sida; bj += 1) {
      const h0 = blanda(bi * 131 + bj);
      if (h0 % 5 === 0) continue;
      const r0 = bi * steg + 6;
      const c0 = bj * steg + 6;
      const tak = markhojd(r0 + kvarter / 2, c0 + kvarter / 2);
      const lameller: Array<[number, number, number, number]> = [
        [r0, c0, djup, kvarter],
        [r0 + kvarter - djup, c0, djup, kvarter],
        [r0 + djup, c0, kvarter - 2 * djup, djup],
        [r0 + djup, c0 + kvarter - djup, kvarter - 2 * djup, djup],
      ];
      lameller.forEach(([lr, lc, h, b], i) => {
        const hojd = 6 + 3 * (blanda(h0 + i) % 13);
        for (let r = lr; r < Math.min(sida, lr + h); r += 1) {
          for (let c = lc; c < Math.min(sida, lc + b); c += 1) z[r * sida + c] = tak + hojd;
        }
      });
    }
  }
  return z;
}

/** `antal` olika platta cellindex, spridda över fältet, alltid desamma. */
export function stickprovsceller(nx: number, ny: number, antal = VERKLIG_STICKPROV): number[] {
  const ut = new Set<number>();
  let i = 0;
  while (ut.size < Math.min(antal, nx * ny)) {
    ut.add(blanda(0x51ab + i) % (nx * ny));
    i += 1;
  }
  return [...ut].sort((a, b) => a - b);
}
