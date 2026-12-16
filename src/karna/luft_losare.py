# ruff: noqa: E501
"""Luftlösare för kärnan (K21) som räknar på K1 v2-rutor: `luft.vindkomfort` och `luft.halt`.

Licensgräns: den här filen ligger i kärnan (GPL v3) och importerar luftdelen (MIT, `src/luft/`),
inte
tvärtom, så luftpaketet saknar `floden_losare.py` (och beroende på `karna`). Lösarna registreras via
`karna.inbyggda`. Luftimporterna sker i `kor()` så att `floden fraga losare` inte laddar scipy i
onödan.

Geometrin kommer ur K1 v2 via `karna.geometri.luftgeometri` (terräng, byggnader, vegetation,
markslag), efter att kärnan har tillämpat K9-scenariot (`byggnad_ny`, `byggnad_hojd`, ...) på
rutorna.

Påverkansradie: `None` (globalt jobb över alla rutor i scenariot). Det finns inget konservativt
mått:
vindfältet kring en byggnad beror på hela rutnätet (tryckprojektionen är global, kölvattnet når ett
tiotal byggnadshöjder nedströms i alla vindriktningar som ingår i statistiken), och halten i en cell
beror på alla källor uppströms. Något mindre än hela scenariot vore ett antagande som inte kan
visas, så jobbet är globalt (se `docs/ANSLUTA_LOSARE.md`: "är du osäker, välj None"). Före/efter
jämförs med `[[jamforelser]]` på GeoTIFF-utdata.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

import numpy as np

from karna.analyslosare import Analyslosare, LosarFel, LosarKontext, LosarUtdata

_GEMENSAMMA = {
    "dx_m",
    "raster_cell_m",
    "riktningar",
    "hojd_doman_m",
    "buffert_uppstroms_m",
    "buffert_nedstroms_m",
    "buffert_sidor_m",
    "omsampling",
    "vegetation",
    "u_ref_m_s",
    "z_ref_m",
    "z0_m",
    "genomstromningar",
    "vaggmodell",
    "z0_vagg_m",
    "backend",
    "metod",
    "klientfalt",
}


def _tal(
    p: Mapping[str, Any],
    namn: str,
    standard: float,
    *,
    over: float | None = None,
    minst: float | None = None,
) -> float:
    v = p.get(namn, standard)
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise LosarFel(f"Parametern '{namn}' måste vara ett ändligt tal, fick {v!r}.")
    try:
        fv = float(v)
    except OverflowError as exc:
        raise LosarFel(f"Parametern '{namn}' måste vara ett ändligt tal, fick {v!r}.") from exc
    if not math.isfinite(fv):
        raise LosarFel(f"Parametern '{namn}' måste vara ett ändligt tal, fick {v!r}.")
    if over is not None and fv <= over:
        raise LosarFel(f"Parametern '{namn}' måste vara > {over}, fick {v}.")
    if minst is not None and fv < minst:
        raise LosarFel(f"Parametern '{namn}' måste vara >= {minst}, fick {v}.")
    return fv


def _valfritt_tal(p: Mapping[str, Any], namn: str) -> float | None:
    if p.get(namn) is None:
        return None
    return _tal(p, namn, 0.0, over=0.0)


def _gemensamma(p: Mapping[str, Any]) -> dict[str, Any]:
    ri = p.get("riktningar", 4)
    if isinstance(ri, bool) or not isinstance(ri, int | float):
        raise LosarFel(f"Parametern 'riktningar' måste vara ett heltal, fick {ri!r}.")
    try:
        ri_f = float(ri)
    except OverflowError as exc:
        raise LosarFel(f"Parametern 'riktningar' måste vara ett heltal, fick {ri!r}.") from exc
    if not math.isfinite(ri_f) or not ri_f.is_integer():
        raise LosarFel(f"Parametern 'riktningar' måste vara ett heltal, fick {ri!r}.")
    if not 1 <= int(ri_f) <= 72:
        raise LosarFel(f"Parametern 'riktningar' måste vara 1-72, fick {ri}.")
    oms = p.get("omsampling", "medel")
    if oms not in ("medel", "max"):
        raise LosarFel(f"omsampling måste vara 'medel' eller 'max', fick {oms!r}.")
    veg = p.get("vegetation", False)
    if not isinstance(veg, bool):
        raise LosarFel(f"vegetation måste vara true/false, fick {veg!r}.")
    vagg = p.get("vaggmodell", "ingen")
    if vagg not in ("ingen", "loglag"):
        raise LosarFel(f"vaggmodell måste vara 'ingen' eller 'loglag', fick {vagg!r}.")
    backend = p.get("backend", "numpy")
    if backend not in ("numpy", "cupy", "wgpu", "auto", "klient"):
        raise LosarFel(
            f"backend måste vara 'numpy', 'cupy', 'wgpu', 'auto' eller 'klient', fick {backend!r}."
        )
    metod = p.get("metod", "lbm")
    if metod not in ("lbm", "snabbvind"):
        raise LosarFel(f"metod måste vara 'lbm' eller 'snabbvind', fick {metod!r}.")
    # backend = "klient": vinden är räknad i användarens webbläsare (WebGPU) och läses ur
    # mappen `klientfalt` (KL3/v1, `luft.klientfalt`). Mappen ingår i parametrarna så att
    # körningens manifest visar var fälten kom ifrån.
    klientfalt = p.get("klientfalt")
    if backend == "klient":
        if metod != "lbm":
            raise LosarFel("backend='klient' gäller bara metod='lbm'.")
        if not isinstance(klientfalt, str) or not klientfalt.strip():
            raise LosarFel("backend='klient' kräver parametern 'klientfalt' (mapp med vindfält).")
    elif klientfalt is not None:
        raise LosarFel("Parametern 'klientfalt' får bara anges med backend='klient'.")
    dx = _tal(p, "dx_m", 4.0, over=0.0)
    return {
        "dx_m": dx,
        "raster_cell_m": _valfritt_tal(p, "raster_cell_m"),
        "riktningar": int(ri),
        "hojd_doman_m": _valfritt_tal(p, "hojd_doman_m"),
        "buffert_uppstroms_m": _tal(p, "buffert_uppstroms_m", 80.0, minst=0.0),
        "buffert_nedstroms_m": _tal(p, "buffert_nedstroms_m", 160.0, minst=0.0),
        "buffert_sidor_m": _tal(p, "buffert_sidor_m", 60.0, minst=0.0),
        "omsampling": oms,
        "vegetation": veg,
        "u_ref_m_s": _tal(p, "u_ref_m_s", 5.0, over=0.0),
        "z_ref_m": _tal(p, "z_ref_m", 10.0, over=0.0),
        "z0_m": _tal(p, "z0_m", 0.5, over=0.0),
        "genomstromningar": _tal(p, "genomstromningar", 2.0, over=0.0),
        "vaggmodell": vagg,
        "z0_vagg_m": _valfritt_tal(p, "z0_vagg_m"),
        "backend": backend,
        "metod": metod,
        **({"klientfalt": str(klientfalt)} if backend == "klient" else {}),
    }


def _kontrollera_okanda(p: Mapping[str, Any], tillatna: set[str], namn: str) -> None:
    okanda = sorted(set(p) - tillatna)
    if okanda:
        raise LosarFel(f"{namn}: okända parametrar {okanda}. Tillåtna: {sorted(tillatna)}.")


def luft_uppstallning(
    rutmappar: Sequence[Path], p: Mapping[str, Any]
) -> tuple[Any, list[float], Any, Any]:
    """K1 v2-rutor och validerade parametrar → (LuftGeometri, riktningar, Inflode, LbmParametrar).

    Gemensam för lösarna här och för servern när den lägger upp jobb till webbläsaren
    (`webb.luft_webgpu_api`): samma uppställning ger samma jobbnycklar.
    """
    from karna.geometri.luftgeometri import luft_geometri
    from luft.lbm import LbmParametrar
    from luft.typer import Inflode

    geom = luft_geometri(
        list(rutmappar),
        dx_m=float(p["dx_m"]),
        raster_cell_m=p["raster_cell_m"],
        hojd_doman_m=p["hojd_doman_m"],
        buffert_uppstroms_m=float(p["buffert_uppstroms_m"]),
        buffert_nedstroms_m=float(p["buffert_nedstroms_m"]),
        buffert_sidor_m=float(p["buffert_sidor_m"]),
        omsampling=p["omsampling"],
        vegetation=bool(p["vegetation"]),
    )
    z0_vagg = p["z0_vagg_m"]
    if p["vaggmodell"] == "loglag" and z0_vagg is None:
        if geom.z0_markyta_m is None:
            raise LosarFel(
                "vaggmodell='loglag' men markytans z0 kan inte räknas (inga markceller)."
            )
        z0_vagg = geom.z0_markyta_m
    g = float(p["genomstromningar"])
    param = LbmParametrar(
        upprampning_genomstromningar=g,
        medel_genomstromningar=g,
        vaggmodell=str(p["vaggmodell"]),
        z0_vagg_m=None if z0_vagg is None else float(z0_vagg),
    )
    n = int(p["riktningar"])
    riktningar = [i * 360.0 / n for i in range(n)]
    inflode = Inflode(float(p["u_ref_m_s"]), float(p["z_ref_m"]), float(p["z0_m"]))
    return geom, riktningar, inflode, param


def _bygg_bibliotek(k: LosarKontext) -> tuple[Any, Any, list[str]]:
    """K1 v2-rutorna → luftgeometri → vindbibliotek (LES per riktning). Returnerar
    (LuftGeometri, Vindbibliotek, varningar)."""
    from karna.geometri import GeometriFel
    from luft.kedja import bygg_vindbibliotek
    from luft.klientfalt import Klientfaltlager
    from luft.typer import LuftFel

    p = k.parametrar
    try:
        geom, riktningar, inflode, param = luft_uppstallning(
            [r.mapp for r in k.scenario.rutor], p
        )
        bib = bygg_vindbibliotek(
            geom.spec,
            riktningar,
            inflode,
            param,
            backend=str(p["backend"]),
            metod=str(p["metod"]),
            klientfalt=Klientfaltlager(str(p["klientfalt"])) if p["backend"] == "klient" else None,
        )
    except (GeometriFel, LuftFel) as exc:
        raise LosarFel(str(exc)) from exc
    return geom, bib, list(geom.varningar) + _klient_varningar(bib)


def _klient_varningar(bib: Any) -> list[str]:
    """En rad till körningens varningar (och därmed rapportens underlag) när vinden är räknad
    i användarens webbläsare. Beslut 2026-12-16: tillåtet under utvecklingsskedet, men ska synas."""
    poster = _klient_matvarden(bib).get("klientfalt", [])
    if not poster:
        return []
    kort = sorted({str(p["gpu_adapter"]) for p in poster if p["gpu_adapter"]})
    return [
        "Vindfälten är räknade i användarens webbläsare (WebGPU, enkel precision"
        + (f", grafikkort: {', '.join(kort)}" if kort else "")
        + f") och uppladdade till servern (KL3/v1), {len(poster)} vindriktning(ar). "
        "Servern har kontrollerat fältens storlek, stabilitet och kontrollsumma men inte räknat om dem."
    ]


def _forsta_riktning_metadata(bib: Any) -> Mapping[str, Any]:
    for_riktn = getattr(bib, "for_riktning", None)
    riktningar = getattr(bib, "riktningar_grad", None)
    if not callable(for_riktn) or not riktningar:
        return {}
    try:
        falt = for_riktn(riktningar[0])
    except (IndexError, KeyError, TypeError, ValueError):
        return {}
    meta = getattr(falt, "metadata", None)
    return meta if isinstance(meta, Mapping) else {}


def _klient_matvarden(bib: Any) -> dict[str, Any]:
    """Beläggen för vindfält räknade i webbläsaren (KL3/v1): grafikkort och kontrollsumma per
    riktning. Tomt för andra backends."""
    for_riktn = getattr(bib, "for_riktning", None)
    riktningar = getattr(bib, "riktningar_grad", None)
    if not callable(for_riktn) or not riktningar:
        return {}
    poster: list[dict[str, Any]] = []
    for r in riktningar:
        try:
            meta = getattr(for_riktn(r), "metadata", None)
        except (IndexError, KeyError, TypeError, ValueError):
            continue
        if not isinstance(meta, Mapping) or meta.get("backend") != "klient":
            continue
        poster.append(
            {
                "riktning_grad": float(r),
                "nyckel": str(meta.get("klientfalt_nyckel", "")),
                "sha256": str(meta.get("klientfalt_sha256", "")),
                "gpu_adapter": str(meta.get("gpu_adapter", "")),
            }
        )
    return {"klientfalt": poster} if poster else {}


def _antal_luftceller(bib: Any) -> int:
    for_riktn = getattr(bib, "for_riktning", None)
    riktningar = getattr(bib, "riktningar_grad", None)
    if not callable(for_riktn) or not riktningar:
        return 0
    total = 0
    for r in riktningar:
        try:
            falt = for_riktn(r)
        except (IndexError, KeyError, TypeError, ValueError):
            continue
        grid = getattr(falt, "grid", None)
        luft = getattr(grid, "luft", None)
        if luft is not None:
            total += int(luft.sum())
    return total


class LuftVindkomfort(Analyslosare):
    """Vindkomfort och vindfara på gånghöjd (NEN 8100 / Lawson) på K1 v2-rutor."""

    namn: ClassVar[str] = "luft.vindkomfort"
    doman: ClassVar[str] = "luft"
    version: ClassVar[str] = "1"
    beskrivning: ClassVar[str] = (
        "Vindkomfort och vindfara på gånghöjd ur LES (LBM) på K1 v2-geometrin; "
        "väder som CSV (tid,vindriktning_grad,vindhastighet_m_s)."
    )
    indataroller: ClassVar[tuple[str, ...]] = ("vader",)
    utdataroller: ClassVar[tuple[str, ...]] = ("komfortklass", "faraklass", "forstarkning")

    def validera_parametrar(self, parametrar: Mapping[str, Any]) -> dict[str, Any]:
        _kontrollera_okanda(
            parametrar, _GEMENSAMMA | {"kriterium", "toppfaktor", "hojd_m"}, self.namn
        )
        ut = _gemensamma(parametrar)
        krit = parametrar.get("kriterium", "nen8100")
        if krit not in ("nen8100", "lawson-lddc"):
            raise LosarFel(f"kriterium måste vara 'nen8100' eller 'lawson-lddc', fick {krit!r}.")
        ut["kriterium"] = krit
        ut["toppfaktor"] = _valfritt_tal(parametrar, "toppfaktor")
        ut["hojd_m"] = _valfritt_tal(parametrar, "hojd_m")
        return ut

    def paverkansradie_m(self, parametrar: Mapping[str, Any]) -> float | None:
        return None  # globalt, se modulens docstring

    def kor(self, kontext: LosarKontext) -> LosarUtdata:
        from luft.export import skriv_geotiff_float
        from luft.typer import LuftFel
        from luft.vindbibliotek import Vaderserie
        from luft.vindkomfort import berakna_komfort

        p = kontext.parametrar
        geom, bib, varningar = _bygg_bibliotek(kontext)
        try:
            vader = Vaderserie.las_csv(kontext.indata["vader"])
            res = berakna_komfort(
                bib,
                vader,
                geom.mosaik.utbredning,
                geom.mosaik.cell_m,
                p["kriterium"],
                p["toppfaktor"],
                p["hojd_m"],
            )
            ut = kontext.utmapp
            forst = np.mean(np.stack(res.forstarkning_per_riktning, axis=0), axis=0)
            skriv_geotiff_float(
                ut / "komfortklass.tif",
                res.komfortklass,
                res.ruta,
                "Komfortklass (index i kriteriets klasslista)",
                "klass",
            )
            skriv_geotiff_float(
                ut / "faraklass.tif",
                res.faraklass,
                res.ruta,
                "Faraklass (index i kriteriets klasslista)",
                "klass",
            )
            skriv_geotiff_float(
                ut / "forstarkning.tif",
                forst,
                res.ruta,
                "Vindförstärkning U_lok/U_ref på gånghöjd (medel över riktningar)",
                "-",
            )
        except LuftFel as exc:
            raise LosarFel(str(exc)) from exc
        forsta_meta = _forsta_riktning_metadata(bib)
        k = res.komfortklass
        giltig = np.isfinite(k)
        matv: dict[str, Any] = dict(geom.matvarden)
        matv.update(
            {
                "luftceller_rutnat": _antal_luftceller(bib),
                "komfortklass_max": float(np.nanmax(k)) if giltig.any() else None,
                "forstarkning_max": float(np.nanmax(forst)) if np.isfinite(forst).any() else None,
                "kriterium": res.kriterium.namn,
                "z0_markyta_m": geom.z0_markyta_m,
                "backend": str(forsta_meta.get("backend", p["backend"])),
                "metod": str(p["metod"]),
                "berakningsplats": str(forsta_meta.get("berakningsplats", "cpu_f32")),
                **_klient_matvarden(bib),
            }
        )
        return LosarUtdata(
            filer={
                "komfortklass": "komfortklass.tif",
                "faraklass": "faraklass.tif",
                "forstarkning": "forstarkning.tif",
            },
            matvarden=matv,
            varningar=tuple(sorted(set(varningar + list(res.varningar)))),
        )


class LuftHalt(Analyslosare):
    """Årsmedelhalt och timserie från vägar (linjekällor) på K1 v2-rutor."""

    namn: ClassVar[str] = "luft.halt"
    doman: ClassVar[str] = "luft"
    version: ClassVar[str] = "2"
    beskrivning: ClassVar[str] = (
        "Årsmedelhalt och timserie på utvärderingshöjd ur LES + linjär spridning på K1 v2-geometrin; "
        "vägar som GeoPackage med emission_g_m_s, väder som CSV."
    )
    indataroller: ClassVar[tuple[str, ...]] = ("vagar", "vader")
    utdataroller: ClassVar[tuple[str, ...]] = ("arsmedel", "timserie")

    def validera_parametrar(self, parametrar: Mapping[str, Any]) -> dict[str, Any]:
        _kontrollera_okanda(
            parametrar,
            _GEMENSAMMA
            | {"amne", "deposition_m_s", "sedimentation_m_s", "utvardering_hojd_m", "receptorer"},
            self.namn,
        )
        ut = _gemensamma(parametrar)
        amne = parametrar.get("amne", "NOx")
        if not isinstance(amne, str) or not amne:
            raise LosarFel(f"amne måste vara en icke-tom text, fick {amne!r}.")
        ut["amne"] = amne
        ut["deposition_m_s"] = _tal(parametrar, "deposition_m_s", 0.0, minst=0.0)
        ut["sedimentation_m_s"] = _tal(parametrar, "sedimentation_m_s", 0.0, minst=0.0)
        ut["utvardering_hojd_m"] = _tal(parametrar, "utvardering_hojd_m", 2.0, over=0.0)
        raw_rec = parametrar.get("receptorer", [])
        if not isinstance(raw_rec, list):
            raise LosarFel("Parametern 'receptorer' måste vara en lista av {namn, x_m, y_m}.")
        receptorer: list[dict[str, Any]] = []
        sedda_rec: set[str] = set()
        for idx, post in enumerate(raw_rec):
            if not isinstance(post, Mapping):
                raise LosarFel(f"receptorer[{idx}] måste vara ett objekt med namn, x_m, y_m.")
            _kontrollera_okanda(post, {"namn", "x_m", "y_m"}, f"{self.namn}.receptorer[{idx}]")
            namn = post.get("namn")
            if not isinstance(namn, str) or not namn.strip():
                raise LosarFel(f"receptorer[{idx}].namn måste vara en icke-tom text.")
            namn = namn.strip()
            if namn == "maxcell":
                raise LosarFel("receptorer: namnet 'maxcell' är reserverat.")
            if namn in sedda_rec:
                raise LosarFel(f"receptorer: duplicerat receptornamn '{namn}'.")
            sedda_rec.add(namn)
            if "x_m" not in post or "y_m" not in post:
                raise LosarFel(f"receptorer[{idx}] ('{namn}') saknar x_m eller y_m.")
            receptorer.append(
                {
                    "namn": namn,
                    "x_m": _tal(post, "x_m", 0.0),
                    "y_m": _tal(post, "y_m", 0.0),
                }
            )
        ut["receptorer"] = receptorer
        return ut

    def paverkansradie_m(self, parametrar: Mapping[str, Any]) -> float | None:
        return None  # globalt: källor och vind uppströms når hela domänen

    def kor(self, kontext: LosarKontext) -> LosarUtdata:
        from luft.export import skriv_halt_geotiff
        from luft.kedja import berakna_halter
        from luft.transport import Amne
        from luft.typer import LuftFel
        from luft.vindbibliotek import CellTimserie, Vaderserie, skriv_timserier_csv

        p = kontext.parametrar
        geom, bib, varningar = _bygg_bibliotek(kontext)
        try:
            linjer, emission = _las_vagar(kontext.indata["vagar"])
            vader = Vaderserie.las_csv(kontext.indata["vader"])
            amne = Amne(
                str(p["amne"]),
                deposition_m_s=float(p["deposition_m_s"]),
                sedimentation_m_s=float(p["sedimentation_m_s"]),
            )
            res = berakna_halter(
                bib,
                amne,
                linjer,
                emission,
                vader,
                geom.mosaik.utbredning,
                geom.mosaik.cell_m,
                utvardering_hojd_m=float(p["utvardering_hojd_m"]),
            )
            arsmedel = res.statistik.arsmedel()
            skriv_halt_geotiff(
                kontext.utmapp / "arsmedel.tif", arsmedel, res.ruta, f"Årsmedelhalt {amne.namn}"
            )
            giltig_ars = np.isfinite(arsmedel)
            har_receptorer = bool(p["receptorer"])
            serier: list[CellTimserie] = []
            max_arsmedel_ug_m3: float | None = None
            maxcell_meta: dict[str, Any] = {}
            if bool(giltig_ars.any()):
                max_idx = int(np.nanargmax(arsmedel))
                r_max, c_max = divmod(max_idx, arsmedel.shape[1])
                max_arsmedel_ug_m3 = float(arsmedel[r_max, c_max] * 1e6)
                maxcell_meta = {
                    "maxcell_rad": int(r_max),
                    "maxcell_kolumn": int(c_max),
                    "maxcell_x_m": float(res.ruta.origo_x_m + (c_max + 0.5) * res.ruta.dx_m),
                    "maxcell_y_m": float(res.ruta.origo_y_m - (r_max + 0.5) * res.ruta.dx_m),
                }
                serier.append(
                    res.statistik.timserie_for_cell(
                        r_max, c_max, receptor="maxcell" if har_receptorer else None
                    )
                )
            else:
                varningar.append(
                    "Årsmedelhalten saknar ändliga celler i utvärderingsrastret (bara NaN); "
                    "max_arsmedel_ug_m3 sätts till null och ingen maxcell-timserie kan beräknas."
                )
            for rec in p["receptorer"]:
                serier.append(
                    res.statistik.timserie_for_receptor(
                        str(rec["namn"]),
                        float(rec["x_m"]),
                        float(rec["y_m"]),
                        res.ruta,
                    )
                )
            skriv_timserier_csv(
                kontext.utmapp / "timserie.csv",
                serier,
                inkludera_receptor=har_receptorer,
            )
        except LuftFel as exc:
            raise LosarFel(str(exc)) from exc
        forsta_meta = _forsta_riktning_metadata(bib)
        matv: dict[str, Any] = dict(geom.matvarden)
        matv.update(res.matvarden)
        matv.update(maxcell_meta)
        matv["max_arsmedel_ug_m3"] = max_arsmedel_ug_m3
        matv["antal_linjer"] = len(linjer)
        matv["backend"] = str(forsta_meta.get("backend", p["backend"]))
        matv["metod"] = str(p["metod"])
        matv["berakningsplats"] = str(forsta_meta.get("berakningsplats", "cpu_f32"))
        matv.update(_klient_matvarden(bib))
        varningar += [v for rp in res.kallrapporter for v in rp.varningar]
        return LosarUtdata(
            filer={"arsmedel": "arsmedel.tif", "timserie": "timserie.csv"},
            matvarden=matv,
            varningar=tuple(sorted(set(varningar))),
        )


def _las_vagar(sokvag: Path) -> tuple[list[Any], list[float]]:
    """Linjekällor ur en GeoPackage med `emission_g_m_s` (EPSG:3011)."""
    import geopandas as gpd
    from shapely.geometry import LineString, MultiLineString

    from luft.typer import LuftFel

    df = gpd.read_file(sokvag)
    if df.crs is None or df.crs.to_epsg() != 3011:
        raise LuftFel(f"{sokvag}: vägarna ska ligga i EPSG:3011.")
    if "emission_g_m_s" not in df.columns:
        raise LuftFel(f"{sokvag}: fältet emission_g_m_s saknas.")
    if len(df) == 0:
        raise LuftFel(f"{sokvag}: väglagret innehåller inga vägar.")
    linjer: list[Any] = []
    emission: list[float] = []
    for rad_nr, (geom, e) in enumerate(zip(df.geometry, df["emission_g_m_s"], strict=True), start=1):
        if e is None or isinstance(e, bool):
            raise LuftFel(f"{sokvag} rad {rad_nr}: emission_g_m_s saknas eller är ogiltigt ({e!r}).")
        try:
            ef = float(e)
        except (TypeError, ValueError, OverflowError) as exc:
            raise LuftFel(
                f"{sokvag} rad {rad_nr}: emission_g_m_s måste vara ett tal, fick {e!r}."
            ) from exc
        if not math.isfinite(ef) or ef < 0.0:
            raise LuftFel(
                f"{sokvag} rad {rad_nr}: emission_g_m_s måste vara ändligt och >= 0, fick {e!r}."
            )
        if geom is None or geom.is_empty:
            raise LuftFel(f"{sokvag} rad {rad_nr}: väggeometrin är tom eller saknas.")
        if isinstance(geom, LineString):
            delar = [geom]
        elif isinstance(geom, MultiLineString):
            delar = list(geom.geoms)
            if not delar or any(g.is_empty for g in delar):
                raise LuftFel(
                    f"{sokvag} rad {rad_nr}: MultiLineString saknar giltiga linjedelar."
                )
        else:
            raise LuftFel(
                f"{sokvag} rad {rad_nr}: väggeometrin måste vara LineString eller "
                f"MultiLineString, fick {geom.geom_type}."
            )
        for g in delar:
            coords = np.asarray(g.coords, dtype=np.float64)[:, :2]
            if coords.shape[0] < 2 or not bool(np.all(np.isfinite(coords))):
                raise LuftFel(
                    f"{sokvag} rad {rad_nr}: väglinje måste ha minst två ändliga koordinater."
                )
            linjer.append(coords)
            emission.append(ef)
    if not linjer:
        raise LuftFel(f"{sokvag}: inga giltiga väglinjer.")
    return linjer, emission


def _tolka_bool_flagga(varde: str | None, kolumn: str, rad_nr: int) -> bool:
    text = (varde or "").strip().lower()
    if text in ("1", "true", "ja", "sant"):
        return True
    if text in ("0", "false", "nej", "falskt", ""):
        return False
    raise LosarFel(f"timserie rad {rad_nr}: ogiltigt värde {varde!r} i '{kolumn}'.")


class LuftMkn(Analyslosare):
    """Monotont MKN-intervall (PM10, dygnsvärde) ur en timserie av lokalt haltbidrag.

    Lösaren räknar inte fram spridningen själv: den tar antingen en given timserie (`indata.timserie`,
    CSV) eller timserien från en `luft.halt`-analys (`beror_pa = ["halt"]`, `timserie.csv`) och
    kräver alltid explicit `bakgrund_ug_m3 >= 0`. Bidraget skalas med källans och depositionens
    faktorintervall (`luft.kanslighet.kor_monoton_mkn_intervall`).
    """

    namn: ClassVar[str] = "luft.mkn"
    doman: ClassVar[str] = "luft"
    version: ClassVar[str] = "1"
    beskrivning: ClassVar[str] = (
        "Monotont MKN-intervall för PM10 (dygn över gräns, årsmedel, 90,4-percentil) ur en "
        "timserie av lokalt haltbidrag (indata.timserie eller beroende på luft.halt) och en explicit bakgrund."
    )
    indataroller: ClassVar[tuple[str, ...]] = ()
    valfria_indataroller: ClassVar[tuple[str, ...]] = ("timserie",)
    utdataroller: ClassVar[tuple[str, ...]] = ("mkn",)

    def validera_parametrar(self, parametrar: Mapping[str, Any]) -> dict[str, Any]:
        _kontrollera_okanda(
            parametrar,
            {
                "bakgrund_ug_m3",
                "emissionsfaktor_intervall",
                "depositionsfaktor_intervall",
                "grans_dygn_ug_m3",
                "max_dygn_ar",
                "receptor",
            },
            self.namn,
        )
        if "bakgrund_ug_m3" not in parametrar:
            raise LosarFel(
                "luft.mkn: parametern 'bakgrund_ug_m3' måste anges (urbana bakgrunden i µg/m³ med "
                "källa i frågans beskrivning); ett förval vore ett gissat tal."
            )
        raw_max_dygn = parametrar.get("max_dygn_ar", 35)
        if isinstance(raw_max_dygn, bool) or not isinstance(raw_max_dygn, int | float):
            raise LosarFel(
                f"Parametern 'max_dygn_ar' måste vara ett heltal >= 0, fick {raw_max_dygn!r}."
            )
        try:
            max_dygn_f = float(raw_max_dygn)
        except OverflowError as exc:
            raise LosarFel(
                f"Parametern 'max_dygn_ar' måste vara ett heltal >= 0, fick {raw_max_dygn!r}."
            ) from exc
        if not math.isfinite(max_dygn_f) or not max_dygn_f.is_integer() or int(max_dygn_f) < 0:
            raise LosarFel(
                f"Parametern 'max_dygn_ar' måste vara ett heltal >= 0, fick {raw_max_dygn!r}."
            )
        ut: dict[str, Any] = {
            "bakgrund_ug_m3": _tal(parametrar, "bakgrund_ug_m3", 0.0, minst=0.0),
            "grans_dygn_ug_m3": _tal(parametrar, "grans_dygn_ug_m3", 50.0, over=0.0),
            "max_dygn_ar": int(max_dygn_f),
        }
        rec = parametrar.get("receptor")
        if rec is not None:
            if not isinstance(rec, str) or not rec.strip():
                raise LosarFel(f"receptor måste vara en icke-tom text, fick {rec!r}.")
            ut["receptor"] = rec.strip()
        for namn, standard, over_noll in (
            ("emissionsfaktor_intervall", (0.8, 1.25), False),
            ("depositionsfaktor_intervall", (0.8, 1.25), True),
        ):
            v = parametrar.get(namn, list(standard))
            if (
                not isinstance(v, list | tuple)
                or len(v) != 2
                or any(isinstance(x, bool) or not isinstance(x, int | float) for x in v)
            ):
                raise LosarFel(f"{namn} måste vara två tal [lägst, högst], fick {v!r}.")
            try:
                lo, hi = float(v[0]), float(v[1])
            except OverflowError as exc:
                grans_txt = "> 0" if over_noll else ">= 0"
                raise LosarFel(
                    f"{namn} måste ha ändliga tal med {grans_txt} och lägst <= högst, fick {v!r}."
                ) from exc
            if (
                not math.isfinite(lo)
                or not math.isfinite(hi)
                or lo > hi
                or (lo <= 0.0 if over_noll else lo < 0.0)
            ):
                grans_txt = "> 0" if over_noll else ">= 0"
                raise LosarFel(
                    f"{namn} måste ha ändliga tal med {grans_txt} och lägst <= högst, fick {v!r}."
                )
            ut[namn] = [lo, hi]
        return ut

    def paverkansradie_m(self, parametrar: Mapping[str, Any]) -> float | None:
        return None  # ingen geometri: en tidsserie per analys

    def kor(self, kontext: LosarKontext) -> LosarUtdata:
        import csv
        import json

        from luft.kanslighet import kor_monoton_mkn_intervall
        from luft.typer import LuftFel

        p = kontext.parametrar
        har_indata = "timserie" in kontext.indata
        halt_ber = kontext.beroenden.get("halt")
        if halt_ber is None:
            kand = [b for b in kontext.beroenden.values() if b.losare == "luft.halt"]
            if len(kand) == 1:
                halt_ber = kand[0]
            elif len(kand) > 1:
                raise LosarFel(
                    "luft.mkn: flera luft.halt-beroenden angivna; använd analys-id 'halt' "
                    "eller exakt ett beroende."
                )
        if har_indata and halt_ber is not None:
            raise LosarFel(
                "luft.mkn: ange antingen indata.timserie eller beroende på luft.halt, inte båda."
            )
        if har_indata:
            sokvag = kontext.indata["timserie"]
        elif halt_ber is not None:
            if halt_ber.mapp is None:
                raise LosarFel(
                    f"luft.mkn: beroendet '{halt_ber.analys_id}' saknar global utdatamapp."
                )
            sokvag = halt_ber.mapp / "timserie.csv"
            if not sokvag.is_file():
                raise LosarFel(
                    f"luft.mkn: beroendet '{halt_ber.analys_id}' saknar timserie.csv ({sokvag})."
                )
        else:
            raise LosarFel(
                "luft.mkn kräver antingen indata 'timserie' (CSV) eller beroende på en "
                "luft.halt-analys (t.ex. beror_pa = ['halt'])."
            )

        mal_receptor: str | None = p.get("receptor")
        antal_svag_vind = 0
        antal_ogiltiga = 0
        nytt_format = False
        try:
            with sokvag.open(encoding="utf-8", newline="") as fh:
                lasare = csv.DictReader(fh)
                falt = lasare.fieldnames or []
                if "halt_bidrag_ug_m3" in falt:
                    nytt_format = True
                    rader = list(lasare)
                    har_rec_kol = "receptor" in falt
                    if har_rec_kol:
                        alla_rec = sorted({(r.get("receptor") or "").strip() for r in rader})
                        if mal_receptor is not None:
                            rader = [
                                r for r in rader if (r.get("receptor") or "").strip() == mal_receptor
                            ]
                            if not rader:
                                raise LosarFel(
                                    f"timserie: receptorn '{mal_receptor}' saknas "
                                    f"(tillgängliga: {alla_rec})."
                                )
                        elif "maxcell" in alla_rec:
                            rader = [r for r in rader if (r.get("receptor") or "").strip() == "maxcell"]
                        elif len(alla_rec) == 1:
                            pass
                        else:
                            raise LosarFel(
                                "timserie innehåller flera receptorer; ange parametern 'receptor' "
                                f"(tillgängliga: {alla_rec})."
                            )
                    elif mal_receptor is not None and mal_receptor != "maxcell":
                        raise LosarFel(
                            f"Parametern receptor='{mal_receptor}' angavs, men timserien saknar "
                            "kolumnen 'receptor'."
                        )
                    varden: list[float] = []
                    for n, rad in enumerate(rader, start=2):
                        svag = (
                            _tolka_bool_flagga(rad.get("svag_vind"), "svag_vind", n)
                            if "svag_vind" in falt
                            else False
                        )
                        ogilt = (
                            _tolka_bool_flagga(rad.get("ogiltig"), "ogiltig", n)
                            if "ogiltig" in falt
                            else False
                        )
                        if ogilt:
                            antal_ogiltiga += 1
                            continue
                        if svag:
                            antal_svag_vind += 1
                            continue
                        text = (rad.get("halt_bidrag_ug_m3") or "").strip()
                        try:
                            v = float(text)
                        except ValueError as exc:
                            raise LosarFel(
                                f"timserie rad {n}: '{text}' i halt_bidrag_ug_m3 är inget tal."
                            ) from exc
                        if not math.isfinite(v) or v < 0.0:
                            raise LosarFel(
                                f"timserie rad {n}: halt_bidrag_ug_m3 måste vara ändligt och >= 0."
                            )
                        varden.append(v)
                elif "lokal_ug_m3" in falt:
                    if mal_receptor is not None:
                        raise LosarFel(
                            f"Parametern receptor='{mal_receptor}' stöds inte för enkel "
                            "timserie utan kolumnen 'receptor'."
                        )
                    varden = []
                    for n, rad in enumerate(lasare, start=2):
                        text = (rad.get("lokal_ug_m3") or "").strip()
                        try:
                            v = float(text)
                        except ValueError as exc:
                            raise LosarFel(f"timserie rad {n}: '{text}' är inget tal.") from exc
                        if not math.isfinite(v):
                            raise LosarFel(f"timserie rad {n}: värdet måste vara ändligt.")
                        varden.append(v)
                else:
                    raise LosarFel(
                        "timserie: saknar kolumnen 'halt_bidrag_ug_m3' eller 'lokal_ug_m3'."
                    )
        except OSError as exc:
            raise LosarFel(f"Kunde inte läsa timserien: {exc}") from exc
        serie = np.asarray(varden, dtype=np.float64)
        try:
            res = kor_monoton_mkn_intervall(
                serie,
                float(p["bakgrund_ug_m3"]),
                emissionsfaktor_intervall=(
                    float(p["emissionsfaktor_intervall"][0]),
                    float(p["emissionsfaktor_intervall"][1]),
                ),
                depositionsfaktor_intervall=(
                    float(p["depositionsfaktor_intervall"][0]),
                    float(p["depositionsfaktor_intervall"][1]),
                ),
                grans_dygn_ug_m3=float(p["grans_dygn_ug_m3"]),
                max_dygn_ar=int(p["max_dygn_ar"]),
            )
        except LuftFel as exc:
            raise LosarFel(str(exc)) from exc
        n_dygn = serie.size // 24
        varningar: list[str] = []
        if antal_svag_vind > 0:
            varningar.append(
                f"{antal_svag_vind} timmar med svag vind (utanför spridningsmodellen) är "
                "exkluderade ur MKN-statistiken och inte antagna som noll."
            )
        if antal_ogiltiga > 0:
            varningar.append(
                f"{antal_ogiltiga} ogiltiga vädertimmar är exkluderade ur MKN-statistiken."
            )
        if serie.size % 24:
            varningar.append(
                f"Timserien har {serie.size} timmar; de {serie.size - n_dygn * 24} sista som inte "
                "fyller ett dygn ingår inte i dygnsstatistiken."
            )
        if n_dygn not in (365, 366):
            varningar.append(
                f"Timserien täcker {n_dygn} hela dygn, inte ett helt år: antal dygn över gränsen och "
                "årsmedel gäller bara den period serien täcker och är inte jämförbara med MKN för ett år."
            )
        matv: dict[str, Any] = {
            "lagst_antal_dygn": res.min_dygn_over_grans,
            "hogst_antal_dygn": res.max_dygn_over_grans,
            "arsmedel_lagst_ug_m3": res.min_arsmedel_ug_m3,
            "arsmedel_hogst_ug_m3": res.max_arsmedel_ug_m3,
            "p90_4_lagst_ug_m3": res.min_percentil_90_4_ug_m3,
            "p90_4_hogst_ug_m3": res.max_percentil_90_4_ug_m3,
            "klarar_garanterat": int(res.klarar_mkn_garanterat),
            "bryter_garanterat": int(res.bryter_mkn_garanterat),
            "antal_timmar": int(serie.size),
            "antal_hela_dygn": int(n_dygn),
            "grans_dygn_ug_m3": float(p["grans_dygn_ug_m3"]),
            "max_dygn_ar_antal_dygn": int(p["max_dygn_ar"]),
            "bakgrund_ug_m3": float(p["bakgrund_ug_m3"]),
            "emissionsfaktor_lagst": res.emissionsfaktor_intervall[0],
            "emissionsfaktor_hogst": res.emissionsfaktor_intervall[1],
            "depositionsfaktor_lagst": res.depositionsfaktor_intervall[0],
            "depositionsfaktor_hogst": res.depositionsfaktor_intervall[1],
        }
        if nytt_format:
            matv["antal_svag_vind_timmar"] = int(antal_svag_vind)
            matv["antal_ogiltiga_timmar"] = int(antal_ogiltiga)
        (kontext.utmapp / "mkn.json").write_text(
            json.dumps({"format": "floden-luft-mkn/v1", "amne": "PM10", "matvarden": matv}, indent=1),
            encoding="utf-8",
        )
        return LosarUtdata(filer={"mkn": "mkn.json"}, matvarden=matv, varningar=tuple(varningar))


LOSARE: list[Analyslosare] = [LuftVindkomfort(), LuftHalt(), LuftMkn()]
