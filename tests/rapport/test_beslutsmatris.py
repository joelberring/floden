# ruff: noqa: E501
"""Enhets- och regressionstester för F13: `rapport.beslutsmatris` och stramare `resonemang`."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from rapport import resonemang as rs
from rapport.beslutsmatris import bygg_beslutsmatris
from rapport.korningsval import korningar_for_samlad
from rapport.pastaende import Belagg, Pastaende
from rapport.referensflode import gardens_mottagare
from rapport.resonemang import Resonemangsstycke
from rapport.skissmall import Tabell, bygg_dokument
from rapport.skissrapport import PlanerarFigurer, SkyfallsTroskelytor
from rapport.webbflode import pastaenden_for
from tests.demovarld.test_demo import Demo, demo, demo_mall  # noqa: F401
from tests.rapport.test_resonemang import GRANSKARE, SKRIBENT, Latsasmodell
from tests.rapport.test_skissrapport import Miljo, _norm, _text_pdf


def _belagg(
    adress: str,
    varde: float,
    *,
    enhet: str | None = "m",
    upplosning: float = 0.01,
    losare: str = "vatten.statisk_fyllning",
    scenarier: tuple[str, ...] = ("fore",),
) -> Belagg:
    return Belagg(
        adress=adress,
        korning_id="k1",
        fil="out.json",
        fil_sha256="a" * 64,
        manifest="run.json",
        manifest_sha256="b" * 64,
        analys="a1",
        losare=losare,
        scenarier=scenarier,
        mottagare="hela_omradet",
        namnare="hela området",
        matt="mått",
        storhet="storhet",
        enhet=enhet,
        tidsdefinition="tid",
        statistik="stat",
        varde=varde,
        upplosning=upplosning,
        jamforbarhet="j",
    )


def _syntetisk_rapport(
    *,
    amnen: tuple[str, ...] = ("skyfall", "dagsljus", "ekologi", "luft"),
    med_jamforelser: bool = True,
    pastaenden: tuple[Pastaende, ...] = (),
) -> Any:
    analyser_map = {
        "skyfall": {"analys": "skyfall", "losare": "vatten.statisk_fyllning"},
        "dagsljus": {"analys": "sol", "losare": "dagsljus.soltimmar_mark"},
        "ekologi": {"analys": "eko", "losare": "ekologi.konnektivitet"},
        "luft": {"analys": "luft", "losare": "luft.mkn"},
    }
    korningar = [
        {
            "korning_id": f"k-{a}",
            "analyser": [analyser_map[a]],
            "jamforelser": (
                [{"namn": "j", "analys": a, "fore": "fore", "efter": "efter", "utdata": "x"}]
                if med_jamforelser and a != "luft"
                else []
            ),
        }
        for a in amnen
    ]
    return SimpleNamespace(
        niva=1,
        amne="samlad",
        amnen=amnen,
        korningar=tuple(korningar),
        fragor=tuple(dict.fromkeys(p.fraga_id for p in pastaenden)),
        pastaenden=pastaenden,
        metoder=(),
        bestallning=None,
        katalog={"fragor": {}},
        installningar=SimpleNamespace(utredning=True, sbk=True),
        dataklass="oppet",
    )


def test_bygg_beslutsmatris_deterministisk_aktiva_domaner_och_bullersparr() -> None:
    ps = (
        Pastaende(
            pastaende_id="p-sk",
            fraga_id="SK-01",
            status="visat",
            text="Djup",
            belagg=(_belagg("matvarde.skyfall.fore.max_djup_m", 0.35),),
            fordjupning="ja",
        ),
        Pastaende(
            pastaende_id="p-dl",
            fraga_id="DL-02",
            status="visat",
            text="Sol",
            belagg=(
                _belagg(
                    "omrade.hela_omradet.sol.fore.soltimmar.medel",
                    6.2,
                    enhet="h",
                    upplosning=0.1,
                    losare="dagsljus.soltimmar_mark",
                ),
            ),
            fordjupning="ja",
        ),
        Pastaende(
            pastaende_id="p-ek",
            fraga_id="EK-08",
            status="visat",
            text="ECA",
            belagg=(
                _belagg(
                    "matvarde.eko.fore.eca_m2",
                    1200.0,
                    enhet="m²",
                    upplosning=1.0,
                    losare="ekologi.konnektivitet",
                    scenarier=("fore",),
                ),
                _belagg(
                    "ekojamforelse.eko.fore.efter.delta_eca_procent",
                    -8.5,
                    enhet="%",
                    upplosning=0.1,
                    losare="ekologi.konnektivitet",
                    scenarier=("fore", "efter"),
                ),
            ),
            fordjupning="ja",
        ),
        Pastaende(
            pastaende_id="p-lu",
            fraga_id="LU-08",
            status="visat",
            text="Luft",
            belagg=(
                _belagg("matvarde.mkn_fore.fore.lagst_antal_dygn", 12.0, enhet="dygn", upplosning=1.0, losare="luft.mkn"),
                _belagg("matvarde.mkn_fore.fore.hogst_antal_dygn", 28.0, enhet="dygn", upplosning=1.0, losare="luft.mkn"),
                _belagg("matvarde.mkn_efter.efter.lagst_antal_dygn", 14.0, enhet="dygn", upplosning=1.0, losare="luft.mkn"),
                _belagg("matvarde.mkn_efter.efter.hogst_antal_dygn", 32.0, enhet="dygn", upplosning=1.0, losare="luft.mkn"),
            ),
            fordjupning="ja",
        ),
    )
    r = _syntetisk_rapport(pastaenden=ps)
    pf = PlanerarFigurer(
        trosklar_fore=SkyfallsTroskelytor("fore", 0.35, 250.0, 90.0, 20.0, 1.0, "f.tif", None),
        trosklar_efter=SkyfallsTroskelytor("efter", 0.48, 310.0, 140.0, 45.0, 1.0, "e.tif", None),
    )
    m1 = bygg_beslutsmatris(r, pf=pf)
    m2 = bygg_beslutsmatris(r, pf=pf)
    assert m1 == m2
    assert m1.kolumner is not None and any("delta" in k.lower() for k in m1.kolumner)
    assert len(m1.rader) == 5  # skyfall, dagsljus, ekologi, luft, buller
    assert m1.rader[0][3].startswith("+0,13")
    assert "−8,5" in m1.rader[2][3]
    assert "+4" in m1.rader[3][3]

    buller_rad = " ".join(m1.rader[-1]).lower()
    assert "buller" in buller_rad and "skiss" in buller_rad and "nord2000_konform = false" in buller_rad
    assert re.search(r"\b\d+[.,]?\d*\s*db\b|\bdba?\b", buller_rad) is None


def test_beslutsmatris_nulage_utelamnar_delta_och_enkel_doman_inga_spokrader() -> None:
    r = _syntetisk_rapport(amnen=("skyfall",), med_jamforelser=False)
    pf = PlanerarFigurer(
        trosklar_fore=SkyfallsTroskelytor("fore", 0.25, 100.0, 40.0, 0.0, 1.0, "f.tif", None),
    )
    m = bygg_beslutsmatris(r, pf=pf)
    assert m.kolumner is not None
    assert not any(tok in " ".join(m.kolumner).lower() for tok in ("skillnad", "delta", "förändring"))
    assert len(m.rader) == 2
    assert m.rader[0][0] == "Skyfall"
    assert "Buller" in m.rader[1][0]


def test_beslutsmatris_utci_rad_och_nan_skydd_samt_ogiltig_nyckel() -> None:
    ps = (
        Pastaende(
            pastaende_id="p-utci",
            fraga_id="SO-01",
            status="visat",
            text="UTCI",
            belagg=(
                _belagg("utci.fore.utci_medel_c", float("nan"), enhet="°C", upplosning=0.1, losare="mikroklimat.utci"),
            ),
            fordjupning="ja",
        ),
    )
    r = _syntetisk_rapport(amnen=("dagsljus",), med_jamforelser=False, pastaenden=ps)
    m = bygg_beslutsmatris(r, pf=PlanerarFigurer())
    txt = " ".join(" ".join(rad) for rad in m.rader)
    assert re.search(r"\bnan\b", txt.lower()) is None
    assert "Underlag saknas" in txt
    assert any("Mikroklimat (UTCI)" in rad[0] for rad in m.rader)

    with pytest.raises(ValueError, match="Okänd domännyckel"):
        bygg_beslutsmatris(r, amnen=["buller_pahittad"])
    with pytest.raises(ValueError, match="Minst en domän"):
        bygg_beslutsmatris(r, amnen=[])


def test_beslutsmatris_utci_utan_dagsljus_och_nan_i_skyfallstrosklar() -> None:
    """UTCI-raden inkluderas även utan `dagsljus` och NaN i `SkyfallsTroskelytor` hanteras rent."""
    ps = (
        Pastaende(
            pastaende_id="p-sk",
            fraga_id="SK-01",
            status="visat",
            text="Djup",
            belagg=(
                _belagg("matvarde.skyfall.fore.max_djup_m", 0.25),
                _belagg("matvarde.skyfall.efter.max_djup_m", 0.25),
            ),
            fordjupning="ja",
        ),
        Pastaende(
            pastaende_id="p-utci",
            fraga_id="SO-01",
            status="visat",
            text="UTCI",
            belagg=(
                _belagg(
                    "utci.fore.utci_medel_c",
                    29.4,
                    enhet="°C",
                    upplosning=0.1,
                    losare="mikroklimat.utci",
                ),
            ),
            fordjupning="ja",
        ),
    )
    r = _syntetisk_rapport(amnen=("skyfall",), med_jamforelser=True, pastaenden=ps)
    pf = PlanerarFigurer(
        trosklar_fore=SkyfallsTroskelytor(
            "fore", float("nan"), 100.0, 20.0, 0.0, 1.0, "f.tif", None
        ),
        trosklar_efter=SkyfallsTroskelytor("efter", 0.30, 120.0, 30.0, 0.0, 1.0, "e.tif", None),
    )
    m = bygg_beslutsmatris(r, pf=pf)
    domaner = [rad[0] for rad in m.rader]
    assert "Skyfall" in domaner
    assert "Mikroklimat (UTCI)" in domaner
    assert m.rader[0][1] == "Underlag saknas"
    assert "0,30" in m.rader[0][2]
    assert m.rader[0][3] == "-"
    txt = " ".join(" ".join(rad) for rad in m.rader)
    assert re.search(r"\bnan\b", txt.lower()) is None

    # Även i nuläge utan jämförelser ska NaN i SkyfallsTroskelytor ge 'Underlag saknas' (inte falla igenom till belägg)
    r_nu = _syntetisk_rapport(amnen=("skyfall",), med_jamforelser=False, pastaenden=ps)
    pf_nu = PlanerarFigurer(
        trosklar_fore=SkyfallsTroskelytor(
            "fore", float("nan"), 100.0, 20.0, 0.0, 1.0, "f.tif", None
        ),
    )
    m_nu = bygg_beslutsmatris(r_nu, pf=pf_nu)
    assert m_nu.rader[0][1] == "Underlag saknas"
    assert any("Mikroklimat (UTCI)" in rad[0] for rad in m_nu.rader)


def test_beslutsmatris_mikroklimat_utci_fallback_vid_olika_scenarionamn() -> None:
    """`utci.fore`/`utci.efter` hittas och delta räknas även när skyfall använder `nulage`/`forslag`."""
    ps = (
        Pastaende(
            pastaende_id="p-sk",
            fraga_id="SK-01",
            status="visat",
            text="Djup",
            belagg=(
                _belagg("matvarde.skyfall.nulage.max_djup_m", 0.15, scenarier=("nulage",)),
                _belagg("matvarde.skyfall.forslag.max_djup_m", 0.10, scenarier=("forslag",)),
            ),
            fordjupning="ja",
        ),
        Pastaende(
            pastaende_id="p-utci",
            fraga_id="SO-01",
            status="visat",
            text="UTCI",
            belagg=(
                _belagg(
                    "utci.fore.utci_medel_c",
                    28.4,
                    enhet="°C",
                    upplosning=0.1,
                    losare="mikroklimat.utci",
                    scenarier=("fore",),
                ),
                _belagg(
                    "utci.efter.utci_medel_c",
                    26.9,
                    enhet="°C",
                    upplosning=0.1,
                    losare="mikroklimat.utci",
                    scenarier=("efter",),
                ),
            ),
            fordjupning="ja",
        ),
    )
    r = _syntetisk_rapport(amnen=("skyfall",), med_jamforelser=True, pastaenden=ps)
    r.korningar[0]["jamforelser"] = [
        {"namn": "j", "analys": "skyfall", "fore": "nulage", "efter": "forslag", "utdata": "x"}
    ]
    pf = PlanerarFigurer(
        trosklar_fore=SkyfallsTroskelytor("nulage", 0.15, 50.0, 0.0, 0.0, 1.0, "f.tif", None),
        trosklar_efter=SkyfallsTroskelytor("forslag", 0.10, 10.0, 0.0, 0.0, 1.0, "e.tif", None),
    )
    m = bygg_beslutsmatris(r, pf=pf)
    utci_rad = next(rad for rad in m.rader if rad[0] == "Mikroklimat (UTCI)")
    assert utci_rad[1].replace("\xa0", " ") == "28,4 °C"
    assert utci_rad[2].replace("\xa0", " ") == "26,9 °C"
    assert utci_rad[3].replace("\xa0", " ") == "−1,5 °C"

    # Dubblett av enbart `utci.fore.` får aldrig läcka in i `Förslag`-kolumnen
    ps_dup = (
        ps[0],
        Pastaende(
            pastaende_id="p-utci-1",
            fraga_id="SO-01",
            status="visat",
            text="UTCI 1",
            belagg=(
                _belagg(
                    "utci.fore.utci_medel_c",
                    28.4,
                    enhet="°C",
                    upplosning=0.1,
                    losare="mikroklimat.utci",
                    scenarier=("fore",),
                ),
            ),
            fordjupning="ja",
        ),
        Pastaende(
            pastaende_id="p-utci-2",
            fraga_id="SO-02",
            status="visat",
            text="UTCI 2",
            belagg=(
                _belagg(
                    "utci.fore.utci_medel_c",
                    28.4,
                    enhet="°C",
                    upplosning=0.1,
                    losare="mikroklimat.utci",
                    scenarier=("fore",),
                ),
            ),
            fordjupning="ja",
        ),
    )
    r_dup = _syntetisk_rapport(amnen=("skyfall",), med_jamforelser=True, pastaenden=ps_dup)
    r_dup.korningar[0]["jamforelser"] = [
        {"namn": "j", "analys": "skyfall", "fore": "nulage", "efter": "forslag", "utdata": "x"}
    ]
    m_dup = bygg_beslutsmatris(r_dup, pf=pf)
    utci_dup = next(rad for rad in m_dup.rader if rad[0] == "Mikroklimat (UTCI)")
    assert utci_dup[1].replace("\xa0", " ") == "28,4 °C"
    assert utci_dup[2] == "Underlag saknas"
    assert utci_dup[3] == "-"


def test_resonemang_samlad_stramare_teckenbudget_och_upprepningskontroll() -> None:
    p = Pastaende(
        pastaende_id="p-1",
        fraga_id="SK-01",
        status="visat",
        text="Största vattendjup är {{matt:matvarde.skyfall.fore.max_djup_m}}.",
        belagg=(_belagg("matvarde.skyfall.fore.max_djup_m", 0.3),),
        fordjupning="ja",
    )
    r_samlad = _syntetisk_rapport(amnen=("skyfall", "dagsljus", "ekologi", "luft"), pastaenden=(p,))
    r_enkel = _syntetisk_rapport(amnen=("skyfall",), pastaenden=(p,))
    r_enkel.amne = "skyfall"

    assert rs.max_tecken_for(r_samlad, "sammanfattning") < rs.MAX_TECKEN
    assert rs.max_tecken_for(r_samlad, "resultat") < rs.MAX_TECKEN
    assert rs.max_tecken_for(r_enkel, "sammanfattning") == rs.MAX_TECKEN
    assert rs.max_stycken_for(r_samlad, "resultat") * rs.max_tecken_for(r_samlad, "resultat") < 32 * 1800

    # Kortare upprepning (< 900 tecken) ska ändå avvisas av upprepningskontrollen i samlad
    fras = "Detta är en förenklad skissållning med schablonantaganden i underlaget. "
    upprepad = Resonemangsstycke(p.text + " " + fras * 4, ("p-1",))
    assert len(upprepad.text) < rs.max_tecken_for(r_samlad, "sammanfattning")
    fel = rs.styckefel(r_samlad, "sammanfattning", [upprepad])
    assert any("upprepar" in f.lower() for f in fel), fel


def test_beslutsmatris_ensidig_pdf_utredning_latsas_och_protokoll_neutral(
    demo: Demo,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Målkonfliktsmatrisen ligger hel på en sida i `huvud_sidor[1:3]` (sida 2–3) i både `utredning` + `Latsasmodell`, `utredning` utan AI, `protokoll` + `sbk` och `protokoll` + `neutral`."""
    m = Miljo(demo, tmp_path / "matris_pdf")
    try:
        valda = korningar_for_samlad(m.rt, "demokvarteret", amnen=["skyfall", "dagsljus", "ekologi", "luft"])
        kids = [str(v["korning_id"]) for v in valda.values()]

        def _norm_pdf(text: str) -> str:
            return " ".join(
                _norm(text)
                .replace("\u2212", "-")
                .replace("\u2013", "-")
                .replace("\u2014", "-")
                .lower()
                .split()
            )

        for namn, med_ai, inst in (
            ("utredning_latsas", True, {}),
            ("utredning_utan_ai", False, {}),
            ("protokoll_sbk", False, {"disposition": "protokoll", "sprakprofil": "sbk"}),
            ("protokoll_neutral", False, {"disposition": "protokoll", "sprakprofil": "neutral"}),
        ):
            r = m.rt.skapa(
                projekt="demokvarteret",
                amne="samlad",
                korningar=kids,
                fragor=["SK-02", "SK-06", "DL-10", "EK-08", "LU-01"],
                mottagare=[gardens_mottagare()],
                ai_stod=False,
                installningar=inst,
            )
            for kw in pastaenden_for(m.rt, r):
                m.rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", **kw)
            if med_ai:
                svar = m.rt.skriv_resonemang(
                    r.rapport_id, Latsasmodell(), skribent=SKRIBENT, granskare=GRANSKARE
                )
                assert svar["status"] == "skrivet", svar
            kontroll = m.rt.kontrollera(r.rapport_id)
            assert kontroll["godkand"], (namn, kontroll)

            pdf_fil = Path(m.rt.exportera(r.rapport_id, "pdf"))
            _, huvud_sidor = _text_pdf(pdf_fil, med_bilaga=False)
            assert len(huvud_sidor) >= 3, namn

            dok = bygg_dokument(m.rt.hamta(r.rapport_id), m.rt)
            tab = next(
                b
                for b in dok.block
                if isinstance(b, Tabell)
                and b.kolumner
                and any("domän" in k.lower() for k in b.kolumner)
                and any("buller" in " ".join(rad).lower() for rad in b.rader)
            )
            kol_tokens = [tok for k in (tab.kolumner or ()) if (tok := _norm_pdf(k))]
            rad_tokens = [
                tok
                for rad in tab.rader
                for j, cell in enumerate(rad)
                if (
                    tok := _norm_pdf(
                        dok.utseende.ljus.get(cell, cell)
                        if tab.ljus_kolumn == j and cell in ("nej", "ja", "kan_inte_avgoras")
                        else cell
                    )
                )
                and tok != "-"
            ]
            assert any(
                all(tok in (sida_norm := _norm_pdf(sida)) for tok in kol_tokens)
                and all(tok in sida_norm for tok in rad_tokens)
                and "buller" in sida_norm
                and "skiss" in sida_norm
                for sida in huvud_sidor[1:3]
            ), (namn, [len(s) for s in huvud_sidor[:4]])
    finally:
        m.app.stang()
