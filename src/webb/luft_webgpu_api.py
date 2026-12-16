"""Webb-API för vind räknad i användarens webbläsare (WebGPU), KL3/v1.

Servern har inget grafikkort. När projektets vind är satt till `klient` räknar webbläsaren
LBM-loopen med samma WGSL-kärna som `luft.wgpu_lbm`, och servern gör resten (geometri,
efterbearbetning, vindkomfort, halter, rapport). Fyra anrop under `/api/projekt/<id>/luft/webgpu`:

1. `GET  …/luft/webgpu`: läget (`vind`, gränser, protokoll).
2. `POST …/luft/webgpu/vind` `{"vind": "klient" | "server"}`: var projektets vind räknas.
3. `POST …/luft/webgpu/plan` `{"ref": "<fråga>"}`: jobben som körningen av frågan behöver, ett
   per scenario och vindriktning, och vilka som redan är räknade. Jobben läggs i lagret.
4. `GET  …/luft/webgpu/jobb/<nyckel>`: jobbet (binärt, gzip) och
   `POST …/luft/webgpu/jobb/<nyckel>`: det räknade fältet (binärt, gzip). Servern kontrollerar
   fältet mot jobbet innan det sparas; det första godkända fältet per nyckel gäller.

Roller: läsa (GET) kräver `lasare`, allt annat `utredare` (`_projekt_krav`). Ett jobb lämnas bara
ut till projekt som har planerat det. Höjddata till webbläsaren för inloggad användare med
projektroll följer beslutet 2026-12-11 (K51) och 2026-12-16 (`docs/BESLUT.md`); MCP berörs inte.
"""

from __future__ import annotations

import json
import os
import threading
from typing import TYPE_CHECKING, Any, Final

from karna.analyslosare import LosarFel
from karna.geometri import GeometriFel
from luft.klientfalt import (
    BERAKNINGSPLATS_KLIENT,
    JOBBPROTOKOLL,
    KONTRAKT_KL3,
    Klientfaltlager,
    jobbnyckel,
    kontrollera_klientkorning,
    packa_upp_gzip,
)
from luft.typer import LuftFel
from luft.wgpu_lbm import forbered_lbm_jobb, shader_sha256
from webb.fel import FlodenWebbFel

if TYPE_CHECKING:
    from webb.api import FlodenApiApp

FORMAT_PLAN: Final[str] = "floden-luft-klientplan/v1"
STANDARD_MAX_KLIENT_CELLER: Final[int] = 4_000_000
FLODEN_MAX_LUFT_KLIENT_CELLER_ENV: Final[str] = "FLODEN_MAX_LUFT_KLIENT_CELLER"
BYTE_PER_CELL_FALT: Final[int] = 24
_HUVUD_MARGINAL_BYTES: Final[int] = 1024 * 1024
_PLAN_LAS = threading.Lock()
"""En plan i taget: varje jobb bygger tabeller för hela 3D-rutnätet i minnet."""


def max_klient_celler() -> int:
    """Största 3D-rutnät (celler per vindriktning) som får läggas ut till webbläsaren."""
    raw = os.environ.get(FLODEN_MAX_LUFT_KLIENT_CELLER_ENV, "").strip()
    if not raw:
        return STANDARD_MAX_KLIENT_CELLER
    try:
        n = int(raw)
    except ValueError as exc:
        raise ValueError(f"Ogiltigt värde i {FLODEN_MAX_LUFT_KLIENT_CELLER_ENV}={raw!r}.") from exc
    if n <= 0:
        raise ValueError(f"{FLODEN_MAX_LUFT_KLIENT_CELLER_ENV} måste vara > 0.")
    return n


def max_klientfalt_bytes() -> int:
    """Största uppladdning av ett vindfält (uppackad och packad): 24 byte per cell plus huvud."""
    return max_klient_celler() * BYTE_PER_CELL_FALT + _HUVUD_MARGINAL_BYTES


def ar_klientfalt_uppladdning(metod: str, sokvag: str) -> bool:
    """Sant för `POST /api/projekt/<id>/luft/webgpu/jobb/<nyckel>`, som får en större kropp."""
    delar = [d for d in sokvag.split("?", 1)[0].split("/") if d]
    return (
        metod == "POST"
        and len(delar) == 7
        and delar[:2] == ["api", "projekt"]
        and delar[3:6] == ["luft", "webgpu", "jobb"]
    )


def ar_klientplan(metod: str, sokvag: str) -> bool:
    """Sant för `POST /api/projekt/<id>/luft/webgpu/<plan|forbered>` (tung: bygger
    3D-rutnäten)."""
    delar = [d for d in sokvag.split("?", 1)[0].split("/") if d]
    return (
        metod == "POST"
        and len(delar) == 6
        and delar[:2] == ["api", "projekt"]
        and delar[3:5] == ["luft", "webgpu"]
        and delar[5] in ("plan", "forbered")
    )


def _validera_projekt(app: FlodenApiApp, projekt_id: str) -> str:
    from webb.buller_hjalp import _validera_projekt_finns  # noqa: PLC0415

    return _validera_projekt_finns(app.kartverktyg, app.projekt, projekt_id)


def _lager(app: FlodenApiApp) -> Klientfaltlager:
    return Klientfaltlager(app.kartverktyg.luft_klientfalt_mapp())


def _tolka_json(kropp: bytes) -> dict[str, Any]:
    try:
        data = json.loads(kropp.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}", status_kod=400) from exc
    if not isinstance(data, dict):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.", status_kod=400)
    return data


def lage(app: FlodenApiApp, projekt_id: str) -> dict[str, Any]:
    """`GET …/luft/webgpu`: var projektets vind räknas och vad webbläsaren behöver veta."""
    pid = _validera_projekt(app, projekt_id)
    return {
        "kontrakt": KONTRAKT_KL3,
        "protokoll": JOBBPROTOKOLL,
        "projekt": pid,
        "vind": app.kartverktyg.luft_vind(pid),
        "berakningsplats": BERAKNINGSPLATS_KLIENT,
        "shader_sha256": shader_sha256(),
        "max_celler": max_klient_celler(),
    }


def satt_vind(app: FlodenApiApp, projekt_id: str, kropp: bytes) -> dict[str, Any]:
    """`POST …/luft/webgpu/vind`: sätter `vind` till `klient` eller `server` för projektet."""
    pid = _validera_projekt(app, projekt_id)
    app.kartverktyg.satt_luft_vind(pid, str(_tolka_json(kropp).get("vind", "")))
    return lage(app, pid)


def _geometrinyckel(j: Any) -> str:
    """Jobb med samma rutor och samma vindparametrar delar vindfält (vindkomfort och halt)."""
    from karna.luft_losare import _GEMENSAMMA  # noqa: PLC0415

    return json.dumps(
        {
            "rutor": sorted([r.ruta_id, r.hash] for r in j.scenario.rutor),
            "parametrar": {k: j.parametrar.get(k) for k in sorted(_GEMENSAMMA)},
        },
        sort_keys=True,
        ensure_ascii=False,
    )


def planera(app: FlodenApiApp, projekt_id: str, kropp: bytes) -> dict[str, Any]:
    """`POST …/luft/webgpu/plan`: lägger upp jobben för frågan `ref` och svarar vilka som återstår.

    Samma uppställning som lösaren gör (`karna.luft_losare.luft_uppstallning` på frågans
    materialiserade scenarier), så att nycklarna blir de som körningen sedan frågar efter.
    """
    pid = _validera_projekt(app, projekt_id)
    ref = _tolka_json(kropp).get("ref")
    if not isinstance(ref, str) or not ref.strip():
        raise FlodenWebbFel("Fältet 'ref' (frågan som ska köras) saknas.", status_kod=400)
    return _plansvar(pid, [ref], _planera_ref(app, pid, ref))


def _plansvar(pid: str, refs: list[str], lista: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "format": FORMAT_PLAN,
        "kontrakt": KONTRAKT_KL3,
        "protokoll": JOBBPROTOKOLL,
        "projekt": pid,
        "ref": refs[0] if len(refs) == 1 else None,
        "refs": refs,
        "shader_sha256": shader_sha256(),
        "jobb": lista,
        "antal": len(lista),
        "aterstar": sum(1 for p in lista if not p["klar"]),
    }


def forbered(app: FlodenApiApp, projekt_id: str, kropp: bytes) -> dict[str, Any]:
    """`POST …/luft/webgpu/forbered`: skriver luftfrågan för ett förslag (`slug`) eller läget
    idag (utan `slug`) precis som körningen gör, och svarar med planen för vindfälten.

    Webben anropar den före `kor` när projektets vind räknas i webbläsaren, räknar det som
    återstår och startar sedan körningen som vanligt. Inget startas här.
    """
    pid = _validera_projekt(app, projekt_id)
    data = _tolka_json(kropp)
    valda_ra = data.get("analyser")
    if not isinstance(valda_ra, list) or not all(isinstance(v, str) for v in valda_ra):
        raise FlodenWebbFel("Fältet 'analyser' måste vara en lista med analysnamn.", status_kod=400)
    valda = [v for v in valda_ra if v.startswith("luft.")]
    slug = data.get("slug")
    if slug is not None and (not isinstance(slug, str) or not slug.strip()):
        raise FlodenWebbFel("Fältet 'slug' måste vara ett scenarionamn.", status_kod=400)
    kv = app.kartverktyg
    vind = kv.luft_vind(pid)
    if not valda or vind != "klient":
        return {**_plansvar(pid, [], []), "vind": vind}
    poster = (
        kv._skriv_fragor(pid, slug, valda)  # noqa: SLF001
        if isinstance(slug, str)
        else kv._skriv_lage_fragor(pid, valda)  # noqa: SLF001
    )
    refs = [str(p["ref"]) for p in poster]
    jobb: dict[str, dict[str, Any]] = {}
    for ref in refs:
        for post in _planera_ref(app, pid, ref):
            jobb.setdefault(post["nyckel"], post)
    return {**_plansvar(pid, refs, list(jobb.values())), "vind": vind}


def _planera_ref(app: FlodenApiApp, pid: str, ref: str) -> list[dict[str, Any]]:
    from karna.luft_losare import luft_uppstallning  # noqa: PLC0415
    from luft.kedja import voxelisera_for_riktning  # noqa: PLC0415
    from webb.kartverktyg import LUFT_LOSARE_MED_VIND  # noqa: PLC0415

    fil = app.fragor.fragefil_eller_none(ref)
    if fil is None:
        raise FlodenWebbFel(f"Okänd fråga '{ref}'.", status_kod=404)
    if app.konto.aktiv and app.projekt_for_fraga(ref, fil) != pid:
        # Frågan hör till ett annat projekt: svara som om den inte fanns.
        raise FlodenWebbFel(f"Okänd fråga '{ref}'.", status_kod=404)
    _, fraga = app.fragor._las(ref)  # noqa: SLF001
    plan = app.fragor._planera(fraga)  # noqa: SLF001
    lager = _lager(app)
    grans = max_klient_celler()
    jobb_ut: dict[str, dict[str, Any]] = {}
    sedda: dict[str, list[str]] = {}
    with _PLAN_LAS:
        for j in plan.jobb:
            if j.losare.namn not in LUFT_LOSARE_MED_VIND:
                continue
            if j.parametrar.get("backend") != "klient":
                continue
            gn = _geometrinyckel(j)
            if gn in sedda:
                for nyckel in sedda[gn]:
                    if j.scenario.id not in jobb_ut[nyckel]["scenarier"]:
                        jobb_ut[nyckel]["scenarier"].append(j.scenario.id)
                continue
            sedda[gn] = []
            try:
                geom, riktningar, inflode, param = luft_uppstallning(
                    [r.mapp for r in j.scenario.rutor], j.parametrar
                )
                kontrollera_klientkorning(inflode, param)
                for r in riktningar:
                    grid = voxelisera_for_riktning(geom.spec, float(r))
                    nx, ny, nz = grid.form
                    if nx * ny * nz > grans:
                        raise FlodenWebbFel(
                            f"Vindriktning {r:g}°: 3D-rutnätet har {nx * ny * nz} celler "
                            f"({nx} × {ny} × {nz}), över gränsen {grans} för beräkning i "
                            "webbläsaren. Välj större celler (dx_m) eller ett mindre område.",
                            status_kod=422,
                        )
                    lbm = forbered_lbm_jobb(grid, inflode, param)
                    nyckel = jobbnyckel(lbm)
                    lager.spara_jobb(
                        lbm,
                        nyckel,
                        {
                            "projekt": [pid],
                            "riktning_grad": float(r),
                            "nx": nx,
                            "ny": ny,
                            "nz": nz,
                            "dx_m": float(grid.dx_m),
                            "steg": lbm.n_steg,
                        },
                    )
                    sedda[gn].append(nyckel)
                    post = jobb_ut.setdefault(
                        nyckel,
                        {
                            "nyckel": nyckel,
                            "riktning_grad": float(r),
                            "nx": nx,
                            "ny": ny,
                            "nz": nz,
                            "dx_m": float(grid.dx_m),
                            "celler": nx * ny * nz,
                            "luftceller": lbm.n_luft,
                            "steg": lbm.n_steg,
                            "scenarier": [],
                            "klar": lager.har_falt(nyckel),
                        },
                    )
                    if j.scenario.id not in post["scenarier"]:
                        post["scenarier"].append(j.scenario.id)
                    del lbm, grid
            except (GeometriFel, LuftFel, LosarFel) as exc:
                raise FlodenWebbFel(str(exc), status_kod=422) from exc
    return list(jobb_ut.values())


def _jobb_for_projekt(app: FlodenApiApp, pid: str, nyckel: str) -> Klientfaltlager:
    """Lagret, efter kontroll att jobbet finns och att projektet har planerat det."""
    lager = _lager(app)
    try:
        if lager.har_jobb(nyckel) and pid in lager.las_beskrivning(nyckel).get("projekt", []):
            return lager
    except LuftFel:
        pass
    # Samma svar för okänd nyckel och annat projekts jobb: en nyckel ska inte gå att pröva.
    raise FlodenWebbFel("Okänt jobb.", status_kod=404)


def hamta_jobb(app: FlodenApiApp, projekt_id: str, nyckel: str) -> bytes:
    """`GET …/luft/webgpu/jobb/<nyckel>`: jobbet som gzip (skickas med `Content-Encoding: gzip`)."""
    pid = _validera_projekt(app, projekt_id)
    return _jobb_for_projekt(app, pid, nyckel).jobb_gzip(nyckel)


def ta_emot_falt(app: FlodenApiApp, projekt_id: str, nyckel: str, kropp: bytes) -> dict[str, Any]:
    """`POST …/luft/webgpu/jobb/<nyckel>`: kontrollerar och sparar det uppladdade fältet."""
    pid = _validera_projekt(app, projekt_id)
    lager = _jobb_for_projekt(app, pid, nyckel)
    if not kropp:
        raise FlodenWebbFel("Uppladdningen är tom.", status_kod=400)
    try:
        data = packa_upp_gzip(kropp, max_klientfalt_bytes()) if kropp[:2] == b"\x1f\x8b" else kropp
        meta = lager.spara_falt(nyckel, data)
    except LuftFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=422) from exc
    return {
        "kontrakt": KONTRAKT_KL3,
        "nyckel": nyckel,
        "klar": True,
        "fanns": bool(meta.get("fanns")),
        "sha256": meta.get("sha256"),
        "mlups": meta.get("mlups"),
        "tid_s": meta.get("tid_s"),
        "max_mach": meta.get("max_mach"),
    }


def hantera(
    app: FlodenApiApp,
    verb: str,
    projekt_id: str,
    rest: list[str],
    kropp: bytes,
) -> tuple[str, Any] | None:
    """Fördelar `/api/projekt/<id>/luft/webgpu/<rest…>`. Svar: `("json", dict)` eller
    `("gzip", bytes)`; `None` för okänd sökväg."""
    if verb == "GET" and not rest:
        return "json", lage(app, projekt_id)
    if verb == "POST" and rest == ["vind"]:
        return "json", satt_vind(app, projekt_id, kropp)
    if verb == "POST" and rest == ["plan"]:
        return "json", planera(app, projekt_id, kropp)
    if verb == "POST" and rest == ["forbered"]:
        return "json", forbered(app, projekt_id, kropp)
    if len(rest) == 2 and rest[0] == "jobb":
        if verb == "GET":
            return "gzip", hamta_jobb(app, projekt_id, rest[1])
        if verb == "POST":
            return "json", ta_emot_falt(app, projekt_id, rest[1], kropp)
    return None
