"""Tester för röktestets logik (`tools/roktest.py`, paket 0.1): kända fel, miljö, demohuset.

Själva röktestet (server + HTTP) körs i CI-jobbet `roktest`, inte här.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from tools import roktest
from tools.roktest import (
    FORVANTADE_FEL,
    FORVANTAT,
    GODKANT,
    OVANTAT_GODKANT,
    STEG,
    UNDERKANT,
    Forvantat,
    Kontext,
    StegFel,
    Svar,
    driftens_miljo,
    klassa,
    steg_ekologi_i_kon,
    steg_ekologi_samtidigt,
)

from demovarld.demo import NORMAL
from demovarld.varld import nytt_hus_polygon


def test_driftens_miljo_lases_ur_compose_filen() -> None:
    m = driftens_miljo()
    assert m["FLODEN_EXEKUTOR"] == "process"
    # Tom i compose-filen (härleds ur minnesbudgeten, åtgärdsplan 2.2) och tas därför inte med.
    assert "FLODEN_JOBB_MAX_RAM_MB" not in m
    assert m["FLODEN_JOBB_MAX_TID_S"] == "300"
    assert m["FLODEN_SERVER"] == "asgi"
    # Tomma förval (t.ex. S3-nycklar) tas inte med, och arbetarens variabler hör inte hit.
    assert "FLODEN_S3_BUCKET" not in m
    assert "FLODEN_JOBBKO_ROT" not in m


def test_driftens_miljo_bara_vald_tjanst(tmp_path: Path) -> None:
    f = tmp_path / "compose.yml"
    f.write_text(
        "services:\n"
        "  floden:\n"
        "    environment:\n"
        "      FLODEN_EXEKUTOR: ${FLODEN_EXEKUTOR:-process}\n"
        '      FLODEN_AUTO: "${FLODEN_AUTO:-1}"\n'
        "      FLODEN_TOM: ${FLODEN_TOM:-}\n"
        "    volumes:\n"
        "      - ./x:/y\n"
        "  annan:\n"
        "    environment:\n"
        "      FLODEN_ANNAN: ${FLODEN_ANNAN:-9}\n",
        encoding="utf-8",
    )
    assert driftens_miljo(f) == {"FLODEN_EXEKUTOR": "process", "FLODEN_AUTO": "1"}


def test_klassa_vanligt_steg() -> None:
    assert klassa("halsa", True, "ok") == (GODKANT, None)
    assert klassa("halsa", False, "HTTP 500")[0] == UNDERKANT


_KANT = Forvantat("TX", "påhittat känt fel för testerna", r"JamforFel: påhittad felbild\.")
"""Ett påhittat känt fel: listan är tom sedan 3.1, men mekanismen ska finnas kvar."""


@pytest.fixture
def kant_fel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(roktest, "FORVANTADE_FEL", {"forslag-sol-klockslag": _KANT})


def test_klassa_kant_fel_med_kand_felbild_ar_forvantat(kant_fel: None) -> None:
    besked = "dagsljus: körningen rita-x-dagsljus-1 slutade med fel: JamforFel: påhittad felbild."
    utfall, anm = klassa("forslag-sol-klockslag", False, besked)
    assert utfall == FORVANTAT and anm is not None and "TX" in anm


@pytest.mark.parametrize(
    "besked",
    [
        "dagsljus: körningen x slutade med fel: LosarFel: skuggmask saknas",
        "dagsljus: körningen x blev inte klar på 900 s (status kor, framsteg None)",
        "POST /api/kartverktyg/demokvarteret/scenarier/x/kor: inget svar (timed out)",
        "POST /api/kartverktyg/demokvarteret/scenarier/x/kor: HTTP 500: ZeroDivisionError",
    ],
)
def test_klassa_kant_fel_annat_fel_tidsgrans_och_inget_svar_ar_underkant(
    kant_fel: None, besked: str
) -> None:
    assert klassa("forslag-sol-klockslag", False, besked)[0] == UNDERKANT


def test_sol_vid_klockslag_ar_vanligt_steg_efter_3_1() -> None:
    """T1 är rättad (3.1): jämförelsefelet är ett vanligt fel, och steget ska gå igenom."""
    besked = (
        "dagsljus: körningen x slutade med fel: JamforFel: Jämförelse stöder bara GeoTIFF, "
        "'skuggmask' är skuggmask.npy."
    )
    assert klassa("forslag-sol-klockslag", False, besked)[0] == UNDERKANT
    assert klassa("forslag-sol-klockslag", True, "klar") == (GODKANT, None)


@pytest.mark.parametrize("steg", ["ekologi-samtidigt", "ekologi-i-kon"])
@pytest.mark.parametrize(
    "besked",
    [
        "anrop 1: HTTP 500: ZeroDivisionError: division by zero; största pagaende i /api/halsa: 0",
        "HTTP 500: SubprocFel: FileNotFoundError: data/x.tif (ingen spec-fil)",
        "försök 1, anrop 1: POST /api/analys/ekologi: inget svar (timed out)",
        "försök 1, anrop 2: HTTP 504: Gateway Timeout",
        "pagaende=0",
    ],
)
def test_klassa_t6_annat_fel_tidsgrans_och_inget_svar_ar_underkant(steg: str, besked: str) -> None:
    assert klassa(steg, False, besked)[0] == UNDERKANT


def test_klassa_kant_fel_med_annan_felbild_ar_underkant(kant_fel: None) -> None:
    utfall, anm = klassa("forslag-sol-klockslag", False, "HTTP 404: Okänd endpoint")
    assert utfall == UNDERKANT and anm is not None and "annat" in anm


def test_klassa_kant_fel_som_gar_igenom_ger_varning(kant_fel: None) -> None:
    utfall, anm = klassa("forslag-sol-klockslag", True, "klar")
    assert utfall == OVANTAT_GODKANT and anm is not None and "VARNING" in anm


def test_forvantade_fel_ar_tomma_efter_3_1() -> None:
    # T6 och T6b är rättade i åtgärdsplan 2.1, T1 i 3.1: röktestet ska sluta med 0 förväntade fel.
    assert FORVANTADE_FEL == {}
    ids = {s.id for s in STEG}
    assert "forslag-sol-klockslag" in ids


def test_lasande_steg_kommer_forst_och_skriver_inte() -> None:
    for s in STEG[:4]:
        assert not s.skriver, s.id


def test_demohuset_ar_demovarldens_nya_hus() -> None:
    assert nytt_hus_polygon(NORMAL.varld()) == roktest.NYTT_HUS_RING


# ------------------------------------------------------------- T6-stegen med falsk klient

_T6_500 = Svar(
    500,
    {},
    json.dumps(
        {
            "fel": "Körningen api-ekologi-x misslyckades: SubprocFel: Beräkningsprocessen "
            "avslutades oväntat (returkod 1): FileNotFoundError: [Errno 2] "
            "No such file or directory: "
            "'/d/korningar/api-ekologi-x/.subproc_spec_abc.json'"
        }
    ).encode(),
)
_OK = Svar(200, {}, b'{"korning_id": "api-ekologi-x"}')
_ZERO = Svar(500, {}, b'{"fel": "ZeroDivisionError: division by zero"}')


class FalskKlient:
    """Ger ekologisvaren i tur och ordning (str = inget svar) och en fast `pagaende` i hälsan."""

    def __init__(self, svar: list[Svar | str], pagaende: int = 0) -> None:
        self.svar = list(svar)
        self.pagaende = pagaende

    def anrop(self, verb: str, sokvag: str, kropp: Any = None, **_: Any) -> Svar:
        assert sokvag == "/api/analys/ekologi"
        s = self.svar.pop(0)
        if isinstance(s, str):
            raise StegFel(f"{verb} {sokvag}: inget svar ({s})")
        time.sleep(0.3)
        return s

    def json(self, verb: str, sokvag: str, kropp: Any = None, **_: Any) -> Any:
        return {"ko": {"pagaende": self.pagaende}}


def _kor(steg_fn: Any, steg_id: str, klient: FalskKlient) -> str:
    ctx = Kontext(klient, True, 10.0, "test")  # type: ignore[arg-type]
    try:
        besked, ok = steg_fn(ctx), True
    except StegFel as exc:
        besked, ok = str(exc), False
    return klassa(steg_id, ok, besked)[0]


def test_t6_krock_ar_underkant_efter_2_1() -> None:
    k = FalskKlient([_T6_500, _OK])
    assert _kor(steg_ekologi_samtidigt, "ekologi-samtidigt", k) == UNDERKANT


def test_t6_annat_5xx_ar_underkant_aven_med_krock() -> None:
    k = FalskKlient([_ZERO, _OK])
    assert _kor(steg_ekologi_samtidigt, "ekologi-samtidigt", k) == UNDERKANT
    k = FalskKlient([_T6_500, _ZERO])
    assert _kor(steg_ekologi_samtidigt, "ekologi-samtidigt", k) == UNDERKANT


def test_t6_inget_svar_ar_underkant() -> None:
    k = FalskKlient(["timed out", _OK])
    assert _kor(steg_ekologi_samtidigt, "ekologi-samtidigt", k) == UNDERKANT


def test_t6_utan_krock_pa_alla_forsok_ar_godkant() -> None:
    k = FalskKlient([_OK] * (2 * roktest.EKOLOGI_KROCKFORSOK))
    assert _kor(steg_ekologi_samtidigt, "ekologi-samtidigt", k) == GODKANT
    assert k.svar == []


def test_t6b_pagaende_noll_och_annat_fel_ar_underkant() -> None:
    def kon(k: FalskKlient) -> str:
        return _kor(steg_ekologi_i_kon, "ekologi-i-kon", k)

    assert kon(FalskKlient([_OK], pagaende=0)) == UNDERKANT
    assert kon(FalskKlient([_OK], pagaende=1)) == GODKANT
    assert kon(FalskKlient([_ZERO], pagaende=0)) == UNDERKANT
    assert kon(FalskKlient(["timed out"])) == UNDERKANT


def test_buller_skiss_och_hybrid_steg_i_roktest() -> None:
    ids = {s.id for s in STEG}
    assert {"buller-skiss", "buller-hybrid"} <= ids
    for s in STEG:
        if s.id in ("buller-skiss", "buller-hybrid"):
            assert s.skriver is True

    class BullerFalskKlient:
        def __init__(self, svar: Svar) -> None:
            self._svar = svar
            self.kroppar: list[dict[str, Any]] = []

        def anrop(self, verb: str, sokvag: str, kropp: Any = None, **_: Any) -> Svar:
            assert verb == "POST"
            assert sokvag == "/api/analys/buller"
            self.kroppar.append(dict(kropp or {}))
            return self._svar

    for metod in ("skiss", "hybrid"):
        ok_svar = Svar(
            200,
            {},
            json.dumps(
                {
                    "metod": metod,
                    "nord2000_konform": False,
                    "metodstatus": "skiss",
                    "rapport_sparrad": False,
                    "sammanfattning": {
                        "laeq_max_dba": 61.5,
                        "antal_nord2000_omraknade": 12 if metod == "hybrid" else 0,
                    },
                    "fasad_buller": {"features": [{"type": "Feature"}]},
                }
            ).encode(),
        )
        k = BullerFalskKlient(ok_svar)
        assert _kor(roktest._buller_steg(metod), f"buller-{metod}", k) == GODKANT  # type: ignore[arg-type]
        assert k.kroppar[0]["metod"] == metod
        assert k.kroppar[0]["vagsegment"] == roktest.BULLER_VAGSEGMENT

    fel_svar = Svar(400, {}, b'{"fel": "Saknar trafik"}')
    assert (
        _kor(roktest._buller_steg("skiss"), "buller-skiss", BullerFalskKlient(fel_svar))  # type: ignore[arg-type]
        == UNDERKANT
    )
