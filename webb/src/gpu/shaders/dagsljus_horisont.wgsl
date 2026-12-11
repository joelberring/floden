// Floden – WebGPU compute shader för dagsljus: horisontprofil, SVF och soltimmar.
// Speglar `src/dagsljus/horisont.py` (Amanatides–Woo i f32, en tråd per cell).
//
// Riktningsvektorerna (SVF-riktningar och solpositioner) räknas i f64 på processorn och kommer som
// buffertar, liksom tan(solhöjden). Skuggaren anropar ingen trigonometrisk funktion: SVF-termen
// cos^2(h) = 1 / (1 + tan^2 h) och "solen syns" = tan(solhöjd) > tan(h). Hörnträffarna i diagonalerna
// beror alltså inte på grafikkortets sin/cos (`webb/src/gpu/dagsljusLayout.ts`, `docs/SNABBSKISS-PLAN.md` punkt 2).
// Fältet räknas i block av rader (`rad_start`, `rad_antal`), ett inskickat kommando per block.
//
// Minnesbudget: 512×512 @ 1 m = 1 MB för z_m + 1 MB för utdata (körs på alla laptop-GPU:er).

struct Params {
    nx: u32,
    ny: u32,
    n_riktningar: u32,
    n_solsteg: u32,
    cell_m: f32,
    rmax_celler: f32,
    steg_h: f32,
    z_max: f32,        // högsta höjden i fältet: strålen avbryts när inget hinder kan höja horisonten
    rad_start: u32,    // första raden i det här passet (>= fonster_r0)
    rad_antal: u32,    // antal rader i passet (inom [fonster_r0, fonster_r1))
    _pad0: u32,        // valfri kolumnstart fonster_c0 (0 = 0)
    _pad1: u32,        // valfri kolumnslut fonster_c1 (0 = nx)
};

struct SolPunkt {
    hojd_rad: f32,
    ex: f32,           // riktningsvektor mot solen (kolumn-led, öster +)
    ey: f32,           // (rad-led, norr = -)
    tan_hojd: f32,     // tan(hojd_rad), räknad på processorn
};

@group(0) @binding(0) var<uniform> params: Params;
@group(0) @binding(1) var<storage, read> z_m: array<f32>;             // (ny * nx), rad 0 = norr
@group(0) @binding(2) var<storage, read> solbanor: array<SolPunkt>;   // (n_solsteg)
@group(0) @binding(3) var<storage, read_write> svf_ut: array<f32>;    // (ny * nx)
@group(0) @binding(4) var<storage, read_write> soltimmar_ut: array<f32>; // (ny * nx)
@group(0) @binding(5) var<storage, read> riktningar: array<vec2<f32>>; // (n_riktningar) (ex, ey)

const AXEL_NOLL: f32 = 1e-6;
const T_MIN: f32 = 1e-5;

// Horisontens lutning tan(h) >= 0 i riktningen (ex, ey) via Amanatides–Woo.
// (ex, ey) = (sin phi, -cos phi) för azimuten phi (0 = norr, medurs), räknad på processorn;
// rad 0 = norr -> norr är -y.
fn horisont_lutning(r0: i32, c0: i32, z0: f32, ex_in: f32, ey_in: f32) -> f32 {
    let nx_i = i32(params.nx);
    let ny_i = i32(params.ny);
    var ex = ex_in;
    var ey = ey_in;
    if (abs(ex) < AXEL_NOLL) { ex = 0.0; }
    if (abs(ey) < AXEL_NOLL) { ey = 0.0; }

    let aex = abs(ex);
    let aey = abs(ey);
    let sx: i32 = select(-1, 1, ex >= 0.0);
    let sy: i32 = select(-1, 1, ey >= 0.0);
    let tdx: f32 = select(1e30, 1.0 / aex, ex != 0.0);
    let tdy: f32 = select(1e30, 1.0 / aey, ey != 0.0);

    var ix: i32 = 0;
    var iy: i32 = 0;
    var cj: i32 = c0;
    var ci: i32 = r0;
    var max_lutning: f32 = 0.0;

    // Heltalsräknare (ix, iy) + korsprodukt eliminerar kumulativ f32-drift och ULP-fel i GPU sin/cos.
    let max_steg = u32(2.0 * params.rmax_celler) + 4u;
    for (var steg: u32 = 0u; steg < max_steg; steg = steg + 1u) {
        let fx = f32(ix) + 0.5;
        let fy = f32(iy) + 0.5;
        let tmx: f32 = select(1e30, fx * tdx, ex != 0.0);
        let tmy: f32 = select(1e30, fy * tdy, ey != 0.0);
        let t = min(tmx, tmy);
        if (t > params.rmax_celler) {
            break;
        }
        // Tidig avbrytning (exakt): senare celler har t >= detta t och dz <= z_max - z0, så deras
        // lutning kan inte överstiga taket. Samma uttryck som lutningen nedan, så avrundningen är monoton.
        let namnare = max(t, T_MIN) * params.cell_m;
        if ((params.z_max - z0) / namnare <= max_lutning) {
            break;
        }
        let lhs: f32 = select(1e30, fx * aey, ex != 0.0);
        let rhs: f32 = select(1e30, fy * aex, ey != 0.0);
        let tie_tol = 1e-5 * max(lhs, rhs);
        let tie = (ex != 0.0) && (ey != 0.0) && (abs(lhs - rhs) <= tie_tol);
        let steg_x = (ex != 0.0) && (tie || lhs < rhs);
        let steg_y = (ey != 0.0) && (tie || rhs < lhs);
        if (steg_x) {
            cj = cj + sx;
            ix = ix + 1;
        }
        if (steg_y) {
            ci = ci + sy;
            iy = iy + 1;
        }
        if (cj < 0 || cj >= nx_i || ci < 0 || ci >= ny_i) {
            break;
        }
        let z_hinder = z_m[u32(ci) * params.nx + u32(cj)];
        if (z_hinder != z_hinder || (bitcast<u32>(z_hinder) & 0x7f800000u) == 0x7f800000u) {
            continue;
        }
        let dz = z_hinder - z0;
        if (dz > 0.0) {
            let lutning = dz / namnare;
            max_lutning = max(max_lutning, lutning);
        }
    }
    return max_lutning;
}

// 16 x 4 trådar: passen är ofta bara några rader höga (`planeraPass` tar multiplar av 4 rader).
@compute @workgroup_size(16, 4, 1)
fn berakna_svf_och_soltimmar(@builtin(global_invocation_id) gid: vec3<u32>) {
    let rad = gid.y + params.rad_start;
    let kol_start = params._pad0;
    let kol_slut = select(min(params._pad1, params.nx), params.nx, params._pad1 == 0u);
    let kol = gid.x + kol_start;
    if (kol >= kol_slut || gid.y >= params.rad_antal || rad >= params.ny) {
        return;
    }
    let idx = rad * params.nx + kol;
    let z0 = z_m[idx];
    if (z0 != z0 || (bitcast<u32>(z0) & 0x7f800000u) == 0x7f800000u) {
        let nan_v = bitcast<f32>(0x7fc00000u);
        svf_ut[idx] = nan_v;
        soltimmar_ut[idx] = nan_v;
        return;
    }
    let r0 = i32(rad);
    let c0 = i32(kol);

    // 1. SVF = (1/K) * sum(cos^2(h_k)), cos^2(h) = 1 / (1 + tan^2(h))
    var svf_sum: f32 = 0.0;
    let k_f = f32(params.n_riktningar);
    for (var k: u32 = 0u; k < params.n_riktningar; k = k + 1u) {
        let r = riktningar[k];
        let m = horisont_lutning(r0, c0, z0, r.x, r.y);
        svf_sum = svf_sum + 1.0 / (1.0 + m * m);
    }
    svf_ut[idx] = svf_sum / k_f;

    // 2. Direkta soltimmar över enbart solpositioner över horisonten (hoppar över norr-sektorn)
    var sol_antal: u32 = 0u;
    for (var s: u32 = 0u; s < params.n_solsteg; s = s + 1u) {
        let sp = solbanor[s];
        if (sp.hojd_rad > 0.0) {
            let m_sol = horisont_lutning(r0, c0, z0, sp.ex, sp.ey);
            if (sp.tan_hojd > m_sol) {
                sol_antal = sol_antal + 1u;
            }
        }
    }
    soltimmar_ut[idx] = f32(sol_antal) * params.steg_h;
}
