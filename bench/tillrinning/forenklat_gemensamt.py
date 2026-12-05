"""Gemensamma hjälpfunktioner för P1b (`forenklat_*.py`): indata till 2D och sänkgraf som i kärnan.

Inget här ändrar någon lösare. Funktionerna gör samma steg som `karna.inbyggda` gör inför
`vatten.2d` och `vatten.statisk_fyllning` (sammanfoga K1-rutor, beskära till `fokus`, öppningar,
takvatten), så att mätskripten kan anropa lösarna direkt med randinflöde eller extra regnvolym.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

HAR = Path(__file__).resolve().parent
DATA = HAR / "data"
E0_M = 150000.0
N0_M = 6575000.0
SIDA_M = 1874.0
X_MIN_REL = -1500.0
X_MAX_REL = 3500.0
KOMMUN_PARAMETRAR = {
    "idf": "stockholmsregn-2024",
    "aterkomsttid_ar": 100.0,
    "varaktighet_min": 360.0,
    "klimatfaktor": 1.4,
    "regntyp": "cds",
}


def fokus_abs(rel: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = rel
    return (E0_M + x0, N0_M + y0, E0_M + x1, N0_M + y1)


def alla_rutor(data: Path = DATA) -> list[Any]:
    """Alla K1-rutor i den påhittade världen som kärnans `Ruta` (via frågan `statisk_runt1500`)."""
    from karna.korplan import planera
    from karna.resultatcache import ResultatCache
    from karna.utredning import las_fraga

    f = las_fraga(data / "fragor" / "statisk_runt1500.toml")
    plan = planera(f, ResultatCache(Path(tempfile.mkdtemp(prefix="p1b-plan-"))))
    return list(plan.jobb[0].scenario.rutor)


def rutor_for(fokus: tuple[float, float, float, float], data: Path = DATA) -> list[Any]:
    """Rutorna som överlappar `fokus`, som `karna.korplan.planera` väljer dem."""
    from karna.korplan import _overlappar_fokus

    return [r for r in alla_rutor(data) if _overlappar_fokus(r, fokus)]


def regn_serie() -> tuple[list[float], list[float], float]:
    """Stockholms förval (Stockholmsregn 2024, 100 år, 360 min, klimatfaktor 1,4, CDS)."""
    from gemensamt.regn import skapa_regn_fran_idf_kalla

    p = KOMMUN_PARAMETRAR
    s = skapa_regn_fran_idf_kalla(
        str(p["idf"]), float(p["aterkomsttid_ar"]), klimatfaktor=float(p["klimatfaktor"]),
        typ=str(p["regntyp"]), varaktighet_min=float(p["varaktighet_min"]),
    )  # fmt: skip
    return list(s.tid_s), list(s.intensitet_mm_h), float(s.total_djup_mm)


def las_mosaik(fokus: tuple[float, float, float, float], data: Path = DATA) -> dict[str, Any]:
    """Som `TvadLokalTroghet.kor`: sammanfoga, beskär till fokus, öppningar, takvatten."""
    from karna.inbyggda import (
        _beskar_mosaik_till_fokus,
        _las_sammanfogade_rutor_med_recipient,
        _las_takpolygoner_for_rutor,
    )
    from sankgraf.hierarki import _applicera_oppningar
    from sankgraf.takvatten import bygg_takvatten
    from sankgraf.typer import MARKSLAG_BYGGNAD

    rutor = rutor_for(fokus, data)
    geo, mark_z, _, markslag, bryt, opp, rec = _las_sammanfogade_rutor_med_recipient(
        "p1b", rutor
    )
    geo, mark_z, _, markslag, rec = _beskar_mosaik_till_fokus(
        geo, mark_z, None, markslag, rec, fokus
    )
    raa = markslag
    if opp:
        mark_z, markslag = _applicera_oppningar(mark_z, markslag, geo, opp)
    oppning_mask = (
        np.asarray((raa == MARKSLAG_BYGGNAD) & (markslag != MARKSLAG_BYGGNAD), dtype=np.bool_)
        if opp
        else None
    )
    tak = bygg_takvatten(
        mark_z, markslag, geo, byggnader=_las_takpolygoner_for_rutor(rutor), andel_ledning=0.0,
        oppning_mask=oppning_mask if (oppning_mask is not None and oppning_mask.any()) else None,
    )  # fmt: skip
    return {
        "rutor": rutor, "geo": geo, "mark_z": mark_z, "markslag": markslag,
        "brytlinjer": list(bryt), "recipient": rec, "takvatten": tak,
    }  # fmt: skip


def las_mosaik_sankgraf(
    fokus: tuple[float, float, float, float], data: Path = DATA
) -> dict[str, Any]:
    """Indata till sänkgrafen som `_bygg_sankgraf_for_rutor` (flerrutorsvägen) läser dem."""
    from karna.inbyggda import (
        _beskar_mosaik_till_fokus,
        _las_sammanfogade_rutor_med_recipient,
        _las_takpolygoner_for_rutor,
    )

    rutor = rutor_for(fokus, data)
    geo, mark, osak, slag, bryt, opp, rec = _las_sammanfogade_rutor_med_recipient("p1b", rutor)
    geo, mark, osak, slag, rec = _beskar_mosaik_till_fokus(geo, mark, osak, slag, rec, fokus)
    return {
        "rutor": rutor, "geo": geo, "mark_z": mark, "osak_z": osak, "markslag": slag,
        "brytlinjer": list(bryt), "oppningar": list(opp), "recipient": rec,
        "takpolygoner": _las_takpolygoner_for_rutor(rutor),
    }  # fmt: skip


def statisk_fyllning_fran_mosaik(
    m: dict[str, Any], regn_m: float | NDArray[np.float64]
) -> tuple[Any, Any]:
    """`vatten.statisk_fyllning` som i kärnans flerrutorsväg, men med valfritt regnraster.

    Samma steg som `karna.inbyggda._bygg_sankgraf_for_rutor` (bygg_sankgraf, takvatten med
    öppningsmask) och `StatiskFyllning.kor` (statisk_fyllning utan avtappning). Ett regnraster
    (m per cell) används för att lägga randinflödets volym i ingångscellerna.
    """
    from dataclasses import replace

    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.takvatten import bygg_takvatten
    from sankgraf.typer import MARKSLAG_BYGGNAD

    kw: dict[str, Any] = {"brytlinjer": m["brytlinjer"], "oppningar": m["oppningar"]}
    if m["recipient"] is not None:
        kw["recipient_mask"] = m["recipient"]
    graf = bygg_sankgraf(m["mark_z"], m["osak_z"], m["markslag"], m["geo"], **kw)
    oppning_mask = np.asarray(
        (m["markslag"] == MARKSLAG_BYGGNAD) & (graf.markslag != MARKSLAG_BYGGNAD), dtype=np.bool_
    )
    tv = bygg_takvatten(
        graf.mark_z, graf.markslag, graf.geo, byggnader=m["takpolygoner"], andel_ledning=0.0,
        oppning_mask=oppning_mask if np.any(oppning_mask) else None,
    )  # fmt: skip
    graf = replace(graf, takvatten=tv)
    return graf, statisk_fyllning(graf, regn_m)


def omrade_ur(a: NDArray[Any], geo: Any) -> NDArray[np.float64]:
    """Skär ut projektområdet (1 874 x 1 874 m) ur ett raster med geotransform `geo`."""
    px = float(geo.pixelstorlek_x)
    c0 = int(round((E0_M - float(geo.x_min)) / px))
    r0 = int(round((float(geo.y_max) - (N0_M + SIDA_M)) / px))
    n = int(round(SIDA_M / px))
    ut = np.asarray(a, dtype=np.float64)[r0 : r0 + n, c0 : c0 + n]
    if ut.shape != (n, n) or r0 < 0 or c0 < 0:
        raise ValueError(f"Rastret täcker inte projektområdet (form {ut.shape}).")
    return np.where(np.isfinite(ut), ut, 0.0)
