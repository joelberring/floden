# ruff: noqa: E501
"""Deterministisk 1-sidas besluts- och målkonfliktsmatris för samlade rapporter (F13).

Sammanställer verifierade nyckeltal, före/efter-deltan (utan LLM) och tröskelindikatorer
för aktiva domäner samt alltid en uttryckligt spärrad rad för buller så länge
`NORD2000_KONFORM = False` eller `RAPPORT_SPARRAD = True`.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Final

from rapport.pastaende import Belagg, formatera_tal, minsta_steg, ordna_fordjupning, standardsteg
from rapport.samlad import AMNE_TILL_PREFIX, AMNES_ETIKETT, aktiva_amnen, buller_sparr_info
from rapport.skissmall import Tabell

if TYPE_CHECKING:
    from rapport.skissrapport import PlanerarFigurer, Rapport, RapportTjanst

_GILTIGA_AMNEN: Final[frozenset[str]] = frozenset(
    {"skyfall", "dagsljus", "sol", "ekologi", "luft", "mikroklimat", "utci", "buller"}
)
_NORMALISERA_AMNE: Final[dict[str, str]] = {"sol": "dagsljus", "utci": "mikroklimat"}
_DOMANORDNING: Final[tuple[str, ...]] = ("skyfall", "dagsljus", "mikroklimat", "ekologi", "luft", "buller")
_DOMAN_PREFIX: Final[dict[str, tuple[str, ...]]] = {
    **AMNE_TILL_PREFIX,
    "mikroklimat": ("SO", "DL"),
}
_FORDJUPNING_ETIKETT: Final[dict[str, str]] = {
    "ja": "Ja",
    "nej": "Nej",
    "kan_inte_avgoras": "Ej avgjort",
}
_SAKNAS: Final[str] = "Underlag saknas"


def _finite(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _fmt_val(
    varde: float,
    enhet: str | None,
    steg: float,
    *,
    tecken: bool = False,
    visa_enhet: bool = True,
) -> str:
    txt = formatera_tal(varde, enhet, steg, visa_enhet=visa_enhet, tecken=tecken)
    if tecken and not txt.startswith(("+", "−", "-")):
        return "+" + txt
    return txt


def _fmt_yta(varde_m2: float, cell_m: float = 1.0, *, tecken: bool = False) -> str:
    steg = max(1.0, cell_m * cell_m)
    return _fmt_val(varde_m2, "m²", steg, tecken=tecken)


def _fmt_belagg(b: Belagg, *, tecken: bool = False, visa_enhet: bool = True) -> str:
    v = _finite(b.varde)
    if v is None:
        return _SAKNAS
    steg = standardsteg(b.enhet, v, b.upplosning)
    if b.enhet == "%" and b.upplosning > 0 and b.upplosning <= 0.1:
        steg = max(0.1, minsta_steg(b.upplosning))
    return _fmt_val(v, b.enhet, steg, tecken=tecken, visa_enhet=visa_enhet)


def _matchande_belagg(r: Rapport, *nyckelord: str) -> list[Belagg]:
    ut: list[Belagg] = []
    for p in getattr(r, "pastaenden", ()):
        for b in p.belagg:
            if all(k in b.adress for k in nyckelord):
                ut.append(b)
    return ut


def _forsta_belagg(r: Rapport, *nyckelord: str) -> tuple[float | None, Belagg | None]:
    traff = _matchande_belagg(r, *nyckelord)
    if not traff:
        return None, None
    b = traff[0]
    return _finite(b.varde), b


def _scenario_par(r: Rapport, amne: str) -> tuple[str | None, str | None]:
    from rapport.samlad import korning_amnen

    for k in getattr(r, "korningar", ()):
        if amne in korning_amnen(k) and k.get("jamforelser"):
            j = k["jamforelser"][0]
            return str(j["fore"]), str(j["efter"])
    for k in getattr(r, "korningar", ()):
        if k.get("jamforelser"):
            j = k["jamforelser"][0]
            return str(j["fore"]), str(j["efter"])
    return None, None


def _fordjupning_for_doman(r: Rapport, doman: str) -> str:
    prefix = _DOMAN_PREFIX.get(doman, ())
    vals = [
        p.fordjupning
        for p in getattr(r, "pastaenden", ())
        if p.status != "ej_tillampligt" and (not prefix or str(p.fraga_id).startswith(prefix))
    ]
    if not vals:
        return "–"
    return _FORDJUPNING_ETIKETT.get(ordna_fordjupning(vals), "–")


def _har_utci_belagg(r: Rapport) -> bool:
    return any(
        b.losare == "mikroklimat.utci" or b.adress.startswith("utci.")
        for p in getattr(r, "pastaenden", ())
        for b in p.belagg
    )


def _normalisera_domaner(r: Rapport, amnen: Sequence[str] | None) -> tuple[str, ...]:
    if amnen is None:
        aktiva = list(aktiva_amnen(r))
        ut: list[str] = []
        for a in aktiva:
            ut.append(a)
            if a == "dagsljus" and _har_utci_belagg(r):
                ut.append("mikroklimat")
        if _har_utci_belagg(r) and "mikroklimat" not in ut:
            ut.append("mikroklimat")
        return tuple(ut)
    if not amnen:
        raise ValueError("Minst en domännyckel krävs för beslutsmatrisen.")
    valda: set[str] = set()
    for ra in amnen:
        ren = str(ra).strip().lower()
        if ren not in _GILTIGA_AMNEN:
            raise ValueError(
                f"Okänd domännyckel {ra!r} i beslutsmatrisen. Tillåtna: {sorted(_GILTIGA_AMNEN)}."
            )
        valda.add(_NORMALISERA_AMNE.get(ren, ren))
    return tuple(d for d in _DOMANORDNING if d in valda)


def _skyfall_rad(r: Rapport, pf: PlanerarFigurer | None, har_jfr: bool) -> tuple[str, ...]:
    etikett = AMNES_ETIKETT["skyfall"]
    troskel = "≥ 0,20 m framkoml., ≥ 0,30 m skada"
    fordj = _fordjupning_for_doman(r, "skyfall")

    tr_f = getattr(pf, "trosklar_fore", None) if pf is not None else None
    tr_e = getattr(pf, "trosklar_efter", None) if pf is not None else None

    if har_jfr:
        fore_sc, efter_sc = _scenario_par(r, "skyfall")
        df: float | None = None
        de: float | None = None
        y20_f: float | None = None
        y20_e: float | None = None
        c_e = 1.0
        fore_nan = False
        efter_nan = False

        if tr_f is not None:
            df = _finite(tr_f.max_djup_m)
            y20_f = _finite(tr_f.yta_over_0_2m_m2)
            if df is not None and y20_f is not None:
                c_f = _finite(tr_f.cellstorlek_m) or 1.0
                fore_s = f"Max {_fmt_val(df, 'm', 0.01)}; ≥20 cm {_fmt_yta(y20_f, c_f)}"
            else:
                fore_s = _SAKNAS
                fore_nan = True
        else:
            df_v, b_df = _forsta_belagg(r, f".{fore_sc}.max_djup" if fore_sc else ".fore.", "max_djup")
            if b_df is None:
                df_v, b_df = _forsta_belagg(r, ".fore.max_djup_m")
            df = df_v
            fore_nan = b_df is not None and df_v is None
            fore_s = _fmt_belagg(b_df) if (b_df is not None and df_v is not None) else _SAKNAS

        if tr_e is not None:
            schakt_proj = bool(getattr(pf, "schakt_inom_projekt", False))
            djup_utan = _finite(getattr(pf, "projekt_max_djup_utan_schakt_m", None))
            de = djup_utan if (schakt_proj and djup_utan is not None) else _finite(tr_e.max_djup_m)
            y20_e = _finite(tr_e.yta_over_0_2m_m2)
            if de is not None and y20_e is not None:
                c_e = _finite(tr_e.cellstorlek_m) or 1.0
                efter_s = f"Max {_fmt_val(de, 'm', 0.01)}; ≥20 cm {_fmt_yta(y20_e, c_e)}"
            else:
                efter_s = _SAKNAS
                efter_nan = True
        else:
            de_v, b_de = _forsta_belagg(r, f".{efter_sc}.max_djup" if efter_sc else ".efter.", "max_djup")
            if b_de is None:
                de_v, b_de = _forsta_belagg(r, ".efter.max_djup_m")
            de = de_v
            efter_nan = b_de is not None and de_v is None
            efter_s = _fmt_belagg(b_de) if (b_de is not None and de_v is not None) else _SAKNAS

        if fore_nan or efter_nan:
            delta_s = "-"
        elif (
            tr_f is not None
            and tr_e is not None
            and df is not None
            and de is not None
            and y20_f is not None
            and y20_e is not None
        ):
            delta_s = f"{_fmt_val(de - df, 'm', 0.01, tecken=True)}; {_fmt_yta(y20_e - y20_f, c_e, tecken=True)}"
        elif df is not None and de is not None:
            delta_s = _fmt_val(de - df, "m", 0.01, tecken=True)
        else:
            dmax_v, b_dmax = _forsta_belagg(r, "jamforelse.", ".max_okning")
            if b_dmax is None:
                dmax_v, b_dmax = _forsta_belagg(r, ".max_okning")
            dyok_v, b_dyok = _forsta_belagg(r, "jamforelse.", ".yta_okning_m2")
            if dmax_v is not None and b_dmax is not None:
                delta_s = _fmt_belagg(b_dmax, tecken=True)
            elif dyok_v is not None and b_dyok is not None:
                delta_s = _fmt_belagg(b_dyok, tecken=True)
            else:
                delta_s = "-"
        if fore_s == _SAKNAS and efter_s == _SAKNAS:
            delta_s = "-"
        return (etikett, fore_s, efter_s, delta_s, troskel, fordj)

    tr_en = tr_e or tr_f
    if tr_en is not None:
        d_en = _finite(tr_en.max_djup_m)
        y20_en = _finite(tr_en.yta_over_0_2m_m2)
        if d_en is not None and y20_en is not None:
            c_en = _finite(tr_en.cellstorlek_m) or 1.0
            nu_s = f"Max {_fmt_val(d_en, 'm', 0.01)}; ≥20 cm {_fmt_yta(y20_en, c_en)}"
            return (etikett, nu_s, troskel, fordj)
        return (etikett, _SAKNAS, troskel, fordj)
    d_v, b_d = _forsta_belagg(r, ".max_djup.max")
    if b_d is None:
        d_v, b_d = _forsta_belagg(r, ".max_djup_m")
    nu_s = _fmt_belagg(b_d) if (b_d is not None and d_v is not None) else _SAKNAS
    return (etikett, nu_s, troskel, fordj)


def _dagsljus_rad(r: Rapport, pf: PlanerarFigurer | None, har_jfr: bool) -> tuple[str, ...]:
    etikett = AMNES_ETIKETT["dagsljus"]
    troskel = "BRE VSC ≥ 27 % / 15 %"
    fordj = _fordjupning_for_doman(r, "dagsljus")

    fore_sc, efter_sc = _scenario_par(r, "dagsljus")
    sol_f_v, b_sol_f = _forsta_belagg(r, "omrade.hela_omradet.", ".soltimmar.medel")
    if b_sol_f is None:
        sol_f_v, b_sol_f = _forsta_belagg(r, ".soltimmar.medel")

    vsc_min_v, b_vsc_min = _forsta_belagg(r, "fasad.", ".vsc_min_procent")
    vsc_under_v, b_vsc_under = _forsta_belagg(r, "fasad.", ".antal_under_grans")
    forl_v, b_forl = _forsta_belagg(r, "jamforelse.", "yta_minskning_over_1h_m2")
    if b_forl is None:
        forl_v, b_forl = _forsta_belagg(r, "jamforelse.", "yta_minskning_m2")
    nytt_v, b_nytt = _forsta_belagg(r, "fasadjamforelse.", ".antal_nytt_under_grans")
    under_e_v, b_under_e = _forsta_belagg(r, "fasadjamforelse.", ".antal_under_grans_efter")
    sol_e_v, b_sol_e = (
        _forsta_belagg(r, f".{efter_sc}.soltimmar.medel") if efter_sc else (None, None)
    )

    # Om något centralt dagsljusbelägg innehåller NaN ska det aldrig maskas av fallback-mått.
    har_nan_belagg = any(
        b is not None and _finite(b.varde) is None
        for b in (b_sol_f, b_vsc_min, b_vsc_under, b_forl, b_nytt, b_under_e, b_sol_e)
    )
    if har_nan_belagg:
        return (
            (etikett, _SAKNAS, _SAKNAS, "-", troskel, fordj)
            if har_jfr
            else (etikett, _SAKNAS, troskel, fordj)
        )

    fore_delar: list[str] = []
    if b_sol_f is not None and sol_f_v is not None:
        fore_delar.append(f"Sol {_fmt_belagg(b_sol_f)}/d")
    if b_vsc_min is not None and vsc_min_v is not None:
        fore_delar.append(f"VSC min {_fmt_belagg(b_vsc_min)}")
    elif b_vsc_under is not None and vsc_under_v is not None:
        fore_delar.append(f"VSC <27%: {_fmt_belagg(b_vsc_under, visa_enhet=False)} st")

    if not fore_delar and pf is not None and pf.utsatta_byggnader:
        ub0 = min(pf.utsatta_byggnader, key=lambda u: u.vsc_min_procent)
        v_min = _finite(ub0.vsc_min_procent)
        if v_min is not None:
            fore_delar.append(f"VSC min {_fmt_val(v_min, '%', 0.1)}")

    fore_s = "; ".join(fore_delar) if fore_delar else _SAKNAS

    if not har_jfr:
        return (etikett, fore_s, troskel, fordj)

    efter_delar: list[str] = []
    if b_sol_e is not None and sol_e_v is not None:
        efter_delar.append(f"Sol {_fmt_belagg(b_sol_e)}/d")
    elif b_forl is not None and forl_v is not None:
        efter_delar.append(f"Solförl. >1 h: {_fmt_belagg(b_forl)}")
    if b_under_e is not None and under_e_v is not None:
        efter_delar.append(f"VSC <27%: {_fmt_belagg(b_under_e, visa_enhet=False)} st")
    elif b_nytt is not None and nytt_v is not None:
        efter_delar.append(f"Nya <27%: {_fmt_belagg(b_nytt, visa_enhet=False)} st")
    efter_s = "; ".join(efter_delar) if efter_delar else _SAKNAS

    delta_delar: list[str] = []
    if sol_f_v is not None and sol_e_v is not None:
        delta_delar.append(f"{_fmt_val(sol_e_v - sol_f_v, 'h', 0.1, tecken=True)}/d")
    elif forl_v is not None and b_forl is not None:
        steg_f = standardsteg(b_forl.enhet, forl_v, b_forl.upplosning)
        delta_delar.append(_fmt_val(-abs(forl_v), b_forl.enhet, steg_f, tecken=True))
    if nytt_v is not None:
        delta_delar.append(f"{_fmt_val(nytt_v, 'st', 1.0, tecken=True)} <27%")
    elif vsc_under_v is not None and under_e_v is not None:
        delta_delar.append(f"{_fmt_val(under_e_v - vsc_under_v, 'st', 1.0, tecken=True)} <27%")
    delta_s = "; ".join(delta_delar) if delta_delar else "-"

    if fore_s == _SAKNAS and efter_s == _SAKNAS:
        delta_s = "-"
    return (etikett, fore_s, efter_s, delta_s, troskel, fordj)


def _mikroklimat_rad(r: Rapport, har_jfr: bool) -> tuple[str, ...]:
    etikett = "Mikroklimat (UTCI)"
    troskel = "UTCI > 32 °C stark stress"
    fordj = _fordjupning_for_doman(r, "mikroklimat")

    fore_sc, efter_sc = _scenario_par(r, "dagsljus")
    utci_all = _matchande_belagg(r, "utci.", "utci_medel_c")
    b_u_f = (
        next((b for b in utci_all if fore_sc and f"utci.{fore_sc}." in b.adress), None)
        or next((b for b in utci_all if fore_sc and fore_sc in b.scenarier), None)
        or next((b for b in utci_all if "utci.fore." in b.adress), None)
        or (utci_all[0] if utci_all else None)
    )
    b_u_e = (
        next((b for b in utci_all if efter_sc and f"utci.{efter_sc}." in b.adress), None)
        or next(
            (b for b in utci_all if b is not b_u_f and efter_sc and efter_sc in b.scenarier),
            None,
        )
        or next(
            (
                b
                for b in utci_all
                if b is not b_u_f
                and (
                    "utci.efter." in b.adress
                    or (
                        b_u_f is not None
                        and (b.scenarier != b_u_f.scenarier or b.adress != b_u_f.adress)
                    )
                )
            ),
            None,
        )
    )
    u_f_v = _finite(b_u_f.varde) if b_u_f is not None else None
    u_e_v = _finite(b_u_e.varde) if b_u_e is not None else None
    if any(b is not None and _finite(b.varde) is None for b in (b_u_f, b_u_e)):
        return (
            (etikett, _SAKNAS, _SAKNAS, "-", troskel, fordj)
            if har_jfr
            else (etikett, _SAKNAS, troskel, fordj)
        )
    fore_s = _fmt_belagg(b_u_f) if (b_u_f is not None and u_f_v is not None) else _SAKNAS
    if not har_jfr:
        return (etikett, fore_s, troskel, fordj)
    efter_s = _fmt_belagg(b_u_e) if (b_u_e is not None and u_e_v is not None) else _SAKNAS
    delta_s = (
        _fmt_val(u_e_v - u_f_v, "°C", 0.1, tecken=True)
        if (u_f_v is not None and u_e_v is not None)
        else "-"
    )
    return (etikett, fore_s, efter_s, delta_s, troskel, fordj)


def _ekologi_rad(r: Rapport, har_jfr: bool) -> tuple[str, ...]:
    etikett = AMNES_ETIKETT["ekologi"]
    troskel = "Konnektivitet (ECA, skiss)"
    fordj = _fordjupning_for_doman(r, "ekologi")

    fore_sc, efter_sc = _scenario_par(r, "ekologi")
    eca_all = _matchande_belagg(r, ".eca_m2")
    if any(_finite(b.varde) is None for b in eca_all):
        return (
            (etikett, _SAKNAS, _SAKNAS, "-", troskel, fordj)
            if har_jfr
            else (etikett, _SAKNAS, troskel, fordj)
        )

    b_eca_f = (
        next((b for b in eca_all if fore_sc and fore_sc in b.scenarier), None)
        or (eca_all[0] if eca_all else None)
    )
    b_eca_e = (
        next((b for b in eca_all if efter_sc and efter_sc in b.scenarier), None)
        or (eca_all[1] if len(eca_all) >= 2 else None)
    )
    dp_v, b_dp = _forsta_belagg(r, "ekojamforelse.", ".delta_eca_procent")
    dm_v, b_dm = _forsta_belagg(r, "ekojamforelse.", ".delta_eca_m2")
    if any(b is not None and _finite(b.varde) is None for b in (b_dp, b_dm)):
        return (
            (etikett, _SAKNAS, _SAKNAS, "-", troskel, fordj)
            if har_jfr
            else (etikett, _SAKNAS, troskel, fordj)
        )

    gyf_all = _matchande_belagg(r, "gyf.", ".gyf")
    gyf_f = next((b for b in gyf_all if fore_sc and fore_sc in b.scenarier), None) or (
        gyf_all[0] if gyf_all else None
    )
    gyf_e = next((b for b in gyf_all if efter_sc and efter_sc in b.scenarier), None) or (
        gyf_all[1] if len(gyf_all) >= 2 else None
    )

    def _eca_gyf(b_eca: Belagg | None, b_gyf: Belagg | None) -> str:
        delar: list[str] = []
        if b_eca is not None and _finite(b_eca.varde) is not None:
            delar.append(f"ECA {_fmt_belagg(b_eca)}")
        if b_gyf is not None and _finite(b_gyf.varde) is not None:
            delar.append(f"GYF {_fmt_belagg(b_gyf)}")
        return "; ".join(delar) if delar else _SAKNAS

    fore_s = _eca_gyf(b_eca_f, gyf_f)
    if not har_jfr:
        return (etikett, fore_s, troskel, fordj)

    efter_s = _eca_gyf(b_eca_e, gyf_e)
    if dp_v is not None and b_dp is not None:
        delta_s = _fmt_belagg(b_dp, tecken=True)
    elif dm_v is not None and b_dm is not None:
        delta_s = _fmt_belagg(b_dm, tecken=True)
    elif b_eca_f is not None and b_eca_e is not None:
        vf, ve = _finite(b_eca_f.varde), _finite(b_eca_e.varde)
        delta_s = _fmt_yta(ve - vf, tecken=True) if (vf is not None and ve is not None) else "-"
    else:
        delta_s = "-"

    if fore_s == _SAKNAS and efter_s == _SAKNAS:
        delta_s = "-"
    return (etikett, fore_s, efter_s, delta_s, troskel, fordj)


def _luft_intervall_text(r: Rapport, prefix: str) -> tuple[str, float | None, float | None, bool]:
    lo_v, b_lo = _forsta_belagg(r, prefix, ".lagst_antal_dygn")
    hi_v, b_hi = _forsta_belagg(r, prefix, ".hogst_antal_dygn")
    if any(b is not None and _finite(b.varde) is None for b in (b_lo, b_hi)):
        return _SAKNAS, None, None, True
    if lo_v is None or hi_v is None:
        return _SAKNAS, None, None, False
    lo_s = _fmt_val(lo_v, None, 1.0, visa_enhet=False)
    hi_s = _fmt_val(hi_v, "dygn", 1.0)
    return f"PM10 {lo_s}–{hi_s}/år", lo_v, hi_v, False


def _luft_rad(r: Rapport, har_jfr: bool) -> tuple[str, ...]:
    etikett = AMNES_ETIKETT["luft"]
    troskel = "MKN PM10 35 dygn; NO2 40 µg/m³"
    fordj = _fordjupning_for_doman(r, "luft")

    fore_s, lo_f, hi_f, nan_f = _luft_intervall_text(r, "mkn_fore")
    if not nan_f and fore_s == _SAKNAS:
        fore_s, lo_f, hi_f, nan_f = _luft_intervall_text(r, "luft_fore")

    if not har_jfr:
        return (etikett, _SAKNAS if nan_f else fore_s, troskel, fordj)

    efter_s, lo_e, hi_e, nan_e = _luft_intervall_text(r, "mkn_efter")
    if not nan_e and efter_s == _SAKNAS:
        efter_s, lo_e, hi_e, nan_e = _luft_intervall_text(r, "luft_efter")

    if nan_f or nan_e:
        return (etikett, _SAKNAS, _SAKNAS, "-", troskel, fordj)

    if hi_f is not None and hi_e is not None:
        delta_s = _fmt_val(hi_e - hi_f, "dygn", 1.0, tecken=True)
    else:
        delta_s = "-"
    if fore_s == _SAKNAS and efter_s == _SAKNAS:
        delta_s = "-"
    return (etikett, fore_s, efter_s, delta_s, troskel, fordj)


def _buller_rad(r: Rapport, har_jfr: bool) -> tuple[str, ...]:
    sparr = buller_sparr_info()
    sparr_kod = (
        f"NORD2000_KONFORM = {sparr['nord2000_konform']}; "
        f"RAPPORT_SPARRAD = {sparr['rapport_sparrad']}"
    )
    if sparr["sparrad"]:
        if har_jfr:
            return (
                "Buller (spärrat)",
                "Spärrat",
                "Spärrat",
                "-",
                f"Ej prövat ({sparr_kod})",
                "Spärrat",
            )
        return (
            "Buller (spärrat)",
            f"Spärrat ({sparr_kod})",
            "Ej prövat — spärrat",
            "Spärrat",
        )

    fordj = _fordjupning_for_doman(r, "buller")
    fore_sc, efter_sc = _scenario_par(r, "buller")
    val_f, bel_f = (
        _forsta_belagg(r, f".{fore_sc}.", "laeq_max_dba")
        if fore_sc
        else (None, None)
    )
    if bel_f is None:
        val_f, bel_f = _forsta_belagg(r, "laeq_max_dba")
    fore_s = _fmt_belagg(bel_f) if bel_f is not None else "Inget underlag"
    troskel = f"Skiss (NORD2000_KONFORM = {sparr['nord2000_konform']})"
    if not har_jfr:
        return ("Buller (skiss)", fore_s, troskel, fordj if fordj != "–" else "Ja")

    val_e, bel_e = (
        _forsta_belagg(r, f".{efter_sc}.", "laeq_max_dba")
        if efter_sc
        else (None, None)
    )
    efter_s = _fmt_belagg(bel_e) if bel_e is not None else fore_s
    if val_f is not None and val_e is not None:
        delta_s = _fmt_val(val_e - val_f, "dBA", 0.1, tecken=True)
    else:
        delta_s = "-"
    return ("Buller (skiss)", fore_s, efter_s, delta_s, troskel, fordj if fordj != "–" else "Ja")


def bygg_beslutsmatris(
    r: Rapport,
    *,
    pf: PlanerarFigurer | None = None,
    amnen: Sequence[str] | None = None,
    tj: RapportTjanst | None = None,
) -> Tabell:
    """Bygger deterministisk 1-sidas besluts- och målkonfliktsmatris (`Tabell`) för samlad rapport.

    - Visar enbart aktiva domäner (inga spökrader) + alltid en spärrad rad för buller utan
      påhittade dB/dBA-värden.
    - Utelämnar deltakolumnen helt när rapporten saknar jämförelser (`jamforelser=[]`).
    - Returnerar `'Underlag saknas'` vid `NaN` eller saknat belägg (aldrig `'nan'`).
    - Kastar `ValueError` om en okänd domännyckel anges i `amnen`.
    """
    del tj  # reserverad för framtida kompletterande underlag; allt hämtas deterministiskt ur r/pf
    domaner = _normalisera_domaner(r, amnen)
    har_jfr = any(bool(k.get("jamforelser")) for k in getattr(r, "korningar", ()))

    rader: list[tuple[str, ...]] = []
    for dom in domaner:
        if dom == "skyfall":
            rader.append(_skyfall_rad(r, pf, har_jfr))
        elif dom == "dagsljus":
            rader.append(_dagsljus_rad(r, pf, har_jfr))
        elif dom == "mikroklimat":
            rader.append(_mikroklimat_rad(r, har_jfr))
        elif dom == "ekologi":
            rader.append(_ekologi_rad(r, har_jfr))
        elif dom == "luft":
            rader.append(_luft_rad(r, har_jfr))

    rader.append(_buller_rad(r, har_jfr))

    if har_jfr:
        return Tabell(
            (
                "Domän",
                "Nuläge (före)",
                "Förslag (efter)",
                "Skillnad / delta",
                "Indikator / tröskel",
                "Fördjupning",
            ),
            tuple(rader),
            (0.13, 0.19, 0.19, 0.16, 0.20, 0.13),
            liten=True,
        )
    return Tabell(
        ("Domän", "Nyckeltal (nuläge)", "Indikator / tröskel", "Fördjupning"),
        tuple(rader),
        (0.17, 0.35, 0.34, 0.14),
        liten=True,
    )


__all__ = ["bygg_beslutsmatris"]
