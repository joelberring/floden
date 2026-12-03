"""Tester för deterministiska fält-/intervallbilagor (`rapport.r2_domaner`, underlag för R3)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

from buller.optimering import valj_bullerskarmar_k
from luft.kanslighet import kor_monoton_mkn_intervall
from rapport.r2_domaner import (
    bygg_bullerskarm_tabell,
    bygg_faltmatningstabell,
    bygg_mkn_intervallrad,
    skapa_r2_fleromans_sammanfattning,
)
from sankgraf.bifurkation import BifurkationsPunkt


def test_modulen_har_ingen_egen_mattkatalog_eller_talformatering() -> None:
    """Dubbletterna av `belaggskalla.MATTKATALOG` och `pastaende.formatera_tal` är borttagna."""
    import rapport.r2_domaner as r2

    for namn in ("MattSpec", "MATTKATALOG_R2", "lista_matt_for_doman", "formatera_svenskt_tal"):
        assert not hasattr(r2, namn), namn
    assert "belägg" in (r2.__doc__ or "") and "R3" in (r2.__doc__ or "")


def test_tal_skrivs_som_i_rapportkedjan() -> None:
    from rapport.pastaende import formatera_tal
    from rapport.r2_domaner import _tal

    assert _tal(1234.5, 1) == "1\u202f234,5" == formatera_tal(1234.5, None, 0.1, visa_enhet=False)
    assert _tal(7430.0, 0) == "7\u202f430"
    assert _tal(10.5, 2) == "10,50"
    assert _tal(float("inf"), 2) == "–"  # oändlig säkerhetsmarginal skrivs inte som tal


def test_faltmatningstabell_mkn_rad_och_bullertabell() -> None:
    """Deterministiska bilagetabeller ska använda svensk sifferform och rätt utfall."""
    p = BifurkationsPunkt(
        nod_id=7,
        primar_ut_till_id=2,
        alternativ_ut_till_id=5,
        overfall_hojd_m=10.50,
        alternativ_hojd_m=10.54,
        marginal_m=0.04,
        osakerhet_komb_m=0.0707,
        sakerhetsmarginal=0.57,
        instabil=True,
        overfall_x=151200.4,
        overfall_y=6580300.2,
        alternativ_x=151210.0,
        alternativ_y=6580300.0,
        paverkad_avrinningsyta_m2=1200.0,
        paverkad_volym_m3=120.0,
    )
    tab = bygg_faltmatningstabell([p])
    assert tab["antal_instabila"] == 1
    assert "10,50" in tab["markdown"]
    assert "0,04" in tab["markdown"]

    # MKN-intervall som passerar 35 dygn/år -> osaker_mkn_grans == True
    lokal = np.full(365 * 24, 38.0, dtype=np.float64)
    iv = kor_monoton_mkn_intervall(
        lokal,
        bakgrund_ug_m3=12.0,
        emissionsfaktor_intervall=(0.8, 1.2),
        depositionsfaktor_intervall=(1.0, 1.0),
    )
    mkn_rad = bygg_mkn_intervallrad("Skolgård norr", iv)
    assert mkn_rad["osaker_mkn_grans"] is True
    assert "fördjupad utredning" in mkn_rad["status_text"]

    # Bullerskärmstabell
    bas = np.array([62.0, 60.0, 58.0])
    val = valj_bullerskarmar_k(
        bas,
        {"S1": np.array([8.0, 6.0, 0.0]), "S2": np.array([0.0, 0.0, 4.0])},
        k=2,
        riktvarde_db=55.0,
    )
    btab = bygg_bullerskarm_tabell(val, riktvarde_db=55.0)
    assert btab["antal_skarmar"] == 2
    assert "| 1 | S1 |" in btab["markdown"]


def test_skapa_r2_fleromans_sammanfattning_hard_sparr_pa_buller_och_nya_domaner() -> None:
    """Samlad R2-sammanfattning hårdspärrar buller och tar enbart domäner med indata."""
    p = BifurkationsPunkt(
        nod_id=3,
        primar_ut_till_id=1,
        alternativ_ut_till_id=2,
        overfall_hojd_m=12.10,
        alternativ_hojd_m=12.13,
        marginal_m=0.03,
        osakerhet_komb_m=0.07,
        sakerhetsmarginal=0.43,
        instabil=True,
        overfall_x=151000.0,
        overfall_y=6580000.0,
        alternativ_x=151010.0,
        alternativ_y=6580000.0,
        paverkad_avrinningsyta_m2=800.0,
        paverkad_volym_m3=80.0,
    )
    iv = kor_monoton_mkn_intervall(
        np.full(365 * 24, 20.0, dtype=np.float64),
        bakgrund_ug_m3=10.0,
        emissionsfaktor_intervall=(0.9, 1.1),
        depositionsfaktor_intervall=(1.0, 1.0),
    )
    val = valj_bullerskarmar_k(
        np.array([61.0, 59.0]),
        {"Skärm A": np.array([7.0, 5.0])},
        k=1,
        riktvarde_db=55.0,
    )
    # Med RAPPORT_SPARRAD = False tillåts bullerskärmar i R2 med obligatorisk skiss-brasklapp
    med_buller = skapa_r2_fleromans_sammanfattning(
        "Demokvarteret",
        bullerskarmar=val,
        inkludera_buller=True,
    )
    assert med_buller["domaner"]["buller"]["metodstatus"] == "skiss"
    assert med_buller["domaner"]["buller"]["nord2000_konform"] is False
    assert med_buller["domaner"]["buller"]["rapport_sparrad"] is False
    assert "NORD2000_KONFORM = False" in med_buller["domaner"]["buller"]["brasklapp"]
    assert "Skärm A" in med_buller["markdown"]
    assert "NORD2000_KONFORM = False" in med_buller["markdown"]

    sam = skapa_r2_fleromans_sammanfattning(
        "Demokvarteret",
        bifurkationer=[p],
        andel_2d_yta=0.25,
        svf_intervall=(0.42, 0.51),
        mkn_intervall=[("Gård syd", iv)],
        ekologi_konnektivitet={"eca_m2": 12_500.0, "pc": 0.00123, "antal_flackar": 4},
        ekologi_skrivbord={
            "skyddade_omraden": {"antal": 2, "antal_overlappar_karna": 1},
            "skogliga_varden": {"antal": 3, "antal_overlappar_karna": 0},
            "artfynd_publika": {
                "antal_publika_fynd": 5,
                "antal_unika_arter": 2,
                "antal_rodlistade_arter": 2,
                "antal_fridlysta_arter": 1,
                "antal_skyddsklassade_filtrerade": 1,
            },
            # Koordinater i indata ska aldrig nå R2-sammanfattningen
            "features": [{"geometry": {"coordinates": [123456.0, 6543210.0]}}],
        },
        gyf_resultat={"gyf": 0.64, "riktmarke": 0.60, "eko_effektiv_area_m2": 1280.0},
        utci_resultat={
            "statistik": {
                "utci_medel_c": 29.4,
                "utci_p90_c": 33.1,
                "utci_max_c": 36.2,
                "t_mrt_medel_c": 44.5,
                "andel_stark_varmestress": 0.18,
            },
            "metodstatus": "skiss",
        },
        luft_skiss_resultat={
            "metodstatus": "skiss",
            "no2_kemi_metod": "fotostationar_no_o3_no2",
            "emissionskalla": {"sha256": "deadbeef"},
            "totalt": {
                "no2_arsmedel_ug_m3": 19.4,
                "pm10_arsmedel_ug_m3": 23.8,
                "pm10_dygn_90_4_ug_m3": 34.2,
            },
        },
        luft_halt_underlag=[
            {
                "analys": "halt",
                "scenario": "fore",
                "amne": "NOx",
                "max_arsmedel_ug_m3": 14.25,
                "fil_sha256": "a1",
            }
        ],
        luft_vindkomfort_underlag=[
            {
                "analys": "vk",
                "scenario": "fore",
                "kriterium": "nen8100",
                "komfortklass_max": 2.0,
                "forstarkning_max": 1.35,
                "fil_sha256": "b2",
            }
        ],
    )
    assert sam["format"] == "floden-r2-sammanfattning/v1"
    assert set(sam["domaner"].keys()) == {"skyfall", "dagsljus", "ekologi", "gyf", "utci", "luft"}
    assert "buller" not in sam["domaner"]
    assert sam["sparrade_domaner"] == {}
    assert "25,0 %" in sam["markdown"]
    assert "0,42–0,51" in sam["markdown"]
    assert "Gård syd" in sam["markdown"]
    assert "Skärm A" not in sam["markdown"]
    assert "dBA" not in sam["markdown"]
    assert "123456" not in json.dumps(sam)
    assert sam["domaner"]["gyf"]["uppfyller_mal"] is True
    assert sam["domaner"]["utci"]["utci_medel_c"] == 29.4
    assert sam["domaner"]["luft"]["luft_skiss"]["totalt"]["no2_arsmedel_ug_m3"] == 19.4
    assert sam["domaner"]["luft"]["halt"][0]["max_arsmedel_ug_m3"] == 14.25
    assert sam["domaner"]["luft"]["vindkomfort"][0]["forstarkning_max"] == 1.35

    # Utelämnade domäner fabriceras aldrig
    minimal = skapa_r2_fleromans_sammanfattning("Endast skyfall", andel_2d_yta=0.1)
    assert set(minimal["domaner"].keys()) == {"skyfall"}


def test_exportera_q2_underlag_pa_a9(tmp_path: Path) -> None:
    """Q2-exportverktyget ska producera giltiga JSON- och GeoPackage-filer för A9."""
    tools_rot = Path(__file__).resolve().parents[2] / "tools"
    if str(tools_rot) not in sys.path:
        sys.path.insert(0, str(tools_rot))
    from exportera_q2_underlag import exportera_q2_underlag

    res = exportera_q2_underlag(
        Path("testsvit/A9_brus_persistens/indata"),
        tmp_path / "q2_ut",
    )
    assert res["antal_noder"] >= 1
    bif_path = Path(res["bifiltrering_json"])
    assert bif_path.is_file()
    assert Path(res["bifurkationer_json"]).is_file()
    assert Path(res["bifurkationer_gpkg"]).is_file()
    bif_data = json.loads(bif_path.read_text(encoding="utf-8"))
    assert bif_data["format"] == "floden-bifiltrering/v1"
    assert bif_data["antal_noder"] == res["antal_noder"]
