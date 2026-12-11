"""Projekt-, körnings-, behörighets- och deltjänst-endpoints för Flodens webb-API."""

from __future__ import annotations

import json
import logging
import math
import urllib.parse
from collections.abc import (
    Callable,
    Mapping,
    Sequence,
)
from pathlib import Path
from typing import TYPE_CHECKING, Any

from karna.korplan import (
    ForhandsgranskningFel,
    ForhandsgranskningResultat,
)
from webb.api_gemensamt import (
    BERAKNINGS_SOKVAGAR,
    _binart_svar,
    _json_svar,
    _utan_cors,
)
from webb.fel import FlodenWebbFel
from webb.kartverktyg import LAGE_IDAG_PREFIX, ForhandsgranskningWebbFel
from webb.projekt import PROJEKT_ID as PROJEKT_ID_DEMO
from webb.projektflytt import (
    STATUS_TORRKORT,
    flytta_projekt,
    hitta_nyare_tillaggs_geografi,
    torrkor_projektflytt,
)
from webb.projektkalla import hitta_projektmapp

if TYPE_CHECKING:
    from webb.api import FlodenApiApp

_logg = logging.getLogger(__name__)


def projekt_for_fraga(app: FlodenApiApp, ref: str, fil: Path | None = None) -> str | None:
    """Ägarprojektet för frågan `ref`, eller `None` för fristående frågor utanför projekt."""
    return app.fragor.agarprojekt_for_fil(
        ref,
        fil,
        kraver_registerid=app.konto.aktiv,
        demo_fragemapp=app._kartverktyg_fragedir(),
    )


def konto_far_se_fraga(
    app: FlodenApiApp,
    konto_id: str | None,
    ref: str,
    fil: Path | None = None,
    *,
    minst: str = "lasare",
) -> bool:
    """Får kontot läsa/planera/köra frågan `ref`? Inloggning av: alltid. På: minst `minst` i
    frågans ägarprojekt; fristående frågor utanför projekt bara för superadmin."""
    if not app.konto.aktiv:
        return True
    if konto_id is None:
        return False
    agarprojekt = app.projekt_for_fraga(ref, fil)
    if agarprojekt is None:
        return bool(app.konto.ar_superadmin(konto_id))
    return bool(app.konto.har_roll(konto_id, agarprojekt, minst))


def fragor_for_konto(app: FlodenApiApp, konto_id: str | None) -> dict[str, Any]:
    """`GET /api/fragor`: filtrerar projektfrågor på användarens behöriga projekt."""
    if not app.konto.aktiv:
        return app.fragor.lista_fragor()
    return app.fragor.lista_fragor(
        filtrera=lambda ref, fil: app.konto_far_se_fraga(
            konto_id, ref, fil, minst="lasare"
        )
    )


def _begart_projekt_ur_kropp(kropp: bytes) -> str | None:
    if not kropp.strip():
        return None
    try:
        payload = json.loads(kropp.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
    valt = payload.get("projekt_id") if isinstance(payload, Mapping) else None
    if valt is None:
        return None
    if not isinstance(valt, str) or not valt.strip():
        raise FlodenWebbFel("Fältet 'projekt_id' ska vara en text.")
    return valt


def projekt_for_start(app: FlodenApiApp, ref: str, kropp: bytes) -> str | None:
    """Projektet en körning av frågan `ref` startas i.

    Projektbundna frågor (inkl. demokvarteret) binds till sitt ägarprojekt och nekar
    motsägande `projekt_id` i kroppen (403). Fristående frågor använder begärt `projekt_id`
    eller `None`.
    """
    begart = app._begart_projekt_ur_kropp(kropp)
    agarprojekt = app.projekt_for_fraga(ref)
    if agarprojekt is not None:
        if begart is not None and begart != agarprojekt:
            raise FlodenWebbFel(
                f"Frågan '{ref}' hör till ett annat projekt och kan inte köras i '{begart}'.",
                status_kod=403,
            )
        return agarprojekt
    return begart


def _forhandsgranska_fraga_ref(app: FlodenApiApp, ref: str) -> ForhandsgranskningResultat:
    """Kör deterministisk förhandsgranskning (A9) mot serverns RAM- och tidsgräns."""
    return app.fragor.forhandsgranska_fraga(ref)


def _forhandsgranskning_422_svar(
    granskning: ForhandsgranskningResultat,
    fel_text: str | None = None,
) -> tuple[int, dict[str, str], bytes]:
    meddelande = fel_text or str(ForhandsgranskningFel(granskning))
    return _json_svar(
        422,
        {
            "fel": meddelande,
            "status": 422,
            "hinder": list(granskning.hinder),
            "atgarder": list(granskning.atgarder),
            "forhandsgranskning": granskning.till_dict(),
        },
    )


def _rensa_cache_efter_flytt(app: FlodenApiApp, projekt_id: str) -> None:
    """Ogiltigförklarar minnescacher för projektet efter en lyckad geografiflytt (A8)."""
    with app._lock:
        nycklar = [k for k in list(app._projektmodell_cache) if k[0] == projekt_id]
        for nyckel in nycklar:
            app._projektmodell_cache.pop(nyckel, None)
    if app._kartverktyg is not None:
        app._kartverktyg.glom_projekt(projekt_id)
    if app._vy3d is not None:
        vy_lock = getattr(app._vy3d, "_lock", None)
        if vy_lock is not None:
            with vy_lock:
                terrang = getattr(app._vy3d, "_terrang_per_projekt", None)
                if isinstance(terrang, dict):
                    terrang.pop(projekt_id, None)
                minne = getattr(app._vy3d, "_minne", None)
                if isinstance(minne, dict):
                    minne.clear()


def flytta_projekt_endpoint(
    app: FlodenApiApp,
    projekt_id: str,
    kropp: bytes,
    *,
    utford_av: str | None = None,
) -> dict[str, Any]:
    """`POST /api/projekt/<id>/flytta`: torrkör eller genomför projektflytt (A8)."""
    if projekt_id in (PROJEKT_ID_DEMO, app.konto.konfig.demoprojekt):
        raise FlodenWebbFel(
            "Demokvarteret kan inte flyttas till en annan geografi.", status_kod=409
        )
    try:
        payload = json.loads(kropp.decode("utf-8") or "null")
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise FlodenWebbFel("Kroppen ska vara giltig JSON.", status_kod=400) from exc
    if not isinstance(payload, Mapping):
        raise FlodenWebbFel("Kroppen ska vara ett JSON-objekt.", status_kod=400)

    tillatna = {"geografi", "ny_geografi", "till", "torrkor", "inkluder_skyfall", "regn_mm"}
    okanda = sorted(set(payload) - tillatna)
    if okanda:
        raise FlodenWebbFel(f"Okända fält: {', '.join(okanda)}.", status_kod=400)

    ny_ref = payload.get("geografi") or payload.get("ny_geografi") or payload.get("till")
    if not isinstance(ny_ref, str) or not ny_ref.strip():
        raise FlodenWebbFel(
            "Ange målgeografi i fältet 'geografi' (t.ex. goteborg-test@v2).", status_kod=400
        )
    torrkor = payload.get("torrkor", False)
    if not isinstance(torrkor, bool):
        raise FlodenWebbFel("Fältet 'torrkor' måste vara true eller false.", status_kod=400)
    inkluder_skyfall = payload.get("inkluder_skyfall", True)
    if not isinstance(inkluder_skyfall, bool):
        raise FlodenWebbFel(
            "Fältet 'inkluder_skyfall' måste vara true eller false.", status_kod=400
        )
    regn_mm_ra = payload.get("regn_mm")
    regn_mm: float | None = None
    if regn_mm_ra is not None:
        if isinstance(regn_mm_ra, bool) or not isinstance(regn_mm_ra, int | float):
            raise FlodenWebbFel("Fältet 'regn_mm' måste vara ett positivt tal.", status_kod=400)
        try:
            regn_mm = float(regn_mm_ra)
        except OverflowError as exc:
            raise FlodenWebbFel(
                "Fältet 'regn_mm' måste vara ett ändligt positivt tal.", status_kod=400
            ) from exc
        if not math.isfinite(regn_mm) or regn_mm <= 0.0:
            raise FlodenWebbFel(
                "Fältet 'regn_mm' måste vara ett ändligt positivt tal.", status_kod=400
            )

    mapp = hitta_projektmapp(
        app.projektmapp, projekt_id, tillat_projektid=not app.konto.aktiv
    )
    if mapp is None:
        raise FlodenWebbFel(f"Okänt projekt '{projekt_id}'.", status_kod=404)

    konfig_rot = app.konfig_fil.resolve().parent
    app_konfig: dict[str, Any] | None = None
    lokal_konfig = konfig_rot / "config.local.toml"
    if app.konfig_fil.is_file() or lokal_konfig.is_file():
        from gemensamt.konfig import KonfigFel, las_konfig

        try:
            app_konfig = las_konfig(app.konfig_fil, lokal_konfig)
        except KonfigFel:
            app_konfig = None

    if torrkor:
        diff = torrkor_projektflytt(
            mapp,
            app.geomapp,
            ny_ref.strip(),
            inkluder_skyfall=inkluder_skyfall,
            regn_mm=float(regn_mm) if regn_mm is not None else None,
            konfig=app_konfig,
        )
        return {
            "status": STATUS_TORRKORT,
            "torrkor": True,
            "projekt_id": projekt_id,
            "fran_geografi": diff.fran_geografi,
            "till_geografi": diff.till_geografi,
            "fran_sha256": diff.fran_sha256,
            "till_sha256": diff.till_sha256,
            "geometri_oforandrad": diff.geometri_oforandrad,
            "andrade_tillaggslager": [dict(p) for p in diff.andrade_tillaggslager],
            "diff": diff.till_dict(),
            "varningar": list(diff.varningar),
        }

    korningar = app.fragor.korningar_for_projekt(projekt_id)
    if any(k.status in ("ko", "kor") for k in korningar):
        raise FlodenWebbFel(
            "Projektet har en pågående körning. Vänta tills den är klar innan flytt.",
            status_kod=409,
        )

    kommun_override = None
    if app._projektskapa is not None and app._projektskapa.kommun_for is not None:
        from geografi.modell import GeografiFel, tolka_ref

        try:
            gid, _ = tolka_ref(ny_ref.strip())
            kommun_override = app._projektskapa.kommun_for(gid)
        except GeografiFel:
            pass

    res = flytta_projekt(
        mapp,
        app.geomapp,
        ny_ref.strip(),
        utford_av=utford_av,
        kommun=kommun_override,
        konfig_rot=konfig_rot,
        inkluder_skyfall=inkluder_skyfall,
        regn_mm=float(regn_mm) if regn_mm is not None else None,
        konfig=app_konfig,
    )
    if res.get("geometri_oforandrad"):
        # Ren tilläggsuppdatering: bevara K1-/sänkgraf-/3D-cacher orörda, uppdatera källpekaren.
        if app._kartverktyg is not None:
            kallor_cache = getattr(app._kartverktyg, "_kallor", None)
            if isinstance(kallor_cache, dict):
                kallor_cache.pop(projekt_id, None)
    else:
        app._rensa_cache_efter_flytt(projekt_id)
    _logg.info(
        "projekt flyttat projekt=%s fran=%s till=%s ren_tillagg=%s",
        projekt_id,
        res["fran_geografi"],
        res["till_geografi"],
        bool(res.get("geometri_oforandrad")),
    )
    return {**res, "projekt_id": projekt_id}


def _hantera_fragor(
    app: FlodenApiApp, verb: str, sokvag: str, kropp: bytes = b""
) -> tuple[int, dict[str, str], bytes]:
    delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d][2:]
    if verb == "GET" and not delar:
        return _json_svar(200, app.fragor.lista_fragor())
    if verb == "GET" and len(delar) == 1:
        return _json_svar(200, app.fragor.hamta_fraga(delar[0]))
    if verb == "POST" and len(delar) == 2 and delar[1] == "plan":
        plan_svar = app.fragor.planera_fraga(delar[0])
        granskning = app._forhandsgranska_fraga_ref(delar[0])
        return _json_svar(200, {**plan_svar, "forhandsgranskning": granskning.till_dict()})
    if verb == "POST" and len(delar) == 2 and delar[1] == "kor":
        projekt_id = app.projekt_for_start(delar[0], kropp)
        app.fragor._kontrollera_diskutrymme()  # noqa: SLF001 - 507 före cachemapp skapas
        granskning = app._forhandsgranska_fraga_ref(delar[0])
        if not granskning.godkand:
            return _forhandsgranskning_422_svar(granskning)
        svar = app.fragor.starta_korning(delar[0], projekt_id)
        if granskning.varningar:
            # Additivt (etapp 4): förhandsgranskningens varningar följer med i startsvaret.
            svar = {**svar, "forhandsgranskning_varningar": list(granskning.varningar)}
        return _json_svar(202, svar)
    return _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})


def _hantera_kartverktyg(
    app: FlodenApiApp,
    verb: str,
    sokvag: str,
    kropp: bytes,
    query: Mapping[str, list[str]],
) -> tuple[int, dict[str, str], bytes]:
    """`/api/kartverktyg/...`: underlag (WMS, ortofoto) och ritade planförslag."""
    delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d][2:]
    kv = app.kartverktyg

    def json_kropp() -> dict[str, Any]:
        if not kropp:
            return {}
        try:
            d = json.loads(kropp.decode("utf-8"))
        except ValueError as exc:
            raise FlodenWebbFel("Anropet är inte giltig JSON.", status_kod=400) from exc
        if not isinstance(d, dict):
            raise FlodenWebbFel("Anropet måste vara ett JSON-objekt.", status_kod=400)
        return d

    if delar[:1] == ["wms"]:
        if verb == "POST" and delar == ["wms", "lager"]:
            return _json_svar(200, kv.wms_lager(json_kropp()))
        if verb == "GET" and delar == ["wms", "bild"]:
            data, typ = kv.wms_bild(query)
            return _binart_svar(200, data, typ)
        return _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})
    if not delar:
        return _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})
    projekt, rest = delar[0], delar[1:]
    if verb == "GET" and not rest:
        return _json_svar(200, kv.projektinfo(projekt))
    if verb == "GET" and rest == ["snabbskiss", "dagsljus"]:
        return _json_svar(200, app.snabbskiss_dagsljus(projekt, query))
    if verb == "GET" and rest == ["ortofoto.png"]:
        png, extra = kv.ortofoto_png(projekt)
        status, huvud, ut = _binart_svar(200, png, "image/png")
        return status, {**huvud, **extra}, ut
    if verb == "GET" and len(rest) == 2 and rest[0] == "geometri" and rest[1].endswith(".png"):
        png, extra = kv.geometri_png(projekt, rest[1].removesuffix(".png"))
        status, huvud, ut = _binart_svar(200, png, "image/png")
        return status, {**huvud, **extra}, ut
    if (
        verb == "GET"
        and len(rest) == 2
        and rest[0] in ("varmestress", "gyf")
        and rest[1].endswith(".png")
    ):
        png, extra = app.varmestress_lager_png(projekt, rest[1].removesuffix(".png"))
        status, huvud, ut = _binart_svar(200, png, "image/png")
        return status, {**huvud, **extra}, ut
    if (
        verb == "GET"
        and len(rest) == 2
        and rest[0] == "varmestress"
        and rest[1].endswith(".tif")
    ):
        tif, extra = app.varmestress_lager_tif(projekt, rest[1].removesuffix(".tif"))
        status, huvud, ut = _binart_svar(200, tif, "image/tiff")
        return status, {**huvud, **extra}, ut
    if (
        verb == "GET"
        and len(rest) == 2
        and rest[0] == "buller"
        and rest[1].endswith(".png")
    ):
        png, extra = app.buller_lager_png(projekt, rest[1].removesuffix(".png"))
        status, huvud, ut = _binart_svar(200, png, "image/png")
        return status, {**huvud, **extra}, ut
    if verb == "GET" and rest == ["hojd"]:
        # Markhöjden under pekaren (steg 2 och 4): samma behörighet som övriga projektdata.
        def _tal(namn: str) -> float:
            try:
                return float((query.get(namn) or [""])[0])
            except ValueError:
                return float("nan")

        return _json_svar(200, kv.markhojd(projekt, _tal("e"), _tal("n")))
    if verb == "POST" and rest == ["sektion"]:
        kropp_s = json_kropp()
        korning_id = kropp_s.get("korning_id")
        if korning_id is not None and korning_id != "":
            if not isinstance(korning_id, str):
                raise FlodenWebbFel(
                    "Fältet 'korning_id' måste vara en text eller null.", status_kod=400
                )
            if app.projekt_for_korning(korning_id.strip()) != projekt:
                raise FlodenWebbFel(f"Okänd körning '{korning_id}'.", status_kod=404)
        return _json_svar(
            200,
            kv.sektion(
                projekt,
                kropp_s.get("punkter"),
                korning_id=korning_id,
                fore_lager=kropp_s.get("fore_lager"),
                efter_lager=kropp_s.get("efter_lager"),
                steg_m=kropp_s.get("steg_m"),
            ),
        )
    if verb == "POST" and rest == ["validera"]:
        return _json_svar(200, kv.validera(projekt, json_kropp()))
    if verb == "POST" and rest == ["skarvatgard"]:
        return _json_svar(200, kv.skarvatgard(projekt, json_kropp()))
    if rest[:1] == ["lage-idag"]:
        # Läget idag (U5a): bara `fore`, inget förslag; utredare för POST.
        kropp_l = json_kropp() if verb == "POST" else {}
        valda_l_ra = kropp_l.get("analyser", [])
        if isinstance(valda_l_ra, str | bytes | Mapping) or not isinstance(valda_l_ra, Sequence):
            raise FlodenWebbFel("Fältet 'analyser' måste vara en lista.", status_kod=400)
        valda_l = [str(x) for x in valda_l_ra]
        avt_l = kropp_l.get("avtappning_mm_h")
        regn_l = kropp_l.get("regn")
        sol_l = kropp_l.get("sol")
        metod_l = kropp_l.get("skyfall_metod")
        forlust_l = kropp_l.get("forlust_profil")
        inf_l = kropp_l.get("infiltration")
        if verb == "POST" and rest == ["lage-idag", "plan"]:
            return _json_svar(
                200,
                kv.planera_lage_idag(
                    projekt,
                    valda_l,
                    avt_l,
                    regn_l,
                    sol_l,
                    metod_l,
                    forlust_profil=forlust_l,
                    infiltration=inf_l,
                ),
            )
        if verb == "POST" and rest == ["lage-idag", "kor"]:
            try:
                return _json_svar(
                    202,
                    kv.kor_lage_idag(
                        projekt,
                        valda_l,
                        avt_l,
                        regn_l,
                        sol_l,
                        metod_l,
                        forlust_profil=forlust_l,
                        infiltration=inf_l,
                    ),
                )
            except ForhandsgranskningWebbFel as exc:
                return _forhandsgranskning_422_svar(exc.granskning, str(exc))
        if verb == "GET" and rest == ["lage-idag", "status"]:
            return _json_svar(200, kv.status_lage_idag(projekt))
        return _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})
    if verb == "GET" and rest == ["scenarier"]:
        return _json_svar(200, kv.lista_scenarier(projekt))
    if verb == "POST" and rest == ["scenarier"]:
        return _json_svar(200, kv.spara_scenario(projekt, None, json_kropp()))
    if len(rest) >= 2 and rest[0] == "scenarier":
        namn = rest[1]
        tail = rest[2:]
        if verb == "GET" and not tail:
            return _json_svar(200, kv.hamta_scenario(projekt, namn))
        if verb == "POST" and not tail:
            return _json_svar(200, kv.spara_scenario(projekt, namn, json_kropp()))
        if verb == "POST" and tail == ["byt-namn"]:
            nytt_namn = str(json_kropp().get("namn", ""))
            return _json_svar(200, kv.byt_namn(projekt, namn, nytt_namn))
        if verb == "POST" and tail == ["ta-bort"]:
            return _json_svar(200, kv.ta_bort_scenario(projekt, namn))
        kropp_d = json_kropp() if verb == "POST" else {}
        valda_ra = kropp_d.get("analyser", [])
        if isinstance(valda_ra, str | bytes | Mapping) or not isinstance(valda_ra, Sequence):
            raise FlodenWebbFel("Fältet 'analyser' måste vara en lista.", status_kod=400)
        valda = [str(x) for x in valda_ra]
        avt = kropp_d.get("avtappning_mm_h")
        regn = kropp_d.get("regn")
        sol = kropp_d.get("sol")
        metod_d = kropp_d.get("skyfall_metod")
        forlust_d = kropp_d.get("forlust_profil")
        inf_d = kropp_d.get("infiltration")
        if verb == "POST" and tail == ["plan"]:
            return _json_svar(
                200,
                kv.planera(
                    projekt,
                    namn,
                    valda,
                    avt,
                    regn,
                    sol,
                    metod_d,
                    forlust_profil=forlust_d,
                    infiltration=inf_d,
                ),
            )
        if verb == "POST" and tail == ["kor"]:
            try:
                return _json_svar(
                    202,
                    kv.kor(
                        projekt,
                        namn,
                        valda,
                        avt,
                        regn,
                        sol,
                        metod_d,
                        forlust_profil=forlust_d,
                        infiltration=inf_d,
                    ),
                )
            except ForhandsgranskningWebbFel as exc:
                return _forhandsgranskning_422_svar(exc.granskning, str(exc))
        if verb == "GET" and tail == ["status"]:
            return _json_svar(200, kv.status(projekt, namn))
    return _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})


def _hantera_3d(
    app: FlodenApiApp, verb: str, sokvag: str, query: Mapping[str, list[str]]
) -> tuple[int, dict[str, str], bytes]:
    """`/api/3d/<projekt>/...`: terräng, byggnader, resultat och fasadpunkter som buffertar."""
    delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d][2:]
    ej = _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})
    if verb != "GET" or not delar:
        return ej
    projekt, rest = delar[0], delar[1:]
    v = app.vy3d

    def heltal(text: str, namn: str) -> int:
        try:
            return int(text)
        except ValueError as exc:
            raise FlodenWebbFel(f"{namn} måste vara ett heltal.", status_kod=400) from exc

    def buffert(data: bytes) -> tuple[int, dict[str, str], bytes]:
        status, huvud, ut = _binart_svar(200, data, "application/octet-stream")
        huvud["Cache-Control"] = "private, max-age=300"
        return status, huvud, ut

    def q(namn: str) -> str | None:
        v = query.get(namn)
        return v[0] if v else None

    if not rest:
        return _json_svar(200, v.info(projekt))
    if rest[0] == "terrang" and len(rest) == 4:
        return buffert(v.terrang_ruta(projekt, *(heltal(x, "Rutindex") for x in rest[1:])))
    if rest[0] == "byggnader" and len(rest) == 1:
        return buffert(v.byggnader(projekt, q("korning"), q("scenario")))
    if rest[0] == "mark" and len(rest) == 6:
        lod, tx, ty = (heltal(x, "Rutindex") for x in rest[3:])
        return buffert(v.mark_ruta(projekt, rest[1], rest[2], lod, tx, ty))
    if rest[0] == "fasad" and len(rest) == 3:
        return buffert(v.fasad(projekt, rest[1], rest[2], q("analys") or "vsc", q("jamfor")))
    if rest[0] == "korning" and len(rest) == 2:
        return _json_svar(200, v.korningsinfo(projekt, rest[1]))
    return ej


def _hantera_korningar(
    app: FlodenApiApp, verb: str, sokvag: str, query: Mapping[str, list[str]] | None = None
) -> tuple[int, dict[str, str], bytes]:
    delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d][2:]
    query = query or {}
    if verb == "GET" and not delar:
        return _json_svar(200, app.fragor.lista_korningar())
    if verb == "GET" and len(delar) == 1:
        return _json_svar(200, app.fragor.korning_status(delar[0]))
    if verb == "GET" and len(delar) == 2 and delar[1] == "resultat":
        return _json_svar(200, app.fragor.resultat(delar[0]))
    if verb == "GET" and len(delar) == 2 and delar[1] == "tidsserie":
        scenario = (query.get("scenario") or [""])[0] or None
        return _json_svar(200, app.fragor.tidsserie(delar[0], scenario))
    if (
        verb == "GET"
        and len(delar) == 4
        and delar[1] == "tidssteg"
        and delar[3].endswith(".png")
    ):
        raw_idx = delar[3].removesuffix(".png")
        if not raw_idx.isdigit():
            raise FlodenWebbFel(f"Ogiltigt tidsstegsindex: {raw_idx!r}.", status_kod=400)
        png = app.fragor.tidssteg_png(delar[0], delar[2], int(raw_idx))
        return _binart_svar(200, png, "image/png")
    if verb == "GET" and len(delar) == 2 and delar[1] == "marksiffror":
        return _json_svar(
            200, app.projekt.marksiffror_for(delar[0], (query.get("lager") or [""])[0])
        )
    if verb == "GET" and len(delar) == 2 and delar[1] == "avlasning":
        try:
            e = float((query.get("e") or [""])[0])
            n = float((query.get("n") or [""])[0])
        except ValueError as exc:
            raise FlodenWebbFel("Parametrarna e och n måste vara tal.", status_kod=400) from exc
        if not (math.isfinite(e) and math.isfinite(n)):
            raise FlodenWebbFel("Parametrarna e och n måste vara ändliga.", status_kod=400)
        lager = (query.get("lager") or [""])[0]
        return _json_svar(200, app.fragor.avlasning(delar[0], lager, e, n))
    if verb == "GET" and len(delar) == 3 and delar[1] == "lager" and delar[2].endswith(".png"):
        png = app.fragor.lager_png(delar[0], delar[2].removesuffix(".png"))
        return _binart_svar(200, png, "image/png")
    if verb == "GET" and len(delar) == 4 and delar[1] == "vektor":

        def _tal(namn: str) -> float | None:
            raa = (query.get(namn) or [""])[0]
            if raa == "":
                return None
            try:
                val = float(raa)
            except (ValueError, OverflowError) as exc:
                raise FlodenWebbFel(
                    f"Parametern {namn} måste vara ett tal.", status_kod=400
                ) from exc
            if not math.isfinite(val):
                raise FlodenWebbFel(
                    f"Parametern {namn} måste vara ett ändligt tal.", status_kod=400
                )
            return val

        return _json_svar(
            200,
            app.fragor.vektor(
                delar[0],
                delar[2],
                delar[3].removesuffix(".json"),
                min_yta_m2=_tal("min_yta_m2"),
                min_volym_m3=_tal("min_volym_m3"),
                min_djup_m=_tal("min_djup_m"),
            ),
        )
    if verb == "GET" and len(delar) == 2 and delar[1] == "sanka":
        try:
            e = float((query.get("e") or [""])[0])
            n = float((query.get("n") or [""])[0])
        except ValueError as exc:
            raise FlodenWebbFel("Parametrarna e och n måste vara tal.", status_kod=400) from exc
        if not (math.isfinite(e) and math.isfinite(n)):
            raise FlodenWebbFel("Parametrarna e och n måste vara ändliga.", status_kod=400)
        return _json_svar(
            200, app.fragor.sanka(delar[0], e, n, (query.get("scenario") or [""])[0] or None)
        )
    if verb == "GET" and len(delar) >= 3 and delar[1] == "fil":
        innehall, typ = app.fragor.fil(delar[0], "/".join(delar[2:]))
        return _binart_svar(200, innehall, typ)
    if verb == "GET" and len(delar) >= 3 and delar[1] == "tabell":
        return _json_svar(200, app.fragor.tabell(delar[0], "/".join(delar[2:])))
    return _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})


def projekt_for_korning(app: FlodenApiApp, korning_id: str) -> str | None:
    """Projektet en körning hör till, eller None (testsvit, äldre körningar).

    Körningens eget `projekt_id` (`korning.json`) gäller först. Demokörningarna som
    `demo.json` pekar ut hör till demokvarteret. Annat finns inte att gå på: K0-manifestet
    (`run.json`) har ingen projektuppgift, och registrets projekt har inga körningar än."""
    k = app.fragor.korning_eller_none(korning_id)
    if k is not None and k.projekt_id:
        return k.projekt_id
    demo = app.fragor.demo()
    if demo.get("finns"):
        for post in demo.get("delar", {}).values():
            if isinstance(post, Mapping) and post.get("korning_id") == korning_id:
                return PROJEKT_ID_DEMO
    return None


def korningsunderlag(app: FlodenApiApp, korning_id: str) -> dict[str, Any]:
    """Vad en körning är för slags underlag (K48, additivt).

    `slag` är `forslag` (körd för ett ritat förslag; `scenario` har då `slug` och `namn` när
    kopplingen finns kvar), `lage_idag` (befintligt läge utan förslag, U5a; projektets egen
    körning), `egen` (annan körning i projektet, till exempel via MCP), `demo`
    (demokörningen som följer med projektet, inget eget förslag) eller `okand`."""
    k = app.fragor.korning_eller_none(korning_id)
    projekt = app.projekt_for_korning(korning_id)
    if k is None or projekt is None:
        return {"slag": "okand", "scenario": None}
    sc = app.kartverktyg.scenarier_per_korning(projekt).get(korning_id)
    if sc is not None:
        return {"slag": "forslag", "scenario": sc}
    if str(k.fraga_id).startswith(LAGE_IDAG_PREFIX):
        return {"slag": "lage_idag", "scenario": None}
    if str(k.fraga_id).startswith("rita-"):
        return {"slag": "forslag", "scenario": None}
    if not k.projekt_id:
        return {"slag": "demo", "scenario": None}
    return {"slag": "egen", "scenario": None}


def konto_far_se_korning(app: FlodenApiApp, konto_id: str | None, korning_id: str) -> bool:
    """Får kontot läsa körningen? Inloggning av: alltid. På: minst `lasare` i körningens
    projekt (demokvarteret följer `demoprojekt_roll`); körning utan projekt bara för
    superadmin; utan konto aldrig. Samma regel för webben och MCP-verktygen."""
    if not app.konto.aktiv:
        return True
    if konto_id is None:
        return False
    projekt_id = app.projekt_for_korning(korning_id)
    if projekt_id is None:
        return app.konto.ar_superadmin(konto_id)
    return app.konto.har_roll(konto_id, projekt_id, "lasare")


def korningar_for_konto(app: FlodenApiApp, konto_id: str | None) -> dict[str, Any]:
    """`GET /api/korningar` och MCP `korningar_lista`: bara körningar kontot får se."""
    alla = app.fragor.lista_korningar()
    if not app.konto.aktiv:
        return alla
    return {
        "korningar": [
            k for k in alla["korningar"] if app.konto_far_se_korning(konto_id, k["korning_id"])
        ]
    }


def projekt_lista_for(
    app: FlodenApiApp, konto_id: str | None, arkiverade: bool = False
) -> dict[str, Any]:
    """Projekten ett konto har tillgång till (`GET /api/projekt` och MCP `projekt_lista`).

    Inloggning av (lokalt): demokvarteret om det är byggt, som förut. Inloggning på:
    demokvarteret (om `demoprojekt_roll` inte är `av`) och projekten där kontot har en
    effektiv roll (uttrycklig, eller ur organisationsrollen: `Register.effektiv_projektroll`,
    fältet `kalla` säger vilket); inget annat, och ingenting alls utan konto. Projekt ur
    registret har ännu inga beräkningar (`finns` är falskt) tills de kopplas till körningar."""
    demo: list[dict[str, Any]] = app.projekt.lista()["projekt"]
    if not app.konto.aktiv:
        return {"projekt": demo}
    if konto_id is None:
        return {"projekt": []}
    demo_roll = app.konto.demoroll()
    ut: list[dict[str, Any]] = (
        [{**p, "roll": demo_roll, "finns": True} for p in demo]
        if demo_roll and not arkiverade
        else []
    )
    for p in app.konto.projekt_for_konto(konto_id, arkiverade):
        ut.append(
            {
                "id": p["id"],
                "namn": p["namn"],
                "undertitel": "Projekt",
                "paahittat": False,
                "beskrivning": "",
                "roll": p["roll"],
                "kalla": p["kalla"],
                "organisation_synlig": p["organisation_synlig"],
                "arkiverad": p["arkiverad"],
                "finns": False,
            }
        )
    return {"projekt": ut}


def _projekt_svar_for_konto(
    app: FlodenApiApp, sokvag: str, konto_id: str, arkiverade: bool = False
) -> tuple[int, list[tuple[str, str]], bytes] | None:
    """`GET /api/projekt` (kontots projekt) och `GET /api/projekt/<id>` för ett projekt ur
    registret. Demokvarteret och allt annat lämnas åt `hantera_forfragan` (None)."""
    delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d]
    if delar[:2] != ["api", "projekt"] or len(delar) > 3:
        return None
    if len(delar) == 2:
        svar = app.projekt_lista_for(konto_id, arkiverade)
    else:
        lista = [
            *app.projekt_lista_for(konto_id)["projekt"],
            *app.projekt_lista_for(konto_id, True)["projekt"],
        ]
        rad = next((p for p in lista if p["id"] == delar[2]), None)
        if rad is None or rad.get("finns"):
            return None
        svar = {**rad, "beskrivning": "Projektet har inga beräkningar än."}
    status, headers, kropp = _json_svar(200, svar)
    ut = [(k, v) for k, v in headers.items() if not k.lower().startswith("access-control-")]
    return status, ut, kropp


def _hantera_projektflytt_http(
    app: FlodenApiApp, projekt_id: str, konto_id: str, las_kropp: Callable[[], bytes]
) -> tuple[int, list[tuple[str, str]], bytes]:
    """`POST /api/projekt/<id>/flytta` med inloggad aktör registrerad i `flyttlogg`."""
    try:
        svar = app.flytta_projekt_endpoint(projekt_id, las_kropp(), utford_av=konto_id)
        return _utan_cors(_json_svar(200, svar))
    except FlodenWebbFel as exc:
        return _utan_cors(
            _json_svar(exc.status_kod, {"fel": str(exc), "status": exc.status_kod})
        )


def _las_projekt_geografi_ref(mapp: Path | None) -> str | None:
    if mapp is None:
        return None
    try:
        data = json.loads((mapp / "projekt.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ref = data.get("geografi") if isinstance(data, Mapping) else None
    return str(ref).strip() if isinstance(ref, str) and ref.strip() else None


def projekt_installningar_lokalt(app: FlodenApiApp, projekt_id: str) -> dict[str, Any]:
    """`GET /api/projekt/<id>/installningar` i lokalt läge utan inloggning."""
    mapp = hitta_projektmapp(app.projektmapp, projekt_id, tillat_projektid=True)
    if mapp is None:
        raise FlodenWebbFel(f"Okänt projekt '{projekt_id}'.", status_kod=404)
    namn = projekt_id
    skapad_ts = 0
    try:
        pdata = json.loads((mapp / "projekt.json").read_text(encoding="utf-8"))
        if isinstance(pdata, Mapping):
            raw_namn = pdata.get("namn")
            if isinstance(raw_namn, str) and raw_namn.strip():
                namn = raw_namn.strip()
        skapad_ts = int((mapp / "projekt.json").stat().st_mtime)
    except (OSError, ValueError):
        pass
    return {
        "projekt_id": projekt_id,
        "projekt": {
            "id": projekt_id,
            "namn": namn,
            "organisation_id": "",
            "organisation": "Lokalt läge",
            "organisation_synlig": False,
            "arkiverad": False,
            "skapad": skapad_ts,
        },
        "din_roll": "utredare",
        "din_roll_kalla": "lokalt",
        "ar_agare": True,
        "far_andra": False,
        "far_andra_delning": False,
        "far_arkivera_radera": False,
        "roller": ["lasare", "utredare"],
        "medlemmar": [],
        "inbjudningar": [],
        "geografi": _las_projekt_geografi_ref(mapp),
        "nyare_tillaggs_geografi": hitta_nyare_tillaggs_geografi(mapp, app.geomapp),
    }


def _hantera_projektinstallning_las(
    app: FlodenApiApp, projekt_id: str, konto_id: str
) -> tuple[int, list[tuple[str, str]], bytes]:
    """`GET /api/projekt/<id>/installningar` (`nyare_tillaggs_geografi` bara för utredare+)."""
    from konto.register import BehorighetFel, RegisterFel

    reg = app.konto.register
    if not app.konto.aktiv or reg is None:
        return _utan_cors(
            _json_svar(
                403,
                {"fel": "Projektinställningar kräver inloggning.", "status": 403},
            )
        )
    try:
        svar = reg.projektinstallningar(konto_id, projekt_id)
    except (BehorighetFel, RegisterFel):
        return _utan_cors(_json_svar(404, {"fel": "Okänt projekt", "status": 404}))

    far_flytta = bool(
        app.konto.har_roll(konto_id, projekt_id, "utredare")
        or app.konto.ar_superadmin(konto_id)
    )
    if far_flytta:
        mapp = hitta_projektmapp(app.projektmapp, projekt_id, tillat_projektid=False)
        svar["geografi"] = _las_projekt_geografi_ref(mapp)
        svar["nyare_tillaggs_geografi"] = (
            hitta_nyare_tillaggs_geografi(mapp, app.geomapp) if mapp is not None else None
        )
    return _utan_cors(_json_svar(200, svar))


def _hantera_projektinstallning(
    app: FlodenApiApp, inst: tuple[str, str], konto_id: str, las_kropp: Callable[[], bytes]
) -> tuple[int, list[tuple[str, str]], bytes]:
    """`GET /api/projekt/<id>/installningar`, `PUT .../namn` och `POST .../radera`."""
    projekt_id, atgard = inst
    if atgard == "installningar":
        return _hantera_projektinstallning_las(app, projekt_id, konto_id)
    try:
        try:
            payload = json.loads(las_kropp().decode("utf-8") or "null")
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise FlodenWebbFel("Kroppen ska vara JSON.", status_kod=400) from exc
        if not isinstance(payload, Mapping):
            raise FlodenWebbFel("Kroppen ska vara ett JSON-objekt.", status_kod=400)
        tjanst = app.projekt_installningar
        svar = (
            tjanst.byt_namn(konto_id, projekt_id, payload)
            if atgard == "namn"
            else tjanst.radera(konto_id, projekt_id, payload)
        )
        return _utan_cors(_json_svar(200, svar))
    except FlodenWebbFel as exc:
        svar_fel = {"fel": str(exc), "status": exc.status_kod}
        return _utan_cors(_json_svar(exc.status_kod, svar_fel))


def _hantera_skapa_projekt(
    app: FlodenApiApp, verb: str, sokvag: str, kontroll: Any, las_kropp: Callable[[], bytes]
) -> tuple[int, list[tuple[str, str]], bytes] | None:
    """`GET /api/geografier` och `POST /api/projekt` (rollerna avgör vem som får)."""
    ren = sokvag.rstrip("/") or "/"
    traff = (verb == "GET" and ren == "/api/geografier") or (
        verb == "POST" and ren == "/api/projekt"
    )
    if not traff:
        return None
    try:
        if not app.konto.aktiv or kontroll.inloggad is None:
            return _utan_cors(
                _json_svar(
                    403,
                    {
                        "fel": "Att skapa projekt kräver inloggning (lokalt: floden projekt skapa).",  # noqa: E501
                        "status": 403,
                    },
                )
            )
        konto_id = kontroll.inloggad.konto_id
        if verb == "GET":
            return _utan_cors(_json_svar(200, app.projekt_skapa.geografier(konto_id)))
        try:
            payload = json.loads(las_kropp().decode("utf-8") or "null")
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise FlodenWebbFel("Kroppen ska vara JSON.", status_kod=400) from exc
        if not isinstance(payload, Mapping):
            raise FlodenWebbFel("Kroppen ska vara ett JSON-objekt.", status_kod=400)
        return _utan_cors(_json_svar(201, app.projekt_skapa.skapa(konto_id, payload)))
    except FlodenWebbFel as exc:
        svar = {"fel": str(exc), "status": exc.status_kod}
        return _utan_cors(_json_svar(exc.status_kod, svar))


def _projekt_for_analys(
    app: FlodenApiApp,
    verb: str,
    sokvag: str,
    kropp: bytes,
    query: Mapping[str, Sequence[str]] | None = None,
) -> str | None:
    """Projektet en analys (`POST/GET /api/analys/...`) gäller, om `omrade_id` är ett projekt.

    Analyserna har projektet i kroppen (eller query för `GET /api/analys/ekologi`), inte i
    sökvägen, så `_projekt_krav` når dem inte. Ogiltig kropp lämnas åt endpointen (400)."""
    ren = sokvag.rstrip("/") or "/"
    omrade_id: Any = None
    if verb == "GET" and ren in (
        "/api/analys/ekologi",
        "/api/analys/gyf",
        "/api/analys/varmestress",
        "/api/analys/luft_skiss",
    ):
        vals = (query or {}).get("omrade_id")
        if (vals is None or not vals) and ren == "/api/analys/luft_skiss":
            vals = (query or {}).get("projekt_id")
        omrade_id = vals[0] if vals else None
    elif verb == "POST" and ren in (
        "/api/analys/bifurkationer",
        "/api/analys/intervall",
        "/api/analys/svf-intervall",
        "/api/analys/ekologi",
        "/api/analys/gyf",
        "/api/analys/varmestress",
        "/api/analys/buller",
        "/api/analys/luft_skiss",
        *BERAKNINGS_SOKVAGAR,
    ):
        try:
            payload = json.loads(kropp.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return None
        if isinstance(payload, Mapping):
            omrade_id = payload.get("omrade_id")
            if (omrade_id is None or omrade_id == "") and ren in (
                "/api/analys/buller",
                "/api/analys/luft_skiss",
            ):
                omrade_id = payload.get("projekt_id")
        else:
            omrade_id = None
    else:
        return None
    if isinstance(omrade_id, str):
        omrade_ren = omrade_id.strip()
        if omrade_ren and (
            app.projekt.ar_projekt(omrade_ren) or app._registrerat_projekt(omrade_ren)
        ):
            return omrade_ren
    return None


def _registrerat_projekt(app: FlodenApiApp, projekt_id: str) -> bool:
    """Finns `projekt_id` i kontoregistret? (Då har det roller, det är inget öppet område.)"""
    register = app.konto.register
    return register is not None and bool(register.projekt_finns(projekt_id))
