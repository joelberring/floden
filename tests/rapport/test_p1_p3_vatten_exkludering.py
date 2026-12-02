"""Tester för exkludering av vatten och öppna recipienter (`P1–P3` samt schaktflaggor)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from floden_mcp.karna_api import FlodenTjanst
from markmodell.hinder_oppningar import HARDGJORT, VATTEN
from rapport.belaggskalla import (
    BelaggFel,
    FlodenBelaggKalla,
    berakna_berorda_byggnader,
    berakna_skyfallstrosklar,
    berakna_troskelyta,
    detektera_lagpunkter,
    detektera_schakt_artefakt,
)
from rapport.pastaende import fyll_text
from rapport.skissrapport import Mottagare
from rapport.webbflode import pastaenden_for
from testsvit.k1_io import GeoTransformInfo, skriv_geotiff


def test_detektera_lagpunkter_och_schakt_exkluderar_vatten_och_recipient(tmp_path: Path) -> None:
    """Djup kanal/bro i `markslag == 8 | recipient.tif` blir aldrig P1–P3 eller schaktflagga."""
    hojd, bredd = 40, 40
    geo = GeoTransformInfo(
        bredd=bredd,
        hojd=hojd,
        x_min=150000.0,
        y_max=6400080.0,
        pixelstorlek_x=2.0,
        pixelstorlek_y=2.0,
        epsg=3011,
        dtype="float32",
    )

    k1_mapp = tmp_path / "k1_ruta"
    k1_mapp.mkdir(parents=True, exist_ok=True)
    markslag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
    markslag[10:30, 10:15] = VATTEN  # djup kanalyta
    recipient = np.zeros((hojd, bredd), dtype=np.uint8)
    recipient[10:30, 10:15] = 1
    recipient[15:20, 15:20] = 1  # brosektion över vatten där NMD/markslag råkat vara hårdgjort (1)

    skriv_geotiff(
        k1_mapp / "markslag.tif",
        markslag,
        x_min=geo.x_min,
        y_max=geo.y_max,
        pixelstorlek=geo.pixelstorlek_x,
    )
    skriv_geotiff(
        k1_mapp / "recipient.tif",
        recipient,
        x_min=geo.x_min,
        y_max=geo.y_max,
        pixelstorlek=geo.pixelstorlek_x,
    )

    # Skapa en minimal FlodenTjanst-liknande stub för att testa _vatten_mask_for_lager direkt.
    tjanst = object.__new__(FlodenTjanst)
    tjanst._k1_rutor_for_korning = lambda _kid, _la: [k1_mapp]  # type: ignore[method-assign]
    la: dict[str, Any] = {
        "pixelstorlek_m": 2.0,
        "utbredning": {"x_min": geo.x_min, "y_max": geo.y_max},
    }
    vatten_mask = FlodenTjanst._vatten_mask_for_lager(
        tjanst, "k_test", la, (hojd, bredd)
    )
    assert vatten_mask is not None
    # Både kanal (markslag == 8) och broceller (recipient == 1) är maskade
    assert bool(np.all(vatten_mask[10:30, 10:15]))
    assert bool(np.all(vatten_mask[15:20, 15:20]))
    assert not bool(vatten_mask[5, 5])

    # Djupt vatten i kanal (4.5 m) och under bro (3.8 m), plus riktig sänka på land (0.45 m)
    djup = np.zeros((hojd, bredd), dtype=np.float64)
    djup[10:30, 10:15] = 4.5
    djup[15:20, 15:20] = 3.8
    djup[5, 30] = 0.45  # riktig lågpunkt på land

    mark_z = np.full((hojd, bredd), 2.5, dtype=np.float64)
    mark_z[10:30, 10:15] = -3.0  # kanalbotten under havsnivå
    mark_z[15:20, 15:20] = -2.5  # under-bro-botten under havsnivå

    lagpunkter = detektera_lagpunkter(
        djup, geo, vatten_mask=vatten_mask, mark_z=mark_z
    )
    assert len(lagpunkter) == 1
    assert lagpunkter[0].id == "P1"
    assert abs(lagpunkter[0].djup_m - 0.45) < 1e-9

    schakt = detektera_schakt_artefakt(djup, mark_z, geo, vatten_mask=vatten_mask)
    assert schakt is None  # kanalbotten och broceller ger aldrig falsk schaktflagga


def test_skyfall_trosklar_och_matning_exkluderar_vatten_och_recipient(tmp_path: Path) -> None:
    """Öppet vatten/recipient (`recipient_vattenniva_rh2000_m > mark_z`) exkluderas helt."""
    import json

    from geografi.modell import KONTRAKT_GEOGRAFI, lager_mapp, lagra, skriv_manifest
    from markmodell.rutnat import Ruta
    from tests.e2e._stod import skriv_syntetisk_k1_v2_ruta
    from webb.api import FlodenApiApp
    from webb.projektkalla import KONTRAKT_PROJEKT

    repo_rot = Path(__file__).resolve().parents[2]
    hojd, bredd = 40, 40
    cell_m = 2.0
    e0, n0 = 150000.0, 6400000.0
    y_max = n0 + hojd * cell_m
    geo = GeoTransformInfo(
        bredd=bredd,
        hojd=hojd,
        x_min=e0,
        y_max=y_max,
        pixelstorlek_x=cell_m,
        pixelstorlek_y=cell_m,
        epsg=3011,
        dtype="float32",
    )

    # 1. Enhetstest av hjälpfunktionerna med vatten_mask + strandnära byggnad
    djup_enkel = np.full((hojd, bredd), 0.004, dtype=np.float64)
    djup_enkel[:10, :] = 2.8  # djupt hamnvatten (400 celler = 1600 m²)
    vmask_enkel = np.zeros((hojd, bredd), dtype=bool)
    vmask_enkel[:10, :] = True
    strand_bygg = [
        {
            "id": "kajhus-1",
            "ring": [
                (e0 + 10.0, y_max - 20.5),
                (e0 + 20.0, y_max - 20.5),
                (e0 + 20.0, y_max - 28.5),
                (e0 + 10.0, y_max - 28.5),
                (e0 + 10.0, y_max - 20.5),
            ],
        }
    ]
    tr_enkel = berakna_skyfallstrosklar(djup_enkel, cell_m, vatten_mask=vmask_enkel)
    assert tr_enkel["yta_over_0_1m_m2"] == 0.0
    assert tr_enkel["yta_over_0_2m_m2"] == 0.0
    assert tr_enkel["yta_over_0_3m_m2"] == 0.0
    assert tr_enkel["max_djup_m"] < 0.02
    yta_20, cnt_20 = berakna_troskelyta(djup_enkel, cell_m, 0.20, vatten_mask=vmask_enkel)
    assert yta_20 == 0.0 and cnt_20 == 0
    n_b, b_ids = berakna_berorda_byggnader(
        djup_enkel, geo, 0.20, strand_bygg, vatten_mask=vmask_enkel, avstand_m=2.0
    )
    assert n_b == 0 and b_ids == ()

    # 2. Full K1 v2 + vatten.2d med recipient_vattenniva_rh2000_m=0.8 m genom FlodenBelaggKalla
    bas = tmp_path / "kust_app"
    geo_rot = bas / "geo"
    proj_rot = bas / "projekt"
    k1_tmp = bas / "k1_kalla"
    ruta = Ruta(
        e_min_m=e0,
        n_min_m=n0,
        storlek_m=hojd * cell_m,
        overlapp_m=0.0,
        upplosning_m=cell_m,
    )
    mark_z = np.full((hojd, bredd), 4.0, dtype=np.float32)
    mark_z[:10, :] = np.float32(-2.0)  # hamnbassäng
    markslag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
    markslag[:10, :] = np.uint8(VATTEN)
    rec = np.zeros((hojd, bredd), dtype=bool)
    rec[:10, :] = True

    skriv_syntetisk_k1_v2_ruta(
        k1_tmp / ruta.namn,
        storlek=hojd,
        upplosning_m=cell_m,
        origo_x=e0,
        origo_y=n0,
        mark_z=mark_z,
        markslag=markslag,
        recipient_mask=rec,
    )
    k1_lager = lagra(geo_rot, k1_tmp)
    k1_lagrad = lager_mapp(geo_rot, k1_lager.sha256)
    x0, y0, x1, y1 = ruta.yttre_bbox
    _, manifest_sha = skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "geo-kust-troskel",
            "version": "v1",
            "kommun": "goteborg",
            "karna_3011": [x0, y0, x1, y1],
            "gransen_3011": [x0, y0, x1, y1],
            "lager": {"k1_rutnat": {"sha256": k1_lager.sha256}},
            "kallor": {"hojd": {"licens": "CC0-1.0", "kalla": "Syntetisk kust"}},
            "oppen_for_mcp": True,
        },
    )
    pmapp = proj_rot / "kust-troskel"
    fdir = pmapp / "fragor"
    fdir.mkdir(parents=True, exist_ok=True)
    (pmapp / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n',
        encoding="utf-8",
    )
    (pmapp / "projekt.json").write_text(
        json.dumps(
            {
                "kontrakt": KONTRAKT_PROJEKT,
                "projekt_id": "kust-troskel",
                "namn": "Kusttröskel",
                "kommun": "goteborg",
                "geografi": "geo-kust-troskel@v1",
                "geografi_manifest_sha256": manifest_sha,
                "avgransning_3011": [x0 + 1.0, y0 + 1.0, x1 - 1.0, y1 - 1.0],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (pmapp / "lage-idag.json").write_text(
        json.dumps({"lage": "idag", "analyser": ["vatten.skyfall"]}),
        encoding="utf-8",
    )
    (fdir / "skyfall.toml").write_text(
        'kontrakt = "K20/v1"\n'
        'fraga_id = "kust-skyfall"\n'
        'beskrivning = "Kustskyfall med recipientnivå"\n\n'
        f'[scenarier.bas]\nbas = "{(k1_lagrad / ruta.namn).as_posix()}"\n\n'
        '[[analyser]]\nid = "skyfall"\nlosare = "vatten.2d"\n'
        "parametrar = { regn_tid_s = [0.0, 60.0], regn_mm_h = [30.0, 30.0], "
        "recipient_vattenniva_rh2000_m = 0.8 }\n",
        encoding="utf-8",
    )

    app = FlodenApiApp(
        testsvit_rot=repo_rot / "testsvit",
        konfig_fil=repo_rot / "config.toml",
        fragemappar=[],
        cachemapp=bas / "cache",
        korningsmapp=bas / "kor",
        kartverktygsmapp=bas / "kv",
        geomapp=geo_rot,
        projektmapp=proj_rot,
        rapportmapp=bas / "rapporter",
        datamappar=[bas],
    )
    try:
        kid = "k-kust-troskel"
        app.fragor.kor_synkront("skyfall", kid, projekt_id="kust-troskel")
        rt = app.rapportjobb.rt
        belagg = rt.kalla
        assert isinstance(belagg, FlodenBelaggKalla)

        tr = belagg.skyfall_trosklar(kid, "skyfall", "bas")
        assert tr is not None
        assert tr.yta_over_0_1m_m2 == 0.0
        assert tr.yta_over_0_2m_m2 == 0.0
        assert tr.yta_over_0_3m_m2 == 0.0
        assert tr.max_djup_m < 0.02

        mat = belagg.skyfall_troskel_matning(kid, "skyfall", "bas", 0.20, anvand_projektmask=False)
        assert mat is not None
        assert mat.yta_m2 == 0.0
        assert mat.antal_celler == 0
        assert mat.antal_giltiga_markceller == 1200  # 1600 - 400 hamnceller

        rap = rt.skapa(projekt="kust-troskel", amne="skyfall", korningar=[kid], ai_stod=False)
        pf = rt.planerarfigurer(rap, skriv_filer=False)
        assert pf.trosklar_fore is not None
        assert pf.trosklar_fore.yta_over_0_2m_m2 == 0.0
        assert pf.trosklar_fore.max_djup_m < 0.02

        # omrade.projektomrade.* och omrade.hela_omradet.* ska exkludera vattenceller
        b_proj_max = belagg.hamta(
            "omrade.projektomrade.skyfall.bas.max_djup.max",
            kid,
            rap.mottagare_per_namn,
        )
        b_hela_max = belagg.hamta(
            "omrade.hela_omradet.skyfall.bas.max_djup.max",
            kid,
            {},
        )
        assert b_proj_max.varde < 0.02
        assert b_hela_max.varde < 0.02
        assert "saknar höjddata" not in b_proj_max.statistik
        assert "saknar höjddata" not in b_hela_max.statistik

        b_proj_medel = belagg.hamta(
            "omrade.projektomrade.skyfall.bas.max_djup.medel",
            kid,
            rap.mottagare_per_namn,
        )
        b_proj_yta = belagg.hamta(
            "omrade.projektomrade.skyfall.bas.max_djup.yta_m2",
            kid,
            rap.mottagare_per_namn,
        )
        assert b_proj_medel.varde < 0.02
        assert b_proj_yta.varde <= 1200 * (cell_m ** 2) + 1e-6

        # SK-01 och SK-12 ska redovisa landdjupet (< 0,02 m), aldrig hamndjupet 2,80 m
        for kw in pastaenden_for(rt, rap):
            rt.lagg_till_pastaende(rap.rapport_id, forfattare="referensflode", **kw)
        rap_med_ps = rt.hamta(rap.rapport_id)
        for fid in ("SK-01", "SK-12"):
            p = next(x for x in rap_med_ps.pastaenden if x.fraga_id == fid)
            txt = fyll_text(p.text, p.belagg_per_adress)
            assert "2,80" not in txt and "2,8" not in txt
            assert "0,00" in txt or "0,01" in txt

        # En mottagare som ligger 100 % i vatten/recipient ska kasta BelaggFel rent
        endast_hamn = {
            "hamn": Mottagare(
                namn="hamn",
                polygon=(
                    (e0 + 2.0, y_max - 18.0),
                    (e0 + 78.0, y_max - 18.0),
                    (e0 + 78.0, y_max - 2.0),
                    (e0 + 2.0, y_max - 2.0),
                ),
                beskrivning="Öppen hamnbassäng",
            )
        }
        with pytest.raises(BelaggFel, match="inga markceller"):
            belagg.hamta("omrade.hamn.skyfall.bas.max_djup.max", kid, endast_hamn)
    finally:
        app.stang()


def test_omrade_kust_skillnad_och_sk01_sk12_exkluderar_hamndjup_3_30m(tmp_path: Path) -> None:
    """Kustkörning med bed=-2,5 m, recipient=0,8 m (3,30 m i hamn) och skillnadslager."""
    import json

    from geografi.modell import KONTRAKT_GEOGRAFI, lager_mapp, lagra, skriv_manifest
    from markmodell.rutnat import Ruta
    from tests.e2e._stod import skriv_syntetisk_k1_v2_ruta
    from webb.api import FlodenApiApp
    from webb.projektkalla import KONTRAKT_PROJEKT

    repo_rot = Path(__file__).resolve().parents[2]
    hojd, bredd = 40, 40
    cell_m = 2.0
    e0, n0 = 150000.0, 6400000.0
    bas = tmp_path / "kust_jfr"
    geo_rot = bas / "geo"
    proj_rot = bas / "projekt"
    ruta = Ruta(
        e_min_m=e0,
        n_min_m=n0,
        storlek_m=hojd * cell_m,
        overlapp_m=0.0,
        upplosning_m=cell_m,
    )

    mark_z_fore = np.full((hojd, bredd), 4.0, dtype=np.float32)
    mark_z_fore[:10, :] = np.float32(-2.5)  # 3,30 m vattendjup vid 0,8 m RH 2000
    mark_z_efter = mark_z_fore.copy()
    mark_z_efter[22:26, 20:24] = np.float32(3.95)  # liten ändring på torr landyta

    markslag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
    markslag[:10, :] = np.uint8(VATTEN)
    rec = np.zeros((hojd, bredd), dtype=bool)
    rec[:10, :] = True

    k1_fore_tmp = bas / "k1_fore"
    k1_efter_tmp = bas / "k1_efter"
    skriv_syntetisk_k1_v2_ruta(
        k1_fore_tmp / ruta.namn,
        storlek=hojd,
        upplosning_m=cell_m,
        origo_x=e0,
        origo_y=n0,
        mark_z=mark_z_fore,
        markslag=markslag,
        recipient_mask=rec,
    )
    skriv_syntetisk_k1_v2_ruta(
        k1_efter_tmp / ruta.namn,
        storlek=hojd,
        upplosning_m=cell_m,
        origo_x=e0,
        origo_y=n0,
        mark_z=mark_z_efter,
        markslag=markslag,
        recipient_mask=rec,
    )
    k1_f = lagra(geo_rot, k1_fore_tmp)
    k1_e = lagra(geo_rot, k1_efter_tmp)
    k1_f_dir = lager_mapp(geo_rot, k1_f.sha256)
    k1_e_dir = lager_mapp(geo_rot, k1_e.sha256)
    x0, y0, x1, y1 = ruta.yttre_bbox
    _, manifest_sha = skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "geo-kust-jfr",
            "version": "v1",
            "kommun": "goteborg",
            "karna_3011": [x0, y0, x1, y1],
            "gransen_3011": [x0, y0, x1, y1],
            "lager": {"k1_rutnat": {"sha256": k1_f.sha256}},
            "kallor": {"hojd": {"licens": "CC0-1.0", "kalla": "Syntetisk kust"}},
            "oppen_for_mcp": True,
        },
    )
    pmapp = proj_rot / "kust-jfr"
    fdir = pmapp / "fragor"
    fdir.mkdir(parents=True, exist_ok=True)
    (pmapp / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n',
        encoding="utf-8",
    )
    (pmapp / "projekt.json").write_text(
        json.dumps(
            {
                "kontrakt": KONTRAKT_PROJEKT,
                "projekt_id": "kust-jfr",
                "namn": "Kustjämförelse",
                "kommun": "goteborg",
                "geografi": "geo-kust-jfr@v1",
                "geografi_manifest_sha256": manifest_sha,
                "avgransning_3011": [x0 + 1.0, y0 + 1.0, x1 - 1.0, y1 - 1.0],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (fdir / "skyfall.toml").write_text(
        'kontrakt = "K20/v1"\n'
        'fraga_id = "kust-jfr"\n'
        'beskrivning = "Kustskyfall med före/efter"\n\n'
        f'[scenarier.fore]\nbas = "{(k1_f_dir / ruta.namn).as_posix()}"\n\n'
        f'[scenarier.efter]\nbas = "{(k1_e_dir / ruta.namn).as_posix()}"\n\n'
        '[[analyser]]\nid = "skyfall"\nlosare = "vatten.2d"\n'
        "parametrar = { regn_tid_s = [0.0, 60.0], regn_mm_h = [30.0, 30.0], "
        "recipient_vattenniva_rh2000_m = 0.8 }\n\n"
        '[[jamforelser]]\nanalys = "skyfall"\n'
        'fore = "fore"\nefter = "efter"\nutdata = "max_djup"\ntroskel = 0.01\n',
        encoding="utf-8",
    )

    app = FlodenApiApp(
        testsvit_rot=repo_rot / "testsvit",
        konfig_fil=repo_rot / "config.toml",
        fragemappar=[],
        cachemapp=bas / "cache",
        korningsmapp=bas / "kor",
        kartverktygsmapp=bas / "kv",
        geomapp=geo_rot,
        projektmapp=proj_rot,
        rapportmapp=bas / "rapporter",
        datamappar=[bas],
    )
    try:
        kid = "k-kust-jfr"
        app.fragor.kor_synkront("skyfall", kid, projekt_id="kust-jfr")
        rt = app.rapportjobb.rt
        belagg = rt.kalla
        assert isinstance(belagg, FlodenBelaggKalla)

        rap = rt.skapa(projekt="kust-jfr", amne="skyfall", korningar=[kid], ai_stod=False)
        pf = rt.planerarfigurer(rap, skriv_filer=False)
        assert pf.trosklar_fore is not None and pf.trosklar_fore.max_djup_m < 0.02

        for sc in ("fore", "efter"):
            b_po = belagg.hamta(
                f"omrade.projektomrade.skyfall.{sc}.max_djup.max",
                kid,
                rap.mottagare_per_namn,
            )
            b_ho = belagg.hamta(f"omrade.hela_omradet.skyfall.{sc}.max_djup.max", kid, {})
            assert b_po.varde < 0.02
            assert b_ho.varde < 0.02

        # Skillnadslager ska räkna enbart markceller (aldrig 3,30 m hamn)
        jf_namn = str(app.fragor.resultat(kid)["jamforelser"][0]["namn"])
        for mott_namn, mott_dict in (
            ("projektomrade", rap.mottagare_per_namn),
            ("hela_omradet", {}),
        ):
            b_okn = belagg.hamta(
                f"omrade.{mott_namn}.skillnad.{jf_namn}.max_okning", kid, mott_dict
            )
            b_y_okn = belagg.hamta(
                f"omrade.{mott_namn}.skillnad.{jf_namn}.yta_okning_m2", kid, mott_dict
            )
            b_y_min = belagg.hamta(
                f"omrade.{mott_namn}.skillnad.{jf_namn}.yta_minskning_m2", kid, mott_dict
            )
            assert b_okn.varde < 0.1
            assert b_y_okn.varde < 200.0
            assert b_y_min.varde < 200.0

        for kw in pastaenden_for(rt, rap):
            rt.lagg_till_pastaende(rap.rapport_id, forfattare="referensflode", **kw)
        rap_med_ps = rt.hamta(rap.rapport_id)
        for fid in ("SK-01", "SK-12"):
            p = next(x for x in rap_med_ps.pastaenden if x.fraga_id == fid)
            txt = fyll_text(p.text, p.belagg_per_adress)
            assert "3,30" not in txt and "3,3" not in txt
    finally:
        app.stang()


def test_matvarde_jamforelse_och_troskel_exkluderar_kusthamn_och_muddring(tmp_path: Path) -> None:
    """Gap C1 & C2: `matvarde.*.max_djup_m`, `jamforelse.*` och `troskel_analys` exkluderar hamn."""
    import json

    from geografi.modell import KONTRAKT_GEOGRAFI, lager_mapp, lagra, skriv_manifest
    from markmodell.rutnat import Ruta
    from tests.e2e._stod import skriv_syntetisk_k1_v2_ruta
    from webb.api import FlodenApiApp
    from webb.projektkalla import KONTRAKT_PROJEKT

    repo_rot = Path(__file__).resolve().parents[2]
    hojd, bredd = 40, 40
    cell_m = 2.0
    e0, n0 = 150000.0, 6400000.0
    bas = tmp_path / "kust_c1c2"
    geo_rot = bas / "geo"
    proj_rot = bas / "projekt"
    ruta = Ruta(
        e_min_m=e0,
        n_min_m=n0,
        storlek_m=hojd * cell_m,
        overlapp_m=0.0,
        upplosning_m=cell_m,
    )

    mark_z_fore = np.full((hojd, bredd), 4.0, dtype=np.float32)
    mark_z_fore[:10, :] = np.float32(-2.5)  # 3,30 m i hamn vid recipient = 0,8 m RH 2000
    mark_z_fore[10:12, 20:22] = np.float32(-2.5)  # bro över recipient (markslag = HARDGJORT)
    mark_z_efter = mark_z_fore.copy()
    mark_z_efter[:10, :] = np.float32(-3.5)  # +1,00 m muddring i hamn (400 celler = 1600 m²)
    mark_z_efter[10:12, 20:22] = np.float32(-3.5)  # muddring under bro i recipient

    markslag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
    markslag[:10, :] = np.uint8(VATTEN)
    rec = np.zeros((hojd, bredd), dtype=bool)
    rec[:10, :] = True
    rec[10:12, 20:22] = True

    k1_fore_tmp = bas / "k1_fore"
    k1_efter_tmp = bas / "k1_efter"
    skriv_syntetisk_k1_v2_ruta(
        k1_fore_tmp / ruta.namn,
        storlek=hojd,
        upplosning_m=cell_m,
        origo_x=e0,
        origo_y=n0,
        mark_z=mark_z_fore,
        markslag=markslag,
        recipient_mask=rec,
    )
    skriv_syntetisk_k1_v2_ruta(
        k1_efter_tmp / ruta.namn,
        storlek=hojd,
        upplosning_m=cell_m,
        origo_x=e0,
        origo_y=n0,
        mark_z=mark_z_efter,
        markslag=markslag,
        recipient_mask=rec,
    )
    k1_f = lagra(geo_rot, k1_fore_tmp)
    k1_e = lagra(geo_rot, k1_efter_tmp)
    k1_f_dir = lager_mapp(geo_rot, k1_f.sha256)
    k1_e_dir = lager_mapp(geo_rot, k1_e.sha256)
    x0, y0, x1, y1 = ruta.yttre_bbox
    _, manifest_sha = skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "geo-kust-c1c2",
            "version": "v1",
            "kommun": "goteborg",
            "karna_3011": [x0, y0, x1, y1],
            "gransen_3011": [x0, y0, x1, y1],
            "lager": {"k1_rutnat": {"sha256": k1_f.sha256}},
            "kallor": {"hojd": {"licens": "CC0-1.0", "kalla": "Syntetisk kust"}},
            "oppen_for_mcp": True,
        },
    )
    pmapp = proj_rot / "kust-c1c2"
    fdir = pmapp / "fragor"
    fdir.mkdir(parents=True, exist_ok=True)
    (pmapp / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n',
        encoding="utf-8",
    )
    (pmapp / "projekt.json").write_text(
        json.dumps(
            {
                "kontrakt": KONTRAKT_PROJEKT,
                "projekt_id": "kust-c1c2",
                "namn": "Kust C1/C2",
                "kommun": "goteborg",
                "geografi": "geo-kust-c1c2@v1",
                "geografi_manifest_sha256": manifest_sha,
                "avgransning_3011": [x0 + 1.0, y0 + 1.0, x1 - 1.0, y1 - 1.0],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (fdir / "skyfall.toml").write_text(
        'kontrakt = "K20/v1"\n'
        'fraga_id = "kust-c1c2"\n'
        'beskrivning = "Kustskyfall med hamnmuddring"\n\n'
        f'[scenarier.fore]\nbas = "{(k1_f_dir / ruta.namn).as_posix()}"\n\n'
        f'[scenarier.efter]\nbas = "{(k1_e_dir / ruta.namn).as_posix()}"\n\n'
        '[[analyser]]\nid = "skyfall"\nlosare = "vatten.2d"\n'
        "parametrar = { regn_tid_s = [0.0, 60.0], regn_mm_h = [30.0, 30.0], "
        "recipient_vattenniva_rh2000_m = 0.8 }\n\n"
        '[[jamforelser]]\nanalys = "skyfall"\n'
        'fore = "fore"\nefter = "efter"\nutdata = "max_djup"\ntroskel = 0.01\n',
        encoding="utf-8",
    )

    # Kontrollkörning helt utan permanent vatten (ska bevara raw_varde orört)
    k1_torr_tmp = bas / "k1_torr"
    mark_z_torr = np.full((hojd, bredd), 4.0, dtype=np.float32)
    mark_z_torr[20:24, 20:24] = np.float32(3.5)
    skriv_syntetisk_k1_v2_ruta(
        k1_torr_tmp / ruta.namn,
        storlek=hojd,
        upplosning_m=cell_m,
        origo_x=e0,
        origo_y=n0,
        mark_z=mark_z_torr,
        markslag=np.full((hojd, bredd), HARDGJORT, dtype=np.uint8),
        recipient_mask=np.zeros((hojd, bredd), dtype=bool),
    )
    k1_t = lagra(geo_rot, k1_torr_tmp)
    k1_t_dir = lager_mapp(geo_rot, k1_t.sha256)
    pmapp_torr = proj_rot / "torr-ref"
    fdir_torr = pmapp_torr / "fragor"
    fdir_torr.mkdir(parents=True, exist_ok=True)
    (pmapp_torr / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n',
        encoding="utf-8",
    )
    (pmapp_torr / "projekt.json").write_text(
        json.dumps(
            {
                "kontrakt": KONTRAKT_PROJEKT,
                "projekt_id": "torr-ref",
                "namn": "Torr referens",
                "kommun": "goteborg",
                "geografi": "geo-kust-c1c2@v1",
                "geografi_manifest_sha256": manifest_sha,
                "avgransning_3011": [x0 + 1.0, y0 + 1.0, x1 - 1.0, y1 - 1.0],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (fdir_torr / "skyfall.toml").write_text(
        'kontrakt = "K20/v1"\n'
        'fraga_id = "torr-ref"\n'
        'beskrivning = "Torr referens"\n\n'
        f'[scenarier.fore]\nbas = "{(k1_t_dir / ruta.namn).as_posix()}"\n\n'
        '[[analyser]]\nid = "skyfall"\nlosare = "vatten.2d"\n'
        "parametrar = { regn_tid_s = [0.0, 60.0], regn_mm_h = [30.0, 30.0] }\n",
        encoding="utf-8",
    )

    app = FlodenApiApp(
        testsvit_rot=repo_rot / "testsvit",
        konfig_fil=repo_rot / "config.toml",
        fragemappar=[],
        cachemapp=bas / "cache",
        korningsmapp=bas / "kor",
        kartverktygsmapp=bas / "kv",
        geomapp=geo_rot,
        projektmapp=proj_rot,
        rapportmapp=bas / "rapporter",
        datamappar=[bas],
    )
    try:
        kid = "k-kust-c1c2"
        app.fragor.kor_synkront("kust-c1c2-skyfall", kid, projekt_id="kust-c1c2")
        rt = app.rapportjobb.rt
        belagg = rt.kalla
        assert isinstance(belagg, FlodenBelaggKalla)

        # Gap C1: matvarde.*.max_djup_m exkluderar hamn (aldrig 3,30 m / 4,30 m)
        assert belagg.hamta("matvarde.skyfall.fore.max_djup_m", kid, {}).varde < 0.02
        assert belagg.hamta("matvarde.skyfall.efter.max_djup_m", kid, {}).varde < 0.02

        # Gap C2 (jamforelse / marksiffror): hamnmuddring +1,00 m / 1600 m² läcker inte
        res = app.fragor.resultat(kid)
        jf_namn = str(res["jamforelser"][0]["namn"])
        assert belagg.hamta(f"jamforelse.{jf_namn}.max_okning", kid, {}).varde < 0.1
        assert belagg.hamta(f"jamforelse.{jf_namn}.yta_okning_m2", kid, {}).varde == 0.0
        assert belagg.hamta(f"jamforelse.{jf_namn}.max_minskning", kid, {}).varde < 0.1
        assert belagg.hamta(f"jamforelse.{jf_namn}.yta_minskning_m2", kid, {}).varde == 0.0

        sk_lager = next(la for la in res["lager"] if la["id"] == f"skillnad.{jf_namn}")
        ms = app.fragor.marksiffror(kid, sk_lager, 0.01)
        assert ms is not None
        assert ms["max_okning"] < 0.1
        assert ms["yta_okning_m2"] == 0.0
        mcp_jf = belagg.tjanst.jamfor(kid)["jamforelser"][0]
        assert mcp_jf["max_okning"]["varde"] < 0.1
        assert mcp_jf["yta_okning_m2"]["varde"] == 0.0
        webb_ms = app.projekt.marksiffror_for(kid, sk_lager["id"])["siffror"]
        assert webb_ms is not None
        assert webb_ms["max_okning"] < 0.1
        assert webb_ms["yta_okning_m2"] == 0.0

        # Gap C2 (troskel_analys): projektomrade och hela_omradet exkluderar hamn
        tr_analys = app.fragor.troskel_analys(
            kid, scenario="fore", min_djup_m=0.20, projekt="kust-c1c2"
        )
        assert tr_analys["projektomrade"]["max_djup_m"] < 0.02
        assert tr_analys["projektomrade"]["yta_m2"] == 0.0
        assert tr_analys["hela_omradet"]["max_djup_m"] < 0.02
        assert tr_analys["hela_omradet"]["yta_m2"] == 0.0

        # Gap C3: MCP resultat_varde(..., omrade=...) & jamfor(..., omrade=...) exkluderar hamn
        poly_ring = [
            [x0 + 1.0, y0 + 1.0],
            [x1 - 1.0, y0 + 1.0],
            [x1 - 1.0, y1 - 1.0],
            [x0 + 1.0, y1 - 1.0],
            [x0 + 1.0, y0 + 1.0],
        ]
        rv = belagg.tjanst.resultat_varde(
            kid, analys="skyfall", roll="max_djup", omrade=poly_ring
        )
        st_per_typ = {s["typ"]: s for s in rv["statistik"]}
        assert st_per_typ["bas"]["max"]["varde"] < 0.02
        assert st_per_typ["scenario"]["max"]["varde"] < 0.02
        assert st_per_typ["skillnad"]["max"]["varde"] < 0.1
        assert st_per_typ["skillnad"]["yta_okning_m2"]["varde"] == 0.0
        inom_jf = belagg.tjanst.jamfor(kid, omrade=poly_ring)["inom_omrade"][0]
        assert inom_jf["max"]["varde"] < 0.1
        assert inom_jf["yta_okning_m2"]["varde"] == 0.0

        # Gap C4: 2D webb-PNG:er (max_djup & skillnad) har alpha == 0 över hamn och bro-recipient
        from io import BytesIO

        from PIL import Image

        for lid in ("skyfall.fore.max_djup", f"skillnad.{jf_namn}"):
            rgba = np.asarray(Image.open(BytesIO(app.fragor.lager_png(kid, lid))).convert("RGBA"))
            assert np.all(rgba[:10, :, 3] == 0), lid
            assert np.all(rgba[10:12, 20:22, 3] == 0), lid

        # Icke-vattenkörning: matvarde.*.max_djup_m förblir exakt som run.json
        kid_torr = "k-torr-ref"
        app.fragor.kor_synkront("torr-ref-skyfall", kid_torr, projekt_id="torr-ref")
        sam_torr = belagg.tjanst.resultat_sammanfattning(
            kid_torr, analys="skyfall", scenario="fore"
        )
        run_max = float(sam_torr["matvarden"][0]["rader"][0]["varden"]["max_djup_m"])
        b_torr = belagg.hamta("matvarde.skyfall.fore.max_djup_m", kid_torr, {})
        assert b_torr.varde == pytest.approx(run_max)
    finally:
        app.stang()
