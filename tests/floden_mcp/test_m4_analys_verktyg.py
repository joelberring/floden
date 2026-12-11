# ruff: noqa: E501
"""Tester för MCP-verktygen `analys_gyf`, `analys_utci` och `analys_luft_skiss` samt K38/RBAC/buller/AI-fallback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from buller.losare_k21 import NORD2000_KONFORM, RAPPORT_SPARRAD
from data_inlasning.trafikverket import TrafikLank
from floden_mcp.analys_verktyg import ANALYS_SKRIVVERKTYG
from floden_mcp.dataklass import Policy
from floden_mcp.server import SKRIVVERKTYG, UTAN_ROLLKRAV, bygg_server
from geografi.modell import KONTRAKT_GEOGRAFI, skriv_manifest
from geografi.smhi_vader import (
    PARAM_RELATIV_FUKTIGHET,
    PARAM_TEMPERATUR,
    PARAM_VINDHASTIGHET,
    PARAM_VINDRIKTNING,
    berakna_varmebolja_utci,
    berakna_vindros_16,
    las_smhi_csv_text,
)
from geografi.trafik_lager import bygg_trafik_lager
from geografi.vader_lager import bygg_vader_lager
from rapport.referensflode import gardens_mottagare
from tests.demovarld.test_demo import Demo
from tests.floden_mcp.test_mcp import Mcp
from tests.floden_mcp.test_mcp_http import Stack, _initiera, _skapa_token, anropa_verktyg
from tests.floden_mcp.test_v1_mcp_sakerhet import _token
from tests.konto.conftest import ANNA, Miljo
from tests.konto.test_nycklar import _inloggad
from tests.webb.test_gyf_utci_api import _SyntetiskGeoV7
from webb.analys_lagring import las_sparad_gyf, las_sparad_luft_skiss, las_sparad_utci
from webb.projektkalla import KONTRAKT_PROJEKT

BO_V7 = {
    "sub": "sub-bo-v7",
    "email": "bo@example.test",
    "email_verified": True,
    "name": "Bo Läsare",
}


def _smhi_csv(varde: float, n_tim: int = 30) -> str:
    rader = ["Datum;Tid (UTC);Värde;Kvalitet"]
    for i in range(n_tim):
        dag = 1 + i // 24
        tim = i % 24
        rader.append(f"2025-07-{dag:02d};{tim:02d}:00:00;{varde};G")
    return "\n".join(rader) + "\n"


def _bygg_komplett_geo_projekt(
    tmp_path: Path,
    miljo: Miljo,
    *,
    oppen: bool = True,
) -> tuple[_SyntetiskGeoV7, str]:
    """Skapar projekt med `k1_rutnat`, `vader_luft` (SMHI + bakgrund) och `trafik` (NVDB)."""
    geo = _SyntetiskGeoV7(tmp_path, miljo)
    bygge = tmp_path / "bygge_extra"
    bygge.mkdir(exist_ok=True)
    x0, y0, x1, y1 = geo.x0, geo.y0, geo.x1, geo.y1

    # SMHI-vindros + UTCI-sommar + bakgrundsluft + kort timserie
    obs_vind = las_smhi_csv_text(_smhi_csv(3.2), parameter_id=PARAM_VINDHASTIGHET)
    obs_rikt = las_smhi_csv_text(_smhi_csv(225.0), parameter_id=PARAM_VINDRIKTNING)
    obs_temp = las_smhi_csv_text(_smhi_csv(26.0), parameter_id=PARAM_TEMPERATUR)
    obs_rh = las_smhi_csv_text(_smhi_csv(55.0), parameter_id=PARAM_RELATIV_FUKTIGHET)
    vindros = berakna_vindros_16(obs_vind, obs_rikt)
    utci_sommar = berakna_varmebolja_utci(
        obs_temp,
        relativ_fuktighet=obs_rh,
        vindhastighet=obs_vind,
    )
    bakgrund = {
        "tillganglig": True,
        "station_id": "goteborg_femman",
        "station_namn": "Göteborg Femman",
        "station_typ": "urban bakgrund",
        "avstand_km": 1.0,
        "kalla": "SMHI/Göteborgs Stad",
        "licens": "CC-BY-4.0",
        "period_start": "2025-01-01",
        "period_slut": "2025-12-31",
        "sha256": None,
        "amnen": {
            "NO2": {"arsmedel_ug_m3": 14.5},
            "PM10": {"arsmedel_ug_m3": 12.0, "percentil_90_4_ug_m3": 22.0},
            "O3": {"arsmedel_ug_m3": 48.0},
        },
        "varningar": [],
    }
    vader_rader = ["tid_iso,temperatur_c,nederbord_mm_h,relativ_fuktighet_pct,vindhastighet_m_s"]
    for i in range(48):
        dag = 1 + i // 24
        tim = i % 24
        vader_rader.append(f"2025-07-{dag:02d}T{tim:02d}:00,18.0,0.0,60.0,3.2")
    v_lager, v_kallor, _ = bygg_vader_lager(
        geo.geo_rot,
        bygge,
        (x0, y0, x1, y1),
        vindros=vindros,
        utci_sommar=utci_sommar,
        bakgrund_luft=bakgrund,
        vader_timserie_csv="\n".join(vader_rader) + "\n",
        villkor_kontrollerade=oppen,
        station_avstand_km=1.2,
        ar=2025,
    )

    # Trafiklager: 1 komplett länk + 1 länk som saknar hastighet (ska filtreras bort utan att gissas)
    lankar = (
        TrafikLank(
            lank_id="nvdb_komplett",
            koordinater_3011=((x0 + 50.0, y0 + 50.0), (x0 + 180.0, y0 + 50.0)),
            gatunamn="Testgatan",
            hastighet_km_h=40.0,
            korfalt=2,
            adt_fordon_dygn=8500.0,
            andel_tung_pct=7.5,
            adt_kalla="Trafikverket Öppet API (NVDB)",
        ),
        TrafikLank(
            lank_id="nvdb_saknar_hast",
            koordinater_3011=((x0 + 60.0, y0 + 80.0), (x0 + 170.0, y0 + 80.0)),
            gatunamn="Okänd hastighet",
            hastighet_km_h=None,
            korfalt=2,
            adt_fordon_dygn=4000.0,
            andel_tung_pct=5.0,
            adt_kalla="Trafikverket Öppet API (NVDB)",
        ),
    )
    t_lager, t_kallor, _ = bygg_trafik_lager(
        geo.geo_rot,
        bygge,
        (x0, y0, x1, y1),
        lankar=lankar,
        kalla_beskrivning="Trafikverket Öppet API (NVDB)",
        licens="CC0-1.0",
        villkor_kontrollerade=oppen,
    )

    mf_fil = geo.geo_rot / "syntgeo-v7" / "v1" / "manifest.json"
    mf_bef = json.loads(mf_fil.read_text(encoding="utf-8"))
    k1_sha = mf_bef["lager"]["k1_rutnat"]["sha256"]
    _, ny_mf_sha = skriv_manifest(
        geo.geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "syntgeo-v7",
            "version": "v2",
            "kommun": "goteborg",
            "karna_3011": [x0 + 10.0, y0 + 10.0, x1 - 10.0, y1 - 10.0],
            "gransen_3011": [x0, y0, x1, y1],
            "lager": {
                "k1_rutnat": {"sha256": k1_sha},
                **v_lager,
                "trafik": t_lager,
            },
            "kallor": {
                **mf_bef["kallor"],
                **v_kallor,
                "trafik": t_kallor,
            },
            "oppen_for_mcp": oppen,
        },
    )

    # Uppdatera projektet till v2 + öppenhetsfil
    (geo.pmapp / "oppenhet.toml").write_text(
        f'kontrakt = "floden-oppenhet/v1"\noppen = {"true" if oppen else "false"}\n'
        f'licens = "{"CC0-1.0" if oppen else "intern"}"\n',
        encoding="utf-8",
    )
    (geo.pmapp / "projekt.json").write_text(
        json.dumps(
            {
                "kontrakt": KONTRAKT_PROJEKT,
                "projekt_id": "kvarteret-v7",
                "register_id": geo.projekt_id,
                "namn": "Kvarteret V7",
                "kommun": "goteborg",
                "geografi": "syntgeo-v7@v2",
                "geografi_manifest_sha256": ny_mf_sha,
                "avgransning_3011": [x0 + 40.0, y0 + 40.0, x1 - 40.0, y1 - 40.0],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return geo, geo.projekt_id


def test_analys_verktyg_i_skrivverktyg_och_utan_rollkrav() -> None:
    forvantade = frozenset(
        {"analys_gyf", "analys_utci", "analys_luft_skiss", "analys_buller"}
    )
    assert set(ANALYS_SKRIVVERKTYG) == forvantade
    assert ANALYS_SKRIVVERKTYG <= SKRIVVERKTYG
    assert not (ANALYS_SKRIVVERKTYG & UTAN_ROLLKRAV)


def test_mcp_analys_gyf_utci_luft_skiss_och_persistens(
    demo: Demo, miljo: Miljo, tmp_path: Path
) -> None:
    """GYF, UTCI och luft_skiss körs via MCP på öppet projekt, persisteras och kräver explicit val."""
    geo, pid = _bygg_komplett_geo_projekt(tmp_path / "g", miljo, oppen=True)
    stack = Stack(demo, miljo, tmp_path / "m", behorighet=True)
    stack.mcp.app.geomapp = geo.geo_rot
    stack.mcp.app.projektmapp = geo.proj_rot
    stack.mcp.app.kartverktyg.geomapp = geo.geo_rot
    stack.mcp.app.kartverktyg.projektrot = geo.proj_rot

    anna_tok = _token(miljo, ANNA)
    bo_tok = _token(miljo, BO_V7)

    with TestClient(stack.skydd, base_url="http://floden.test") as client:
        sess_anna = _initiera(client, {"Authorization": f"Bearer {anna_tok}"})
        sess_bo = _initiera(client, {"Authorization": f"Bearer {bo_tok}"})

        # 1. Bo (lasare) nekas på alla tre analysverktygen (SKRIVVERKTYG -> kräver utredare)
        for v in sorted(ANALYS_SKRIVVERKTYG):
            fel_bo, txt_bo, _ = anropa_verktyg(client, sess_bo, v, {"projekt": pid})
            assert fel_bo, f"{v} borde nekas för lasare"
            assert "utredare" in txt_bo.lower()

        # 2. Anna (utredare) kör GYF med spara=True -> persisteras i analys_resultat/gyf/
        fel_gyf, txt_gyf, gyf = anropa_verktyg(
            client,
            sess_anna,
            "analys_gyf",
            {"projekt": pid, "profil": "goteborg", "spara": True},
        )
        assert not fel_gyf, txt_gyf
        assert gyf["dataklass"] == "oppet"
        assert gyf["profil"] == "goteborg"
        assert gyf["sparad"] is True
        assert las_sparad_gyf(geo.pmapp) is not None

        # 3. Anna kör UTCI (med platsens SMHI p95) -> persisteras i analys_resultat/utci/
        fel_utci, txt_utci, utci = anropa_verktyg(
            client,
            sess_anna,
            "analys_utci",
            {
                "projekt": pid,
                "forval": "platsens_smhi_p95",
                "antal_riktningar": 12,
                "spara": True,
            },
        )
        assert not fel_utci, txt_utci
        assert utci["dataklass"] == "oppet"
        assert utci["forval"] == "platsens_smhi_p95"
        assert utci["sparad"] is True
        assert las_sparad_utci(geo.pmapp) is not None

        # 4. luft_skiss utan anvand_skiss_schablon nekas (ingen tyst schablon)
        fel_sch, txt_sch, _ = anropa_verktyg(
            client,
            sess_anna,
            "analys_luft_skiss",
            {"projekt": pid, "anvand_skiss_schablon": False},
        )
        assert fel_sch
        assert "schablon" in txt_sch.lower() or "emissionsfaktor" in txt_sch.lower()

        # 5. Anna kör luft_skiss från projektets NVDB-trafik + vader_luft -> filtrerar bort ofullständig länk, sparar
        fel_luft, txt_luft, luft = anropa_verktyg(
            client,
            sess_anna,
            "analys_luft_skiss",
            {"projekt": pid, "anvand_skiss_schablon": True, "spara": True},
        )
        assert not fel_luft, txt_luft
        assert luft["dataklass"] == "oppet"
        assert luft["metodstatus"] == "skiss"
        assert luft["nortrip_kord"] is True
        assert luft["antal_segment"] == 1
        assert luft["trafikurval"]["antal_lankar_i_utsnitt"] == 2
        assert luft["trafikurval"]["bortfiltrerade_saknar_hastighet"] == 1
        assert luft["totalt"]["no2_arsmedel_ug_m3"] is not None
        assert luft["sparad"] is True
        assert las_sparad_luft_skiss(geo.pmapp) is not None

        # 6. Okänt projekt / testsvit-namn nekas rent med okand
        fel_okand, _, _ = anropa_verktyg(
            client,
            sess_anna,
            "analys_gyf",
            {"projekt": "finns-inte"},
        )
        assert fel_okand


def test_mcp_analys_verktyg_k38_sparr_och_lasare_token_sparr(
    demo: Demo, miljo: Miljo, tmp_path: Path
) -> None:
    """Icke-öppet projekt (K38) och omfang='lasare'-token blockeras för alla 3 analysverktygen."""
    geo, pid = _bygg_komplett_geo_projekt(tmp_path / "g_closed", miljo, oppen=False)
    stack = Stack(demo, miljo, tmp_path / "m_closed", behorighet=True)
    stack.mcp.app.geomapp = geo.geo_rot
    stack.mcp.app.projektmapp = geo.proj_rot
    stack.mcp.app.kartverktyg.geomapp = geo.geo_rot
    stack.mcp.app.kartverktyg.projektrot = geo.proj_rot

    anna_tok = _token(miljo, ANNA)
    webb_anna, _ = _inloggad(miljo, ANNA)  # type: ignore[arg-type]
    las_svar = _skapa_token(webb_anna, namn="lasare-tok", omfang="lasare")
    las_tok = str(las_svar["token"])

    with TestClient(stack.skydd, base_url="http://floden.test") as client:
        sess_anna = _initiera(client, {"Authorization": f"Bearer {anna_tok}"})
        sess_las = _initiera(client, {"Authorization": f"Bearer {las_tok}"})

        for v in sorted(ANALYS_SKRIVVERKTYG):
            fel_k38, txt_k38, _ = anropa_verktyg(client, sess_anna, v, {"projekt": pid})
            assert fel_k38, f"{v} borde blockeras av K38 för icke-öppet projekt"
            assert "öppna data" in txt_k38.lower() or "nekad" in txt_k38.lower()

            fel_tok, txt_tok, _ = anropa_verktyg(
                client, sess_las, v, {"projekt": "demokvarteret"}
            )
            assert fel_tok, f"{v} borde blockeras för token omfang=lasare"
            assert "403" in txt_tok


def test_buller_sparr_och_rapport_skapa_ai_fallback_och_skrivet(
    demo: Demo, miljo: Miljo, tmp_path: Path
) -> None:
    """Buller tillåts i beställning/skissläge med skiss-brasklapp (NORD2000_KONFORM=False) och rapport_skapa(ai_resonemang=True) faller tillbaka säkert vid API-fel."""
    assert NORD2000_KONFORM is False
    assert RAPPORT_SPARRAD is False

    mcp = Mcp(demo, tmp_path / "m_ai")
    mcp.app.rapportmapp = tmp_path / "rapporter_miss"

    def _fail_skicka(url: str, huvuden: Any, kropp: bytes, timeout_s: float) -> tuple[int, bytes]:
        return 503, b'{"error": {"type": "overloaded_error"}}'

    mcp.server = bygg_server(
        mcp.tjanst,
        policy=Policy(),
        logg=mcp.logg,
        miljo={"FLODEN_ANTHROPIC_NYCKEL": "sk-ant-test-nyckel-hemlig"},
        ai_skicka=_fail_skicka,
    )

    # Beställning för buller tillåts nu med skiss-status, medan rapport_skapa utan bullerkörning i demo ger tydligt underlagsfel
    r_b = mcp.anropa("bestallning_skapa", {"syfte": "Bullertest", "amnen": ["buller"]})
    assert not r_b.is_error, r_b.content[0].text

    r_rap_b = mcp.anropa("rapport_skapa", {"amne": "buller"})
    assert r_rap_b.is_error
    assert "buller" in str(r_rap_b.content[0].text).lower()

    # Samlad rapport med ai_resonemang=True faller tillbaka till mall vid 503 utan krasch/hemlighetsläcka
    rap = mcp.ok(
        "rapport_skapa",
        {
            "korningar": ["demo-vatten", "demo-dagsljus"],
            "amne": "samlad",
            "amnen": ["skyfall", "dagsljus"],
            "mottagare": [gardens_mottagare()],
            "ai_resonemang": True,
        },
    )
    assert rap["ai_resonemang"]["begard"] is True
    assert rap["ai_resonemang"]["status"] == "mall"
    assert "sk-ant-test" not in json.dumps(rap)
    assert rap["buller_sparrad"]["sparrad"] is False
    assert rap["buller_sparrad"]["nord2000_konform"] is False
    assert mcp.ok("rapport_kontrollera", {"rapport_id": rap["rapport_id"]})["godkand"] is True


def test_mcp_gyf_och_utci_vantar_pa_platsen_och_svarar_upptagen(
    demo: Demo, miljo: Miljo, tmp_path: Path
) -> None:
    """Åtgärdsplan 2.1 (granskningen av #268, punkt 5 och 7): MCP:s `analys_gyf` och `analys_utci`
    tar samma plats som webbens GYF/UTCI och körningarna. Är den upptagen svarar verktyget begripligt att
    servern är upptagen och när man kan försöka igen, i stället för ett rått fel."""
    import threading

    geo, pid = _bygg_komplett_geo_projekt(tmp_path / "g_upptagen", miljo, oppen=True)
    stack = Stack(demo, miljo, tmp_path / "m_upptagen", behorighet=True)
    stack.mcp.app.geomapp = geo.geo_rot
    stack.mcp.app.projektmapp = geo.proj_rot
    stack.mcp.app.kartverktyg.geomapp = geo.geo_rot
    stack.mcp.app.kartverktyg.projektrot = geo.proj_rot
    fragor = stack.mcp.app.fragor
    fragor.tung_plats_vanta_s = 0.2
    fragor.platser.satt_antal(1)  # en plats, som på CX23: testets plats fyller den
    tagen = threading.Event()
    slapp = threading.Event()

    def hall() -> None:
        with fragor.tung_plats("testet"):
            tagen.set()
            slapp.wait(60)

    trad = threading.Thread(target=hall, daemon=True)
    trad.start()
    assert tagen.wait(10)
    anna_tok = _token(miljo, ANNA)
    try:
        with TestClient(stack.skydd, base_url="http://floden.test") as client:
            sess = _initiera(client, {"Authorization": f"Bearer {anna_tok}"})
            for verktyg in ("analys_gyf", "analys_utci", "analys_buller"):
                fel, txt, _ = anropa_verktyg(client, sess, verktyg, {"projekt": pid})
                assert fel, verktyg
                assert "Servern är upptagen" in txt, txt
                assert "försök igen om 10 s" in txt, txt
                assert "[floden]upptagen" in txt, txt
    finally:
        slapp.set()
        trad.join(10)


def test_mcp_analys_buller_skiss_och_hybrid_med_trafiklager_och_l7_sparr(
    demo: Demo, miljo: Miljo, tmp_path: Path
) -> None:
    """`analys_buller` stöder `skiss` och `hybrid`, laddar `lager.trafik` och spärrar utan trafik."""
    geo, pid = _bygg_komplett_geo_projekt(tmp_path / "g_buller", miljo, oppen=True)
    stack = Stack(demo, miljo, tmp_path / "m_buller", behorighet=True)
    stack.mcp.app.geomapp = geo.geo_rot
    stack.mcp.app.projektmapp = geo.proj_rot
    stack.mcp.app.kartverktyg.geomapp = geo.geo_rot
    stack.mcp.app.kartverktyg.projektrot = geo.proj_rot

    anna_tok = _token(miljo, ANNA)
    with TestClient(stack.skydd, base_url="http://floden.test") as client:
        sess_anna = _initiera(client, {"Authorization": f"Bearer {anna_tok}"})

        # 1. Demokvarteret saknar lager.trafik -> L7 nekar utan explicit vagsegment
        fel_demo, txt_demo, _ = anropa_verktyg(
            client, sess_anna, "analys_buller", {"projekt": "demokvarteret"}
        )
        assert fel_demo
        assert "trafiklager" in txt_demo.lower() or "vagsegment" in txt_demo.lower()

        # 2. Projekt med lager.trafik kör skiss automatiskt med kompletta länkar
        fel_skiss, txt_skiss, skiss = anropa_verktyg(
            client, sess_anna, "analys_buller", {"projekt": pid, "metod": "skiss"}
        )
        assert not fel_skiss, txt_skiss
        assert skiss["dataklass"] == "oppet"
        assert skiss["metod"] == "skiss"
        assert skiss["nord2000_konform"] is False
        assert skiss["metodstatus"] == "skiss"
        assert skiss["rapport_sparrad"] is False
        assert skiss["sammanfattning"]["fasad_lafmax_max_dba"] is None
        assert skiss["trafikurval"]["antal_lankar_i_utsnitt"] == 2
        assert skiss["trafikurval"]["bortfiltrerade_saknar_hastighet"] == 1
        assert skiss["sammanfattning"]["laeq_max_dba"] is not None

        # 3. Hybrid kör skiss + Nord2000 på flaggade fasadpunkter
        fel_hyb, txt_hyb, hyb = anropa_verktyg(
            client,
            sess_anna,
            "analys_buller",
            {"projekt": pid, "metod": "hybrid", "max_kritiska_punkter": 25},
        )
        assert not fel_hyb, txt_hyb
        assert hyb["metod"] == "hybrid"
        assert hyb["nord2000_konform"] is False
        assert hyb["sammanfattning"]["metod"] == "hybrid"
