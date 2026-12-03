// Floden – WebGPU compute shader för 3D-LBM (D3Q19, reguljariserad BGK + Smagorinsky LES).
// Speglar `src/luft/lbm.py`:
// - Lagrar f_bar = f_i - w_i i f32 (hög precision vid låga Machtal)
// - Reguljariserad 2:a ordningens BGK-kollision (H10/R10-momentprojektion) + Hou (1996) Smagorinsky
// - Exakt implicit kvadratisk vegetationsdämpning + valfri log-lag väggmodell
// - Strömning med speglande tak (SPEGEL_Z), halvvägs bounce-back/väggspegling på fasta celler/mark,
//   samt inflöde (jämvikt / icke-jämviktsextrapolation) och utflöde (noll-gradient / tryck).
// - Numeriskt stabil Welford-ackumulering i f32 för medelfält, varians (k_res) och u_std.

struct LbmParams {
    nx: u32,
    ny: u32,
    nz: u32,
    x_periodisk: u32,
    tau0: f32,
    cs_smag2: f32,
    cd_dx: f32,
    samla: u32,
    prov_nr: u32,
    inflodesrand: u32,
    utflodesrand: u32,
    bruk_refl_tab: u32,
    bruk_vagg_koef: u32,
    u_in_offset: u32,
    g_x: f32,
    g_y: f32,
    g_z: f32,
    _pad0: u32,
    _pad1: u32,
    _pad2: u32,
};

@group(0) @binding(0) var<uniform> p: LbmParams;
@group(0) @binding(1) var<storage, read> fast: array<u32>;
@group(0) @binding(2) var<storage, read> lad: array<f32>;
@group(0) @binding(3) var<storage, read> f_in: array<f32>;
@group(0) @binding(4) var<storage, read_write> f_out: array<f32>;
@group(0) @binding(5) var<storage, read_write> u_ut: array<vec4<f32>>;
@group(0) @binding(6) var<storage, read_write> acc_u: array<vec4<f32>>;
@group(0) @binding(7) var<storage, read_write> acc_uu0: array<vec4<f32>>;
@group(0) @binding(8) var<storage, read_write> acc_uu1: array<vec4<f32>>;
@group(0) @binding(9) var<storage, read> vagg_koef: array<vec4<f32>>;
@group(0) @binding(10) var<storage, read> refl_tab: array<u32>;
@group(0) @binding(11) var<storage, read> u_in_buf: array<vec4<f32>>;

// Exakt samma ordning som C_D3Q19 och W_D3Q19 i `src/luft/lbm.py`
const CX = array<i32, 19>(0, 1, -1, 0, 0, 0, 0, 1, -1, 1, -1, 1, -1, 1, -1, 0, 0, 0, 0);
const CY = array<i32, 19>(0, 0, 0, 1, -1, 0, 0, 1, -1, -1, 1, 0, 0, 0, 0, 1, -1, 1, -1);
const CZ = array<i32, 19>(0, 0, 0, 0, 0, 1, -1, 0, 0, 0, 0, 1, -1, -1, 1, 1, -1, -1, 1);
const OPP = array<u32, 19>(0u, 2u, 1u, 4u, 3u, 6u, 5u, 8u, 7u, 10u, 9u, 12u, 11u, 14u, 13u, 16u, 15u, 18u, 17u);
const SPEGEL_Z = array<u32, 19>(0u, 1u, 2u, 3u, 4u, 6u, 5u, 7u, 8u, 9u, 10u, 13u, 14u, 11u, 12u, 17u, 18u, 15u, 16u);
const W = array<f32, 19>(
    0.33333334,
    0.055555556, 0.055555556, 0.055555556, 0.055555556, 0.055555556, 0.055555556,
    0.027777778, 0.027777778, 0.027777778, 0.027777778,
    0.027777778, 0.027777778, 0.027777778, 0.027777778,
    0.027777778, 0.027777778, 0.027777778, 0.027777778
);

fn cell_idx(x: u32, y: u32, z: u32) -> u32 {
    return (x * p.ny + y) * p.nz + z;
}

fn jamvikt_q(q: u32, drho: f32, ux: f32, uy: f32, uz: f32) -> f32 {
    let cx = f32(CX[q]);
    let cy = f32(CY[q]);
    let cz = f32(CZ[q]);
    let cu = cx * ux + cy * uy + cz * uz;
    let u2 = ux * ux + uy * uy + uz * uz;
    let rho = 1.0 + drho;
    return W[q] * (drho + rho * (3.0 * cu + 4.5 * cu * cu - 1.5 * u2));
}

fn las_refl(idx: u32, q: u32) -> u32 {
    let ord_i = q / 6u;
    let bit_i = (q % 6u) * 5u;
    let ord = refl_tab[idx * 4u + ord_i];
    return (ord >> bit_i) & 31u;
}

@compute @workgroup_size(4, 4, 4)
fn kollidera(@builtin(global_invocation_id) gid: vec3<u32>) {
    if (gid.x >= p.nx || gid.y >= p.ny || gid.z >= p.nz) {
        return;
    }
    let n_tot = p.nx * p.ny * p.nz;
    let idx = cell_idx(gid.x, gid.y, gid.z);
    if (fast[idx] != 0u) {
        u_ut[idx] = vec4<f32>(0.0, 0.0, 0.0, 0.0);
        for (var q: u32 = 0u; q < 19u; q = q + 1u) {
            f_out[q * n_tot + idx] = 0.0;
        }
        return;
    }

    var f_loc: array<f32, 19>;
    var drho: f32 = 0.0;
    var jx: f32 = 0.0;
    var jy: f32 = 0.0;
    var jz: f32 = 0.0;
    var mxx: f32 = 0.0;
    var myy: f32 = 0.0;
    var mzz: f32 = 0.0;
    var mxy: f32 = 0.0;
    var mxz: f32 = 0.0;
    var myz: f32 = 0.0;

    for (var q: u32 = 0u; q < 19u; q = q + 1u) {
        let val = f_in[q * n_tot + idx];
        f_loc[q] = val;
        let cx = f32(CX[q]);
        let cy = f32(CY[q]);
        let cz = f32(CZ[q]);
        drho = drho + val;
        jx = jx + cx * val;
        jy = jy + cy * val;
        jz = jz + cz * val;
        mxx = mxx + cx * cx * val;
        myy = myy + cy * cy * val;
        mzz = mzz + cz * cz * val;
        mxy = mxy + cx * cy * val;
        mxz = mxz + cx * cz * val;
        myz = myz + cy * cz * val;
    }

    let rho = 1.0 + drho;
    let inv_rho = 1.0 / max(rho, 1e-4);

    var fx: f32 = rho * p.g_x;
    var fy: f32 = rho * p.g_y;
    var fz: f32 = rho * p.g_z;
    var ux = (jx + 0.5 * fx) * inv_rho;
    var uy = (jy + 0.5 * fy) * inv_rho;
    var uz = (jz + 0.5 * fz) * inv_rho;

    let alfa = p.cd_dx * lad[idx];
    if (alfa > 0.0) {
        let fart = sqrt(ux * ux + uy * uy + uz * uz);
        let skala = 2.0 / (1.0 + sqrt(1.0 + 2.0 * alfa * fart));
        let ux_ny = ux * skala;
        let uy_ny = uy * skala;
        let uz_ny = uz * skala;
        let fart_ny = fart * skala;
        let drag = -rho * alfa * fart_ny;
        fx = fx + drag * ux_ny;
        fy = fy + drag * uy_ny;
        fz = fz + drag * uz_ny;
        ux = ux_ny;
        uy = uy_ny;
        uz = uz_ny;
    }

    if (p.bruk_vagg_koef != 0u) {
        let vk = vagg_koef[idx];
        var fvx: f32 = 0.0;
        var fvy: f32 = 0.0;
        var fvz: f32 = 0.0;
        if (vk.x > 0.0) {
            let ft = sqrt(uy * uy + uz * uz);
            let sk = 2.0 / (1.0 + sqrt(1.0 + 2.0 * vk.x * ft));
            let c = vk.x * rho * ft * sk * sk;
            fvy = fvy - c * uy;
            fvz = fvz - c * uz;
        }
        if (vk.y > 0.0) {
            let ft = sqrt(ux * ux + uz * uz);
            let sk = 2.0 / (1.0 + sqrt(1.0 + 2.0 * vk.y * ft));
            let c = vk.y * rho * ft * sk * sk;
            fvx = fvx - c * ux;
            fvz = fvz - c * uz;
        }
        if (vk.z > 0.0) {
            let ft = sqrt(ux * ux + uy * uy);
            let sk = 2.0 / (1.0 + sqrt(1.0 + 2.0 * vk.z * ft));
            let c = vk.z * rho * ft * sk * sk;
            fvx = fvx - c * ux;
            fvy = fvy - c * uy;
        }
        ux = ux + 0.5 * fvx * inv_rho;
        uy = uy + 0.5 * fvy * inv_rho;
        uz = uz + 0.5 * fvz * inv_rho;
        fx = fx + fvx;
        fy = fy + fvy;
        fz = fz + fvz;
    }

    // Pi^neq (matchar Lbm3d._kollidera exakt)
    let ruxx = rho * ux * ux;
    let ruyy = rho * uy * uy;
    let ruzz = rho * uz * uz;
    let ruxy = rho * ux * uy;
    let ruxz = rho * ux * uz;
    let ruyz = rho * uy * uz;

    let pxx = mxx - ruxx - drho * (1.0 / 3.0) + ux * fx;
    let pyy = myy - ruyy - drho * (1.0 / 3.0) + uy * fy;
    let pzz = mzz - ruzz - drho * (1.0 / 3.0) + uz * fz;
    let pxy = mxy - ruxy + 0.5 * (ux * fy + uy * fx);
    let pxz = mxz - ruxz + 0.5 * (ux * fz + uz * fx);
    let pyz = myz - ruyz + 0.5 * (uy * fz + uz * fy);

    let pp = pxx * pxx + pyy * pyy + pzz * pzz + 2.0 * (pxy * pxy + pxz * pxz + pyz * pyz);
    var tau = p.tau0;
    if (p.cs_smag2 > 0.0) {
        tau = 0.5 * (p.tau0 + sqrt(p.tau0 * p.tau0 + 25.455844 * p.cs_smag2 * sqrt(pp) * inv_rho));
    }
    let omega_m1 = 1.0 - 1.0 / tau;
    let g_fak = 1.0 - 0.5 / tau;

    let ajx = jx + fx;
    let ajy = jy + fy;
    let ajz = jz + fz;

    let axx = ruxx + omega_m1 * pxx + g_fak * (2.0 * ux * fx);
    let ayy = ruyy + omega_m1 * pyy + g_fak * (2.0 * uy * fy);
    let azz = ruzz + omega_m1 * pzz + g_fak * (2.0 * uz * fz);
    let axy = ruxy + omega_m1 * pxy + g_fak * (ux * fy + uy * fx);
    let axz = ruxz + omega_m1 * pxz + g_fak * (ux * fz + uz * fx);
    let ayz = ruyz + omega_m1 * pyz + g_fak * (uy * fz + uz * fy);
    let tr_a = (axx + ayy + azz) * (1.0 / 3.0);

    for (var q: u32 = 0u; q < 19u; q = q + 1u) {
        let cx = f32(CX[q]);
        let cy = f32(CY[q]);
        let cz = f32(CZ[q]);
        let cj = cx * ajx + cy * ajy + cz * ajz;
        let qpi = (
            cx * cx * axx + cy * cy * ayy + cz * cz * azz
            + 2.0 * (cx * cy * axy + cx * cz * axz + cy * cz * ayz)
            - tr_a
        );
        f_out[q * n_tot + idx] = W[q] * (drho + 3.0 * cj + 4.5 * qpi);
    }

    let nu_t = max(0.0, (tau - p.tau0) / 3.0);
    u_ut[idx] = vec4<f32>(ux, uy, uz, nu_t);

    if (p.samla != 0u) {
        let k = p.prov_nr;
        let uh = sqrt(ux * ux + uy * uy);
        if (k <= 1u) {
            acc_u[idx] = vec4<f32>(ux, uy, uz, nu_t);
            acc_uu0[idx] = vec4<f32>(0.0, 0.0, 0.0, 0.0);
            acc_uu1[idx] = vec4<f32>(0.0, 0.0, uh, 0.0);
        } else {
            let inv_k = 1.0 / f32(k);
            let old = acc_u[idx];
            let dx = ux - old.x;
            let dy = uy - old.y;
            let dz = uz - old.z;
            let dn = nu_t - old.w;
            let nx_m = old.x + dx * inv_k;
            let ny_m = old.y + dy * inv_k;
            let nz_m = old.z + dz * inv_k;
            let nn_m = old.w + dn * inv_k;
            acc_u[idx] = vec4<f32>(nx_m, ny_m, nz_m, nn_m);

            let dx2 = ux - nx_m;
            let dy2 = uy - ny_m;
            let dz2 = uz - nz_m;
            acc_uu0[idx] = acc_uu0[idx] + vec4<f32>(dx * dx2, dy * dy2, dz * dz2, dx * dy2);

            let uu1 = acc_uu1[idx];
            let d_uh = uh - uu1.z;
            let n_uh = uu1.z + d_uh * inv_k;
            acc_uu1[idx] = vec4<f32>(
                uu1.x + dx * dz2,
                uu1.y + dy * dz2,
                n_uh,
                uu1.w + d_uh * (uh - n_uh)
            );
        }
    }
}

@compute @workgroup_size(4, 4, 4)
fn stromma(@builtin(global_invocation_id) gid: vec3<u32>) {
    if (gid.x >= p.nx || gid.y >= p.ny || gid.z >= p.nz) {
        return;
    }
    let n_tot = p.nx * p.ny * p.nz;
    let idx = cell_idx(gid.x, gid.y, gid.z);
    if (fast[idx] != 0u) {
        for (var q: u32 = 0u; q < 19u; q = q + 1u) {
            f_out[q * n_tot + idx] = 0.0;
        }
        return;
    }
    if (p.x_periodisk == 0u && (gid.x == 0u || gid.x == p.nx - 1u)) {
        return;
    }

    for (var q: u32 = 0u; q < 19u; q = q + 1u) {
        if (p.bruk_refl_tab != 0u && q > 0u) {
            let r = las_refl(idx, q);
            if (r < 19u) {
                f_out[q * n_tot + idx] = f_in[r * n_tot + idx];
                continue;
            }
        }
        let sx_raw = i32(gid.x) - CX[q];
        let sy_raw = i32(gid.y) - CY[q];
        let sy = u32((sy_raw + i32(p.ny)) % i32(p.ny));
        let sz = i32(gid.z) - CZ[q];

        var val: f32;
        if (sz < 0) {
            // Mark under k=0: halvvägs bounce-back
            val = f_in[OPP[q] * n_tot + idx];
        } else if (sz >= i32(p.nz)) {
            // Tak: friktionsfri spegling (SPEGEL_Z i översta lagret)
            var sx_t = sx_raw;
            if (p.x_periodisk != 0u) {
                sx_t = (sx_t + i32(p.nx)) % i32(p.nx);
            }
            if (sx_t < 0 || sx_t >= i32(p.nx)) {
                val = f_in[OPP[q] * n_tot + idx];
            } else {
                let t_idx = cell_idx(u32(sx_t), sy, p.nz - 1u);
                val = f_in[SPEGEL_Z[q] * n_tot + t_idx];
            }
        } else {
            var sx = sx_raw;
            if (p.x_periodisk != 0u) {
                sx = (sx + i32(p.nx)) % i32(p.nx);
            }
            if (sx < 0 || sx >= i32(p.nx)) {
                val = f_in[q * n_tot + idx];
            } else {
                let s_idx = cell_idx(u32(sx), sy, u32(sz));
                if (fast[s_idx] != 0u) {
                    val = f_in[OPP[q] * n_tot + idx];
                } else {
                    val = f_in[q * n_tot + s_idx];
                }
            }
        }
        f_out[q * n_tot + idx] = val;
    }
}

@compute @workgroup_size(1, 8, 8)
fn rand_x(@builtin(global_invocation_id) gid: vec3<u32>) {
    if (p.x_periodisk != 0u || gid.y >= p.ny || gid.z >= p.nz) {
        return;
    }
    let n_tot = p.nx * p.ny * p.nz;

    // 1. Inflöde x = 0
    let idx0 = cell_idx(0u, gid.y, gid.z);
    if (fast[idx0] != 0u) {
        for (var q: u32 = 0u; q < 19u; q = q + 1u) {
            f_out[q * n_tot + idx0] = 0.0;
        }
    } else {
        let u_in = u_in_buf[p.u_in_offset + gid.y * p.nz + gid.z];
        if (p.inflodesrand == 0u) {
            for (var q: u32 = 0u; q < 19u; q = q + 1u) {
                f_out[q * n_tot + idx0] = jamvikt_q(q, 0.0, u_in.x, u_in.y, u_in.z);
            }
        } else {
            let idx1 = cell_idx(1u, gid.y, gid.z);
            var fi: array<f32, 19>;
            var drho1: f32 = 0.0;
            var jx1: f32 = 0.0;
            var jy1: f32 = 0.0;
            var jz1: f32 = 0.0;
            for (var q: u32 = 0u; q < 19u; q = q + 1u) {
                let v = f_out[q * n_tot + idx1];
                fi[q] = v;
                drho1 = drho1 + v;
                jx1 = jx1 + f32(CX[q]) * v;
                jy1 = jy1 + f32(CY[q]) * v;
                jz1 = jz1 + f32(CZ[q]) * v;
            }
            let inv_rho1 = 1.0 / max(1.0 + drho1, 1e-4);
            let ux1 = jx1 * inv_rho1;
            let uy1 = jy1 * inv_rho1;
            let uz1 = jz1 * inv_rho1;
            for (var q: u32 = 0u; q < 19u; q = q + 1u) {
                let fneq = fi[q] - jamvikt_q(q, drho1, ux1, uy1, uz1);
                f_out[q * n_tot + idx0] = jamvikt_q(q, drho1, u_in.x, u_in.y, u_in.z) + fneq;
            }
        }
    }

    // 2. Utflöde x = nx - 1
    let idx_ut = cell_idx(p.nx - 1u, gid.y, gid.z);
    if (fast[idx_ut] != 0u) {
        for (var q: u32 = 0u; q < 19u; q = q + 1u) {
            f_out[q * n_tot + idx_ut] = 0.0;
        }
    } else {
        let idx_inre = cell_idx(p.nx - 2u, gid.y, gid.z);
        if (p.utflodesrand == 0u) {
            for (var q: u32 = 0u; q < 19u; q = q + 1u) {
                f_out[q * n_tot + idx_ut] = f_out[q * n_tot + idx_inre];
            }
        } else {
            var fi: array<f32, 19>;
            var drho_u: f32 = 0.0;
            var jx_u: f32 = 0.0;
            var jy_u: f32 = 0.0;
            var jz_u: f32 = 0.0;
            for (var q: u32 = 0u; q < 19u; q = q + 1u) {
                let v = f_out[q * n_tot + idx_inre];
                fi[q] = v;
                drho_u = drho_u + v;
                jx_u = jx_u + f32(CX[q]) * v;
                jy_u = jy_u + f32(CY[q]) * v;
                jz_u = jz_u + f32(CZ[q]) * v;
            }
            let inv_rho_u = 1.0 / max(1.0 + drho_u, 1e-4);
            let ux_u = jx_u * inv_rho_u;
            let uy_u = jy_u * inv_rho_u;
            let uz_u = jz_u * inv_rho_u;
            for (var q: u32 = 0u; q < 19u; q = q + 1u) {
                let fneq = fi[q] - jamvikt_q(q, drho_u, ux_u, uy_u, uz_u);
                f_out[q * n_tot + idx_ut] = jamvikt_q(q, 0.0, ux_u, uy_u, uz_u) + fneq;
            }
        }
    }
}

// Bevarad enkelstegs pull-collide entry point (för direkta WGSL-referensanrop)
@compute @workgroup_size(4, 4, 4)
fn steg_pull_kollidera(@builtin(global_invocation_id) gid: vec3<u32>) {
    if (gid.x >= p.nx || gid.y >= p.ny || gid.z >= p.nz) {
        return;
    }
    let n_tot = p.nx * p.ny * p.nz;
    let idx = cell_idx(gid.x, gid.y, gid.z);
    if (fast[idx] != 0u) {
        u_ut[idx] = vec4<f32>(0.0, 0.0, 0.0, 0.0);
        return;
    }

    var f_loc: array<f32, 19>;
    var drho: f32 = 0.0;
    var jx: f32 = 0.0;
    var jy: f32 = 0.0;
    var jz: f32 = 0.0;

    for (var q: u32 = 0u; q < 19u; q = q + 1u) {
        let sx = i32(gid.x) - CX[q];
        let sy_raw = i32(gid.y) - CY[q];
        let sy = (sy_raw + i32(p.ny)) % i32(p.ny);
        let sz = i32(gid.z) - CZ[q];

        var val: f32;
        if (sz < 0) {
            val = f_in[OPP[q] * n_tot + idx];
        } else if (sz >= i32(p.nz)) {
            if (sx < 0 || sx >= i32(p.nx)) {
                val = f_in[OPP[q] * n_tot + idx];
            } else {
                let t_idx = cell_idx(u32(sx), u32(sy), p.nz - 1u);
                val = f_in[SPEGEL_Z[q] * n_tot + t_idx];
            }
        } else if (sx < 0 || sx >= i32(p.nx)) {
            val = f_in[OPP[q] * n_tot + idx];
        } else {
            let s_idx = cell_idx(u32(sx), u32(sy), u32(sz));
            if (fast[s_idx] != 0u) {
                val = f_in[OPP[q] * n_tot + idx];
            } else {
                val = f_in[q * n_tot + s_idx];
            }
        }
        f_loc[q] = val;
        drho = drho + val;
        jx = jx + f32(CX[q]) * val;
        jy = jy + f32(CY[q]) * val;
        jz = jz + f32(CZ[q]) * val;
    }

    let rho = 1.0 + drho;
    let inv_rho = 1.0 / max(rho, 1e-4);
    var ux = jx * inv_rho;
    var uy = jy * inv_rho;
    var uz = jz * inv_rho;

    let alfa = p.cd_dx * lad[idx];
    var fx: f32 = 0.0;
    var fy: f32 = 0.0;
    var fz: f32 = 0.0;
    if (alfa > 0.0) {
        let u_mag = sqrt(ux * ux + uy * uy + uz * uz);
        let skala = 2.0 / (1.0 + sqrt(1.0 + 2.0 * alfa * u_mag));
        let ux_ny = ux * skala;
        let uy_ny = uy * skala;
        let uz_ny = uz * skala;
        fx = 2.0 * rho * (ux_ny - ux);
        fy = 2.0 * rho * (uy_ny - uy);
        fz = 2.0 * rho * (uz_ny - uz);
        ux = ux_ny;
        uy = uy_ny;
        uz = uz_ny;
    }

    let u2 = ux * ux + uy * uy + uz * uz;
    var pxx: f32 = 0.0; var pyy: f32 = 0.0; var pzz: f32 = 0.0;
    var pxy: f32 = 0.0; var pxz: f32 = 0.0; var pyz: f32 = 0.0;
    for (var q: u32 = 0u; q < 19u; q = q + 1u) {
        let cx = f32(CX[q]); let cy = f32(CY[q]); let cz = f32(CZ[q]);
        let cu = cx * ux + cy * uy + cz * uz;
        let feq_bar = W[q] * (drho + rho * (3.0 * cu + 4.5 * cu * cu - 1.5 * u2));
        let fneq = f_loc[q] - feq_bar;
        pxx = pxx + cx * cx * fneq;
        pyy = pyy + cy * cy * fneq;
        pzz = pzz + cz * cz * fneq;
        pxy = pxy + cx * cy * fneq;
        pxz = pxz + cx * cz * fneq;
        pyz = pyz + cy * cz * fneq;
    }
    let pi_norm = sqrt(pxx * pxx + pyy * pyy + pzz * pzz + 2.0 * (pxy * pxy + pxz * pxz + pyz * pyz));
    let tau = 0.5 * (p.tau0 + sqrt(p.tau0 * p.tau0 + 25.455844 * p.cs_smag2 * pi_norm * inv_rho));
    let omega = 1.0 / tau;
    let guo_fak = 1.0 - 0.5 * omega;

    for (var q: u32 = 0u; q < 19u; q = q + 1u) {
        let cx = f32(CX[q]); let cy = f32(CY[q]); let cz = f32(CZ[q]);
        let cu = cx * ux + cy * uy + cz * uz;
        let feq_bar = W[q] * (drho + rho * (3.0 * cu + 4.5 * cu * cu - 1.5 * u2));
        let cf = cx * fx + cy * fy + cz * fz;
        let uf = ux * fx + uy * fy + uz * fz;
        let si = W[q] * guo_fak * (3.0 * (cf - uf) + 9.0 * cu * cf);
        f_out[q * n_tot + idx] = f_loc[q] + omega * (feq_bar - f_loc[q]) + si;
    }

    let nu_t = max(0.0, (tau - p.tau0) / 3.0);
    u_ut[idx] = vec4<f32>(ux, uy, uz, nu_t);
}
