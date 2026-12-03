"""Fristående pilot-CLI för surrogatgrundmodulen mot Göteborgs K1-data eller A1-testsvit.

Exempel (skarp pilot i Göteborg Guldheden):
    .venv/bin/python tools/kor_surrogat_pilot.py

Exempel (snabb enkelkörning mot testsvit/A1_enkel_sanka):
    .venv/bin/python tools/kor_surrogat_pilot.py \\
        --k1-mapp testsvit/A1_enkel_sanka/indata \\
        --ut-mapp data/lokal/surrogat_pilot_a1 \\
        --mall-typ enkel --antal-punkter 2 --subgrid-faktor 1
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

REPO_ROT = Path(__file__).resolve().parents[1]
SRC_ROT = REPO_ROT / "src"
if str(SRC_ROT) not in sys.path:
    sys.path.insert(0, str(SRC_ROT))

DEFAULT_K1_MAPP = (
    "data/lokal/geo/_lager/"
    "f2d6f9c5365db8400fd1953ec17a746b6e06c80fd6b2aedf979f78af0f4c246e/"
    "mm_-209500_6412000"
)
DEFAULT_UT_MAPP = "data/lokal/surrogat_pilot_guldheden"


def _rektangel(e0: float, n0: float, e1: float, n1: float) -> tuple[tuple[float, float], ...]:
    return ((e0, n0), (e1, n0), (e1, n1), (e0, n1))


def _los_sokvag(raw_path: str | Path) -> Path:
    p = Path(raw_path)
    if p.is_absolute() or p.exists():
        return p
    kandidat = REPO_ROT / p
    if kandidat.exists():
        return kandidat
    return p


def bygg_guldheden_designrum(
    bas_recept_sha256: str,
) -> tuple[Any, list[Any]]:
    """Bygger Göteborg Guldhedens 7-parameters/3-villkors/4-mottagares designrum."""
    from surrogat import (
        ByggbarhetsVillkor,
        GeometriSpec,
        Mottagare,
        ParameterSpec,
        ParametriseradMall,
    )

    parametrar = (
        ParameterSpec("gard_hojd_delta_m", "m", -0.40, 0.40, "hojdyta_delta_m"),
        ParameterSpec("magasin_djup_m", "m", 0.00, 1.20, "magasin_djup_m"),
        ParameterSpec("vall_hojd_m", "m", 0.00, 0.80, "vall_hojd_m"),
        ParameterSpec("hardgjord_andel", "andel", 0.20, 0.90, "hardgjord_andel"),
        ParameterSpec("troskel_hojd_delta_m", "m", -0.30, 0.30, "hojdyta_delta_m"),
        ParameterSpec("klimatfaktor", "-", 1.20, 1.40, "klimatfaktor"),
        ParameterSpec("regn_varaktighet_min", "min", 5.0, 10.0, "regn_varaktighet_min"),
    )
    geometrier = {
        "gard_hojd_delta_m": GeometriSpec(
            polygon=_rektangel(-209412.0, 6412348.0, -209392.0, 6412368.0),
            slant_forhallande=2.0,
        ),
        "magasin_djup_m": GeometriSpec(
            polygon=_rektangel(-209308.0, 6412288.0, -209288.0, 6412308.0),
        ),
        "vall_hojd_m": GeometriSpec(
            polygon=_rektangel(-209422.0, 6412350.0, -209414.0, 6412370.0),
            slant_forhallande=1.5,
        ),
        "hardgjord_andel": GeometriSpec(
            polygon=_rektangel(-209285.0, 6412288.0, -209265.0, 6412308.0),
        ),
        "troskel_hojd_delta_m": GeometriSpec(
            polygon=_rektangel(-209395.0, 6412312.0, -209375.0, 6412332.0),
        ),
    }
    villkor = (
        ByggbarhetsVillkor(
            namn="schaktbalans_gard_magasin",
            beskrivning="gard_hojd_delta_m - 0.5 * magasin_djup_m <= 0.15",
            koefficienter={"gard_hojd_delta_m": 1.0, "magasin_djup_m": -0.5},
            max_summa=0.15,
        ),
        ByggbarhetsVillkor(
            namn="vall_relativ_gard",
            beskrivning="vall_hojd_m - gard_hojd_delta_m <= 0.85",
            koefficienter={"vall_hojd_m": 1.0, "gard_hojd_delta_m": -1.0},
            max_summa=0.85,
        ),
        ByggbarhetsVillkor(
            namn="dagvatten_kapacitet_magasin",
            beskrivning="0.5 * hardgjord_andel - magasin_djup_m <= 0.25",
            koefficienter={"hardgjord_andel": 0.5, "magasin_djup_m": -1.0},
            max_summa=0.25,
        ),
    )
    mall = ParametriseradMall(
        mall_id="goteborg_guldheden_pilot_v1",
        bas_recept_sha256=bas_recept_sha256,
        parametrar=parametrar,
        villkor=villkor,
        geometrier=geometrier,
        bas_regn_mm=35.0,
        bas_klimatfaktor=1.0,
        bas_varaktighet_min=10.0,
        efterrinning_s=300.0,
        aterkomsttid_ar=100.0,
    )
    mottagare = [
        Mottagare(
            mottagare_id="dr_allards_gata",
            namn="Doktor Allards gata",
            e_m=-209421.75,
            n_m=6412095.41,
            gransvarde_m=0.20,
            radie_m=2.0,
            kategori="kanslig",
        ),
        Mottagare(
            mottagare_id="lagpunkt_gard",
            namn="Lågpunkt gård",
            e_m=-209402.50,
            n_m=6412358.50,
            gransvarde_m=0.20,
            radie_m=2.0,
            kategori="kanslig",
        ),
        Mottagare(
            mottagare_id="troskel_slag",
            namn="Tröskel mot granne",
            e_m=-209385.50,
            n_m=6412321.50,
            gransvarde_m=0.15,
            radie_m=2.0,
            kategori="granne",
        ),
        Mottagare(
            mottagare_id="magasin_utlopp",
            namn="Magasin utlopp",
            e_m=-209298.50,
            n_m=6412298.50,
            gransvarde_m=0.30,
            radie_m=2.0,
            kategori="ovrigt",
        ),
    ]
    return mall, mottagare


def bygg_enkel_designrum(
    bas_recept_sha256: str,
    geo: Any,
) -> tuple[Any, list[Any]]:
    """Bygger ett kompakt 2-parameters/1-villkors designrum för syntetisk/A1-verifiering."""
    from surrogat import (
        ByggbarhetsVillkor,
        GeometriSpec,
        Mottagare,
        ParameterSpec,
        ParametriseradMall,
    )

    bredd_m = float(geo.bredd) * float(geo.pixelstorlek_x)
    hojd_m = float(geo.hojd) * float(geo.pixelstorlek_y)
    cx = float(geo.x_min) + 0.5 * bredd_m
    cy = float(geo.y_max) - 0.5 * hojd_m
    halv = min(bredd_m, hojd_m) * 0.12

    mall = ParametriseradMall(
        mall_id="enkel_test_pilot_v1",
        bas_recept_sha256=bas_recept_sha256,
        parametrar=(
            ParameterSpec("magasin_djup_m", "m", 0.0, 0.30, "magasin_djup_m"),
            ParameterSpec("klimatfaktor", "-", 1.0, 1.30, "klimatfaktor"),
        ),
        villkor=(
            ByggbarhetsVillkor(
                namn="enkel_budget",
                beskrivning="magasin_djup_m + 0.2 * klimatfaktor <= 0.52",
                koefficienter={"magasin_djup_m": 1.0, "klimatfaktor": 0.2},
                max_summa=0.52,
            ),
        ),
        geometrier={
            "magasin_djup_m": GeometriSpec(
                polygon=_rektangel(cx - halv, cy - halv, cx + halv, cy + halv),
            ),
        },
        bas_regn_mm=30.0,
        bas_klimatfaktor=1.0,
        bas_varaktighet_min=10.0,
        efterrinning_s=60.0,
    )
    mottagare = [
        Mottagare(
            mottagare_id="sanka_centrum",
            namn="Sänka centrum",
            e_m=cx,
            n_m=cy,
            gransvarde_m=0.45,
            radie_m=max(0.25, min(bredd_m, hojd_m) * 0.04),
            kategori="kanslig",
        ),
        Mottagare(
            mottagare_id="sanka_kant",
            namn="Sänka kant",
            e_m=float(geo.x_min) + 0.25 * bredd_m,
            n_m=float(geo.y_max) - 0.25 * hojd_m,
            gransvarde_m=0.20,
            radie_m=max(0.25, min(bredd_m, hojd_m) * 0.04),
            kategori="ovrigt",
        ),
    ]
    return mall, mottagare


def _resolva_motorer(motorer_flagga: str, endast_statisk: bool) -> tuple[str, ...]:
    from surrogat import SurrogatFel

    norm = motorer_flagga.strip().lower()
    if endast_statisk:
        if norm == "2d":
            raise SurrogatFel("--endast-statisk kan inte kombineras med --motorer 2d.")
        return ("statisk",)
    if norm in ("bada", "both"):
        return ("statisk", "2d")
    if norm == "statisk":
        return ("statisk",)
    if norm == "2d":
        return ("2d",)
    raise SurrogatFel(f"Ogiltigt värde för --motorer: {motorer_flagga!r}.")


def kor_surrogat_pilot(
    k1_mapp: str | Path = DEFAULT_K1_MAPP,
    ut_mapp: str | Path = DEFAULT_UT_MAPP,
    *,
    antal_punkter: int = 12,
    slumpfro: int = 42,
    slut_tid_s: float | None = None,
    subgrid_faktor: int = 4,
    endast_statisk: bool = False,
    motorer: str = "bada",
    mall_typ: str = "guldheden",
    skriv_ut: bool = True,
) -> dict[str, Any]:
    """Kör komplett piloturval, deterministiska simuleringar och GIS-fri export."""
    from gemensamt.hash import sha256_fil
    from gemensamt.manifest import FilPost
    from lapp.tillampa import tillampa_lapp
    from surrogat import (
        BESKED_ETIKETTER,
        FlodenMotor,
        LatinHypercubeUrval,
        SurrogatFel,
        berakna_punkt_sha256,
        bygg_lapp_och_regn,
        klassificera_besked,
        skriv_forskningsdataset,
    )
    from surrogat.kontrakt import _validera_andlig, _validera_ut_mapp
    from vatten.blaytor import k1_filer, las_k1

    ut_sokvag = _validera_ut_mapp(ut_mapp, "ut_mapp")
    if not ut_sokvag.is_absolute():
        ut_sokvag = REPO_ROT / ut_sokvag
    if ut_sokvag.resolve() == REPO_ROT.resolve():
        raise SurrogatFel("ut_mapp får inte peka på repots rotkatalog.")

    if (
        isinstance(subgrid_faktor, bool)
        or not isinstance(subgrid_faktor, int)
        or subgrid_faktor < 1
    ):
        raise SurrogatFel(f"subgrid_faktor måste vara heltal >= 1, fick {subgrid_faktor!r}.")

    if slut_tid_s is not None:
        slut_tid_s = _validera_andlig(
            slut_tid_s, "slut_tid_s", minst=0.0, storre_an_minst=True
        )

    k1_sokvag = _los_sokvag(k1_mapp)
    if not k1_sokvag.is_dir():
        raise FileNotFoundError(f"K1-mappen saknas: {k1_sokvag}")

    recept_fil = k1_sokvag / "recept.json"
    if not recept_fil.is_file():
        raise FileNotFoundError(f"K1-receptet saknas i '{k1_sokvag}': {recept_fil}")
    recept_data = json.loads(recept_fil.read_text(encoding="utf-8"))
    if not isinstance(recept_data, dict):
        raise SurrogatFel(f"recept.json i '{k1_sokvag}' måste vara ett JSON-objekt.")

    bas_sha_raw = recept_data.get("recept_sha256")
    bas_sha = (
        str(bas_sha_raw).strip()
        if isinstance(bas_sha_raw, str) and bas_sha_raw.strip()
        else sha256_fil(recept_fil)
    )

    filer = k1_filer(k1_sokvag)
    k1 = las_k1(filer)

    valda_motorer = _resolva_motorer(motorer, endast_statisk)
    if mall_typ == "guldheden":
        mall, mottagare = bygg_guldheden_designrum(bas_sha)
    elif mall_typ == "enkel":
        mall, mottagare = bygg_enkel_designrum(bas_sha, k1.geo)
    else:
        raise SurrogatFel(f"Ogiltig --mall-typ {mall_typ!r}, tillåtna: 'guldheden', 'enkel'.")

    urval = LatinHypercubeUrval(slumpfro=slumpfro)
    punkter = urval.valj_punkter(mall, antal_punkter)

    motor_statisk = FlodenMotor("statisk") if "statisk" in valda_motorer else None
    motor_2d = FlodenMotor("2d", subgrid_faktor=subgrid_faktor) if "2d" in valda_motorer else None
    if motor_statisk is not None:
        motor_statisk.forbered_bas(k1, bas_recept_sha256=bas_sha)

    resultat = []
    for idx, punkt in enumerate(punkter, start=1):
        lapp, regn_param = bygg_lapp_och_regn(mall, punkt, bas_recept_sha256=bas_sha)
        punkt_sha = berakna_punkt_sha256(mall, punkt, bas_recept_sha256=bas_sha)
        if slut_tid_s is not None:
            if slut_tid_s < regn_param["varaktighet_s"]:
                raise SurrogatFel(
                    f"--slut-tid-s ({slut_tid_s}) får inte vara mindre än "
                    f"punktens regnvaraktighet ({regn_param['varaktighet_s']} s)."
                )
            regn_param["slut_tid_s"] = float(slut_tid_s)

        lappad = tillampa_lapp(
            k1.mark_z,
            k1.osakerhet_z,
            k1.markslag,
            k1.geo,
            lapp,
            bas_brytlinjer=k1.brytlinjer,
            bas_oppningar=k1.oppningar,
            bas_recept_sha256=bas_sha,
        )

        if motor_statisk is not None:
            regn_statisk = {
                **regn_param,
                "initialforlust_mm": {1: 1.0, 4: 5.0, 8: 0.0, 9: 0.0},
            }
            res_s = motor_statisk.kor(lappad, regn_statisk, mottagare, punkt_sha)
            resultat.append(res_s)
            if skriv_ut:
                print(
                    f"[{idx}/{len(punkter)}] {res_s.motor_namn}: "
                    f"{res_s.kortid_s:.3f} s, volymfel={res_s.volymfel_rel:.2e}",
                    flush=True,
                )

        if motor_2d is not None:
            regn_2d = {
                **regn_param,
                "initialforlust_mm": 2.0,
                "jordart": "sand",
            }
            res_2d = motor_2d.kor(lappad, regn_2d, mottagare, punkt_sha)
            resultat.append(res_2d)
            if skriv_ut:
                print(
                    f"[{idx}/{len(punkter)}] {res_2d.motor_namn}: "
                    f"{res_2d.kortid_s:.3f} s, volymfel={res_2d.volymfel_rel:.2e}",
                    flush=True,
                )

    indata_poster = [FilPost("k1_recept", "recept.json", sha256_fil(recept_fil))]
    for roll, sokvag in sorted(filer.items()):
        indata_poster.append(FilPost(f"k1_{roll}", sokvag.name, sha256_fil(sokvag)))

    exporterade = skriv_forskningsdataset(
        resultat,
        mall,
        ut_sokvag,
        punkter=punkter,
        mottagare=mottagare,
        bas_recept_sha256=bas_sha,
        inkludera_geometrier=False,
        indata=indata_poster,
        extra_parametrar={
            "urvalsstrategi": urval.namn,
            "slumpfro": slumpfro,
            "antal_punkter": antal_punkter,
            "subgrid_faktor": subgrid_faktor,
            "slut_tid_s_overstyrning": slut_tid_s,
            "mall_typ": mall_typ,
            "motorer": list(valda_motorer),
        },
    )

    if skriv_ut:
        print()
        print("=== Sammanfattning surrogatpilot ===")
        print(f"Mall: {mall.mall_id} ({mall_typ}), K1: {k1_sokvag}")
        print(
            f"Urval: {urval.namn} (N={len(punkter)}, slumpfrö={slumpfro}), "
            f"motorer={list(valda_motorer)}"
        )
        print()
        print("Motorstatistik:")
        print(
            f"{'Motor':<18} {'Kvalitet':<10} {'N':>4} "
            f"{'Median (s)':>12} {'Max (s)':>10} {'Max volymfel':>14}"
        )
        for m_namn in sorted({r.motor_namn for r in resultat}):
            del_r = [r for r in resultat if r.motor_namn == m_namn]
            tider = [r.kortid_s for r in del_r]
            volfel = [r.volymfel_rel for r in del_r if r.volymfel_rel is not None]
            max_vol = f"{max(volfel):.3e}" if volfel else "-"
            print(
                f"{m_namn:<18} {del_r[0].kvalitet:<10} {len(del_r):>4} "
                f"{statistics.median(tider):>12.3f} {max(tider):>10.3f} {max_vol:>14}"
            )
        print()
        print("Mottagardjup per motor (m):")
        print(
            f"{'Motor':<18} {'Mottagare':<18} {'Gräns':>7} "
            f"{'Min (m)':>9} {'Median (m)':>11} {'Max (m)':>9}  Besked"
        )
        for m_namn in sorted({r.motor_namn for r in resultat}):
            del_r = [r for r in resultat if r.motor_namn == m_namn]
            for mot in mottagare:
                djup = [r.djup_per_mottagare_m[mot.mottagare_id] for r in del_r]
                d_min = min(djup)
                d_med = statistics.median(djup)
                d_max = max(djup)
                status = klassificera_besked(d_min, d_max, mot.gransvarde_m)
                print(
                    f"{m_namn:<18} {mot.mottagare_id:<18} {mot.gransvarde_m:>7.2f} "
                    f"{d_min:>9.4f} {d_med:>11.4f} {d_max:>9.4f}  "
                    f"{status} ({BESKED_ETIKETTER[status]})"
                )
        print()
        print("Exporterade filer:")
        for roll, fil in exporterade.items():
            print(f"  {roll}: {fil}")

    return {
        "mall": mall,
        "mottagare": mottagare,
        "punkter": punkter,
        "resultat": resultat,
        "filer": exporterade,
    }


def bygg_parser() -> argparse.ArgumentParser:
    """Bygger argumentparser för `tools/kor_surrogat_pilot.py`."""
    ap = argparse.ArgumentParser(
        prog="kor_surrogat_pilot",
        description="Kör baslinjeurval och Floden statisk+2D pilot för surrogatgrundmodulen.",
    )
    ap.add_argument(
        "--k1-mapp",
        default=DEFAULT_K1_MAPP,
        help="Sökväg till K1-indatamapp (default: Göteborg Guldheden v2).",
    )
    ap.add_argument(
        "--ut-mapp",
        default=DEFAULT_UT_MAPP,
        help="Utmapp för dataset.parquet, designrum.json och run.json.",
    )
    ap.add_argument(
        "--antal-punkter",
        type=int,
        default=12,
        help="Antal byggbara LHS-punkter att simulera (default: 12).",
    )
    ap.add_argument(
        "--slumpfro",
        type=int,
        default=42,
        help="Deterministiskt slumpfrö för LatinHypercubeUrval (default: 42).",
    )
    ap.add_argument(
        "--slut-tid-s",
        type=float,
        default=None,
        help="Valfri överstyrning av 2D-simuleringens slut_tid_s (måste vara >= varaktighet_s).",
    )
    ap.add_argument(
        "--subgrid-faktor",
        type=int,
        default=4,
        help="Subgrid-faktor för FlodenMotor('2d') (default: 4).",
    )
    ap.add_argument(
        "--endast-statisk",
        action="store_true",
        help="Kör endast FlodenMotor('statisk') (hoppar över 2D).",
    )
    ap.add_argument(
        "--motorer",
        choices=("statisk", "2d", "bada", "both"),
        default="bada",
        help="Vilka motorer som ska köras: statisk, 2d eller bada/both (default: bada).",
    )
    ap.add_argument(
        "--mall-typ",
        choices=("guldheden", "enkel"),
        default="guldheden",
        help="Designrumsmall: 'guldheden' (default) eller 'enkel' för syntetisk/A1-test.",
    )
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    """CLI-ingång för `tools/kor_surrogat_pilot.py`."""
    from gemensamt.manifest import ManifestFel

    ap = bygg_parser()
    args = ap.parse_args(argv)
    try:
        kor_surrogat_pilot(
            k1_mapp=args.k1_mapp,
            ut_mapp=args.ut_mapp,
            antal_punkter=args.antal_punkter,
            slumpfro=args.slumpfro,
            slut_tid_s=args.slut_tid_s,
            subgrid_faktor=args.subgrid_faktor,
            endast_statisk=args.endast_statisk,
            motorer=args.motorer,
            mall_typ=args.mall_typ,
            skriv_ut=True,
        )
    except (FileNotFoundError, OSError, ValueError, ManifestFel) as exc:
        print(f"Fel: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
