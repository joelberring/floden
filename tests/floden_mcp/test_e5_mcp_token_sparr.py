# ruff: noqa: E501
"""Tester för Etapp 5 (A14): begränsad MCP agent-token (`omfang: lasare | utredare | superadmin`).

Verifierar trippellås och läs-/skrivspärrar:
1. Trippellås på alla `utv_*`-verktyg: kräver `FLODEN_MCP_UTVECKLINGSLAGE == "1"` OCH
   `Register.ar_superadmin(konto_id)` OCH `token_omfang == "superadmin"`.
2. Negativt: superadmin-konto med `omfang="utredare"` (förval) eller `"lasare"` får alltid hård
   403 på `utv_drift_halsa`, `utv_projekt_radera`, `utv_disk_stada`, `utv_lagring_stada`,
   `utv_projekt_roll_satt` och övriga `utv_*`-verktyg även med `FLODEN_MCP_UTVECKLINGSLAGE=1`.
3. Negativt: token med `omfang="lasare"` nekas med 403 på samtliga `SKRIVVERKTYG` och
   `projekt_skapa` (även när kontot har rollen `utredare` eller `superadmin`), men tillåts läsa.
4. Positivt: superadmin-konto med `omfang="superadmin"` + `FLODEN_MCP_UTVECKLINGSLAGE=1` släpps
   igenom.
5. Icke-superadmin kan inte skapa `omfang="superadmin"`, och en manipulerad DB-rad ger ändå 403.
6. OAuth-token (`fl_oat_...`) för superadmin begränsas alltid till `omfang="utredare"` (403 på `utv_*`).
"""

from __future__ import annotations

import json
from pathlib import Path

from starlette.testclient import TestClient

from floden_mcp.dataklass import DataKlass, Policy
from floden_mcp.server import SKRIVVERKTYG
from konto.mcptoken import hash_token
from konto.oauth import pkce_utmaning
from tests.demovarld.test_demo import Demo
from tests.floden_mcp.test_mcp_http import (
    BO,
    Stack,
    _initiera,
    _kor_skydd,
    _skapa_token,
    anropa_verktyg,
)
from tests.floden_mcp.test_mcp_utvecklingslage import (
    ALLA_UTV_VERKTYG,
    UtvStack,
    _skapa_superadmin,
)
from tests.floden_mcp.test_v1_mcp_sakerhet import SUPER, _skriv_projekt
from tests.konto.conftest import ANNA, Miljo
from tests.konto.test_nycklar import _inloggad, _skriv
from tests.konto.test_projekt_per_anvandare_hjalp import setup_projekt


def test_trippellas_superadmin_med_utredare_och_lasare_token_far_403_pa_utv_verktyg(
    demo: Demo, miljo: Miljo, tmp_path: Path
) -> None:
    """Superadmin-konto med `omfang='utredare'` (säkert förval) eller `'lasare'` får alltid 403
    på `utv_*`-verktyg även när `FLODEN_MCP_UTVECKLINGSLAGE=1`; `omfang='superadmin'` släpps igenom."""
    ids = setup_projekt(miljo)
    webb_sup, sup_id = _inloggad(miljo, SUPER)  # type: ignore[arg-type]
    miljo.register.ge_superadmin(sup_id)

    # 1) Förval utan angivet omfang -> 'utredare' (aldrig superadmin av misstag!)
    tok_forval = _skapa_token(webb_sup, "agent-forval")
    assert tok_forval["omfang"] == "utredare"

    # 2) Uttryckligt omfang='lasare'
    tok_las = _skapa_token(webb_sup, "agent-lasare", omfang="lasare")
    assert tok_las["omfang"] == "lasare"

    # 3) Uttryckligt omfang='superadmin'
    tok_sup = _skapa_token(webb_sup, "drift-superadmin", omfang="superadmin")
    assert tok_sup["omfang"] == "superadmin"

    stack = UtvStack(demo, miljo, tmp_path / "trippel", env={"FLODEN_MCP_UTVECKLINGSLAGE": "1"})
    _skriv_projekt(
        stack.mcp.app.projektmapp,
        "anna-oppet",
        ids.anna_projekt,
        oppen=True,
        fraga_namn="anna-skyfall",
        bas=demo.varld / "vatten" / "bas",
    )
    with miljo.register.db.lasning() as c:
        oppet_namn = str(
            c.execute("SELECT namn FROM projekt WHERE id = ?", (ids.anna_projekt,)).fetchone()[0]
        )

    kritiska_utv: list[tuple[str, dict[str, object]]] = [
        ("utv_drift_halsa", {}),
        ("utv_projekt_radera", {"projekt_id": ids.anna_projekt, "bekrafta_namn": oppet_namn}),
        ("utv_disk_stada", {"torrkor": False}),
        ("utv_lagring_stada", {"torrkor": False}),
        (
            "utv_projekt_roll_satt",
            {"projekt_id": ids.anna_projekt, "konto_id": sup_id, "projekt_roll": "utredare"},
        ),
    ]

    with TestClient(stack.skydd, base_url="http://floden.test") as klient:
        sess_utr = _initiera(klient, {"Authorization": f"Bearer {tok_forval['token']}"})
        sess_las = _initiera(klient, {"Authorization": f"Bearer {tok_las['token']}"})
        sess_sup = _initiera(klient, {"Authorization": f"Bearer {tok_sup['token']}"})

        # Både utredare- och lasare-token på superadmin-kontot får 403 på kritiska och alla utv_*.
        for omf_namn, sess in (("utredare", sess_utr), ("lasare", sess_las)):
            for verktyg_namn, arg in kritiska_utv:
                fel, text, _ = anropa_verktyg(klient, sess, verktyg_namn, arg)
                assert fel, f"{verktyg_namn} skulle ha nekats för superadmin med omfang={omf_namn}"
                assert "403" in text and "superadmin" in text.lower(), (omf_namn, verktyg_namn, text)
            for namn in sorted(ALLA_UTV_VERKTYG):
                fel, text, _ = anropa_verktyg(klient, sess, namn, {})
                assert fel and "403" in text, (omf_namn, namn, text)

        # Inget projekt raderades av de nekade anropen.
        assert (stack.mcp.app.projektmapp / "anna-oppet").is_dir()
        assert miljo.register.projekt_finns(ids.anna_projekt)

        # Superadmin-kontot med omfang='superadmin' släpps igenom!
        fel_ok, text_ok, halsa = anropa_verktyg(klient, sess_sup, "utv_drift_halsa", {})
        assert not fel_ok, text_ok
        assert halsa["mcp_utvecklingslage"] is True
        assert halsa["konto_db"]["integrity_check"] == "ok"

    # Hashkedjan i körloggen är hel, loggar token_omfang och läcker inga token-hemligheter eller PII.
    ok_kedja, rader_n, fel_rad = stack.logg.verifiera()
    assert ok_kedja and fel_rad is None and rader_n > 0
    nekade = [r for r in stack.logg.las() if r.get("utfall") == "nekad_behorighet"]
    assert any(r.get("token_omfang") == "utredare" for r in nekade)
    assert any(r.get("token_omfang") == "lasare" for r in nekade)
    logg_text = stack.logg.sokvag.read_text(encoding="utf-8")
    for hemligt in (tok_forval["token"], tok_las["token"], tok_sup["token"], "super@example.test"):
        assert str(hemligt) not in logg_text


def test_lasare_token_far_403_pa_alla_skrivverktyg_men_far_lasa(
    demo: Demo, miljo: Miljo, tmp_path: Path
) -> None:
    """En token med `omfang='lasare'` får alltid 403 på alla `SKRIVVERKTYG` + `projekt_skapa`,
    även när ägarkontot är `utredare` i projektet och i demokvarteret."""
    ids = setup_projekt(miljo)  # Bo är utredare i bo_projekt och demokvarteret
    webb_bo, _ = _inloggad(miljo, BO)  # type: ignore[arg-type]
    tok_las = _skapa_token(webb_bo, "bo-lasare", omfang="lasare")
    tok_utr = _skapa_token(webb_bo, "bo-utredare", omfang="utredare")

    klasser = {"demokvarteret": DataKlass.OPPET, ids.bo_projekt: DataKlass.OPPET}
    stack = Stack(
        demo,
        miljo,
        tmp_path / "lasare",
        behorighet=True,
        policy=Policy(projektklasser=klasser),
    )
    with TestClient(stack.skydd, base_url="http://floden.test") as klient:
        sess_las = _initiera(klient, {"Authorization": f"Bearer {tok_las['token']}"})
        sess_utr = _initiera(klient, {"Authorization": f"Bearer {tok_utr['token']}"})

        # Läsande verktyg fungerar med omfang='lasare'.
        for las_verktyg in ("metoder_lista", "projekt_lista", "projekt_info"):
            fel, text, _ = anropa_verktyg(klient, sess_las, las_verktyg, {})
            assert not fel, (las_verktyg, text)

        # Samtliga SKRIVVERKTYG + projekt_skapa nekas med 403 för omfang='lasare'!
        for skriv_verktyg in sorted(SKRIVVERKTYG | {"projekt_skapa"}):
            arg = {"projekt": ids.bo_projekt} if skriv_verktyg in ("scenario_skapa", "fraga_skapa", "kor") else {}
            fel, text, _ = anropa_verktyg(klient, sess_las, skriv_verktyg, arg)
            assert fel, f"{skriv_verktyg} skulle ha nekats för omfang='lasare'"
            assert "403" in text and "lasare" in text.lower(), (skriv_verktyg, text)

        # Med omfang='utredare' passerar Bo skrivspärren på sitt projekt (får inte 403 omfang-fel).
        fel_u, text_u, _ = anropa_verktyg(
            klient, sess_utr, "scenario_skapa", {"projekt": ids.bo_projekt}
        )
        assert "403" not in text_u and "omfang" not in text_u.lower(), (fel_u, text_u)


def test_icke_superadmin_kan_inte_skapa_eller_anvanda_superadmin_omfang(
    demo: Demo, miljo: Miljo, tmp_path: Path
) -> None:
    """Icke-superadmin nekas 403 vid skapande av `omfang='superadmin'`, och även en manuellt
    manipulerad DB-rad nekas med 403 i trippellåset eftersom `ar_superadmin(konto_id)` är False."""
    webb_anna, anna_id = _inloggad(miljo, ANNA)
    status, svar = _skriv(
        webb_anna, "POST", "/konto/mcp-token", {"namn": "eskaleringsforsok", "omfang": "superadmin"}
    )
    assert status == 403 and svar["kod"] == "ingen-behorighet"

    # Skapa vanlig token och manipulera DB-raden direkt till omfang='superadmin' för negativt test.
    vanlig = _skapa_token(webb_anna, "anna-vanlig", omfang="utredare")
    with miljo.register.db.transaktion() as c:
        c.execute(
            "UPDATE mcp_token SET omfang = 'superadmin' WHERE token_hash = ?",
            (hash_token(vanlig["token"]),),
        )

    stack = UtvStack(demo, miljo, tmp_path / "tamper", env={"FLODEN_MCP_UTVECKLINGSLAGE": "1"})
    with TestClient(stack.skydd, base_url="http://floden.test") as klient:
        sess = _initiera(klient, {"Authorization": f"Bearer {vanlig['token']}"})
        fel, text, _ = anropa_verktyg(klient, sess, "utv_drift_halsa", {})
        assert fel and "403" in text and "superadmin" in text.lower()
    assert not miljo.register.ar_superadmin(anna_id)


def test_flagga_av_nekar_aven_superadmin_token_och_oauth_begransas_till_utredare(
    demo: Demo, miljo: Miljo, tmp_path: Path
) -> None:
    """Trippellåset kräver alla tre lås samtidigt: flagga=0 nekar även `omfang='superadmin'`,
    och en OAuth-token (`fl_oat_...`) på superadmin-konto begränsas till `omfang='utredare'`."""
    sup_id, tok_sup = _skapa_superadmin(miljo, omfang="superadmin")

    # 1) FLODEN_MCP_UTVECKLINGSLAGE=0 -> 403 även för superadmin-konto + omfang='superadmin'.
    stack_av = UtvStack(demo, miljo, tmp_path / "av", env={"FLODEN_MCP_UTVECKLINGSLAGE": "0"})
    with TestClient(stack_av.skydd, base_url="http://floden.test") as klient:
        sess = _initiera(klient, {"Authorization": f"Bearer {tok_sup}"})
        fel, text, _ = anropa_verktyg(klient, sess, "utv_drift_halsa", {})
        assert fel and "403" in text

    # 2) OAuth access-token (fl_oat_...) för superadmin får omfang='utredare' i KontoSkydd -> 403 på utv_*.
    assert miljo.adapter.oauth is not None
    klient_reg = miljo.adapter.oauth.registrera("Claude-app", ["https://claude.ai/api/mcp/auth_callback"])
    verifierare = "v" * 48
    kod = miljo.adapter.oauth.skapa_kod(
        klient_reg["id"],
        sup_id,
        "https://claude.ai/api/mcp/auth_callback",
        pkce_utmaning(verifierare),
        miljo.adapter.oauth.resurs,
    )
    oauth_svar = miljo.adapter.oauth.byt_kod(
        kod,
        klient_reg["id"],
        "https://claude.ai/api/mcp/auth_callback",
        verifierare,
        miljo.adapter.oauth.resurs,
    )
    access_token = str(oauth_svar["access_token"])

    st, _, _, scope = _kor_skydd(miljo, "POST", {"Authorization": f"Bearer {access_token}"})
    assert st == 200 and scope["floden_token_omfang"] == "utredare"

    stack_pa = UtvStack(demo, miljo, tmp_path / "pa", env={"FLODEN_MCP_UTVECKLINGSLAGE": "1"})
    with TestClient(stack_pa.skydd, base_url="http://floden.test") as klient:
        sess_oauth = _initiera(klient, {"Authorization": f"Bearer {access_token}"})
        for verktyg_namn in ("utv_drift_halsa", "utv_projekt_radera", "utv_disk_stada"):
            fel_o, text_o, _ = anropa_verktyg(klient, sess_oauth, verktyg_namn, {})
            assert fel_o and "403" in text_o, (verktyg_namn, text_o)

    # Kontrollera att scope från KontoSkydd bär exakt omfang även för fl_mcp_-token (aldrig hemligheten).
    st_s, _, _, scope_s = _kor_skydd(miljo, "GET", {"Authorization": f"Bearer {tok_sup}"})
    assert st_s == 200 and scope_s["floden_token_omfang"] == "superadmin"
    floden_falt = {k: v for k, v in scope_s.items() if k.startswith("floden_")}
    assert floden_falt["floden_konto"] == sup_id
    assert tok_sup not in json.dumps(floden_falt)
