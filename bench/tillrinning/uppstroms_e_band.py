# ruff: noqa: E501
"""P1c (E): lämnar kärnans `_extrahera_uppstroms_for_k21` ett tomt band runt projektfönstret?

    PYTHONPATH=src python bench/tillrinning/uppstroms_e_band.py

Kör funktionen på P1:s påhittade värld med projektrutan som `fokus` (som `vatten.2d` med
`uppstroms_inflode`), fångar den yttre mosaiken som den skickar till
`tvad.uppstroms_inflode.extrahera_uppstroms_inflode` och avbryter där (själva inflödet räknas inte).
Räknar celler utan höjd (NaN) i den yttre mosaiken som ligger i projektets egna K1-rutor utanför
`fokus`. Ingenting rättas. Skriver nyckeln `e_band` i `bench/tillrinning/uppstroms.json`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

HAR = Path(__file__).resolve().parent
sys.path.insert(0, str(HAR))

import forenklat_gemensamt as g  # noqa: E402


class _Fangad(Exception):
    pass


def main() -> int:
    import tvad.uppstroms_inflode as ui
    from karna import inbyggda as inb

    fokus = g.fokus_abs((0.0, 0.0, g.SIDA_M, g.SIDA_M))
    m = g.las_mosaik(fokus)
    rutor = m["rutor"]
    fangat: dict[str, Any] = {}

    def fanga(z: Any, ms: Any, geo: Any, mal_geo: Any, *a: Any, **k: Any) -> Any:
        fangat.update({"z": np.array(z), "geo": geo, "mal_geo": mal_geo})
        raise _Fangad

    orig = ui.extrahera_uppstroms_inflode
    ui.extrahera_uppstroms_inflode = fanga  # type: ignore[assignment]
    try:
        tider, mm_h, _ = g.regn_serie()
        inb._extrahera_uppstroms_for_k21(
            "e-band", scenario_rutor=rutor, mal_mark_z=m["mark_z"], mal_markslag=m["markslag"], mal_geo=m["geo"],
            mal_brytlinjer=m["brytlinjer"], tider=tider, mm_h=mm_h, slut_tid_s=None,
            spec={"metod": "tid_area_manning", "min_tillrinning_m2": 500.0, "dt_hydrograf_s": 60.0, "grov_subgrid_faktor": 4},
            avtappning_mm_h=0.0, infiltration_spec=None, takvatten_aktiv=False, takvatten_andel_ledning=0.0,
        )  # fmt: skip
    except _Fangad:
        pass
    finally:
        ui.extrahera_uppstroms_inflode = orig  # type: ignore[assignment]
    z, geo, mal = fangat["z"], fangat["geo"], fangat["mal_geo"]
    px = float(geo.pixelstorlek_x)
    xs = [float(r.x_min) for r in rutor] + [float(r.x_max) for r in rutor]
    ys = [float(r.y_min) for r in rutor] + [float(r.y_max) for r in rutor]
    c0, c1 = int(round((min(xs) - geo.x_min) / px)), int(round((max(xs) - geo.x_min) / px))
    r0, r1 = int(round((geo.y_max - max(ys)) / px)), int(round((geo.y_max - min(ys)) / px))
    egna = np.zeros(z.shape, dtype=bool)
    egna[r0:r1, c0:c1] = True
    mc0 = int(round((mal.x_min - geo.x_min) / px))
    mr0 = int(round((geo.y_max - mal.y_max) / px))
    mal_mask = np.zeros(z.shape, dtype=bool)
    mal_mask[mr0 : mr0 + mal.hojd, mc0 : mc0 + mal.bredd] = True
    band = egna & ~mal_mask
    nan_band = band & ~np.isfinite(z)
    ut = {
        "fokus_relativt_m": [0.0, 0.0, g.SIDA_M, g.SIDA_M],
        "egna_rutor": len(rutor),
        "egna_rutors_utstrackning_relativt_m": [min(xs) - g.E0_M, min(ys) - g.N0_M, max(xs) - g.E0_M, max(ys) - g.N0_M],
        "yttre_mosaik_celler": int(z.size),
        "celler_i_egna_rutor_utanfor_fokus": int(band.sum()),
        "varav_utan_hojd_nan": int(nan_band.sum()),
        "bandets_bredd_m": {"norr": round(max(ys) - fokus[3], 1), "oster": round(max(xs) - fokus[2], 1),
                            "soder": round(fokus[1] - min(ys), 1), "vaster": round(fokus[0] - min(xs), 1)},
        "nan_utanfor_egna_rutor": int((~egna & ~np.isfinite(z)).sum()),
    }  # fmt: skip
    print(json.dumps(ut, ensure_ascii=False))
    p = HAR / "uppstroms.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    data["e_band"] = ut
    p.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
