"""E2E-validering av öppna, reproducerbara Göteborgsexempel över samtliga Floden-domäner."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import docx
import numpy as np
import pyarrow.parquet as pq
import pypdf
import pytest
import rasterio

from gemensamt.hash import sha256_fil
from gemensamt.manifest import RunManifest

REPO_ROT = Path(__file__).resolve().parents[2]
EXEMPEL_ROT = REPO_ROT / "exempel"
PROJEKT_KATALOGER = (
    "goteborg_haga_nya_allen",
    "goteborg_guldheden_dr_allard",
)

GOTEBORG_3011_E_BOUNDS = (-235000.0, -185000.0)
GOTEBORG_3011_N_BOUNDS = (6385000.0, 6440000.0)
EPOST_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TEXT_ANDELSER = {".json", ".toml", ".md", ".py", ".csv", ".txt"}

PAKRAVD_MODULER = {
    "karna:vatten.statisk_fyllning",
    "karna:vatten.dynamik",
    "karna:vatten.2d",
    "karna:geometri.lutning",
    "karna:dagsljus.horisont",
    "karna:dagsljus.svf_mark",
    "karna:dagsljus.soltimmar_mark",
    "karna:dagsljus.soltimmar_sammanhangande",
    "karna:dagsljus.soltimmar_fasad",
    "karna:dagsljus.vsc_fasad",
    "karna:dagsljus.skuggmask_vid_klockslag",
    "karna:ekologi.konnektivitet",
    "karna:buller.nord2000",
    "buller.nord2000.gpu_baslinje",
    "karna:luft.vindkomfort",
    "karna:luft.halt",
    "karna:luft.mkn",
    "webb.analys.intervall",
    "webb.analys.svf_intervall",
    "mikroklimat.utci",
    "webb.analys.gyf",
    "webb_rutt",
    "surrogat.urval_bas",
    "rapport",
}


def _las_json(fil: Path) -> dict[str, Any]:
    return dict(json.loads(fil.read_text(encoding="utf-8")))


@pytest.mark.tier1
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
def test_goteborg_exempel_struktur_oppenhet_och_granser() -> None:
    """Verifierar att exakt två öppna Göteborgsexempel finns, utan Stockholm/PII/lokala sökvägar."""
    gbg_kataloger = sorted(
        p.name for p in EXEMPEL_ROT.iterdir() if p.is_dir() and "goteborg" in p.name.lower()
    )
    assert gbg_kataloger == sorted(PROJEKT_KATALOGER)
    assert (EXEMPEL_ROT / "GOTEBORG_SAMMANFATTNING.md").is_file()

    kontrollerade_filer: list[Path] = [
        EXEMPEL_ROT / "GOTEBORG_SAMMANFATTNING.md",
        EXEMPEL_ROT / "goteborg_gemensamt.py",
    ]
    for slug in PROJEKT_KATALOGER:
        proj = EXEMPEL_ROT / slug
        assert (proj / "README.md").is_file()
        assert (proj / "kor.py").is_file()
        assert (proj / "sammanfattning.md").is_file()
        assert (proj / "sammanfattning.json").is_file()

        opp = tomllib.loads((proj / "oppenhet.toml").read_text(encoding="utf-8"))
        assert opp["oppen"] is True
        assert opp["licens"] == "CC0-1.0"

        meta = _las_json(proj / "projekt.json")
        assert meta["kommun"] == "goteborg"
        for nyckel in ("karna_3011", "avgransning_3011"):
            e0, n0, e1, n1 = (float(v) for v in meta[nyckel])
            assert GOTEBORG_3011_E_BOUNDS[0] <= e0 < e1 <= GOTEBORG_3011_E_BOUNDS[1]
            assert GOTEBORG_3011_N_BOUNDS[0] <= n0 < n1 <= GOTEBORG_3011_N_BOUNDS[1]

        kontrollerade_filer.extend(
            p for p in proj.rglob("*") if p.is_file() and p.suffix.lower() in TEXT_ANDELSER
        )

    for fil in kontrollerade_filer:
        txt = fil.read_text(encoding="utf-8", errors="replace")
        assert "stockholm" not in txt.lower(), f"Förbjuden 'stockholm'-träff i {fil}"
        assert not EPOST_RE.search(txt), f"Möjlig PII/e-post i {fil}"
        for forbjuden in ("/Users/", "/var/folders/", "/private/", "data/lokal/"):
            assert forbjuden not in txt, f"Hårdkodad lokal sökväg {forbjuden!r} i {fil}"


@pytest.mark.tier1
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
@pytest.mark.parametrize("slug", PROJEKT_KATALOGER)
def test_goteborg_exempel_indata_k1_nmd_och_trafik(slug: str) -> None:
    """Verifierar självbärande öppna K1 v2-, NMD-, väder- och trafikindata."""
    indata = EXEMPEL_ROT / slug / "indata"
    mark_filer = list((indata / "k1").rglob("mark.tif"))
    assert len(mark_filer) == 1
    k1_ruta = mark_filer[0].parent

    for namn in ("mark.tif", "terrang.tif", "markslag.tif", "osakerhet.tif"):
        with rasterio.open(k1_ruta / namn) as src:
            assert src.crs is not None
            assert src.crs.to_epsg() == 3011
            arr = src.read(1)
            assert np.all(np.isfinite(arr)), f"Icke-ändliga celler i {k1_ruta / namn}"

    with rasterio.open(k1_ruta / "terrang.tif") as src:
        terr = src.read(1)
        relief = float(terr.max() - terr.min())
        assert relief > 20.0

    for filnamn in (
        "recept.json",
        "byggnader.gpkg",
        "brytlinjer.gpkg",
        "oppningar.gpkg",
    ):
        assert (k1_ruta / filnamn).is_file()

    with rasterio.open(indata / "nmd" / "nmd.tif") as src:
        assert src.crs is not None and src.crs.to_epsg() == 3011
        assert np.all(np.isfinite(src.read(1)))

    for vaderfil in (
        "bakgrund_luft.json",
        "utci_sommar.json",
        "vindros.json",
        "vader_vind.csv",
    ):
        assert (indata / "vader_luft" / vaderfil).is_file()

    trafik = _las_json(indata / "trafiksegment.json")
    assert len(trafik["segment"]) >= 3


def _verifiera_exporterade_rapporter(rap_rot: Path) -> None:
    """Verifierar PDF/DOCX/JSON/Markdown-rapporter samt obligatoriska metodbrasklappar."""
    assert (rap_rot / "markdown" / "buller_md" / "rapport.md").is_file()
    assert (rap_rot / "markdown" / "luft_md" / "rapport.md").is_file()

    for amne in ("buller", "luft", "samlad"):
        amne_mapp = rap_rot / amne
        rap = _las_json(amne_mapp / "rapport.json")
        assert rap["rapportkontroll"]["godkand"] is True

        pdf_fil = amne_mapp / f"{amne}_skissrapport.pdf"
        docx_fil = amne_mapp / f"{amne}_skissrapport.docx"
        assert pdf_fil.is_file() and pdf_fil.stat().st_size > 1000
        assert docx_fil.is_file() and docx_fil.stat().st_size > 1000

        pdf_txt = "\n".join(p.extract_text() or "" for p in pypdf.PdfReader(str(pdf_fil)).pages)
        docx_obj = docx.Document(str(docx_fil))
        docx_txt = "\n".join(par.text for par in docx_obj.paragraphs)

        for text in (pdf_txt, docx_txt):
            assert "skiss" in text.lower()
            if amne in ("buller", "samlad"):
                assert "nord2000" in text.lower()
            if amne in ("luft", "samlad"):
                assert "cedval" in text.lower()


@pytest.mark.tier1
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
@pytest.mark.parametrize("slug", PROJEKT_KATALOGER)
def test_goteborg_exempel_alla_domaner_och_manifest(slug: str) -> None:
    """Verifierar sparade körresultat, run.json-manifest och surrogat-parquet för alla domäner."""
    proj = EXEMPEL_ROT / slug
    res_rot = proj / "resultat"
    if not res_rot.is_dir():
        pytest.skip(
            f"{res_rot} saknas i ren git-utcheckning (resultat/ är gitignorerad); "
            "kör kor.py lokalt eller via isolerad omkörning."
        )
    sam = _las_json(proj / "sammanfattning.json")

    assert sam["kontrakt"] == "floden-exempel-sammanfattning/v1"
    assert sam["kommun"] == "goteborg"
    assert sam["oppen"] is True

    moduler_sedda: set[str] = set()
    alla_run_filer = sorted(proj.rglob("run.json"))
    assert len(alla_run_filer) >= 44
    for rf in alla_run_filer:
        man = RunManifest.fran_dict(_las_json(rf))
        assert man.utdata, f"Saknar utdata i {rf}"
        for ut in man.utdata:
            ut_sokvag = rf.parent / ut.fil
            assert ut_sokvag.is_file(), f"Saknad utdatafil {ut_sokvag} från {rf}"
            assert sha256_fil(ut_sokvag) == ut.sha256, (
                f"SHA-256-avvikelse för utdata {ut.fil} i {rf}"
            )
        for ind in man.indata:
            ind_sokvag = rf.parent / ind.fil
            if ind_sokvag.is_file():
                assert sha256_fil(ind_sokvag) == ind.sha256, (
                    f"SHA-256-avvikelse för indata {ind.fil} i {rf}"
                )

    run_filer = sorted(res_rot.rglob("run.json"))
    assert len(run_filer) >= 43
    for rf in run_filer:
        man = RunManifest.fran_dict(_las_json(rf))
        moduler_sedda.add(man.modul)

    sam_md = (proj / "sammanfattning.md").read_text(encoding="utf-8")
    assert "None (" not in sam_md, f"Trasig hårdvarurad i {proj / 'sammanfattning.md'}"

    saknade = PAKRAVD_MODULER - moduler_sedda
    assert not saknade, f"Saknade moduler i {slug}: {sorted(saknade)}"
    assert (res_rot / "buller" / "buller_api.json").is_file()
    assert (res_rot / "ekologi" / "ekologi_api.json").is_file()
    assert (res_rot / "luft" / "luft_skiss.json").is_file()

    dom = sam["domaner"]
    assert dom["skyfall"]["tvad_max_djup_m"] > 0.0
    assert 0.0 < dom["dagsljus"]["svf_medel_fore"] < 1.0
    assert dom["utci"]["fore_medel_c"] > 20.0
    assert 0.0 <= dom["gyf"]["fore"] <= 2.0
    assert dom["ekologi"]["eca_fore_m2"] > 0.0
    assert dom["buller"]["nord2000_konform"] is False
    assert dom["buller"]["metodstatus"] == "skiss"
    assert dom["buller"]["nord2000_cpu_max_laeq_dba"] > 40.0
    assert dom["luft"]["cedval_validerad"] is False
    assert dom["luft"]["metodstatus"] == "skiss"
    assert dom["luft"]["nox_3d_max_arsmedel_ug_m3"] > 0.0
    assert dom["rutt"]["antal_kanter_totalt"] >= 4

    tab = pq.read_table(res_rot / "surrogat" / "dataset.parquet")
    assert tab.num_rows >= 8


@pytest.mark.tier1
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
@pytest.mark.parametrize("slug", PROJEKT_KATALOGER)
def test_goteborg_exempel_exporterade_rapporter_med_brasklappar(slug: str) -> None:
    """Verifierar PDF/DOCX/JSON/Markdown-rapporter samt obligatoriska metodbrasklappar."""
    rap_rot = EXEMPEL_ROT / slug / "resultat" / "rapport"
    if not rap_rot.is_dir():
        pytest.skip(
            f"{rap_rot} saknas i ren git-utcheckning (resultat/ är gitignorerad); "
            "verifieras färskt i test_goteborg_exempel_cli_help_och_isolerad_omkorning."
        )
    _verifiera_exporterade_rapporter(rap_rot)


@pytest.mark.tier1
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
def test_goteborg_exempel_cli_help_och_isolerad_omkorning(tmp_path: Path) -> None:
    """Verifierar kor.py --help och isolerad Guldheden-omkörning till tmp_path."""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROT / "src")

    for slug in PROJEKT_KATALOGER:
        kor_skript = EXEMPEL_ROT / slug / "kor.py"
        hjalp = subprocess.run(
            [sys.executable, str(kor_skript), "--help"],
            cwd=REPO_ROT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert hjalp.returncode == 0, hjalp.stderr
        assert "--utdata-rot" in hjalp.stdout

    ut = tmp_path / "guldheden_ut"
    res = subprocess.run(
        [
            sys.executable,
            str(EXEMPEL_ROT / "goteborg_guldheden_dr_allard" / "kor.py"),
            "--utdata-rot",
            str(ut),
            "--enhet",
            "cpu",
        ],
        cwd=REPO_ROT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"

    ny_sam = _las_json(ut / "sammanfattning.json")
    ref_sam = _las_json(EXEMPEL_ROT / "goteborg_guldheden_dr_allard" / "sammanfattning.json")
    assert ny_sam["kord_med_enhet"] == {"buller_baslinje": "cpu", "luft": "numpy"}
    assert ny_sam["domaner"]["skyfall"]["statisk_max_djup_m"] == pytest.approx(
        ref_sam["domaner"]["skyfall"]["statisk_max_djup_m"],
        abs=1e-4,
    )
    assert ny_sam["domaner"]["gyf"]["fore"] == pytest.approx(
        ref_sam["domaner"]["gyf"]["fore"],
        abs=1e-3,
    )
    _verifiera_exporterade_rapporter(ut / "rapport")
    for rf in sorted(ut.rglob("run.json")):
        man = RunManifest.fran_dict(_las_json(rf))
        for u in man.utdata:
            p = rf.parent / u.fil
            assert p.is_file() and sha256_fil(p) == u.sha256, (rf, u.fil)
    assert "None (" not in (ut / "sammanfattning.md").read_text(encoding="utf-8")
