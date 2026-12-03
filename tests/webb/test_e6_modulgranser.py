"""Etapp 6B (A18 del 2): modulgränser, radantal, cyklisk importfrihet och re-exports.

Verifierar att:
1. Ingen `src/webb/api*.py`-fil och ingen `.ts`-fil i hela `webb/src/` överstiger 2 000 rader.
2. Delmodulerna under `src/webb/api*.py` bildar en strikt acyklisk importgraf vid körning
   (utan cirkulära runtime-importer).
3. Delmodulerna `webb/src/flode/arbetsyta*.ts` bildar en strikt acyklisk importgraf utan
   cirkulära runtime-importer.
4. Alla publika och testade re-exports i `webb.api` samt `webb/src/flode/arbetsyta.ts` består.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

_ROT = Path(__file__).resolve().parents[2]
_WEBB_PY = _ROT / "src" / "webb"
_WEBB_TS = _ROT / "webb" / "src"
_MAX_RADER = 2000


def _radantal(fil: Path) -> int:
    return len(fil.read_text(encoding="utf-8").splitlines())


def test_inga_webb_api_moduler_overstiger_2000_rader() -> None:
    """Varje `src/webb/api*.py` ska vara strikt under 2 000 rader."""
    filer = sorted(_WEBB_PY.glob("api*.py"))
    assert len(filer) >= 5, (
        f"Förväntade uppdelade api*.py-moduler, hittade: {[f.name for f in filer]}"
    )
    overtramp = [(f.name, _radantal(f)) for f in filer if _radantal(f) >= _MAX_RADER]
    assert not overtramp, f"Filer >= {_MAX_RADER} rader i src/webb/: {overtramp}"


def test_inga_ts_filer_i_webb_src_overstiger_2000_rader() -> None:
    """Ingen `.ts`-fil i hela `webb/src/` får överstiga 2 000 rader."""
    filer = sorted(_WEBB_TS.rglob("*.ts"))
    assert filer, "Hittade inga .ts-filer i webb/src/"
    overtramp = [
        (f.relative_to(_ROT).as_posix(), _radantal(f))
        for f in filer
        if _radantal(f) >= _MAX_RADER
    ]
    assert not overtramp, f"TypeScript-filer >= {_MAX_RADER} rader: {overtramp}"


def _runtime_webb_api_importer(pyfil: Path) -> set[str]:
    """Namnen på `webb.api*`-moduler som importeras på modulnivå utanför TYPE_CHECKING."""
    trad = ast.parse(pyfil.read_text(encoding="utf-8"), filename=pyfil.name)
    kanter: set[str] = set()

    def _besok(satser: list[ast.stmt]) -> None:
        for nod in satser:
            if isinstance(nod, ast.If):
                # Hoppa över `if TYPE_CHECKING:`-grenen (endast statisk typkontroll)
                if isinstance(nod.test, ast.Name) and nod.test.id == "TYPE_CHECKING":
                    _besok(nod.orelse)
                    continue
                _besok(nod.body)
                _besok(nod.orelse)
            elif isinstance(nod, ast.Import):
                for alias in nod.names:
                    if alias.name.startswith("webb.api"):
                        kanter.add(alias.name.split(".")[1])
            elif isinstance(nod, ast.ImportFrom) and nod.level == 0 and nod.module:
                if nod.module == "webb":
                    for alias in nod.names:
                        if alias.name.startswith("api"):
                            kanter.add(alias.name)
                elif nod.module.startswith("webb.api"):
                    kanter.add(nod.module.split(".")[1])

    _besok(trad.body)
    return kanter


def _hitta_cykel(graf: dict[str, set[str]]) -> list[str] | None:
    """Returnerar första hittade riktade cykeln i `graf`, annars None."""
    farg: dict[str, int] = {}  # 0/saknas = osett, 1 = pågående, 2 = klar
    stig: list[str] = []

    def _dfs(nod: str) -> list[str] | None:
        farg[nod] = 1
        stig.append(nod)
        for granne in sorted(graf.get(nod, ())):
            if granne not in graf:
                continue
            if farg.get(granne, 0) == 1:
                return stig[stig.index(granne) :] + [granne]
            if farg.get(granne, 0) == 0:
                cykel = _dfs(granne)
                if cykel is not None:
                    return cykel
        stig.pop()
        farg[nod] = 2
        return None

    for nod in sorted(graf):
        if farg.get(nod, 0) == 0:
            cykel = _dfs(nod)
            if cykel is not None:
                return cykel
    return None


def test_inga_cirkulara_runtime_importer_i_webb_api() -> None:
    """`src/webb/api*.py` får inte ha cirkulära runtime-importer."""
    filer = sorted(_WEBB_PY.glob("api*.py"))
    graf = {f.stem: _runtime_webb_api_importer(f) for f in filer}
    cykel = _hitta_cykel(graf)
    assert cykel is None, (
        f"Cirkulär runtime-import upptäckt i src/webb/api*.py: {' -> '.join(cykel)}"
    )


def test_inga_cirkulara_runtime_importer_i_arbetsyta_ts() -> None:
    """`webb/src/flode/arbetsyta*.ts` (produktionsfiler) får inte ha cirkulära runtime-importer."""
    flode = _WEBB_TS / "flode"
    filer = sorted(f for f in flode.glob("arbetsyta*.ts") if not f.name.endswith(".test.ts"))
    assert len(filer) >= 5, (
        f"Förväntade uppdelade arbetsyta*.ts-moduler, hittade: {[f.name for f in filer]}"
    )
    imp_re = re.compile(
        r"""^\s*(?:import|export)\s+(?!type\b).*?\bfrom\s+["']\./(arbetsyta[^"']*\.ts)["']""",
        re.MULTILINE | re.DOTALL,
    )
    graf: dict[str, set[str]] = {}
    for fil in filer:
        txt = fil.read_text(encoding="utf-8")
        # Ta bort enrads- och blockkommentarer före enkel importskanning
        rensad = re.sub(r"/\*.*?\*/", "", txt, flags=re.DOTALL)
        rensad = re.sub(r"//.*", "", rensad)
        traffar: set[str] = set()
        for sats in rensad.split(";"):
            m = imp_re.search(sats)
            if m:
                traffar.add(m.group(1))
        graf[fil.name] = traffar
    cykel = _hitta_cykel(graf)
    assert cykel is None, (
        f"Cirkulär runtime-import upptäckt i webb/src/flode/arbetsyta*.ts: {' -> '.join(cykel)}"
    )


def test_webb_api_bevarar_alla_publika_reexports() -> None:
    """`webb.api` re-exporterar samtliga publika och testade symboler utan brutna bindningar."""
    import webb.api as api_mod

    kravda_modulsymboler = (
        "API_VERSION",
        "BERAKNINGS_SOKVAGAR",
        "FlodenApiApp",
        "LaddatOmrade",
        "REPO_ROT",
        "STANDARD_CACHEMAPP",
        "STANDARD_DATAMAPPAR",
        "STANDARD_DEMOMAPP",
        "STANDARD_FRAGEMAPP",
        "STANDARD_KARTVERKTYGSMAPP",
        "STANDARD_KLIENTMAPP",
        "STANDARD_KORNINGSMAPP",
        "STANDARD_PROJEKTMAPP",
        "STANDARD_RAPPORTMAPP",
        "_projekt_krav",
        "_skapa_fragetjanst",
        "kor_monoton_intervallanalys",
        "main",
        "skapa_http_server",
    )
    saknade = [namn for namn in kravda_modulsymboler if not hasattr(api_mod, namn)]
    assert not saknade, f"Saknade re-exports i webb.api: {saknade}"

    kravda_metoder = (
        "hantera_forfragan",
        "hantera_http",
        "kor_simulering",
        "kor_kumulativ_risk",
        "kor_rutt_analys",
        "generera_webb_rapport",
        "kor_bifurkation_analys",
        "kor_intervall_analys",
        "kor_svf_intervall_analys",
        "kor_buller_optimering_analys",
        "kor_luft_mkn_analys",
        "hamta_ekologi_analys",
        "kor_ekologi_analys",
        "hamta_gyf_analys",
        "kor_gyf_analys",
        "hamta_troskel_analys",
        "hamta_troskel_bild",
        "hamta_varmestress_analys",
        "kor_varmestress_analys",
        "flytta_projekt_endpoint",
    )
    saknade_metoder = [
        m for m in kravda_metoder if not callable(getattr(api_mod.FlodenApiApp, m, None))
    ]
    assert not saknade_metoder, f"Saknade metoder på FlodenApiApp: {saknade_metoder}"


def _ts_exporter(kallkod: str) -> set[str]:
    """Extrahera exporterade värde- och typnamn ur en TypeScript-fil."""
    exporter: set[str] = set()
    for m in re.finditer(
        r"^\s*export\s+(?:async\s+)?(?:function|const|let|var|class|type|interface)\s+([A-Za-z_]\w*)",
        kallkod,
        re.MULTILINE,
    ):
        exporter.add(m.group(1))
    for m in re.finditer(r"export\s*\{([^}]+)\}", kallkod, re.DOTALL):
        for del_str in m.group(1).split(","):
            ren = re.sub(r"^\s*type\s+", "", del_str.strip())
            if not ren:
                continue
            namn = ren.split(" as ")[-1].strip()
            if namn:
                exporter.add(namn)
    return exporter


def test_arbetsyta_ts_bevarar_publika_reexports() -> None:
    """`webb/src/flode/arbetsyta.ts` exponerar samtliga 45 publika exporter som tidigare."""
    exporter = _ts_exporter((_WEBB_TS / "flode" / "arbetsyta.ts").read_text(encoding="utf-8"))
    kravda = (
        "visaArbetsyta",
        "ARBETSYTA_KLICK_SELEKTOR",
        "OSAKERHET_KNAPP_ID",
        "AMNEN_ORDNING",
        "AMNESNAMN",
        "AMNESNAMN_KORT",
        "EKOLOGI_UTAN_NMD_TEXT",
        "RASTER_OPACITET_MIN",
        "RASTER_OPACITET_MAX",
        "RASTER_OPACITET_FORVAL",
        "klammaRasterOpacitet",
        "amneForAnalysId",
        "harEkologiUnderlag",
        "forvaldaAnalyserForInfo",
        "korbaraAmnenI",
        "analyserForAktivtAmne",
        "domanStatus",
        "skiktDomanerHtml",
        "skiktLagerHtml",
        "skiktVaxlaIkon",
        "skiktVaxlaEtikett",
        "skiktPanelHtml",
        "kanStartaKorningForAnalyser",
        "korKnappEtiketterForAmne",
        "valjAmneEfterKorning",
        "skapa3dAterkoppling",
        "renderaHjalpElement",
        "nulageTipsHtmlForAmne",
        "underlagEtikettForAmne",
        "lagerGruppEtikettForAmne",
        "lasKartanForAmne",
        "arPilTangent",
        "arKartcentrumKortkommando",
        "beraknaKartcentrumSweref",
        "forflyttaKartvyMedPil",
        "formateraKartcentrumEtikett",
        "skapaTangentbordsAvlasning",
        "tillampaCadInmatning",
        "nulageEkologiTalHtml",
        "renderaAvlasningElement",
        "DomanStatusIndata",
        "DomanStatusUt",
        "PilTangent",
        "PlaneringsDoman",
        "SkiktPanelIndata",
    )
    saknade = [namn for namn in kravda if namn not in exporter]
    assert not saknade, f"Saknade exporter/re-exports i arbetsyta.ts: {saknade}"


def test_cad_buller_api_och_buller_hjalp_modulgranser() -> None:
    """`cad_buller_api.py` & `buller_hjalp.py` är < 2 000 rader, acykliska och re-exporterade."""
    cad_fil = _WEBB_PY / "cad_buller_api.py"
    hjalp_fil = _WEBB_PY / "buller_hjalp.py"
    assert _radantal(cad_fil) < 1350, f"cad_buller_api.py är {_radantal(cad_fil)} rader (>= 1350)"
    assert _radantal(hjalp_fil) < 1400, f"buller_hjalp.py är {_radantal(hjalp_fil)} rader (>= 1400)"
    assert _radantal(cad_fil) < _MAX_RADER and _radantal(hjalp_fil) < _MAX_RADER

    # `buller_hjalp.py` får aldrig importera `cad_buller_api` (globalt eller i funktion).
    trad = ast.parse(hjalp_fil.read_text(encoding="utf-8"), filename=hjalp_fil.name)
    for nod in ast.walk(trad):
        if isinstance(nod, ast.Import):
            for alias in nod.names:
                assert "cad_buller_api" not in alias.name
        elif isinstance(nod, ast.ImportFrom) and nod.module:
            assert "cad_buller_api" not in nod.module

    import webb.buller_hjalp as hjalp_mod
    import webb.cad_buller_api as cad_mod

    for namn in hjalp_mod.__all__:
        assert hasattr(cad_mod, namn), f"cad_buller_api saknar re-export av {namn}"
        assert getattr(cad_mod, namn) is getattr(hjalp_mod, namn)
    assert cad_mod.NORD2000_KONFORM is False
    assert cad_mod.RAPPORT_SPARRAD is False
    assert cad_mod.BULLER_METODSTATUS == "skiss"
