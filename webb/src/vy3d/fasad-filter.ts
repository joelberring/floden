/*
 * Rena hjälpmetoder (utan Three.js) för våningsfiltrering och BRE-etiketter på VSC-fasader i 3D.
 */

export interface FiltreradeFasadPunkter {
  pos: Float32Array;
  varden: Float32Array;
  urval: Uint32Array;
}

/** Returnerar sorterade unika våningsnummer (>= 1) ur en våningsbuffert. */
export function hamtaVaningar(vaning: ArrayLike<number>): number[] {
  const sedda = new Set<number>();
  for (let i = 0; i < vaning.length; i++) {
    const v = vaning[i] as number;
    if (Number.isFinite(v) && v >= 1) sedda.add(Math.trunc(v));
  }
  return Array.from(sedda).sort((a, b) => a - b);
}

/**
 * Filtrerar fasadpunkter per våning (eller alla när `aktivVaning == null`) och bygger en
 * 1:1-indexmappning (`urval`) från filtrerat vertexindex till originalindex i `FasadData`.
 */
export function filtreraFasadPunkter(
  pos: Float32Array,
  vaning: ArrayLike<number>,
  varden: Float32Array,
  aktivVaning: number | null,
): FiltreradeFasadPunkter {
  const n = Math.min(Math.floor(pos.length / 3), vaning.length, varden.length);
  if (aktivVaning === null) {
    const urval = new Uint32Array(n);
    for (let i = 0; i < n; i++) urval[i] = i;
    return {
      pos: pos.slice(0, n * 3),
      varden: varden.slice(0, n),
      urval,
    };
  }
  let antal = 0;
  for (let i = 0; i < n; i++) {
    if ((vaning[i] as number) === aktivVaning) antal += 1;
  }
  const utPos = new Float32Array(antal * 3);
  const utVal = new Float32Array(antal);
  const urval = new Uint32Array(antal);
  let k = 0;
  for (let i = 0; i < n; i++) {
    if ((vaning[i] as number) !== aktivVaning) continue;
    utPos[k * 3] = pos[i * 3] as number;
    utPos[k * 3 + 1] = pos[i * 3 + 1] as number;
    utPos[k * 3 + 2] = pos[i * 3 + 2] as number;
    utVal[k] = varden[i] as number;
    urval[k] = i;
    k += 1;
  }
  return { pos: utPos, varden: utVal, urval };
}

export function breKlassEtikett(vsc: number): string {
  if (vsc >= 27) return "Grön · god (≥ 27 %)";
  if (vsc >= 15) return "Gul · begränsad (15–27 %)";
  if (vsc >= 5) return "Orange · starkt begränsad (5–15 %)";
  return "Röd · kritisk (< 5 %)";
}
