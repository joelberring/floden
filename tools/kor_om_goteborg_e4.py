# ruff: noqa: E501
"""Kör om Göteborgs lika-mot-lika-körningar (Etapp 4, K37) på K1-rutor med NMD-grönytor.

Bakgrund (`PLAN.md`, Nu punkt 4): rättningarna av grönytorna (NMD 4/5/7 i `markslag.tif`) och
Lindholmens vattenmask finns i koden sedan 2026-12-03, men bara profilen `mike21_matchad` är omkörd
på ombyggda rutor. De sex filerna `e4_skyfall_{haga,lindholmen,guldheden}_{konservativ,smhi_lik}.json`
i granskningspaketet bygger fortfarande på de gamla rutorna (bara markslag 1/8/9, falsk vattenyta på
Lindholmen). Det här skriptet kör om dem med exakt samma 2×2-kärnor och inställningar som de
befintliga filerna och skriver en före/efter-tabell.

Rutorna kräver Göteborgs öppna höjdmodell, baskarta och läns-NMD, som inte ligger i repot. Kör därför
skriptet där de ombyggda rutorna finns (din dator), på ett av två sätt:

    # a) Mappade geografier (data/lokal/geo/<geografi>/<version>/manifest.json + _lager/)
    PYTHONPATH=src:. python tools/kor_om_goteborg_e4.py --geografi-rot data/lokal/geo \\
        --geografi haga=goteborg-test@v2 lindholmen=goteborg-lindholmen@v2 guldheden=goteborg-guldheden@v3

    # b) Lösa K1-mappar (en mapp per område som innehåller rutmapparna mm_*)
    PYTHONPATH=src:. python tools/kor_om_goteborg_e4.py \\
        --k1-mapp haga=/sökväg/haga_k1 lindholmen=/sökväg/lindholmen_k1 guldheden=/sökväg/guldheden_k1

Skriptet stoppar innan något körs om någon kärnruta saknar genomsläpplig mark (markslag 4/5/6/7),
det vill säga om rutorna är de gamla, eller om någon av kärnans 12 ringrutor (`--uppstroms-inflode`)
saknas i samma lagermapp. `--kontrollera` gör bara de kontrollerna. Lägg till
`--profiler mike21_matchad` för att även köra om den profilen (förval: bara de sex inaktuella).
Ingen siffra i granskningspaketets README ändras av skriptet; före/efter-tabellen skrivs till
`--ut-md` (förval `utdata/e4_omkorning/jamforelse.md`).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import rasterio

REPO = Path(__file__).resolve().parents[1]
PAKET = REPO / "docs" / "validering" / "granskningspaket-skyfall-dagsljus"
KONTROLLPUNKTER = REPO / "data" / "referens" / "goteborg_checkpoints.json"

# 2×2-kärnor (EPSG:3011, K1 v2 500 m-rutor) exakt som i de befintliga K37-filerna.
KARNOR: dict[str, list[str]] = {
    "haga": [
        "mm_-210000_6413500",
        "mm_-210000_6414000",
        "mm_-210500_6413500",
        "mm_-210500_6414000",
    ],
    "lindholmen": [
        "mm_-211000_6414500",
        "mm_-211000_6415000",
        "mm_-211500_6414500",
        "mm_-211500_6415000",
    ],
    "guldheden": [
        "mm_-210000_6412000",
        "mm_-209500_6412000",
        "mm_-210000_6412500",
        "mm_-209500_6412500",
    ],
}
STANDARD_PROFILER = ["konservativ", "smhi_lik"]
GENOMSLAPPLIGA = (4, 5, 6, 7)
RUTSTORLEK_M = 500


def _par(varden: list[str] | None, flagga: str) -> dict[str, str]:
    ut: dict[str, str] = {}
    for v in varden or []:
        if "=" not in v:
            raise SystemExit(f"Fel: {flagga} väntar sig område=värde, fick {v!r}")
        k, _, w = v.partition("=")
        if k not in KARNOR:
            raise SystemExit(f"Fel: okänt område {k!r} (giltiga: {', '.join(KARNOR)})")
        ut[k] = w
    return ut


def _rutor_for(omrade: str, args: argparse.Namespace) -> tuple[list[Path], str]:
    k1 = _par(args.k1_mapp, "--k1-mapp")
    geo = _par(args.geografi, "--geografi")
    if omrade in k1:
        mapp = Path(k1[omrade]).expanduser()
        return [mapp / r for r in KARNOR[omrade]], str(mapp)
    if omrade in geo:
        if args.geografi_rot is None:
            raise SystemExit("Fel: --geografi kräver --geografi-rot.")
        sys.path.insert(0, str(REPO / "src"))
        sys.path.insert(0, str(REPO))
        from tools.jamfor_smhi_skyfall import _losa_geografi_rutor

        gid, _, ver = geo[omrade].partition("@")
        return _losa_geografi_rutor(
            Path(args.geografi_rot).expanduser(), gid, version=ver or None, rutnamn=KARNOR[omrade]
        )
    raise SystemExit(f"Fel: ange --k1-mapp eller --geografi för {omrade}.")


def kontrollera_markslag(rutor: list[Path]) -> tuple[bool, dict[str, Any]]:
    """True om kärnan har genomsläpplig mark; andelar per markslag i procent."""
    antal: dict[int, int] = {}
    tot = 0
    for r in rutor:
        fil = r / "markslag.tif"
        if not fil.is_file():
            raise SystemExit(f"Fel: {fil} saknas.")
        with rasterio.open(fil) as ds:
            a = ds.read(1)
        koder, n = np.unique(a, return_counts=True)
        for k, c in zip(koder.tolist(), n.tolist(), strict=True):
            antal[int(k)] = antal.get(int(k), 0) + int(c)
        tot += int(a.size)
    andel = {str(k): round(100.0 * c / tot, 2) for k, c in sorted(antal.items())}
    ok = any(antal.get(k, 0) > 0 for k in GENOMSLAPPLIGA)
    return ok, andel


def ringrutor(karna: list[str]) -> list[str]:
    """Namnen på rutorna närmast utanför kärnan (12 stycken för en 2×2-kärna)."""
    steg = (-RUTSTORLEK_M, 0, RUTSTORLEK_M)
    ring: set[str] = set()
    for namn in karna:
        x, y = (int(v) for v in namn.removeprefix("mm_").split("_"))
        ring |= {f"mm_{x + dx}_{y + dy}" for dx in steg for dy in steg}
    return sorted(ring - set(karna))


def saknade_ringrutor(rutor: list[Path]) -> list[str]:
    """Ringrutor utan `mark.tif` eller `markslag.tif` i kärnrutornas lagermapp.

    `jamfor_smhi_skyfall.py --uppstroms-inflode` tar tyst de grannrutor som finns, så en ofullständig
    ring ger för litet randinflöde utan felmeddelande.
    """
    mapp = rutor[0].parent
    return [
        namn
        for namn in ringrutor([r.name for r in rutor])
        if not all((mapp / namn / fil).is_file() for fil in ("mark.tif", "markslag.tif"))
    ]


def _nyckeltal(fil: Path) -> dict[str, Any] | None:
    if not fil.is_file():
        return None
    d = json.loads(fil.read_text(encoding="utf-8"))
    fall = d["delar"]["skyfall"]["fall"][0]
    det = fall["detaljer"]
    sim = det["simulering_2d"]
    fys = sim["fysik"]
    ms = sim["doman"]["markslag"]
    pj = det.get("punkt_jamforelse") or {}
    kl = ms.get("klasser", {})
    vatten = next((v["andel_pct"] for k, v in kl.items() if k.startswith("8:")), 0.0)
    return {
        "kodversion": d.get("kodversion"),
        "skapad_utc": d.get("skapad_utc"),
        "genomslapplig_pct": round(
            100.0 * ms.get("genomslappliga_celler", 0) / max(1, ms.get("totalt_celler", 1)), 2
        ),
        "vatten_pct": vatten,
        "max_djup_m": fys.get("max_djup_m"),
        "max_hastighet_m_s": fys.get("max_hastighet_m_s"),
        "spikar": sim["rimlighet"].get("antal_hastighetsspikar"),
        "in_m3": fys.get("in_m3"),
        "infiltrerat_m3": fys.get("infiltrerat_m3"),
        "initial_m3": fys.get("initial_forlust_m3"),
        "avtappat_m3": fys.get("avtappat_m3"),
        "volymfel_rel": fys.get("volymfel_rel"),
        "mike21_inom_cell": pj.get("antal_inom_intervall_plus_minus_5cm_cell"),
        "mike21_inom_geometri": pj.get("antal_inom_intervall_plus_minus_5cm_utvarderad"),
        "mike21_antal": pj.get("antal_djup_utvarderade"),
    }


def _fmt(v: Any) -> str:
    if v is None:
        return "–"
    if isinstance(v, float):
        return f"{v:.3e}" if 0 < abs(v) < 1e-3 else f"{v:,.3f}".replace(",", " ")
    return str(v)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--k1-mapp", nargs="+", metavar="OMRADE=MAPP")
    ap.add_argument("--geografi-rot", type=Path)
    ap.add_argument("--geografi", nargs="+", metavar="OMRADE=ID[@VERSION]")
    ap.add_argument("--omraden", nargs="+", default=list(KARNOR), choices=list(KARNOR))
    ap.add_argument(
        "--profiler",
        nargs="+",
        default=STANDARD_PROFILER,
        choices=["konservativ", "smhi_lik", "mike21_matchad"],
    )
    ap.add_argument(
        "--ut-katalog",
        type=Path,
        default=PAKET,
        help="Var K37-JSON skrivs (förval: granskningspaketet).",
    )
    ap.add_argument(
        "--ut-md", type=Path, default=REPO / "utdata" / "e4_omkorning" / "jamforelse.md"
    )
    ap.add_argument(
        "--kontrollera", action="store_true", help="Kontrollera bara markslaget, kör inget."
    )
    args = ap.parse_args(argv)

    # 1. Kontrollera alla områden innan något körs.
    rutor_per: dict[str, list[Path]] = {}
    fel = False
    ring_fel = False
    for om in args.omraden:
        rutor, kalla = _rutor_for(om, args)
        for r in rutor:
            if not r.is_dir():
                raise SystemExit(f"Fel: K1-rutan {r} saknas.")
        ok, andel = kontrollera_markslag(rutor)
        print(
            f"{om}: {kalla}  markslag (%): {andel}  {'OK' if ok else 'SAKNAR GRÖNYTOR (4/5/6/7)'}"
        )
        fel |= not ok
        saknas = saknade_ringrutor(rutor)
        if saknas:
            print(f"{om}: SAKNAR RINGRUTOR ({len(saknas)} av 12): {', '.join(saknas)}")
            ring_fel = True
        rutor_per[om] = rutor
    if fel:
        print(
            "Stopp: minst ett område har gamla rutor utan NMD-grönytor. Mappa om geografin med NMD "
            "(floden geografi mappa, [filpaket.nmd] i data/kommuner/goteborg.toml) och försök igen.",
            file=sys.stderr,
        )
    if ring_fel:
        print(
            "Stopp: minst ett område saknar ringrutor i samma lagermapp; uppströms randinflöde skulle "
            "bli ofullständigt. Använd en geografi som täcker kärnan och alla 12 grannrutor.",
            file=sys.stderr,
        )
    if fel or ring_fel:
        return 2
    if args.kontrollera:
        return 0

    # 2. Kör om, spara före-värden först.
    args.ut_katalog.mkdir(parents=True, exist_ok=True)
    args.ut_md.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO / "src"), str(REPO), env.get("PYTHONPATH", "")]
    ).rstrip(os.pathsep)
    rader: list[tuple[str, str, dict[str, Any] | None, dict[str, Any] | None]] = []
    for om in args.omraden:
        for prof in args.profiler:
            namn = f"e4_skyfall_{om}_{prof}"
            json_ut = args.ut_katalog / f"{namn}.json"
            fore = _nyckeltal(PAKET / f"{namn}.json")
            cmd = [
                sys.executable,
                str(REPO / "tools" / "jamfor_smhi_skyfall.py"),
                "--k1-rutor",
                *map(str, rutor_per[om]),
                "--profil",
                prof,
                "--omrade",
                om,
                "--subgrid-faktor",
                "10",
                "--uppstroms-inflode",
                "--ref-punkter",
                str(KONTROLLPUNKTER),
                "--ut-json",
                str(json_ut),
                "--ut-md",
                str(args.ut_md.parent / f"{namn}.md"),
            ]
            print(f"\n== {om} / {prof} ==\n{' '.join(cmd)}", flush=True)
            proc = subprocess.run(cmd, cwd=REPO, env=env, check=False)
            if proc.returncode != 0:
                print(f"Fel: {om}/{prof} avslutades med kod {proc.returncode}", file=sys.stderr)
                return proc.returncode
            rader.append((om, prof, fore, _nyckeltal(json_ut)))

    # 3. Före/efter-tabell.
    falt = [
        ("genomslapplig_pct", "Genomsläpplig (%)"),
        ("vatten_pct", "Vatten (%)"),
        ("infiltrerat_m3", "Infiltrerat (m³)"),
        ("initial_m3", "Initial (m³)"),
        ("avtappat_m3", "Avtappat (m³)"),
        ("in_m3", "In (m³)"),
        ("max_djup_m", "Max djup (m)"),
        ("max_hastighet_m_s", "Max v (m/s)"),
        ("spikar", "Spikar >15"),
        ("volymfel_rel", "Rel. volymfel"),
        ("mike21_inom_cell", "MIKE 21 inom ±0,05 (cell)"),
        ("mike21_inom_geometri", "MIKE 21 inom ±0,05 (geometri)"),
    ]
    ut = [
        "# Göteborg E4 – omkörning på rutor med NMD-grönytor",
        "",
        "Värden ur K37-filerna före (befintlig fil i granskningspaketet) och efter omkörningen, oförändrade.",
        "",
    ]
    for om, prof, fore, efter in rader:
        ut += [
            f"## {om} / `{prof}`",
            "",
            f"Före: `{(fore or {}).get('kodversion')}` {(fore or {}).get('skapad_utc')} · "
            f"Efter: `{(efter or {}).get('kodversion')}` {(efter or {}).get('skapad_utc')}",
            "",
            "| Mått | Före | Efter |",
            "|---|---:|---:|",
        ]
        ut += [
            f"| {rub} | {_fmt((fore or {}).get(k))} | {_fmt((efter or {}).get(k))} |"
            for k, rub in falt
        ]
        ut.append("")
    args.ut_md.write_text("\n".join(ut), encoding="utf-8")
    print(f"\nKlart. Före/efter: {args.ut_md}\nK37-filer: {args.ut_katalog}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
