"""Tester för röktestets logik (`tools/roktest.py`, paket 0.1): kända fel, miljö, demohuset.

Själva röktestet (server + HTTP) körs i CI-jobbet `roktest`, inte här.
"""

from __future__ import annotations

from pathlib import Path

from tools import roktest
from tools.roktest import (
    FORVANTADE_FEL,
    FORVANTAT,
    GODKANT,
    OVANTAT_GODKANT,
    STEG,
    UNDERKANT,
    driftens_miljo,
    klassa,
)

from demovarld.demo import NORMAL
from demovarld.varld import nytt_hus_polygon


def test_driftens_miljo_lases_ur_compose_filen() -> None:
    m = driftens_miljo()
    assert m["FLODEN_EXEKUTOR"] == "process"
    assert m["FLODEN_JOBB_MAX_RAM_MB"] == "2200"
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


def test_klassa_kant_fel_med_kand_felbild_ar_forvantat() -> None:
    utfall, anm = klassa("forslag-sol-klockslag", False, "JamforFel: 'skuggmask' är skuggmask.npy")
    assert utfall == FORVANTAT and anm is not None and "T1" in anm


def test_klassa_kant_fel_med_annan_felbild_ar_underkant() -> None:
    utfall, anm = klassa("forslag-sol-klockslag", False, "HTTP 404: Okänd endpoint")
    assert utfall == UNDERKANT and anm is not None and "annat" in anm


def test_klassa_kant_fel_som_gar_igenom_ger_varning() -> None:
    utfall, anm = klassa("ekologi-samtidigt", True, "båda 200")
    assert utfall == OVANTAT_GODKANT and anm is not None and "VARNING" in anm


def test_forvantade_fel_pekar_pa_steg_som_finns() -> None:
    ids = {s.id for s in STEG}
    assert set(FORVANTADE_FEL) <= ids
    assert {f.fynd for f in FORVANTADE_FEL.values()} == {"T1", "T6"}


def test_lasande_steg_kommer_forst_och_skriver_inte() -> None:
    for s in STEG[:4]:
        assert not s.skriver, s.id


def test_demohuset_ar_demovarldens_nya_hus() -> None:
    assert nytt_hus_polygon(NORMAL.varld()) == roktest.NYTT_HUS_RING
