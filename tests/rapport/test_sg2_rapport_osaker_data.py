# ruff: noqa: E501
"""4.3: End-to-end-verifiering av rött osäkerhetsraster, antaganden, skisskontroll, Word/PNG och beläggskälla."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from dagsljus.exempelkvarter import bygg_ruta, rektangel
from floden_mcp.karna_api import FlodenTjanst
from floden_mcp.karta import rendera_karta
from karna.korplan import kor_utredning
from karna.resultatcache import ResultatCache
from karna.utredning import fraga_fran_dict
from rapport.belaggskalla import BelaggFel, FlodenBelaggKalla
from rapport.figurer import FARG_OSAKER_KLASS1, FARG_OSAKER_KLASS2, rendera_kartfigur
from rapport.skisskontroll import kontroll_text
from rapport.skissrapport import Mottagare, RapportTjanst
from testsvit.k1_io import GeoTransformInfo, las_geotiff, skriv_geotiff
from webb.api import FlodenApiApp

REPO = Path(__file__).resolve().parents[2]


def _rakna_roda_osaker_pixlar(bild: bytes | Image.Image) -> tuple[int, int]:
    """Räknar pixlar nära klass 2 (#c62828 = 198,40,40) respektive klass 1 (#e57373 = 229,115,115)."""
    im = Image.open(io.BytesIO(bild)) if isinstance(bild, bytes) else bild
    arr = np.asarray(im.convert("RGB"), dtype=np.int16)
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    # Klass 2 (starkt mörkröd #c62828 eller blandad på ljus bakgrund): tydligt R >> G, B
    k2 = (r >= 170) & (g <= 95) & (b <= 95) & ((r - g) >= 90)
    # Klass 1 (ljusröd #e57373 eller blandad)
    k1 = (r >= 200) & (g >= 95) & (g <= 185) & (b >= 95) & (b <= 185) & ((r - g) >= 45)
    return int(np.count_nonzero(k2)), int(np.count_nonzero(k1))


def _text_docx(fil: Path) -> str:
    import docx

    delar: list[str] = []
    bilaga = fil.with_name(f"{fil.stem}_bilaga{fil.suffix}")
    for f in (fil, bilaga):
        if not f.is_file():
            continue
        d = docx.Document(str(f))
        delar += [p.text for p in d.paragraphs]
        for tab in d.tables:
            for rad in tab.rows:
                delar += [c.text for c in rad.cells]
    return "\n".join(delar)


def test_figurer_och_mcp_karta_ritar_roda_osakerhetspixlar_och_teckenforklaring() -> None:
    """rendera_kartfigur och floden_mcp.karta.rendera_karta ritar verifierbara röda pixlar för klass 1 & 2."""
    assert FARG_OSAKER_KLASS2 == (198, 40, 40)
    assert FARG_OSAKER_KLASS1 == (229, 115, 115)

    raster = np.full((40, 40), 0.25, dtype=np.float32)
    raster[5:15, 5:15] = np.nan
    osaker = np.zeros((40, 40), dtype=np.uint8)
    osaker[5:15, 5:15] = 2
    osaker[18:26, 18:26] = 1
    geo = GeoTransformInfo(
        x_min=150000.0,
        y_max=6576040.0,
        pixelstorlek_x=1.0,
        pixelstorlek_y=1.0,
        bredd=40,
        hojd=40,
        epsg=3011,
        dtype="float32",
    )

    # 1. Direkt via rapport.figurer.rendera_kartfigur (med & utan osaker_data_mask)
    png_utan = rendera_kartfigur(
        raster,
        stil="skyfall_djup",
        geo=geo,
        titel="Skyfall utan osäkerhetsmask",
    )
    png_med = rendera_kartfigur(
        raster,
        stil="skyfall_djup",
        geo=geo,
        osaker_data_mask=osaker,
        titel="Skyfall med osäkerhetsmask",
    )
    k2_utan, _ = _rakna_roda_osaker_pixlar(png_utan)
    k2_med, k1_med = _rakna_roda_osaker_pixlar(png_med)
    assert k2_utan == 0
    assert k2_med > 200, f"Förväntade röda klass-2-pixlar i kartfigur, fick {k2_med}"
    assert k1_med > 100, f"Förväntade ljusröda klass-1-pixlar i kartfigur, fick {k1_med}"

    # 2. Via floden_mcp.karta.rendera_karta
    lager = {
        "id": "sky.fore.max_djup",
        "analys": "sky",
        "scenario": "fore",
        "roll": "max_djup",
        "doman": "vatten",
        "etikett": "Största vattendjup",
        "enhet": "m",
        "typ": "bas",
        "farg": "vattendjup",
        "skala": {"min": 0.0, "max": 1.0},
        "teckenforklaring": {
            "typ": "klasser",
            "klasser": [{"fran": 0.02, "farg": "#cfe8ff", "etikett": "0,02–0,10 m"}],
        },
        "utbredning": {
            "x_min": 150000.0,
            "y_min": 6576000.0,
            "x_max": 150040.0,
            "y_max": 6576040.0,
        },
        "pixelstorlek_m": 1.0,
    }
    png_mcp, _meta_mcp = rendera_karta(
        lager=lager,
        raster=raster,
        tak=None,
        byggnader=(),
        korning_id="k1",
        kodversion="test",
        skiss=True,
        osaker_data=osaker,
    )
    k2_mcp, k1_mcp = _rakna_roda_osaker_pixlar(png_mcp)
    assert k2_mcp > 200
    assert k1_mcp > 100


def _bygg_nan_miljo(rot: Path) -> tuple[FlodenApiApp, FlodenTjanst, RapportTjanst, str, str]:
    """Bygger en lokal miljö med K1 v2-ruta med 6×6 NaN-lucka samt färdiga skyfall- och dagsljuskörningar."""
    bas_fore = rot / "varld" / "vatten" / "bas"
    bas_efter = rot / "bas_efter"
    hus_fore = [rektangel(150018.0, 150026.0, 6576018.0, 6576026.0, 8.0, "h1")]
    hus_efter = [
        *hus_fore,
        rektangel(150028.0, 150034.0, 6576018.0, 6576026.0, 10.0, "h2"),
    ]
    rm_f = bygg_ruta(bas_fore, 150000.0, 6576000.0, 40.0, hus_fore)
    rm_e = bygg_ruta(bas_efter, 150000.0, 6576000.0, 40.0, hus_efter)

    # Skapa en verklig sänka (så skyfall har vatten) OCH en tydlig 6×6 NaN-lucka i sydväst ([30:36, 4:10])
    # x = 150004..150010, y = 6576004..6576010 (rad 30..36 eftersom y_max = 6576040)
    for rm in (rm_f, rm_e):
        for filnamn in ("terrang.tif", "mark.tif"):
            arr, geo = las_geotiff(rm / filnamn)
            arr = np.asarray(arr, dtype=np.float32).copy()
            # Bevara byggnadernas höjd i mark.tif men skapa en sänka (-0,4 m) och 6×6 NaN-lucka på mark
            arr = np.where(arr <= 1.0, 0.5, arr)
            arr[6:14, 6:14] = 0.1  # sänka i nordväst (x=150006..150014, y=6576026..6576034)
            arr[30:36, 4:10] = np.nan  # 36 celler saknar höjddata i sydväst
            skriv_geotiff(
                rm / filnamn,
                arr,
                x_min=geo.x_min,
                y_max=geo.y_max,
                pixelstorlek=geo.pixelstorlek_x,
            )

    fragemapp = rot / "fragor"
    fragemapp.mkdir()
    cache = ResultatCache(rot / "cache")
    korn_rot = rot / "korningar"

    # 1. Skyfallskörning (före + efter + skillnad)
    sky_fraga_dict: dict[str, Any] = {
        "kontrakt": "K20/v1",
        "fraga_id": "sg2-skyfall-nan",
        "scenarier": {
            "fore": {"bas": str(bas_fore)},
            "efter": {"bas": str(bas_efter)},
        },
        "analyser": [
            {
                "id": "skyfall",
                "losare": "vatten.statisk_fyllning",
                "parametrar": {"regn_mm": 60.0, "takvatten": False},
            }
        ],
        "jamforelser": [
            {
                "analys": "skyfall",
                "fore": "fore",
                "efter": "efter",
                "utdata": "max_djup",
                "troskel": 0.05,
            }
        ],
    }
    sky_fil = fragemapp / "demo_vatten.json"
    sky_fil.write_text(json.dumps(sky_fraga_dict), encoding="utf-8")
    (rot / "varld" / "demo.json").write_text(
        json.dumps({"delar": {"demo_vatten": {"jobb": 2}}}),
        encoding="utf-8",
    )
    sky_kid = "k-sg2-sky-nan"
    sky_mapp = korn_rot / sky_kid
    kor_utredning(fraga_fran_dict(sky_fraga_dict, REPO), cache, sky_mapp / "resultat")
    (sky_mapp / "korning.json").write_text(
        json.dumps(
            {
                "korning_id": sky_kid,
                "ref": "demo_vatten",
                "fraga_id": "sg2-skyfall-nan",
                "fraga_fil": str(sky_fil),
                "status": "klar",
                "skapad": "2026-11-29T00:00:00Z",
                "start": "2026-11-29T00:00:00Z",
                "slut": "2026-11-29T00:00:01Z",
                "fel": None,
                "jobb_totalt": 2,
                "plan_nyckel": "sg2-sky",
            }
        ),
        encoding="utf-8",
    )

    # 2. Dagsljuskörning (SVF före + efter)
    dl_fraga_dict: dict[str, Any] = {
        "kontrakt": "K20/v1",
        "fraga_id": "sg2-svf-nan",
        "scenarier": {
            "fore": {"bas": str(bas_fore)},
            "efter": {"bas": str(bas_efter)},
        },
        "analyser": [
            {
                "id": "svf",
                "losare": "dagsljus.svf_mark",
                "parametrar": {
                    "cellstorlek_m": 1.0,
                    "azimutriktningar": 8,
                    "hojd_max_m": 12.0,
                    "h_min_grader": 15.0,
                },
            }
        ],
        "jamforelser": [
            {
                "analys": "svf",
                "fore": "fore",
                "efter": "efter",
                "utdata": "svf",
                "troskel": 0.05,
            }
        ],
    }
    dl_fil = fragemapp / "dl_nan.json"
    dl_fil.write_text(json.dumps(dl_fraga_dict), encoding="utf-8")
    dl_kid = "k-sg2-dl-nan"
    dl_mapp = korn_rot / dl_kid
    kor_utredning(fraga_fran_dict(dl_fraga_dict, REPO), cache, dl_mapp / "resultat")
    (dl_mapp / "korning.json").write_text(
        json.dumps(
            {
                "korning_id": dl_kid,
                "ref": "dl_nan",
                "fraga_id": "sg2-svf-nan",
                "fraga_fil": str(dl_fil),
                "status": "klar",
                "skapad": "2026-11-29T00:00:00Z",
                "start": "2026-11-29T00:00:00Z",
                "slut": "2026-11-29T00:00:01Z",
                "fel": None,
                "jobb_totalt": 2,
                "plan_nyckel": "sg2-dl",
            }
        ),
        encoding="utf-8",
    )

    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[fragemapp],
        cachemapp=rot / "cache",
        korningsmapp=korn_rot,
        kartverktygsmapp=rot / "kartverktyg",
        datamappar=[rot / "data"],
        rapportmapp=rot / "rapporter",
    )
    app.fragor.demomapp = rot / "varld"
    tjanst = FlodenTjanst(app, rot=REPO, mcp_mapp=rot / "mcp")
    rt = RapportTjanst(tjanst, lokala_forval={})
    return app, tjanst, rt, sky_kid, dl_kid


def test_e2e_rapport_word_png_skisskontroll_mcp_karta_och_belaggskalla_med_nan(
    tmp_path: Path,
) -> None:
    """Verifierar hela kedjan: MCP-karta -> K33-rapport -> röda PNG-pixlar -> skisskontroll -> Word -> BelaggKalla."""
    app, tjanst, rt, sky_kid, dl_kid = _bygg_nan_miljo(tmp_path)
    try:
        # 1. MCP-kartor via FlodenTjanst.karta innehåller röda osäkerhetspixlar för BÅDE skyfall & dagsljus
        for kid, analys, roll in ((sky_kid, "skyfall", "max_djup"), (dl_kid, "svf", "svf")):
            k_png, _meta = tjanst.karta(kid, analys, typ="bas", roll=roll)
            k2_px, _ = _rakna_roda_osaker_pixlar(k_png)
            assert k2_px > 40, (
                f"MCP-kartan {analys}.{roll} saknar röda osäkerhetspixlar (fick {k2_px})"
            )

        # 2. BelaggKalla: mottagarpolygon 100 % i NaN-luckan ([4..10, 4..10] i SWEREF 150004..150010, 6576004..6576010)
        bk = FlodenBelaggKalla(tjanst)
        mott_hel_nan = {
            "nan_ruta": Mottagare(
                namn="nan_ruta",
                polygon=(
                    (150004.5, 6576004.5),
                    (150009.5, 6576004.5),
                    (150009.5, 6576009.5),
                    (150004.5, 6576009.5),
                ),
                beskrivning="Hål utan höjddata",
            ),
            "halv_nan": Mottagare(
                namn="halv_nan",
                # Täcker x=150004..150014, y=6576004..6576010 -> 6×6 NaN + 4×6 giltig mark
                polygon=(
                    (150004.0, 6576004.0),
                    (150014.0, 6576004.0),
                    (150014.0, 6576010.0),
                    (150004.0, 6576010.0),
                ),
                beskrivning="Delvis täckt gård",
            ),
        }

        # 100 %-NaN-mottagare MÅSTE kasta BelaggFel för BÅDE dagsljus och skyfall (inkl. yta_over_0_1m_m2!)
        with pytest.raises(BelaggFel, match="saknar höjddata|inga markceller|giltiga"):
            bk.hamta("omrade.nan_ruta.svf.fore.svf.medel", dl_kid, mott_hel_nan)
        with pytest.raises(BelaggFel, match="saknar höjddata|inga markceller|giltiga"):
            bk.hamta("omrade.nan_ruta.skyfall.fore.max_djup.max", sky_kid, mott_hel_nan)
        with pytest.raises(BelaggFel, match="saknar höjddata|inga markceller|giltiga"):
            bk.hamta(
                "omrade.nan_ruta.skyfall.fore.max_djup.yta_over_0_1m_m2", sky_kid, mott_hel_nan
            )

        # Delvis NaN-överlappande mottagare exkluderar NaN och flaggar täckningsgraden!
        b_dl = bk.hamta("omrade.halv_nan.svf.fore.svf.medel", dl_kid, mott_hel_nan)
        assert np.isfinite(b_dl.varde)
        assert "täckningsgrad" in b_dl.statistik
        assert "saknar höjddata" in b_dl.statistik

        b_sky = bk.hamta("omrade.halv_nan.skyfall.fore.max_djup.max", sky_kid, mott_hel_nan)
        assert np.isfinite(b_sky.varde)
        assert "täckningsgrad" in b_sky.statistik

        # 3. K33-rapport med NaN-körning: röda pixlar i sparade rapportkartor + antaganden + skisskontroll + Word
        r = rt.skapa(
            projekt="demokvarteret",
            amne="skyfall",
            korningar=[sky_kid],
            mottagare=[mott_hel_nan["halv_nan"].till_dict()],
            ai_stod=False,
        )
        assert r.korningar[0]["osaker_data"]["har_osaker_data"] is True
        assert int(r.korningar[0]["osaker_data"]["saknar_hojd_celler"]) >= 36
        assert any("osaker_data" in a or "höjddata" in a for a in r.korningar[0]["antaganden"])

        # Verifiera att sparade kartfiler i rapporten innehåller faktiska röda pixlar (#c62828)
        rapportmapp = rt.arkiv.rapportmapp(r.rapport_id)
        assert r.kartor
        for karta in r.kartor:
            k_png = (rapportmapp / karta.fil).read_bytes()
            k2_px, _ = _rakna_roda_osaker_pixlar(k_png)
            assert k2_px > 40, f"Rapportkartan {karta.fil} saknar rött osäkerhetsraster ({k2_px} px)"

        # Skisskontroll ska INTE skriva tyst "- Osäkerhet: ok" utan tydlig VARNING
        k_svar = rt.kontrollera(r.rapport_id)
        osak_punkt = next(p for p in k_svar["punkter"] if p["id"] == "osakerhet")
        assert osak_punkt["godkand"] is True, osak_punkt
        assert osak_punkt["varningar"]
        k_txt = kontroll_text(k_svar)
        assert "- Osäkerhet: ok" not in k_txt
        assert "VARNING" in k_txt

        # Lägg till påståenden för alla frågor så Word-export går igenom kontrollen och kolla DOCX-texten
        for idx, fid in enumerate(r.fragor):
            if idx == 0:
                rt.lagg_till_pastaende(
                    r.rapport_id,
                    fraga_id=fid,
                    status="underlag_saknas",
                    fordjupning="ja",
                    text=(
                        "Inom delvis täckt gård uppmäts största vattendjup "
                        "{{matt:omrade.halv_nan.skyfall.fore.max_djup.max}} före förslaget "
                        "(skiss, ofullständig höjddata)."
                    ),
                    belagg=["omrade.halv_nan.skyfall.fore.max_djup.max"],
                    saknat_underlag=["Kompletterande höjddata i ytor markerade som osäker data."],
                    forfattare="referensflode",
                )
            else:
                rt.lagg_till_pastaende(
                    r.rapport_id,
                    fraga_id=fid,
                    status="ej_tillampligt",
                    fordjupning="nej",
                    text="Inte prövat i detta skissunderlag.",
                    motivering="Testunderlag fokuserar på höjdluckor och rött osäkerhetsraster.",
                    forfattare="referensflode",
                )
        word_fil = rt.exportera(r.rapport_id, "word")
        word_text = _text_docx(word_fil)
        assert "höjddata" in word_text or "osaker_data" in word_text

        # Manipuleringstest: tar man bort osäkerhetsnotisen ur antaganden ska skisskontroll STOPPA export!
        r_fil = rapportmapp / "rapport.json"
        r_data = json.loads(r_fil.read_text(encoding="utf-8"))
        r_data["korningar"][0]["antaganden"] = [
            a
            for a in r_data["korningar"][0]["antaganden"]
            if "osaker_data" not in a and "höjddata" not in a
        ]
        r_fil.write_text(json.dumps(r_data, ensure_ascii=False), encoding="utf-8")
        k_efter = rt.kontrollera(r.rapport_id)
        osak_efter = next(p for p in k_efter["punkter"] if p["id"] == "osakerhet")
        assert osak_efter["godkand"] is False
        assert osak_efter["fel"]
    finally:
        app.fragor.stang()
