"""Testhjälp: ett påhittat men giltigt klientfält (det webbläsaren laddar upp) utan grafikkort."""

from __future__ import annotations

import numpy as np

from luft.klientfalt import falt_till_bytes
from luft.wgpu_lbm import TAB_FAST, Ackumulatorer, LbmJobb


def syntetiska_ackumulatorer(jobb: LbmJobb, skala: float = 1.0) -> Ackumulatorer:
    """Medelvind = inflödesprofilen (gånger `skala`) i luftceller och noll i fasta celler."""
    n = jobb.n_celler
    luft = (jobb.tab[:, 3] & np.uint32(TAB_FAST)) == 0
    ux = np.broadcast_to(jobb.u_in_z[None, None, :], (jobb.nx, jobb.ny, jobb.nz)).reshape(-1)
    medel = np.zeros((n, 4), dtype=np.float32)
    medel[luft, 0] = (skala * ux[luft]).astype(np.float32)
    medel[luft, 3] = np.float32(1e-4)
    var = np.where(luft, 1e-6 * max(jobb.n_prov - 1, 1), 0.0).astype(np.float32)
    return Ackumulatorer(
        medel=medel,
        var_summa=var,
        uh_var_summa=(0.5 * var).astype(np.float32),
        n_prov=jobb.n_prov,
        max_mach=float(np.max(jobb.u_in_z) * np.sqrt(3.0)),
        tau_min=jobb.tau0,
        tid_s=2.0,
    )


def syntetisk_uppladdning(jobb: LbmJobb, nyckel: str, skala: float = 1.0) -> bytes:
    return falt_till_bytes(
        nyckel,
        syntetiska_ackumulatorer(jobb, skala),
        {"vendor": "test", "description": "Påhittat grafikkort <script>", "hemligt": "x"},
    )
