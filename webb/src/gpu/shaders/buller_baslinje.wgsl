// Floden – WebGPU compute shader för bullerutbredning (`BaslinjeKarna`, skissläge, f32).
// Speglar `src/buller/akustik/baslinje.py`:
// - Geometrisk spridning -10*lg(4*pi*R1^2)
// - Skärmning med dominerande kant + Kurze–Anderson (max 24 dB)
// - Fri siktlinje: ekvivalent minsta-kvadratplan + Delany–Bazley + Chien–Soroka
//   sfärisk reflektion med Weidemans 40-terms Faddeeva över 7 delfrekvenser per tersband
// - ISO 9613-1 luftabsorption

struct BullerParams {
    n_banor: u32,
    n_delfrek: u32,
    c_m_s: f32,
    _pad0: u32,
};

@group(0) @binding(0) var<uniform> p: BullerParams;
@group(0) @binding(1) var<storage, read> start: array<u32>;        // (n_banor + 1)
@group(0) @binding(2) var<storage, read> x_m: array<f32>;          // CSR x
@group(0) @binding(3) var<storage, read> z_m: array<f32>;          // CSR z
@group(0) @binding(4) var<storage, read> sigma_arr: array<f32>;    // CSR segment sigma
@group(0) @binding(5) var<storage, read> kalla_h: array<f32>;      // (n_banor)
@group(0) @binding(6) var<storage, read> mott_h: array<f32>;       // (n_banor)
@group(0) @binding(7) var<storage, read> mitt_hz: array<f32>;      // (27)
@group(0) @binding(8) var<storage, read> alfa_db_m: array<f32>;    // (27)
@group(0) @binding(9) var<storage, read> del_hz: array<f32>;       // (27 * n_delfrek)
@group(0) @binding(10) var<storage, read_write> h_out: array<f32>; // (n_banor * 27)

const PI: f32 = 3.141592653589793;
const SQRT_PI: f32 = 1.772453850905516;
const INV_SQRT_PI: f32 = 0.5641895835477563;
const INV_LN10: f32 = 0.4342944819032518;
const WEIDEMAN_L: f32 = 5.318295897; // sqrt(40 / sqrt(2))

// Exakt samma 40 Weideman-koefficienter (högsta grad först) som `src/buller/akustik/faddeeva.py`
const WEIDEMAN_A = array<f32, 40>(
    -1.778210428e-15, 1.244216373e-15, 1.133033065e-14, -5.394808429e-15,
    -7.079477978e-14, 1.363604146e-14, 4.530733928e-13, 1.200959879e-13,
    -2.907637971e-12, -2.727418291e-12, 1.771436331e-11, 3.472733212e-11,
    -9.055129979e-11, -3.563234152e-10, 2.108599961e-10, 3.017780492e-09,
    3.249746516e-09, -1.831561680e-08, -6.351773489e-08, 1.419864236e-08,
    5.912136953e-07, 1.483566113e-06, -1.066013898e-06, -1.800744714e-05,
    -5.591309264e-05, -3.939363145e-05, 4.398070160e-04, 2.705405633e-03,
    1.004818624e-02, 2.920291647e-02, 7.182361779e-02, 1.550426380e-01,
    2.998943800e-01, 5.266528988e-01, 8.472174577e-01, 1.256381568e+00,
    1.725383085e+00, 2.201513795e+00, 2.616054153e+00, 2.899624509e+00
);

fn log10_f32(v: f32) -> f32 {
    return log(v) * INV_LN10;
}

fn c_mul(a: vec2<f32>, b: vec2<f32>) -> vec2<f32> {
    return vec2<f32>(a.x * b.x - a.y * b.y, a.x * b.y + a.y * b.x);
}

fn c_div(a: vec2<f32>, b: vec2<f32>) -> vec2<f32> {
    let denom = max(b.x * b.x + b.y * b.y, 1e-30);
    return vec2<f32>((a.x * b.x + a.y * b.y) / denom, (a.y * b.x - a.x * b.y) / denom);
}

fn faddeeva_ovre(z: vec2<f32>) -> vec2<f32> {
    // L - i*z = (L + z.y) - i*z.x
    // L + i*z = (L - z.y) + i*z.x
    let namnare = vec2<f32>(WEIDEMAN_L + z.y, -z.x);
    let kvot = c_div(vec2<f32>(WEIDEMAN_L - z.y, z.x), namnare);
    var p_acc = vec2<f32>(WEIDEMAN_A[0], 0.0);
    for (var n: u32 = 1u; n < 40u; n = n + 1u) {
        p_acc = c_mul(p_acc, kvot) + vec2<f32>(WEIDEMAN_A[n], 0.0);
    }
    let nam2 = c_mul(namnare, namnare);
    return c_div(2.0 * p_acc, nam2) + c_div(vec2<f32>(INV_ROT_PI_F(), 0.0), namnare);
}

fn INV_ROT_PI_F() -> f32 {
    return INV_SQRT_PI;
}

fn faddeeva(z: vec2<f32>) -> vec2<f32> {
    if (z.y >= 0.0) {
        return faddeeva_ovre(z);
    }
    let w_speg = faddeeva_ovre(vec2<f32>(-z.x, -z.y));
    let e_re = clamp(-(z.x * z.x - z.y * z.y), -80.0, 80.0);
    let e_im = -2.0 * z.x * z.y;
    let mag = 2.0 * exp(e_re);
    let exp_term = vec2<f32>(mag * cos(e_im), mag * sin(e_im));
    return exp_term - w_speg;
}

@compute @workgroup_size(64)
fn berakna_baslinje(@builtin(global_invocation_id) gid: vec3<u32>) {
    let b = gid.x;
    if (b >= p.n_banor) {
        return;
    }

    let p0 = start[b];
    let p1 = start[b + 1u];
    let s0 = p0 - b;
    let n_seg = p1 - p0 - 1u;

    let z0 = z_m[p0];
    let z_s = z0 + kalla_h[b];
    let x_r = x_m[p1 - 1u];
    let z_r = z_m[p1 - 1u] + mott_h[b];
    let r1_m = length(vec2<f32>(x_r, z_r - z_s));
    let spridning_db = -10.0 * log10_f32(4.0 * PI * r1_m * r1_m);

    // 1. Kontrollera siktlinje och hitta dominerande skärmkant
    var skarmad: bool = false;
    var delta_m: f32 = 0.0;
    if (p1 - p0 >= 3u) {
        for (var i: u32 = p0 + 1u; i < p1 - 1u; i = i + 1u) {
            let xi = x_m[i];
            let zi = z_m[i];
            let sikt = z_s + (z_r - z_s) * (xi / x_r);
            if (zi > sikt) {
                skarmad = true;
                let d_cand = length(vec2<f32>(xi, zi - z_s)) + length(vec2<f32>(x_r - xi, z_r - zi)) - r1_m;
                delta_m = max(delta_m, d_cand);
            }
        }
    }

    if (skarmad) {
        for (var band: u32 = 0u; band < 27u; band = band + 1u) {
            let n_fres = 2.0 * delta_m * mitt_hz[band] / p.c_m_s;
            let x_ka = sqrt(2.0 * PI * n_fres);
            var kvot: f32 = 1.0;
            if (x_ka >= 1e-6) {
                if (x_ka > 15.0) {
                    kvot = x_ka;
                } else {
                    kvot = x_ka / tanh(x_ka);
                }
            }
            let skarm_db = min(5.0 + 20.0 * log10_f32(kvot), 24.0);
            let luft_db = alfa_db_m[band] * (r1_m + delta_m);
            h_out[b * 27u + band] = spridning_db - skarm_db - luft_db;
        }
        return;
    }

    // 2. Fri siktlinje: ekvivalent minsta-kvadratplan (centrerad runt z0 för f32-precision)
    let x0 = x_m[p0];
    let langd = x_r - x0;
    var m_z: f32 = 0.0;
    var m_xz: f32 = 0.0;
    for (var i: u32 = p0; i < p1 - 1u; i = i + 1u) {
        let xa = x_m[i];
        let xb = x_m[i + 1u];
        let dx = xb - xa;
        let za = z_m[i] - z0;
        let zb = z_m[i + 1u] - z0;
        m_z = m_z + dx * 0.5 * (za + zb);
        m_xz = m_xz + dx * (xa * (2.0 * za + zb) + xb * (za + 2.0 * zb)) / 6.0;
    }
    let x_medel = x0 + 0.5 * langd;
    let z_medel = m_z / langd;
    let varians_x = (langd * langd) / 12.0;
    let kovarians = m_xz / langd - x_medel * z_medel;
    let b_lut = kovarians / varians_x;
    let a_lin = (z_medel - b_lut * x_medel) + z0;

    let cos_fi = 1.0 / sqrt(1.0 + b_lut * b_lut);
    let h_s = max((z_s - a_lin) * cos_fi, 0.0);
    let h_r = max((z_r - (a_lin + b_lut * x_r)) * cos_fi, 0.0);
    let t_s = b_lut * (z_s - a_lin) * cos_fi;
    let t_r = (x_r + b_lut * (z_r - a_lin)) * cos_fi;
    let d_m = t_r - t_s;
    let r1_eq = length(vec2<f32>(d_m, h_s - h_r));
    let r2_eq = length(vec2<f32>(d_m, h_s + h_r));
    let cos_theta = (h_s + h_r) / max(r2_eq, 1e-12);
    let andel = select(0.5, h_s / (h_s + h_r), (h_s + h_r) > 0.0);
    let x_spegel = (t_s + andel * d_m) * cos_fi;

    // Segmentindex vid x_spegel (matchar np.searchsorted(x, x_spegel, side="right") - 1)
    var seg: u32 = 0u;
    for (var i: u32 = 1u; i < n_seg; i = i + 1u) {
        if (x_m[p0 + i] <= x_spegel) {
            seg = i;
        } else {
            break;
        }
    }
    let sigma = sigma_arr[s0 + seg];
    // Undvik katastrofal utsläckning i (r2_eq - r1_eq) genom rationalisering
    let dr_eq = (4.0 * h_s * h_r) / max(r2_eq + r1_eq, 1e-12);
    let r1_div_r2 = r1_eq / max(r2_eq, 1e-12);

    // 3. Tvåstrålesumma över tersband och delfrekvenser
    for (var band: u32 = 0u; band < 27u; band = band + 1u) {
        var sum_faktor: f32 = 0.0;
        for (var df: u32 = 0u; df < p.n_delfrek; df = df + 1u) {
            let f_hz = del_hz[band * p.n_delfrek + df];
            let k = 2.0 * PI * f_hz / p.c_m_s;
            var beta = vec2<f32>(0.0, 0.0);
            if (sigma < 1e20) {
                let kvot = f_hz / sigma;
                let z_re = 1.0 + 9.08 * pow(kvot, -0.75);
                let z_im = 11.9 * pow(kvot, -0.73);
                beta = c_div(vec2<f32>(1.0, 0.0), vec2<f32>(z_re, z_im));
            }
            let c_plus_b = vec2<f32>(cos_theta, 0.0) + beta;
            var r_p = vec2<f32>(1.0, 0.0);
            if (dot(c_plus_b, c_plus_b) > 0.0) {
                r_p = c_div(vec2<f32>(cos_theta, 0.0) - beta, c_plus_b);
            }
            let w = c_mul(vec2<f32>(0.5, 0.5), sqrt(k * r2_eq) * c_plus_b);
            let wf = faddeeva(w);
            // F(w) = 1 + i*sqrt(pi)*w*w_F(w)
            let iw = vec2<f32>(-w.y, w.x);
            let f_w = vec2<f32>(1.0, 0.0) + SQRT_PI * c_mul(iw, wf);
            let q_ref = r_p + c_mul(vec2<f32>(1.0, 0.0) - r_p, f_w);
            let phase = k * dr_eq;
            let exp_ph = vec2<f32>(cos(phase), sin(phase));
            let falt = vec2<f32>(1.0, 0.0) + r1_div_r2 * c_mul(q_ref, exp_ph);
            let faktor = min(dot(falt, falt), 4.0);
            sum_faktor = sum_faktor + faktor;
        }
        let medel = max(sum_faktor / f32(p.n_delfrek), 1e-12);
        let mark_db = 10.0 * log10_f32(medel);
        let luft_db = alfa_db_m[band] * r1_m;
        h_out[b * 27u + band] = spridning_db + mark_db - luft_db;
    }
}
