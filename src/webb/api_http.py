"""HTTP-routing, kontokontroll och lokal HTTP-server för Flodens webb-API."""

from __future__ import annotations

import json
import logging
import mimetypes
import urllib.parse
from collections.abc import (
    Callable,
    Mapping,
    Sequence,
)
from http.server import (
    BaseHTTPRequestHandler,
    ThreadingHTTPServer,
)
from typing import TYPE_CHECKING, Any

from konto import Forfragan
from webb import api_arbetare as _api_arbetare
from webb.api_gemensamt import (
    _FILTYPER,
    BERAKNINGS_SOKVAGAR,
    _ar_cad_eller_buller_projekt_sokvag,
    _ar_projektflytt_sokvag,
    _binart_svar,
    _json_svar,
    _projekt_krav,
    _projektinstallning_krav,
    _utan_cors,
)
from webb.fel import FlodenWebbFel
from webb.moduler import lista_moduler
from webb.prov import PREFIX as PROV_PREFIX
from webb.prov import prov_svar

if TYPE_CHECKING:
    from webb.api import FlodenApiApp

_logg = logging.getLogger(__name__)


def hantera_forfragan(
    app: FlodenApiApp,
    metod: str,
    sokvag: str,
    kropp: bytes = b"",
) -> tuple[int, dict[str, str], bytes]:
    """Hanterar en HTTP-förfrågan och returnerar `(status, headers, json_bytes)`."""
    verb = metod.upper().strip()
    if verb == "OPTIONS":
        return _json_svar(200, {"status": "ok"})

    parsed = urllib.parse.urlsplit(sokvag)
    ren_sokvag = parsed.path.rstrip("/") or "/"
    query = urllib.parse.parse_qs(parsed.query)

    try:
        if ren_sokvag == "/api/arbetare" or ren_sokvag.startswith("/api/arbetare/"):
            status, headers_l, ut_kropp = _api_arbetare.hantera_arbetare_http(
                app, verb, ren_sokvag, {}, lambda: kropp
            )
            return status, dict(headers_l), ut_kropp

        if verb == "GET" and ren_sokvag == "/api/halsa":
            return _json_svar(200, app.halsa())

        if verb == "GET" and ren_sokvag == "/api/ekologi/natverk":
            return _json_svar(200, app.ekologi_natverk_lista())

        if verb == "GET" and ren_sokvag == "/api/regn":
            region_param = query.get("region", [None])[0]
            return _json_svar(200, app.lista_regn(region=region_param))

        if verb == "GET" and ren_sokvag == "/api/fragekatalog":
            return _json_svar(200, app.fragekatalog(query))

        if verb == "GET" and ren_sokvag == "/api/moduler":
            return _json_svar(200, lista_moduler(app._demo_moduler()))

        if verb == "GET" and ren_sokvag == "/api/geografi/forberaknade":
            return _json_svar(200, app.forberaknade_geografier())

        if ren_sokvag == "/api/projekt" or ren_sokvag.startswith("/api/projekt/"):
            delar_p = [urllib.parse.unquote(d) for d in ren_sokvag.split("/") if d][2:]
            if verb == "POST" and len(delar_p) == 2 and delar_p[1] == "rapporter":
                return _json_svar(202, app.rapportjobb.starta(delar_p[0], kropp))
            if verb == "POST" and len(delar_p) == 2 and delar_p[1] == "flytta":
                return _json_svar(200, app.flytta_projekt_endpoint(delar_p[0], kropp))
            if verb == "POST" and len(delar_p) == 2 and delar_p[1] == "trafik":
                return _json_svar(200, app.spara_projekt_trafik_endpoint(delar_p[0], kropp))
            if (
                verb == "POST"
                and len(delar_p) == 3
                and delar_p[1] == "ekologi"
                and delar_p[2] == "faltlager"
            ):
                return _json_svar(
                    200,
                    app.importera_projekt_ekologi_faltlager_endpoint(delar_p[0], kropp, query),
                )
            if (
                verb == "POST"
                and len(delar_p) == 3
                and delar_p[1] == "cad"
                and delar_p[2] == "importera"
            ):
                return _json_svar(200, app.importera_cad(delar_p[0], kropp, query))
            if len(delar_p) >= 3 and delar_p[1:3] == ["luft", "webgpu"]:
                from webb import luft_webgpu_api  # noqa: PLC0415

                svar_lw = luft_webgpu_api.hantera(app, verb, delar_p[0], delar_p[3:], kropp)
                if svar_lw is None:
                    return _json_svar(
                        404, {"fel": f"Okänd endpoint: {verb} {ren_sokvag}", "status": 404}
                    )
                if svar_lw[0] == "gzip":
                    status_lw, huvud_lw, ut_lw = _binart_svar(
                        200, svar_lw[1], "application/octet-stream"
                    )
                    huvud_lw["Content-Encoding"] = "gzip"
                    huvud_lw["Cache-Control"] = "private, max-age=3600"
                    return status_lw, huvud_lw, ut_lw
                return _json_svar(200, svar_lw[1])
            if verb == "POST" and len(delar_p) == 4 and delar_p[1:3] == ["cad", "3d"]:
                from webb import modell3d_api  # noqa: PLC0415

                if delar_p[3] == "las":
                    return _json_svar(
                        200, modell3d_api.las_3d_uppladdning(app, delar_p[0], kropp, query)
                    )
                if delar_p[3] == "importera":
                    return _json_svar(
                        200, modell3d_api.importera_3d_uppladdning(app, delar_p[0], kropp)
                    )
            if (
                verb == "POST"
                and len(delar_p) == 5
                and delar_p[1:3] == ["cad", "3d"]
                and delar_p[4] == "terrang"
            ):
                from webb import modell3d_api  # noqa: PLC0415

                return _json_svar(
                    200,
                    modell3d_api.terrang_till_forslag(app, delar_p[0], delar_p[3], kropp),
                )
            if verb == "GET" and len(delar_p) == 5 and delar_p[1:3] == ["cad", "3d"]:
                from webb import modell3d_api  # noqa: PLC0415

                data, ctyp, ut_namn = modell3d_api.hamta_3d_resultat(
                    app, delar_p[0], delar_p[3], delar_p[4]
                )
                status3d, huvud3d, ut3d = _binart_svar(200, data, ctyp)
                huvud3d["Content-Disposition"] = f'attachment; filename="{ut_namn}"'
                return status3d, huvud3d, ut3d
            if verb != "GET":
                return _json_svar(405, {"fel": "Metoden är inte tillåten.", "status": 405})
            delar = [urllib.parse.unquote(d) for d in ren_sokvag.split("/") if d][2:]
            if not delar:
                return _json_svar(200, app.projekt.lista())
            if len(delar) == 1:
                svar = app.projekt.hamta(delar[0])
                svar["rapporter"] = app.rapporter_for(delar[0])
                return _json_svar(200, svar)
            if len(delar) == 2 and delar[1] == "installningar":
                return _json_svar(200, app.projekt_installningar_lokalt(delar[0]))
            if len(delar) == 2 and delar[1] == "trafik":
                return _json_svar(200, app.hamta_projekt_trafik_endpoint(delar[0]))
            if len(delar) == 2 and delar[1] == "vader_luft":
                return _json_svar(200, app.hamta_projekt_vader_luft_endpoint(delar[0]))
            if len(delar) == 3 and delar[1] == "ekologi" and delar[2] == "skrivbord":
                return _json_svar(200, app.hamta_projekt_ekologi_skrivbord_endpoint(delar[0]))
            if len(delar) == 3 and delar[1] == "cad" and delar[2] == "exportera":
                return app.exportera_cad(delar[0], query)
            if len(delar) == 2 and delar[1] == "rapporter":
                return _json_svar(
                    200,
                    {
                        "rapporter": app.rapporter_for(delar[0]),
                        **app.rapportjobb.mojligheter(delar[0]),
                    },
                )
            if len(delar) == 4 and delar[1] == "rapporter" and delar[2] == "jobb":
                return _json_svar(200, app.rapportjobb.status(delar[0], delar[3]))
            if len(delar) == 3 and delar[1] == "rapporter":
                return _json_svar(200, app.rapport_innehall(delar[0], delar[2]))
            if len(delar) == 5 and delar[1] == "rapporter" and delar[3] == "fil":
                return app.rapportfil(delar[0], delar[2], delar[4])

        if ren_sokvag == "/api/fragor" or ren_sokvag.startswith("/api/fragor/"):
            return app._hantera_fragor(verb, ren_sokvag, kropp)

        if ren_sokvag.startswith("/api/kartverktyg/"):
            return app._hantera_kartverktyg(verb, ren_sokvag, kropp, query)

        if ren_sokvag.startswith("/api/3d/"):
            return app._hantera_3d(verb, ren_sokvag, query)

        if verb == "GET" and ren_sokvag == "/api/demo":
            return _json_svar(200, app.fragor.demo())

        if ren_sokvag == "/api/korningar" or ren_sokvag.startswith("/api/korningar/"):
            return app._hantera_korningar(verb, ren_sokvag, query)

        if verb == "GET" and ren_sokvag == "/api/omraden":
            return _json_svar(200, app.lista_omraden())

        if verb == "GET" and ren_sokvag.startswith("/api/omraden/"):
            delar = [d for d in ren_sokvag.split("/") if d]
            if (
                len(delar) == 4
                and delar[0] == "api"
                and delar[1] == "omraden"
                and delar[3] == "lager"
            ):
                omrade_id = urllib.parse.unquote(delar[2])
                return _json_svar(200, app.hamta_omrade_lager(omrade_id))

        if verb == "POST" and ren_sokvag == "/api/kor":
            return _json_svar(200, app.kor_simulering(kropp))

        if verb == "POST" and ren_sokvag == "/api/risk":
            return _json_svar(200, app.kor_kumulativ_risk(kropp))

        if verb == "POST" and ren_sokvag == "/api/rapport":
            return _json_svar(200, app.generera_webb_rapport(kropp))

        if verb == "POST" and ren_sokvag == "/api/rutt":
            return _json_svar(200, app.kor_rutt_analys(kropp))

        if verb == "POST" and ren_sokvag == "/api/analys/bifurkationer":
            return _json_svar(200, app.kor_bifurkation_analys(kropp))

        if verb == "POST" and ren_sokvag == "/api/analys/intervall":
            return _json_svar(200, app.kor_intervall_analys(kropp))

        if verb == "POST" and ren_sokvag == "/api/analys/svf-intervall":
            return _json_svar(200, app.kor_svf_intervall_analys(kropp))

        if verb == "GET" and ren_sokvag == "/api/analys/ekologi":
            return _json_svar(200, app.hamta_ekologi_analys(query))

        if verb == "POST" and ren_sokvag == "/api/analys/ekologi":
            return _json_svar(200, app.kor_ekologi_analys(kropp))

        if verb == "POST" and ren_sokvag == "/api/analys/ekologi-atgarder":
            return _json_svar(200, app.kor_ekologi_atgarder_celf(kropp))

        if verb == "POST" and ren_sokvag == "/api/analys/buller":
            return _json_svar(200, app.kor_buller_skiss_analys(kropp))

        if verb == "POST" and ren_sokvag == "/api/analys/buller-skarmar":
            return _json_svar(200, app.kor_buller_optimering_analys(kropp))

        if verb == "POST" and ren_sokvag == "/api/analys/luft-mkn":
            return _json_svar(200, app.kor_luft_mkn_analys(kropp))

        if verb == "POST" and ren_sokvag == "/api/analys/luft-atgarder":
            return _json_svar(200, app.kor_luft_atgarder_celf(kropp))

        if verb == "GET" and ren_sokvag == "/api/analys/luft_skiss":
            return _json_svar(200, app.hamta_luft_skiss_analys_endpoint(query))

        if verb == "POST" and ren_sokvag == "/api/analys/luft_skiss":
            return _json_svar(200, app.kor_luft_skiss_analys_endpoint(kropp))

        if verb == "GET" and ren_sokvag == "/api/analys/gyf":
            return _json_svar(200, app.hamta_gyf_analys(query))

        if verb == "POST" and ren_sokvag == "/api/analys/gyf":
            return _json_svar(200, app.kor_gyf_analys(kropp))

        if verb == "GET" and ren_sokvag == "/api/analys/troskel":
            return _json_svar(200, app.hamta_troskel_analys(query))

        if verb == "GET" and ren_sokvag == "/api/analys/troskel/bild":
            png = app.hamta_troskel_bild(query)
            status_t, huvud_t, ut_t = _binart_svar(200, png, "image/png")
            huvud_t["Cache-Control"] = "private, max-age=300"
            return status_t, huvud_t, ut_t

        if verb == "GET" and ren_sokvag == "/api/analys/varmestress":
            return _json_svar(200, app.hamta_varmestress_analys(query))

        if verb == "POST" and ren_sokvag == "/api/analys/varmestress":
            return _json_svar(200, app.kor_varmestress_analys(kropp))

        if ren_sokvag.startswith(PROV_PREFIX):
            status, svar = prov_svar(verb, ren_sokvag)
            return _json_svar(status, svar)

        return _json_svar(
            404,
            {
                "fel": f"Okänd endpoint: {verb} {ren_sokvag}",
                "status": 404,
            },
        )
    except FlodenWebbFel as exc:
        status, headers, kropp = _json_svar(
            exc.status_kod,
            {
                "fel": str(exc),
                "status": exc.status_kod,
            },
        )
        retry_after = getattr(exc, "retry_after_s", None)
        if retry_after is not None:
            headers["Retry-After"] = str(int(retry_after))
        elif exc.status_kod == 503:
            headers["Retry-After"] = "5"
        return status, headers, kropp
    except Exception:  # noqa: BLE001 - returnera tydligt API-fel utan tyst krasch
        _logg.exception("Oväntat fel i webb-API (%s %s)", verb, ren_sokvag)
        return _json_svar(
            500,
            {
                "fel": "Internt serverfel.",
                "status": 500,
            },
        )


def hantera_http(
    app: FlodenApiApp,
    metod: str,
    ra_sokvag: str,
    rubriker: Mapping[str, str],
    las_kropp: Callable[[], bytes],
) -> tuple[int, list[tuple[str, str]], bytes]:
    """Hela HTTP-vägen: konto, statiska klientfiler, inloggningskontroll och API.

    Ordningen följer `docs/KONTO.md` avsnitt 8: `/konto/*` först, sedan klientens statiska
    filer (de innehåller ingen data, så att inloggningssidan kan visas), sedan
    `kraver_inloggning` (och `kraver_projektbehorighet` för projekt-endpoints) **före** att
    kroppen läses, och sist API:t. Med inloggning på skickas ingen
    `Access-Control-Allow-Origin`: klient och API nås från samma ursprung. `las_kropp` anropas
    högst en gång och bara när kroppen behövs.
    """
    verb = metod.upper()
    req = Forfragan.fran_ra(verb, ra_sokvag, rubriker)
    if req.sokvag == "/api/arbetare" or req.sokvag.startswith("/api/arbetare/"):
        return app._hantera_arbetare_http(verb, req.sokvag, req.headers, las_kropp)
    if app.konto.ager_sokvag(req.sokvag):
        try:
            kropp_in = las_kropp() if verb in ("POST", "PUT", "PATCH", "DELETE") else b""
        except FlodenWebbFel as exc:
            svar_fel = _json_svar(
                exc.status_kod, {"fel": str(exc), "status": exc.status_kod}
            )
            if app.konto.aktiv:
                return _utan_cors(svar_fel)
            status, headers, kropp = svar_fel
            return status, list(headers.items()), kropp
        return app.konto.hantera_konto(verb, req.sokvag, req.query, req.headers, kropp_in)
    if verb in ("GET", "HEAD") and not req.sokvag.startswith("/api"):
        statisk = app._statisk(req.sokvag, verb == "HEAD")
        if statisk is not None:
            return statisk
    inst = _projektinstallning_krav(verb, req.sokvag) if app.konto.aktiv else None
    if inst is not None:
        # Rätten prövas av registret (ägare, organisationsadmin, superadmin).
        kontroll = app.konto.kraver_inloggning(req)
        if not kontroll.tillaten or kontroll.inloggad is None:
            assert kontroll.svar is not None
            return kontroll.svar
        return app._hantera_projektinstallning(inst, kontroll.inloggad.konto_id, las_kropp)
    flytt_pid = _ar_projektflytt_sokvag(verb, req.sokvag) if app.konto.aktiv else None
    if flytt_pid is not None:
        # RBAC + IDOR + CSRF för `POST /api/projekt/<id>/flytta`: kräver utredare/ägare/admin.
        kontroll = app.konto.kraver_inloggning(req)
        if not kontroll.tillaten or kontroll.inloggad is None:
            assert kontroll.svar is not None
            return kontroll.svar
        flytt_konto_id = kontroll.inloggad.konto_id
        if not (
            app.konto.har_roll(flytt_konto_id, flytt_pid, "utredare")
            or app.konto.ar_superadmin(flytt_konto_id)
        ):
            return _utan_cors(
                _json_svar(
                    403,
                    {
                        "fel": "Saknar behörighet att flytta projektet "
                        "(rollen utredare, ägare eller administratör krävs).",
                        "status": 403,
                    },
                )
            )
        return app._hantera_projektflytt_http(flytt_pid, flytt_konto_id, las_kropp)
    projekt_krav = _projekt_krav(verb, req.sokvag) if app.konto.aktiv else None
    if projekt_krav is not None:
        if _ar_cad_eller_buller_projekt_sokvag(req.sokvag):
            kontroll = app.konto.kraver_inloggning(req)
            if not kontroll.tillaten:
                assert kontroll.svar is not None
                return kontroll.svar
            pid_krav = projekt_krav[0].strip()
            if not pid_krav or not (
                app.projekt.ar_projekt(pid_krav) or app._registrerat_projekt(pid_krav)
            ):
                return _utan_cors(
                    _json_svar(
                        404,
                        {"fel": f"Okänt projekt '{projekt_krav[0]}'.", "status": 404},
                    )
                )
            kontroll = app.konto.kraver_projektbehorighet(
                req, pid_krav, minst=projekt_krav[1]
            )
        else:
            kontroll = app.konto.kraver_projektbehorighet(
                req, projekt_krav[0], minst=projekt_krav[1]
            )
    else:
        kontroll = app.konto.kraver_inloggning(req)
    if not kontroll.tillaten:
        assert kontroll.svar is not None
        return kontroll.svar
    # WebGPU-provet (src/webb/prov.py) är bara för superadmin när inloggning är på.
    if (
        app.konto.aktiv
        and req.sokvag.startswith(PROV_PREFIX)
        and (kontroll.inloggad is None or not kontroll.inloggad.superadmin)
    ):
        return _utan_cors(
            _json_svar(403, {"fel": "Provsidorna är bara för superadmin.", "status": 403})
        )
    # Legacy `POST /api/rapport` (testsvitsexport) kräver superadmin när inloggning är aktiv;
    # projektrapporter skapas via `POST /api/projekt/<id>/rapporter` (kräver utredare).
    if (
        app.konto.aktiv
        and verb == "POST"
        and (req.sokvag.rstrip("/") or "/") == "/api/rapport"
        and (kontroll.inloggad is None or not kontroll.inloggad.superadmin)
    ):
        return _utan_cors(
            _json_svar(
                403,
                {
                    "fel": "Legacy /api/rapport är bara för superadmin när inloggning är på "
                    "(använd /api/projekt/<id>/rapporter).",
                    "status": 403,
                },
            )
        )
    nytt = app._hantera_skapa_projekt(verb, req.sokvag, kontroll, las_kropp)
    if nytt is not None:
        return nytt
    if verb == "GET" and app.konto.aktiv and kontroll.inloggad is not None:
        eget = app._projekt_svar_for_konto(
            req.sokvag,
            kontroll.inloggad.konto_id,
            "1" in req.query.get("arkiverade", []),
        )
        if eget is not None:
            return eget
    try:
        kropp_in = las_kropp() if verb in ("POST", "PUT", "PATCH") else b""
    except FlodenWebbFel as exc:
        svar_fel = _json_svar(exc.status_kod, {"fel": str(exc), "status": exc.status_kod})
        if app.konto.aktiv:
            return _utan_cors(svar_fel)
        status, headers, kropp = svar_fel
        return status, list(headers.items()), kropp
    if app.konto.aktiv and (req.sokvag.rstrip("/") + "/").startswith("/api/korningar/"):
        delar = [urllib.parse.unquote(d) for d in req.sokvag.split("/") if d]
        konto_id = kontroll.inloggad.konto_id if kontroll.inloggad is not None else None
        if len(delar) >= 3 and not app.konto_far_se_korning(konto_id, delar[2]):
            # 404 i stället för 403: ett körnings-id får inte gå att pröva sig fram till.
            return _utan_cors(
                _json_svar(404, {"fel": f"Okänd körning '{delar[2]}'.", "status": 404})
            )
    if (
        app.konto.aktiv
        and verb == "GET"
        and (req.sokvag.rstrip("/") or "/") == "/api/korningar"
    ):
        konto_id = kontroll.inloggad.konto_id if kontroll.inloggad is not None else None
        return _utan_cors(_json_svar(200, app.korningar_for_konto(konto_id)))
    if app.konto.aktiv and (req.sokvag.rstrip("/") + "/").startswith("/api/fragor/"):
        f_delar = [urllib.parse.unquote(d) for d in req.sokvag.split("/") if d]
        konto_id = kontroll.inloggad.konto_id if kontroll.inloggad is not None else None
        if verb == "GET" and f_delar == ["api", "fragor"]:
            return _utan_cors(_json_svar(200, app.fragor_for_konto(konto_id)))
        if (verb == "GET" and len(f_delar) == 3 and f_delar[:2] == ["api", "fragor"]) or (
            verb == "POST"
            and len(f_delar) == 4
            and f_delar[:2] == ["api", "fragor"]
            and f_delar[3] == "plan"
        ):
            ref_f = f_delar[2]
            try:
                fil_f = app.fragor.fragefil_eller_none(ref_f)
            except FlodenWebbFel as exc:
                return _utan_cors(
                    _json_svar(exc.status_kod, {"fel": str(exc), "status": exc.status_kod})
                )
            if fil_f is None or not app.konto_far_se_fraga(
                konto_id, ref_f, fil_f, minst="lasare"
            ):
                return _utan_cors(
                    _json_svar(404, {"fel": f"Okänd fråga '{ref_f}'.", "status": 404})
                )
        if (
            verb == "POST"
            and len(f_delar) == 4
            and f_delar[:2] == ["api", "fragor"]
            and f_delar[3] == "kor"
        ):
            ref_k = f_delar[2]
            try:
                fil_k = app.fragor.fragefil_eller_none(ref_k)
                begart_projekt = app._begart_projekt_ur_kropp(kropp_in)
            except FlodenWebbFel as exc:
                return _utan_cors(
                    _json_svar(exc.status_kod, {"fel": str(exc), "status": exc.status_kod})
                )
            agarprojekt = app.projekt_for_fraga(ref_k, fil_k)
            if fil_k is not None:
                if agarprojekt is None:
                    # Fristående frågefil utanför projekt: endast superadmin.
                    if konto_id is None or not app.konto.ar_superadmin(konto_id):
                        return _utan_cors(
                            _json_svar(404, {"fel": f"Okänd fråga '{ref_k}'.", "status": 404})
                        )
                    if begart_projekt is not None and not app.konto.har_roll(
                        konto_id, begart_projekt, "utredare"
                    ):
                        return _utan_cors(
                            _json_svar(
                                403,
                                {
                                    "fel": "Saknar behörighet att starta körningar i projektet "
                                    "(rollen utredare krävs).",
                                    "status": 403,
                                },
                            )
                        )
                else:
                    # Projektbunden fråga: minst `lasare` för att se den (annars 404),
                    # matchande `projekt_id` om angivet och `utredare` i ägarprojektet.
                    if konto_id is None or not app.konto.har_roll(
                        konto_id, agarprojekt, "lasare"
                    ):
                        return _utan_cors(
                            _json_svar(404, {"fel": f"Okänd fråga '{ref_k}'.", "status": 404})
                        )
                    if begart_projekt is not None and begart_projekt != agarprojekt:
                        return _utan_cors(
                            _json_svar(
                                403,
                                {
                                    "fel": f"Frågan '{ref_k}' hör till ett annat projekt och "
                                    f"kan inte köras i '{begart_projekt}'.",
                                    "status": 403,
                                },
                            )
                        )
                    if not app.konto.har_roll(konto_id, agarprojekt, "utredare"):
                        return _utan_cors(
                            _json_svar(
                                403,
                                {
                                    "fel": "Saknar behörighet att starta körningar i projektet "
                                    "(rollen utredare krävs).",
                                    "status": 403,
                                },
                            )
                        )
            else:
                # Frågereferens saknar fil på disk (t.ex. demo-ref eller okänd ref):
                # kontrollera ägarprojekt/begärt projekt innan `starta_korning` ger 404.
                if agarprojekt is not None:
                    if begart_projekt is not None and begart_projekt != agarprojekt:
                        return _utan_cors(
                            _json_svar(
                                403,
                                {
                                    "fel": f"Frågan '{ref_k}' hör till ett annat projekt och "
                                    f"kan inte köras i '{begart_projekt}'.",
                                    "status": 403,
                                },
                            )
                        )
                    ok = konto_id is not None and app.konto.har_roll(
                        konto_id, agarprojekt, "utredare"
                    )
                else:
                    ok = konto_id is not None and (
                        app.konto.har_roll(konto_id, begart_projekt, "utredare")
                        if begart_projekt is not None
                        else app.konto.ar_superadmin(konto_id)
                    )
                if not ok:
                    return _utan_cors(
                        _json_svar(
                            403,
                            {
                                "fel": "Saknar behörighet att starta körningar i projektet "
                                "(ange 'projekt_id' där du är utredare).",
                                "status": 403,
                            },
                        )
                    )
    if app.konto.aktiv and verb == "POST":
        start = [urllib.parse.unquote(d) for d in req.sokvag.split("/") if d]
        if len(start) == 4 and start[:2] == ["api", "kartverktyg"] and start[3] == "sektion":
            konto_id = kontroll.inloggad.konto_id if kontroll.inloggad is not None else None
            try:
                sektion_payload = json.loads(kropp_in.decode("utf-8")) if kropp_in else {}
            except (UnicodeDecodeError, ValueError, RecursionError):
                sektion_payload = {}
            kid = (
                sektion_payload.get("korning_id")
                if isinstance(sektion_payload, Mapping)
                else None
            )
            if isinstance(kid, str) and kid.strip():
                kid_ren = kid.strip()
                if (
                    not app.konto_far_se_korning(konto_id, kid_ren)
                    or app.projekt_for_korning(kid_ren) != start[2]
                ):
                    return _utan_cors(
                        _json_svar(404, {"fel": f"Okänd körning '{kid}'.", "status": 404})
                    )
    ren_troskel = req.sokvag.rstrip("/") or "/"
    if (
        app.konto.aktiv
        and verb == "GET"
        and ren_troskel in ("/api/analys/troskel", "/api/analys/troskel/bild")
    ):
        konto_id = kontroll.inloggad.konto_id if kontroll.inloggad is not None else None
        raw_proj_q = (req.query.get("projekt") or [""])[0].strip()
        if raw_proj_q:
            kontroll_p = app.konto.kraver_projektbehorighet(req, raw_proj_q, minst="lasare")
            if not kontroll_p.tillaten:
                assert kontroll_p.svar is not None
                return kontroll_p.svar
        raw_kid_q = (req.query.get("korning_id") or [""])[0].strip()
        if raw_kid_q and (
            not app.konto_far_se_korning(konto_id, raw_kid_q)
            or (raw_proj_q and app.projekt_for_korning(raw_kid_q) != raw_proj_q)
        ):
            return _utan_cors(
                _json_svar(404, {"fel": f"Okänd körning '{raw_kid_q}'.", "status": 404})
            )
    analys_projekt = app._projekt_for_analys(verb, req.sokvag, kropp_in, req.query)
    if analys_projekt is not None and app.konto.aktiv:
        ren_analys = req.sokvag.rstrip("/") or "/"
        if ren_analys in BERAKNINGS_SOKVAGAR:
            # Beräkningarna (`/api/kor|risk|rutt`) sparar inget: läsare räcker. Saknad roll
            # ger 404, som för körningar: ett projekt-id får inte gå att pröva sig fram till.
            konto_id = kontroll.inloggad.konto_id if kontroll.inloggad is not None else None
            if konto_id is None or not app.konto.har_roll(konto_id, analys_projekt, "lasare"):
                return _utan_cors(
                    _json_svar(404, {"fel": f"Okänt område '{analys_projekt}'.", "status": 404})
                )
        else:
            # B13: `POST /api/analys/ekologi` och `POST /api/analys/buller` kräver `utredare`+.
            # Läsande `GET /api/analys/...` muterar aldrig projektet och tillåter `lasare`
            # (obehöriga utanför projektet får alltid 403).
            minst_roll = (
                "utredare"
                if verb == "POST"
                and ren_analys
                in (
                    "/api/analys/ekologi",
                    "/api/analys/buller",
                    "/api/analys/luft_skiss",
                    "/api/analys/gyf",
                    "/api/analys/varmestress",
                )
                else "lasare"
            )
            kontroll = app.konto.kraver_projektbehorighet(
                req, analys_projekt, minst=minst_roll
            )
            if not kontroll.tillaten:
                assert kontroll.svar is not None
                return kontroll.svar
    # Kontot följer med till de få anrop som behöver det (AI-skriven löptext använder kontots
    # egen nyckel); det skickas aldrig vidare i svar eller loggar.
    from webb.aktuellt_konto import aterstall_aktuellt_konto, satt_aktuellt_konto

    marke = satt_aktuellt_konto(
        kontroll.inloggad.konto_id if kontroll.inloggad is not None else None
    )
    try:
        status, headers, kropp = app.hantera_forfragan(verb, ra_sokvag, kropp_in)
    finally:
        aterstall_aktuellt_konto(marke)
    ut = list(headers.items())
    if app.konto.aktiv:
        ut = [(k, v) for k, v in ut if not k.lower().startswith("access-control-")]
    return status, ut, kropp


def _statisk(
    app: FlodenApiApp, sokvag: str, bara_huvud: bool
) -> tuple[int, list[tuple[str, str]], bytes] | None:
    """En fil ur den byggda klienten (`webb/dist`), eller None om sökvägen inte är en."""
    rot = app.klientmapp
    if rot is None:
        return None
    rel = urllib.parse.unquote(sokvag).lstrip("/") or "index.html"
    fil = (rot / rel).resolve()
    if not fil.is_relative_to(rot.resolve()) or not fil.is_file():
        return None
    innehall = fil.read_bytes()
    typ = _FILTYPER.get(fil.suffix.lower()) or mimetypes.guess_type(fil.name)[0]
    rubriker = [
        ("Content-Type", typ or "application/octet-stream"),
        ("Content-Length", str(len(innehall))),
        ("Cache-Control", "no-cache"),
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "strict-origin-when-cross-origin"),
    ]
    return 200, rubriker, b"" if bara_huvud else innehall


def bygg_http_server(app: FlodenApiApp, host: str, port: int) -> ThreadingHTTPServer:
    """Bygger en `ThreadingHTTPServer` kopplad till en färdig `FlodenApiApp`."""
    max_bytes = 25 * 1024 * 1024

    class _FlodenHandler(BaseHTTPRequestHandler):
        def _skicka(
            self, status: int, headers: Sequence[tuple[str, str]], kropp: bytes, huvud: bool = False
        ) -> None:
            self.send_response(status)
            for nyckel, varde in headers:
                self.send_header(nyckel, varde)
            if not any(n.lower() == "content-length" for n, _ in headers):
                self.send_header("Content-Length", str(len(kropp)))
            self.end_headers()
            if not huvud:
                self.wfile.write(kropp)

        def _las_kropp(self) -> bytes:
            raw_len = self.headers.get("Content-Length", "0") or "0"
            try:
                langd = int(raw_len)
            except ValueError as exc:
                raise FlodenWebbFel(f"Ogiltig Content-Length: {raw_len!r}", status_kod=400) from exc
            from webb.luft_webgpu_api import (  # noqa: PLC0415
                ar_klientfalt_uppladdning,
                max_klientfalt_bytes,
            )
            from webb.modell3d_api import ar_3d_uppladdning, max_3d_import_bytes  # noqa: PLC0415

            if ar_3d_uppladdning(self.command, self.path):
                grans = max_3d_import_bytes()
            elif ar_klientfalt_uppladdning(self.command, self.path):
                grans = max(max_bytes, max_klientfalt_bytes())
            else:
                grans = max_bytes
            if langd < 0 or langd > grans:
                raise FlodenWebbFel(
                    f"Förfrågningskropp överstiger maxgränsen ({grans} byte).", status_kod=413
                )
            return self.rfile.read(langd) if langd > 0 else b""

        def _hantera(self, metod: str) -> None:
            rubriker: dict[str, str] = {}
            for k, v in self.headers.items():
                kl = k.lower()
                if kl in rubriker:
                    sep = "; " if kl == "cookie" else ", "
                    rubriker[kl] = f"{rubriker[kl]}{sep}{v}"
                else:
                    rubriker[kl] = v
            status, headers, kropp = app.hantera_http(metod, self.path, rubriker, self._las_kropp)
            self._skicka(status, headers, kropp, huvud=metod == "HEAD")

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._hantera("OPTIONS")

        def do_HEAD(self) -> None:  # noqa: N802
            self._hantera("HEAD")

        def do_GET(self) -> None:  # noqa: N802
            self._hantera("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._hantera("POST")

        def do_PUT(self) -> None:  # noqa: N802
            self._hantera("PUT")

        def do_DELETE(self) -> None:  # noqa: N802
            self._hantera("DELETE")

        def log_message(self, format: str, *args: Any) -> None:
            return

    class _FlodenHttpServer(ThreadingHTTPServer):
        def server_close(self) -> None:
            try:
                super().server_close()
            finally:
                app.stang()

    return _FlodenHttpServer((host, port), _FlodenHandler)
