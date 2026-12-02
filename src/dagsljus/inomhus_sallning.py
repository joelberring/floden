"""BRE 209-klassning, grannpåverkan och översiktlig typrums-DF-sållning (Nivå 3A, skiss).

Modulen beräknar:
1. Fyrgradig BRE 209-klassning av vertikal himmelskomponent (VSC) på fasadpunkter.
2. Grannpåverkan enligt BRE 209 (dubbelt villkor: ``VSC_efter < 27 %`` OCH
   ``VSC_efter / VSC_före < 0,80``).
3. Deterministisk, parametriserad typrumssållning av medeldagsljusfaktor (DF) enligt
   Lynes/Hopkinson split-flux-metod samt nödvändig glasandel av golvarea för ``DF = 1,0 %``.

Alla DF-resultat märks uttryckligen ``metodstatus = "skiss"`` med angivna typrumsparametrar:
fasadpunkterna kommer från K11-genererade punkter och inga verkliga fönster eller planlösningar
antas eller uppfinns.
"""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from dagsljus.matt import VSC_OSKYMD
from gemensamt.hash import sha256_fil

VSC_OSKYMD_PROCENT: Final[float] = 100.0 * VSC_OSKYMD
BRE_GOD_GRANS_PROCENT: Final[float] = 27.0
BRE_BEGRANSAD_GRANS_PROCENT: Final[float] = 15.0
BRE_KRITISK_GRANS_PROCENT: Final[float] = 5.0
BRE_GRANNPAVERKAN_KVOT: Final[float] = 0.80

# Referensgeometri för typrummet i Nivå 3A (bredd B = 4,0 m, rumshöjd H = 2,7 m,
# referensdjup d_ref = 4,0 m, höjd över fönstermitt till ovanliggande balkong h_b = 1,5 m).
_TYPRUM_BREDD_M: Final[float] = 4.0
_TYPRUM_HOJD_M: Final[float] = 2.7
_TYPRUM_REF_DJUP_M: Final[float] = 4.0
_TYPRUM_BALKONG_HOJD_M: Final[float] = 1.5

STANDARD_TYPRUM_PARAMETRAR: Final[dict[str, float]] = {
    "glasandel_av_golv": 0.15,
    "ljustransmittans": 0.70,
    "rumsdjup_m": 4.0,
    "medelreflektans": 0.50,
    "balkong_utkragning_m": 0.0,
}
GLASANDEL_SPANN: Final[tuple[float, float]] = (0.10, 0.15)


@dataclass(frozen=True)
class Bre209Klass:
    """Fyrgradig BRE 209-klassificering av VSC på fasad."""

    klass: str
    etikett: str
    farg: str
    farg_namn: str
    troskel_min_procent: float
    troskel_max_procent: float | None


@dataclass(frozen=True)
class GrannpaverkanBre:
    """Resultat av BRE 209:s dubbla villkor för grannpåverkan."""

    paverkad: bool
    kvot: float
    vsc_fore: float
    vsc_efter: float


@dataclass(frozen=True)
class TyprumDfResultat:
    """Resultat av deterministisk Lynes/Hopkinson split-flux-sållning (Nivå 3A, skiss)."""

    metodstatus: str
    df_procent: float
    df_spann_min_procent: float
    df_spann_max_procent: float
    nodvandig_glasandel: float
    bre_klass: str
    bre_etikett: str
    vsc_procent: float
    glasandel_av_golv: float
    ljustransmittans: float
    rumsdjup_m: float
    medelreflektans: float
    balkong_utkragning_m: float


def _kontrollera_tal(varde: Any, namn: str) -> float:
    if isinstance(varde, bool) or not isinstance(varde, int | float):
        raise ValueError(f"{namn} måste vara ett ändligt tal, fick {varde!r}.")
    v = float(varde)
    if not math.isfinite(v):
        raise ValueError(f"{namn} måste vara ett ändligt tal, fick {varde!r}.")
    return v


def _kontrollera_vsc(vsc_procent: Any, namn: str = "vsc_procent") -> float:
    v = _kontrollera_tal(vsc_procent, namn)
    if v < 0.0 or v > 100.0:
        raise ValueError(f"{namn} måste ligga i [0, 100], fick {v}.")
    return v


def klassificera_bre_209(vsc_procent: float) -> Bre209Klass:
    """Klassificerar VSC (%) i BRE 209:s fyrgradiga skala (Grön/Gul/Orange/Röd)."""
    v = _kontrollera_vsc(vsc_procent)
    if v >= BRE_GOD_GRANS_PROCENT:
        return Bre209Klass(
            klass="god",
            etikett="Grön · God (≥ 27 %)",
            farg="#3E8268",
            farg_namn="gron",
            troskel_min_procent=27.0,
            troskel_max_procent=None,
        )
    if v >= BRE_BEGRANSAD_GRANS_PROCENT:
        return Bre209Klass(
            klass="begransad",
            etikett="Gul · Begränsad (15–27 %)",
            farg="#E8CF6B",
            farg_namn="gul",
            troskel_min_procent=15.0,
            troskel_max_procent=27.0,
        )
    if v >= BRE_KRITISK_GRANS_PROCENT:
        return Bre209Klass(
            klass="starkt_begransad",
            etikett="Orange · Starkt begränsad (5–15 %)",
            farg="#C96F3B",
            farg_namn="orange",
            troskel_min_procent=5.0,
            troskel_max_procent=15.0,
        )
    return Bre209Klass(
        klass="kritisk",
        etikett="Röd · Kritisk (< 5 %)",
        farg="#7A2018",
        farg_namn="rod",
        troskel_min_procent=0.0,
        troskel_max_procent=5.0,
    )


def grannpaverkan_bre(vsc_fore: float, vsc_efter: float) -> GrannpaverkanBre:
    """Prövar BRE 209:s dubbla villkor för betydande grannpåverkan:

    ``vsc_efter < 27 %`` OCH ``vsc_fore > 0`` OCH ``(vsc_efter / vsc_fore) < 0,80``.
    """
    fore = _kontrollera_vsc(vsc_fore, "vsc_fore")
    efter = _kontrollera_vsc(vsc_efter, "vsc_efter")
    if fore == 0.0:
        return GrannpaverkanBre(paverkad=False, kvot=0.0, vsc_fore=fore, vsc_efter=efter)
    kvot = efter / fore
    paverkad = (efter < BRE_GOD_GRANS_PROCENT) and (kvot < BRE_GRANNPAVERKAN_KVOT)
    return GrannpaverkanBre(paverkad=paverkad, kvot=kvot, vsc_fore=fore, vsc_efter=efter)


def _validera_rumsparametrar(
    *,
    glasandel_av_golv: float,
    ljustransmittans: float,
    rumsdjup_m: float,
    medelreflektans: float,
    balkong_utkragning_m: float,
) -> dict[str, float]:
    g = _kontrollera_tal(glasandel_av_golv, "glasandel_av_golv")
    t = _kontrollera_tal(ljustransmittans, "ljustransmittans")
    d = _kontrollera_tal(rumsdjup_m, "rumsdjup_m")
    r = _kontrollera_tal(medelreflektans, "medelreflektans")
    b = _kontrollera_tal(balkong_utkragning_m, "balkong_utkragning_m")
    if g <= 0.0:
        raise ValueError(f"glasandel_av_golv måste vara > 0, fick {g}.")
    if not (0.0 < t <= 1.0):
        raise ValueError(f"ljustransmittans måste ligga i (0, 1], fick {t}.")
    if d <= 0.0:
        raise ValueError(f"rumsdjup_m måste vara > 0, fick {d}.")
    if not (0.0 <= r < 1.0):
        raise ValueError(f"medelreflektans måste ligga i [0, 1), fick {r}.")
    if b < 0.0:
        raise ValueError(f"balkong_utkragning_m måste vara >= 0, fick {b}.")
    return {
        "glasandel_av_golv": g,
        "ljustransmittans": t,
        "rumsdjup_m": d,
        "medelreflektans": r,
        "balkong_utkragning_m": b,
    }


def salla_typrum_df(
    vsc_procent: float,
    *,
    glasandel_av_golv: float = STANDARD_TYPRUM_PARAMETRAR["glasandel_av_golv"],
    ljustransmittans: float = STANDARD_TYPRUM_PARAMETRAR["ljustransmittans"],
    rumsdjup_m: float = STANDARD_TYPRUM_PARAMETRAR["rumsdjup_m"],
    medelreflektans: float = STANDARD_TYPRUM_PARAMETRAR["medelreflektans"],
    balkong_utkragning_m: float = STANDARD_TYPRUM_PARAMETRAR["balkong_utkragning_m"],
) -> TyprumDfResultat:
    """Översiktlig, deterministisk typrums-DF-sållning (Lynes/Hopkinson split-flux, skiss).

    Beräkningen skalar himmelsvinkeln linjärt ur VSC relativt en oskymd fasad
    (``VSC_OSKYMD_PROCENT ≈ 39,62 %``), reducerar effektiv öppningsvinkel för eventuell
    balkongutkragning, och beräknar medeldagsljusfaktorn som:

        DF = T * (A_g / A_tot) * (d_ref / d) * theta_eff / (1 - R^2)

    där ``A_g = glasandel_av_golv * B * d`` och ``A_tot = 2*B*d + 2*H*(B + d)``.
    """
    vsc = _kontrollera_vsc(vsc_procent)
    par = _validera_rumsparametrar(
        glasandel_av_golv=glasandel_av_golv,
        ljustransmittans=ljustransmittans,
        rumsdjup_m=rumsdjup_m,
        medelreflektans=medelreflektans,
        balkong_utkragning_m=balkong_utkragning_m,
    )
    g = par["glasandel_av_golv"]
    t = par["ljustransmittans"]
    d = par["rumsdjup_m"]
    r = par["medelreflektans"]
    b = par["balkong_utkragning_m"]

    theta_0 = 90.0 * (vsc / VSC_OSKYMD_PROCENT)
    balkong_faktor = (
        math.degrees(math.atan(_TYPRUM_BALKONG_HOJD_M / b)) / 90.0 if b > 0.0 else 1.0
    )
    theta_eff = theta_0 * balkong_faktor
    a_tot = 2.0 * _TYPRUM_BREDD_M * d + 2.0 * _TYPRUM_HOJD_M * (_TYPRUM_BREDD_M + d)
    k_geom = (_TYPRUM_BREDD_M * _TYPRUM_REF_DJUP_M) / a_tot
    faktor_per_glasandel = t * k_geom * theta_eff / (1.0 - r * r)

    df_procent = faktor_per_glasandel * g
    df_spann_min = faktor_per_glasandel * GLASANDEL_SPANN[0]
    df_spann_max = faktor_per_glasandel * GLASANDEL_SPANN[1]
    nodvandig_glasandel = (
        1.0 / faktor_per_glasandel if faktor_per_glasandel > 0.0 else float("inf")
    )
    bre = klassificera_bre_209(vsc)
    return TyprumDfResultat(
        metodstatus="skiss",
        df_procent=df_procent,
        df_spann_min_procent=df_spann_min,
        df_spann_max_procent=df_spann_max,
        nodvandig_glasandel=nodvandig_glasandel,
        bre_klass=bre.klass,
        bre_etikett=bre.etikett,
        vsc_procent=vsc,
        glasandel_av_golv=g,
        ljustransmittans=t,
        rumsdjup_m=d,
        medelreflektans=r,
        balkong_utkragning_m=b,
    )


def salla_vsc_fil(
    vsc_csv: Path | str,
    utmapp: Path | str,
    *,
    glasandel_av_golv: float = STANDARD_TYPRUM_PARAMETRAR["glasandel_av_golv"],
    ljustransmittans: float = STANDARD_TYPRUM_PARAMETRAR["ljustransmittans"],
    rumsdjup_m: float = STANDARD_TYPRUM_PARAMETRAR["rumsdjup_m"],
    medelreflektans: float = STANDARD_TYPRUM_PARAMETRAR["medelreflektans"],
    balkong_utkragning_m: float = STANDARD_TYPRUM_PARAMETRAR["balkong_utkragning_m"],
) -> Path:
    """Sållar alla giltiga rader i `vsc.csv` och skriver `inomhus_sallning.csv` + `run.json`."""
    par = _validera_rumsparametrar(
        glasandel_av_golv=glasandel_av_golv,
        ljustransmittans=ljustransmittans,
        rumsdjup_m=rumsdjup_m,
        medelreflektans=medelreflektans,
        balkong_utkragning_m=balkong_utkragning_m,
    )
    infil = Path(vsc_csv)
    ut = Path(utmapp)
    ut.mkdir(parents=True, exist_ok=True)
    ut_csv = ut / "inomhus_sallning.csv"

    antal_totalt = 0
    antal_giltiga = 0
    df_varden: list[float] = []
    klass_antal: dict[str, int] = {
        "god": 0,
        "begransad": 0,
        "starkt_begransad": 0,
        "kritisk": 0,
    }

    kolumner = (
        "fasad_id",
        "byggnad_id",
        "vaning",
        "vaderstreck",
        "vsc_procent",
        "bre_klass",
        "bre_etikett",
        "df_skiss_procent",
        "df_spann_10_procent",
        "df_spann_15_procent",
        "nodvandig_glasandel",
        "status",
    )

    with infil.open("r", encoding="utf-8", newline="") as fh_in, ut_csv.open(
        "w", encoding="utf-8", newline=""
    ) as fh_ut:
        rd = csv.DictReader(fh_in)
        wr = csv.writer(fh_ut, lineterminator="\n")
        wr.writerow(kolumner)
        for rad in rd:
            antal_totalt += 1
            fid = str(rad.get("fasad_id") or "")
            bid = str(rad.get("byggnad_id") or "")
            vaning_txt = str(rad.get("vaning") or "")
            vaderstreck = str(rad.get("vaderstreck") or "")
            status = str(rad.get("status") or "")
            vsc_txt = str(rad.get("vsc_procent") or "").strip()
            if status != "ok" or not vsc_txt:
                wr.writerow([fid, bid, vaning_txt, vaderstreck, "", "", "", "", "", "", "", status])
                continue
            vsc = float(vsc_txt)
            res = salla_typrum_df(vsc, **par)
            bre = klassificera_bre_209(vsc)
            klass_antal[bre.klass] = klass_antal.get(bre.klass, 0) + 1
            antal_giltiga += 1
            df_varden.append(res.df_procent)
            wr.writerow(
                [
                    fid,
                    bid,
                    vaning_txt,
                    vaderstreck,
                    f"{vsc:.4f}",
                    bre.klass,
                    bre.etikett,
                    f"{res.df_procent:.4f}",
                    f"{res.df_spann_min_procent:.4f}",
                    f"{res.df_spann_max_procent:.4f}",
                    f"{res.nodvandig_glasandel:.4f}"
                    if math.isfinite(res.nodvandig_glasandel)
                    else "",
                    status,
                ]
            )

    manifest: dict[str, Any] = {
        "kontrakt": "K0/v1",
        "analys": "dagsljus.inomhus_sallning",
        "metodstatus": "skiss",
        "varning": (
            "Översiktlig typrumssållning (Nivå 3A, skiss): baserad på K11-fasadpunkter, "
            "inga verkliga fönster eller planlösningar antas."
        ),
        "parametrar": dict(par),
        "glasandel_spann": list(GLASANDEL_SPANN),
        "indata": {"vsc_csv": infil.name, "sha256": sha256_fil(infil)},
        "utdata": {"inomhus_sallning": ut_csv.name, "sha256": sha256_fil(ut_csv)},
        "matvarden": {
            "antal_punkter_totalt": antal_totalt,
            "antal_punkter_giltiga": antal_giltiga,
            "df_skiss_min_procent": min(df_varden) if df_varden else None,
            "df_skiss_medel_procent": (sum(df_varden) / len(df_varden)) if df_varden else None,
            "bre_klass_antal": klass_antal,
        },
    }
    manifest_fil = ut / "run.json"
    manifest_fil.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest_fil


def kor_inomhus_sallning(
    vsc_csv: Path | str, utmapp: Path | str, **rum_par: Any
) -> Mapping[str, Any]:
    """Alias för `salla_vsc_fil` som returnerar det skrivna manifestet."""
    manifest_fil = salla_vsc_fil(vsc_csv, utmapp, **rum_par)
    return dict(json.loads(manifest_fil.read_text(encoding="utf-8")))


__all__ = [
    "BRE_BEGRANSAD_GRANS_PROCENT",
    "BRE_GOD_GRANS_PROCENT",
    "BRE_GRANNPAVERKAN_KVOT",
    "BRE_KRITISK_GRANS_PROCENT",
    "GLASANDEL_SPANN",
    "STANDARD_TYPRUM_PARAMETRAR",
    "VSC_OSKYMD_PROCENT",
    "Bre209Klass",
    "GrannpaverkanBre",
    "TyprumDfResultat",
    "grannpaverkan_bre",
    "klassificera_bre_209",
    "kor_inomhus_sallning",
    "salla_typrum_df",
    "salla_vsc_fil",
]
