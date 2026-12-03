#!/usr/bin/env python3
"""Startskript för att förberäkna ett öppet område i Google Colab (eller annan GPU-maskin).

Exempel i en Colab-cell (med GPU aktiverad under Körtid -> Ändra körtidstyp -> T4/L4/A100):

    !git clone https://github.com/joelberring/floden.git
    %cd floden
    !pip install -e ".[s3]" cupy-cuda12x

    # Lokal lagring (t.ex. Google Drive, enbart öppen data):
    !python scripts/colab_forberakna.py \\
        --omrade /content/drive/MyDrive/floden/goteborg.geojson \\
        --moduler vatten2d,dagsljus \\
        --upplosning-m 1.0 \\
        --utdata /content/drive/MyDrive/floden/cache_goteborg

    # Eller kör snabb syntetisk GPU-benchmark för buller och luft (öppen testdata):
    !python scripts/colab_forberakna.py \\
        --buller-luft-benchmark \\
        --enhet auto

    # Eller direkt från & till S3 / Hetzner Object Storage (kräver FLODEN_S3_* i miljön):
    !python scripts/colab_forberakna.py \\
        --omrade /content/drive/MyDrive/floden/goteborg.geojson \\
        --moduler vatten2d,dagsljus \\
        --k1-kalla s3 \\
        --lagring s3 \\
        --kommun goteborg \\
        --upplosning-m 1.0 \\
        --utdata /tmp/floden_batch_status

    # Återupptagbar 2-fas stadsgeografi (K1 v2 + NMD + Rust sankgraf_k2 + GPU-horisont -> S3):
    !python scripts/colab_forberakna.py \\
        --stadsgeografi \\
        --kommun goteborg \\
        --geografi-id goteborg-centrum \\
        --omrade-namn centrum-5km \\
        --lagring s3 \\
        --enhet auto \\
        --geo-rot /tmp/floden_geo

Endast öppen data (`--dataklass oppen`) tillåts i moln-/Colab-miljö enligt `AGENTS.md`.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

_ROT = Path(__file__).resolve().parents[1]
for _p in (_ROT, _ROT / "src"):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from gemensamt.gpu import cuda_tillganglig, tillgangligt_vram_mb  # noqa: E402
from gemensamt.konfig import KonfigFel, las_konfig  # noqa: E402
from gemensamt.objektlagring import (  # noqa: E402
    LokalLagring,
    ObjektLagring,
    ObjektLagringFel,
    las_lagring_konfig,
    skapa_lagring,
)
from geografi.stadsbatch import StadsbatchFel, StadsbatchKonfig, kor_stadsbatch  # noqa: E402
from karna.batch import (  # noqa: E402
    BatchFel,
    BatchKonfig,
    ar_molnmiljo,
    generera_rutor_for_omrade,
    kontrollera_dataskydd,
    kor_batch_rutor,
    skapa_k1_rutkorare,
    skapa_s3_k1_rutkorare,
)


class _ColabArgumentParser(argparse.ArgumentParser):
    """ArgumentParser med `default=None` för `--upplosning-m` vid `--stadsgeografi`
    (bevarar kommunens TOML) och bakåtkompatibelt `1.0` m för det äldre `--omrade`-läget."""

    def parse_known_args(  # type: ignore[override]
        self,
        args: Sequence[str] | None = None,
        namespace: argparse.Namespace | None = None,
    ) -> tuple[argparse.Namespace, list[str]]:
        ns, rest = super().parse_known_args(args, namespace)
        if not getattr(ns, "stadsgeografi", False) and getattr(ns, "upplosning_m", None) is None:
            ns.upplosning_m = 1.0
        return ns, rest


def bygg_parser() -> argparse.ArgumentParser:
    """Bygger argumentparser för Colab-förberäkning (`floden forberakna` + `--stadsgeografi`)."""
    parser = _ColabArgumentParser(
        description="Förberäkna öppna data i Google Colab eller lokal GPU-miljö."
    )
    parser.add_argument(
        "--stadsgeografi",
        action="store_true",
        default=False,
        help=(
            "Kör återupptagbar 2-fas stadsgeografi-byggare (K1 v2 + inbränd NMD + Rust sankgraf_k2 "
            "+ GPU/CPU horisont + rutindex.json + K46 manifest.json via geografi.stadsbatch)."
        ),
    )
    parser.add_argument(
        "--omrade",
        type=Path,
        default=None,
        help=(
            "GeoJSON eller GeoPackage (krävs utan --stadsgeografi; "
            "valfri områdesfil med --stadsgeografi)."
        ),
    )
    parser.add_argument(
        "--moduler",
        default="vatten2d,dagsljus",
        help="Kommaseparerade moduler (standard: vatten2d,dagsljus).",
    )
    parser.add_argument(
        "--utdata",
        type=Path,
        default=None,
        help=(
            "Utdatamapp för rutcache och batch_status.json "
            "(krävs utan --stadsgeografi; lokal lagring vid --stadsgeografi --lagring lokal)."
        ),
    )
    parser.add_argument(
        "--geografi-id",
        type=str,
        default=None,
        help=(
            "Geografi-id för --stadsgeografi "
            "(t.ex. goteborg-centrum; standard: <kommun>-centrum)."
        ),
    )
    parser.add_argument(
        "--omrade-namn",
        type=str,
        default=None,
        help="Områdesnamn ur kommunfilen [omraden.<namn>] vid --stadsgeografi (t.ex. centrum-5km).",
    )
    parser.add_argument(
        "--version",
        type=str,
        default="v1",
        help="Versionsnummer vid --stadsgeografi (standard: v1).",
    )
    parser.add_argument(
        "--geo-rot",
        type=Path,
        default=Path("data/lokal/geo"),
        help="Lokal geo-rot för manifest.json, rutindex.json och _filcache vid --stadsgeografi.",
    )
    parser.add_argument(
        "--azimutriktningar",
        type=int,
        default=None,
        help=(
            "Antal azimutriktningar K för horisont vid --stadsgeografi "
            "(standard: kommunfilens värde)."
        ),
    )
    parser.add_argument(
        "--hojd-max-m",
        type=float,
        default=None,
        help="Max hinderhöjd (m) för horisontens påverkansradie vid --stadsgeografi.",
    )
    parser.add_argument(
        "--h-min-grader",
        type=float,
        default=None,
        help="Minsta solhöjd (grader) för horisontens påverkansradie vid --stadsgeografi.",
    )
    parser.add_argument(
        "--hojdmodell-url",
        action="append",
        default=[],
        help="Extra URL till kommunens höjdmodellpaket vid --stadsgeografi (kan upprepas).",
    )
    parser.add_argument(
        "--hojdmodell-fil",
        action="append",
        type=Path,
        default=[],
        help="Lokal ZIP/GeoTIFF-fil för höjdmodell vid --stadsgeografi (kan upprepas).",
    )
    parser.add_argument(
        "--nmd-fil",
        type=Path,
        default=None,
        help=(
            "Lokal NMD-fil (.tif) för inbränning i markslag.tif "
            "och markunderlag vid --stadsgeografi."
        ),
    )
    parser.add_argument(
        "--vmi-fil",
        type=Path,
        default=None,
        help="Valfri lokal VMI-fil vid --stadsgeografi.",
    )
    parser.add_argument(
        "--trafik-fil",
        type=Path,
        default=None,
        help="Valfri öppen trafikfil (.csv/.gpkg) vid --stadsgeografi.",
    )
    parser.add_argument(
        "--hamta-vader-luft",
        action="store_true",
        default=False,
        help=(
            "Hämta SMHI + urban bakgrundsluft (t.ex. Göteborg Femman) "
            "i Fas 3 vid --stadsgeografi."
        ),
    )
    parser.add_argument(
        "--hamta-skyddad-natur",
        action="store_true",
        default=False,
        help="Hämta Naturvårdsverket WFS + Skogsstyrelsen + VMI i Fas 3 vid --stadsgeografi.",
    )
    parser.add_argument(
        "--hoppa-sankgraf",
        action="store_true",
        default=False,
        help="Hoppa över Rust sankgraf_k2 i Fas 1 vid --stadsgeografi.",
    )
    parser.add_argument(
        "--hoppa-horisont",
        action="store_true",
        default=False,
        help="Hoppa över horisontberäkning i Fas 2 vid --stadsgeografi.",
    )
    parser.add_argument(
        "--max-rutor",
        type=int,
        default=None,
        help="Begränsa antal rutor vid --stadsgeografi (t.ex. provkörning).",
    )
    parser.add_argument(
        "--enhet",
        choices=("auto", "cuda", "cpu"),
        default="auto",
        help="Beräkningsenhet (standard: auto).",
    )
    parser.add_argument(
        "--precision",
        choices=("f64", "f32"),
        default="f64",
        help="Flyttalsprecision (standard: f64).",
    )
    parser.add_argument(
        "--rutstorlek-m",
        type=float,
        default=500.0,
        help="Rutstorlek i meter (standard: 500).",
    )
    parser.add_argument(
        "--overlapp-m",
        type=float,
        default=25.0,
        help="Överlapp i meter (standard: 25).",
    )
    parser.add_argument(
        "--upplosning-m",
        type=float,
        default=None,
        help=(
            "Rasterupplösning i meter "
            "(standard: kommunfilens upplosning_m vid --stadsgeografi, annars 1.0)."
        ),
    )
    parser.add_argument(
        "--k1-kalla",
        choices=("lokal", "s3"),
        default="lokal",
        help=(
            "Källa för K1-rutor: 'lokal' (--k1-rot, standard) eller 's3' "
            "(geografi/<kommun>/<ruta>/k1/)."
        ),
    )
    parser.add_argument(
        "--k1-rot",
        type=Path,
        default=None,
        help="Valfri rotmapp med förberedda K1-rutor (<k1-rot>/mm_<E>_<N>/).",
    )
    parser.add_argument(
        "--lagring",
        choices=("lokal", "s3"),
        default="lokal",
        help="Mållagring för rutor: 'lokal' (standard) eller 's3' (Hetzner Object Storage).",
    )
    parser.add_argument(
        "--kommun",
        type=str,
        default="standard",
        help="Kommunnamn i objektlagringsprefixet geografi/<kommun>/<ruta>/ (standard: standard).",
    )
    parser.add_argument(
        "--behall-radata",
        action="store_true",
        default=False,
        help="Behåll temporär arbetskatalog efter uppladdning (för felsökning; standard: False).",
    )
    parser.add_argument(
        "--konfig",
        type=Path,
        default=Path("config.toml"),
        help="Sökväg till config.toml för [lagring] vid --lagring s3 (standard: config.toml).",
    )
    parser.add_argument(
        "--torrkor",
        action="store_true",
        default=False,
        help="Lista rutor som täcker området utan att starta beräkning.",
    )
    parser.add_argument(
        "--buller-luft-benchmark",
        action="store_true",
        default=False,
        help=(
            "Kör öppen syntetisk GPU-benchmark och CPU-paritetskontroll för både "
            "buller (BaslinjeKarna) och luft (D3Q19 LBM)."
        ),
    )
    return parser


def skapa_batch_konfig(args: argparse.Namespace) -> BatchKonfig:
    """Bygger en deterministisk `BatchKonfig` (alltid `dataklass='oppen'`) utifrån CLI-flaggor."""
    moduler = tuple(m.strip() for m in str(args.moduler).split(",") if m.strip())
    eff_upplosning_m = float(args.upplosning_m) if args.upplosning_m is not None else 1.0
    return BatchKonfig(
        moduler=moduler,
        utdata_rot=args.utdata,
        enhet=args.enhet,
        precision=args.precision,
        dataklass="oppen",
        rutstorlek_m=args.rutstorlek_m,
        overlapp_m=args.overlapp_m,
        upplosning_m=eff_upplosning_m,
        kommun=args.kommun,
        lagring_typ=args.lagring,
        behall_radata=bool(args.behall_radata),
        indata_filer=(args.omrade,),
    )


def _skapa_s3_lagring(konfig_fil: Path) -> ObjektLagring:
    app_konfig: dict[str, Any] = {}
    if konfig_fil.is_file():
        lokal_k = konfig_fil.parent / "config.local.toml"
        app_konfig = las_konfig(konfig_fil, lokal_k if lokal_k.is_file() else None)
    lk = las_lagring_konfig(app_konfig)
    if lk.typ != "s3":
        lk = replace(lk, typ="s3")
    return skapa_lagring(lk)


def skapa_stadsbatch_konfig(args: argparse.Namespace) -> StadsbatchKonfig:
    """Bygger en deterministisk `StadsbatchKonfig` för `--stadsgeografi`."""
    kommun_id = str(args.kommun).strip()
    if kommun_id == "standard":
        kommun_id = "goteborg"
    geografi_id = (args.geografi_id or f"{kommun_id}-centrum").strip()
    return StadsbatchKonfig(
        kommun_id=kommun_id,
        geografi_id=geografi_id,
        omrade_namn=args.omrade_namn,
        version=str(args.version).strip(),
        geo_rot=Path(args.geo_rot),
        enhet=args.enhet,
        rutstorlek_m=float(args.rutstorlek_m),
        upplosning_m=float(args.upplosning_m) if args.upplosning_m is not None else None,
        azimutriktningar=args.azimutriktningar,
        hojd_max_m=args.hojd_max_m,
        h_min_grader=args.h_min_grader,
        bygg_sankgraf=not bool(args.hoppa_sankgraf),
        bygg_horisont=not bool(args.hoppa_horisont),
        torrkor=bool(args.torrkor),
        behall_radata=bool(args.behall_radata),
        max_rutor=args.max_rutor,
        k1_kalla_rot=args.k1_rot,
        hojdmodell_urlar=tuple(str(u) for u in (args.hojdmodell_url or ())),
        hojdmodell_filer=tuple(Path(p) for p in (args.hojdmodell_fil or ())),
        nmd_fil=args.nmd_fil,
        vmi_fil=args.vmi_fil,
        trafik_fil=args.trafik_fil,
        hamta_vader_luft=bool(args.hamta_vader_luft),
        hamta_skyddad_natur=bool(args.hamta_skyddad_natur),
        omrade_fil=args.omrade,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    objektlagring: ObjektLagring | None = None,
) -> int:
    parser = bygg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    # Colab tillåter aldrig icke-öppen data.
    dataklass = "oppen"
    try:
        kontrollera_dataskydd(dataklass)
    except BatchFel as exc:
        print(f"Fel: {exc}", file=sys.stderr)
        return 2

    vram = tillgangligt_vram_mb()
    print(f"Molnmiljö: {'ja' if ar_molnmiljo() else 'nej'}")
    print(f"CUDA tillgänglig: {'ja' if cuda_tillganglig() else 'nej'} (VRAM: {vram} MB)")

    if getattr(args, "buller_luft_benchmark", False):
        from scripts.colab_gpu_benchmark import kor_benchmark

        mod_set = {m.strip() for m in str(args.moduler).split(",") if m.strip()}
        if mod_set == {"vatten2d", "dagsljus"}:
            mod_set = {"luft", "buller"}
        kor_benchmark(
            moduler=tuple(sorted(mod_set & {"luft", "buller"}) or ("luft", "buller")),
            enhet=args.enhet,
        )
        return 0

    if args.stadsgeografi:
        try:
            sb_konfig = skapa_stadsbatch_konfig(args)
            vald_s3 = objektlagring
            if vald_s3 is None:
                if args.lagring == "s3":
                    vald_s3 = _skapa_s3_lagring(args.konfig)
                else:
                    lokal_rot = (
                        args.utdata
                        if args.utdata is not None
                        else (Path(args.geo_rot) / "_s3_lokal")
                    )
                    vald_s3 = LokalLagring(lokal_rot)
            res = kor_stadsbatch(sb_konfig, objektlagring=vald_s3)
        except (StadsbatchFel, KonfigFel, ObjektLagringFel) as exc:
            print(f"Fel vid stadsgeografi-förberäkning: {exc}", file=sys.stderr)
            return 2

        if res.torrkor:
            print(f"[torrkör] {res.ref}: {res.antal_rutor} rutor ({res.berakningsplats}).")
        else:
            print(
                f"Stadsgeografi klar ({res.ref}, {res.berakningsplats}): "
                f"{res.antal_rutor} rutor "
                f"(K1 {res.k1_byggda} nya / {res.k1_hoppade} hoppade, "
                f"sänkgraf {res.sankgraf_byggda} / {res.sankgraf_hoppade}, "
                f"horisont {res.horisont_byggda} / {res.horisont_hoppade})."
            )
        return 0

    if args.omrade is None or args.utdata is None:
        print(
            "Fel: --omrade och --utdata krävs när --stadsgeografi inte anges.",
            file=sys.stderr,
        )
        return 2

    try:
        eff_upplosning_m = float(args.upplosning_m) if args.upplosning_m is not None else 1.0
        rutor = generera_rutor_for_omrade(
            args.omrade,
            rutstorlek_m=args.rutstorlek_m,
            overlapp_m=args.overlapp_m,
            upplosning_m=eff_upplosning_m,
        )
        if args.torrkor:
            print(f"Totalt {len(rutor)} rutor för {args.omrade.name}:")
            for r in rutor:
                print(f"  {r.namn}")
            return 0

        print(f"Genererade {len(rutor)} rutor för {args.omrade.name}. Startar förberäkning...")
        konfig = skapa_batch_konfig(args)
        if args.k1_kalla == "s3" and args.k1_rot is not None:
            raise BatchFel("--k1-rot kan inte kombineras med --k1-kalla s3.")
        s3_lagring = objektlagring
        if (args.lagring == "s3" or args.k1_kalla == "s3") and s3_lagring is None:
            s3_lagring = _skapa_s3_lagring(args.konfig)
        vald_lagring = s3_lagring if args.lagring == "s3" else None
        if args.k1_kalla == "s3":
            assert s3_lagring is not None
            rutkorare = skapa_s3_k1_rutkorare(s3_lagring, args.kommun)
        else:
            rutkorare = skapa_k1_rutkorare(args.k1_rot) if args.k1_rot is not None else None
        status = kor_batch_rutor(
            rutor, konfig, rutkorare=rutkorare, objektlagring=vald_lagring
        )
    except (BatchFel, KonfigFel, ObjektLagringFel) as exc:
        print(f"Fel vid förberäkning: {exc}", file=sys.stderr)
        return 2

    print(
        f"Klart ({status.berakningsplats}): {len(status.klara)} nya, "
        f"{len(status.hoppade)} hoppade (cache), {len(status.felade)} felade "
        f"på {status.total_tid_s:.1f} s."
    )
    return 0 if not status.felade else 1


if __name__ == "__main__":
    raise SystemExit(main())
