"""Hjälpen: data/hjalp/*.toml, docs/HJALP.md och webbsidans data hänger ihop och håller."""

from __future__ import annotations

import copy
from pathlib import Path

from gemensamt import hjalp


def test_hjalpen_har_inga_fel() -> None:
    assert hjalp.kontrollera(hjalp.las_hjalp()) == []


def test_markdown_och_webbdata_ar_genererade_ur_datafilerna() -> None:
    data = hjalp.las_hjalp()
    antal = hjalp.metodantal()
    assert hjalp.HJALP_MD.read_text(encoding="utf-8") == hjalp.markdown(
        data, antal
    ), "docs/HJALP.md är inte i takt: kör python tools/generera_hjalp.py"
    assert hjalp.TS_UT.read_text(encoding="utf-8") == hjalp.ts_innehall(
        data, antal
    ), "webb/src/hjalp/data.generated.ts är inte i takt: kör python tools/generera_hjalp.py"


def test_tre_delar_och_varje_steg_har_hjalp() -> None:
    data = hjalp.las_hjalp()
    assert [d["id"] for d in data["delar"]] == list(hjalp.DELAR)
    for steg in hjalp.STEG:
        assert hjalp.filtrera(data, steg=steg)["delar"], f"inget avsnitt för steget {steg}"


def test_metodstatus_raknas_ur_registret_och_skrivs_inte_for_hand() -> None:
    antal = hjalp.metodantal()
    assert antal["alla"] == antal["skiss"] + antal["rapport"] > 0
    md = hjalp.markdown(hjalp.las_hjalp(), antal)
    assert hjalp.metodrad(antal) in md
    # Antalet står aldrig i datafilerna (en hänvisning till metodstatus.toml är tillåten).
    for p in hjalp.HJALP_MAPP.glob("*.toml"):
        assert "[metodstatus]" not in p.read_text(encoding="utf-8")


def _minsta() -> dict:
    avsnitt = {"id": "a", "rubrik": "R", "text": ["T"], "kallor": ["README.md"]}
    return {
        "uppdaterad": "2026-11-29",
        "delar": [
            {
                "id": d,
                "rubrik": d,
                "uppdaterad": "2026-11-29",
                "ingress": "I",
                "avsnitt": [{**avsnitt, "id": f"{d}-a"}],
            }
            for d in hjalp.DELAR
        ],
    }


def test_kontrollen_hittar_fel() -> None:
    assert hjalp.kontrollera(_minsta()) == []

    def fel_med(andra) -> list[str]:
        d = copy.deepcopy(_minsta())
        andra(d["delar"][0]["avsnitt"][0], d)
        return hjalp.kontrollera(d)

    assert any("finns inte" in f for f in fel_med(lambda a, d: a.update(kallor=["finns/inte.md"])))
    assert any("kallor saknas" in f for f in fel_med(lambda a, d: a.update(kallor=[])))
    assert any("okänt steg" in f for f in fel_med(lambda a, d: a.update(steg=["resultat"])))
    assert any("okänt ämne" in f for f in fel_med(lambda a, d: a.update(amne=["vatten"])))
    assert any(
        "personuppgift" in f for f in fel_med(lambda a, d: a.update(text=["Fråga a.b@exempel.se"]))
    )
    assert any("bakåtcitattecken" in f for f in fel_med(lambda a, d: a.update(text=["`trasig"])))
    assert any("okända fält" in f for f in fel_med(lambda a, d: a.update(bild="x.png")))
    assert any("exakt f och s" in f for f in fel_med(lambda a, d: a.update(fragor=[{"f": "Q"}])))
    assert any(
        "id finns redan" in f
        for f in fel_med(lambda a, d: a.update(id=d["delar"][1]["avsnitt"][0]["id"]))
    )
    assert any("id ska vara" in f for f in fel_med(lambda a, d: a.update(id="Stora Bokstäver")))
    utan = copy.deepcopy(_minsta())
    utan["delar"].pop()
    assert any("delarna ska vara" in f for f in hjalp.kontrollera(utan))


def test_filtrera_och_innehall() -> None:
    d = copy.deepcopy(_minsta())
    d["delar"][0]["avsnitt"].append(
        {
            "id": "tva",
            "rubrik": "Tröskel",
            "steg": ["karta"],
            "amne": ["skyfall"],
            "text": ["Djup över 20 cm."],
            "kallor": ["README.md"],
        }
    )
    assert [a["avsnitt"] for a in hjalp.innehall(d)] == [
        "anvanda-a",
        "tva",
        "teknik-a",
        "begransningar-a",
    ]
    assert [a["id"] for x in hjalp.filtrera(d, steg="karta")["delar"] for a in x["avsnitt"]] == [
        "tva"
    ]
    assert [a["id"] for x in hjalp.filtrera(d, amne="skyfall")["delar"] for a in x["avsnitt"]] == [
        "tva"
    ]
    assert [a["id"] for x in hjalp.filtrera(d, sok="TRÖSKEL")["delar"] for a in x["avsnitt"]] == [
        "tva"
    ]
    assert [x["id"] for x in hjalp.filtrera(d, del_id="teknik")["delar"]] == ["teknik"]
    assert hjalp.filtrera(d, sok="finns inte någonstans")["delar"] == []


def test_las_hjalp_tal_att_en_del_saknas(tmp_path: Path) -> None:
    (tmp_path / "anvanda.toml").write_text(
        '[del]\nid = "anvanda"\nrubrik = "R"\nuppdaterad = "2026-11-29"\ningress = "I"\n\n'
        '[[avsnitt]]\nid = "x"\nrubrik = "X"\ntext = ["T"]\nkallor = ["README.md"]\n',
        encoding="utf-8",
    )
    data = hjalp.las_hjalp(tmp_path)
    assert [d["id"] for d in data["delar"]] == ["anvanda"]
    assert any("delarna ska vara" in f for f in hjalp.kontrollera(data))
