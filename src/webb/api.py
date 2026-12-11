"""Lokalt HTTP/JSON-API för Flodens webbklient (T10)."""

from __future__ import annotations

import argparse
import math
import os
import threading
import tomllib
from collections.abc import Mapping, Sequence
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np

from dynamik.ensemble import kor_ensemble
from dynamik.handelsestyrd import kor_dynamik_handelsestyrd
from dynamik.intervall import kor_monoton_intervallanalys as kor_monoton_intervallanalys
from gemensamt.hash import (
    sha256_bytes,
    sha256_fil,
)
from gemensamt.konfig import las_konfig
from gemensamt.koordinater import (
    EPSG_INTERN,
    HOJDSYSTEM,
)
from gemensamt.manifest import KONTRAKT_K0
from gemensamt.objektlagring import ObjektLagringFel
from geografi.forberaknad_lager import (
    ForberaknadKommunLager,
    ForberaknadLagerFel,
    forberaknad_lager_fran_miljo,
)
from geografi.modell import STANDARD_GEOROT
from konto import KontoAdapter
from lapp.kontrakt import (
    KONTRAKT_K3,
    Gatusektion,
    las_gatusektioner_fran_konfig,
)
from sankgraf.typer import SankGrafFel
from testsvit.k1_io import (
    K1FormatFel,
    las_geotiff,
    las_regn_csv,
)
from testsvit.korare import (
    Testfall,
    TestsvitFel,
    hitta_testfall,
)
from webb import (
    api_analys as _api_analys,
)
from webb import (
    api_arbetare as _api_arbetare,
)
from webb import (
    api_http as _api_http,
)
from webb import (
    api_projekt as _api_projekt,
)
from webb import (
    api_simulering as _api_simulering,
)
from webb import (
    api_snabbskiss as _api_snabbskiss,
)
from webb.api_gemensamt import (
    _ENSEMBLE_FAKTORER as _ENSEMBLE_FAKTORER,
)
from webb.api_gemensamt import (
    _FILTYPER as _FILTYPER,
)
from webb.api_gemensamt import (
    API_VERSION as API_VERSION,
)
from webb.api_gemensamt import (
    BERAKNINGS_SOKVAGAR as BERAKNINGS_SOKVAGAR,
)
from webb.api_gemensamt import (
    REPO_ROT as REPO_ROT,
)
from webb.api_gemensamt import (
    STANDARD_CACHEMAPP as STANDARD_CACHEMAPP,
)
from webb.api_gemensamt import (
    STANDARD_DATAMAPPAR as STANDARD_DATAMAPPAR,
)
from webb.api_gemensamt import (
    STANDARD_DEMOMAPP as STANDARD_DEMOMAPP,
)
from webb.api_gemensamt import (
    STANDARD_FRAGEMAPP as STANDARD_FRAGEMAPP,
)
from webb.api_gemensamt import (
    STANDARD_KARTVERKTYGSMAPP as STANDARD_KARTVERKTYGSMAPP,
)
from webb.api_gemensamt import (
    STANDARD_KLIENTMAPP as STANDARD_KLIENTMAPP,
)
from webb.api_gemensamt import (
    STANDARD_KORNINGSMAPP as STANDARD_KORNINGSMAPP,
)
from webb.api_gemensamt import (
    STANDARD_PROJEKTMAPP as STANDARD_PROJEKTMAPP,
)
from webb.api_gemensamt import (
    STANDARD_RAPPORTMAPP as STANDARD_RAPPORTMAPP,
)
from webb.api_gemensamt import (
    LaddatOmrade as LaddatOmrade,
)
from webb.api_gemensamt import (
    _ar_cad_eller_buller_projekt_sokvag as _ar_cad_eller_buller_projekt_sokvag,
)
from webb.api_gemensamt import (
    _ar_projektflytt_sokvag as _ar_projektflytt_sokvag,
)
from webb.api_gemensamt import (
    _bestam_overlapp_m_rutor as _bestam_overlapp_m_rutor,
)
from webb.api_gemensamt import (
    _binart_svar as _binart_svar,
)
from webb.api_gemensamt import (
    _brann_in_byggnader_pa_geo as _brann_in_byggnader_pa_geo,
)
from webb.api_gemensamt import (
    _bygg_projektlapp_fran_payload as _bygg_projektlapp_fran_payload,
)
from webb.api_gemensamt import (
    _cachemapp_sokvag as _cachemapp_sokvag,
)
from webb.api_gemensamt import (
    _ensemble_payload as _ensemble_payload,
)
from webb.api_gemensamt import (
    _extrakt_svf_terrang_och_byggnader as _extrakt_svf_terrang_och_byggnader,
)
from webb.api_gemensamt import (
    _json_svar as _json_svar,
)
from webb.api_gemensamt import (
    _K1Markmodell as _K1Markmodell,
)
from webb.api_gemensamt import (
    _klientmapp as _klientmapp,
)
from webb.api_gemensamt import (
    _kopiera_entreer_fran_payload as _kopiera_entreer_fran_payload,
)
from webb.api_gemensamt import (
    _las_k1_markmodell as _las_k1_markmodell,
)
from webb.api_gemensamt import (
    _las_k1_markmodell_rutor as _las_k1_markmodell_rutor,
)
from webb.api_gemensamt import (
    _projekt_krav as _projekt_krav,
)
from webb.api_gemensamt import (
    _projektinstallning_krav as _projektinstallning_krav,
)
from webb.api_gemensamt import (
    _rapportmapp as _rapportmapp,
)
from webb.api_gemensamt import (
    _raster_statistik as _raster_statistik,
)
from webb.api_gemensamt import (
    _skapa_ensemble_scenarier as _skapa_ensemble_scenarier,
)
from webb.api_gemensamt import (
    _skapa_fragetjanst as _skapa_fragetjanst,
)
from webb.api_gemensamt import (
    _skapa_kartverktyg as _skapa_kartverktyg,
)
from webb.api_gemensamt import (
    _skapa_konto as _skapa_konto,
)
from webb.api_gemensamt import (
    _testsvitrot as _testsvitrot,
)
from webb.api_gemensamt import (
    _tolka_forluster as _tolka_forluster,
)
from webb.api_gemensamt import (
    _tolka_heltal as _tolka_heltal,
)
from webb.api_gemensamt import (
    _tolka_regnserie as _tolka_regnserie,
)
from webb.api_gemensamt import (
    _tolka_tal as _tolka_tal,
)
from webb.api_gemensamt import (
    _utan_cors as _utan_cors,
)
from webb.fel import FlodenWebbFel
from webb.fragor import (
    STANDARD_EXEKUTOR,
    STANDARD_MAX_KO,
    FragaTjanst,
    las_exekutor_lage,
)
from webb.kartverktyg import KartverktygTjanst
from webb.projekt import ProjektTjanst
from webb.projektinstallningar import ProjektInstallningarTjanst
from webb.projektskapa import ProjektSkapaTjanst
from webb.rapportjobb import RapportJobbTjanst
from webb.rendering import (
    DEFAULT_KALLOR,
    bbox_3011_till_wgs84,
    brytlinjer_till_geojson,
    byggnader_till_geojson,
    rendera_djup_png_base64,
    rendera_hillshade_png_base64,
    sankgraf_flodesvagar_till_geojson,
    sankgraf_noder_till_geojson,
)
from webb.subproc_kor import (
    cgroup_minne_grans_mb,
    disk_ledig_gb,
    las_disk_varning_gb,
    process_rss_mb,
)
from webb.vy3d import Vy3dTjanst


class FlodenApiApp:
    """Testbar applikationsrouter för Flodens lokala webb-API (T10)."""

    def __init__(
        self,
        *,
        testsvit_rot: str | Path | None = None,
        konfig_fil: str | Path = "config.toml",
        fragemappar: Sequence[str | Path] | None = None,
        cachemapp: str | Path | None = None,
        korningsmapp: str | Path | None = None,
        konto: KontoAdapter | None = None,
        klientmapp: str | Path | None = None,
        kartverktygsmapp: str | Path | None = None,
        datamappar: Sequence[str | Path] | None = None,
        tillat_loopback_underlag: bool = False,
        rapportmapp: str | Path | None = None,
        geomapp: str | Path | None = None,
        projektmapp: str | Path | None = None,
        forberaknad_lager: ForberaknadKommunLager | None = None,
        max_2d_celler: int | None = None,
    ) -> None:
        self.rapportmapp = _rapportmapp(Path(konfig_fil), rapportmapp)
        _rot = Path(konfig_fil).resolve().parent

        def _abs(p: str | Path) -> Path:
            return Path(p) if Path(p).is_absolute() else _rot / p

        self.geomapp = _abs(geomapp or STANDARD_GEOROT)
        self.projektmapp = _abs(projektmapp or STANDARD_PROJEKTMAPP)
        self._forberaknad_lager: ForberaknadKommunLager | None = forberaknad_lager
        self._forberaknad_lager_inlast = forberaknad_lager is not None
        self._arbetare_lagring: Any = None
        self._projektskapa: ProjektSkapaTjanst | None = None
        self._projektinst: ProjektInstallningarTjanst | None = None
        self._rapportjobb: RapportJobbTjanst | None = None
        self._kartkonfig = (kartverktygsmapp, datamappar, tillat_loopback_underlag)
        self._max_2d_celler = max_2d_celler
        self._kartverktyg: KartverktygTjanst | None = None
        self._vy3d: Vy3dTjanst | None = None
        self.konfig_fil = Path(konfig_fil)
        self.testsvit_rot = _testsvitrot(self.konfig_fil, testsvit_rot)
        self.konto = konto if konto is not None else _skapa_konto(self.konfig_fil)
        self.klientmapp = _klientmapp(self.konfig_fil, klientmapp)
        self._cachemapp_sokvag = _cachemapp_sokvag(self.konfig_fil, cachemapp)
        self._fragekonfig = (fragemappar, cachemapp, korningsmapp)
        self._fragor: FragaTjanst | None = None
        self._lock = threading.Lock()
        self._sektioner_lock = threading.Lock()
        self._omrade_cache: dict[str, LaddatOmrade] = {}
        self._projektmodell_cache: dict[
            tuple[str, tuple[tuple[str, int], ...]], _K1Markmodell
        ] = {}
        self._sektioner_cache: dict[str, Gatusektion] | None = None
        self._sektioner_snapshot: list[dict[str, Any]] | None = None
        from webb.cad_buller_api import BullerLagerCache
        from webb.gyf_utci import VarmestressLagerCache

        self._varmestress_lager = VarmestressLagerCache()
        self._buller_lager = BullerLagerCache()

    def stang(self) -> None:
        """Stänger bakgrundsexekutorer i `FragaTjanst` och ev. `RapportJobbTjanst` rent."""
        with self._lock:
            fragor = self._fragor
            rapportjobb = self._rapportjobb
        if fragor is not None:
            fragor.stang()
        if rapportjobb is not None:
            stang_rj = getattr(rapportjobb, "stang", None)
            if callable(stang_rj):
                stang_rj()

    def _kartverktyg_fragedir(self) -> Path:
        """Kartverktygets egen frågemapp (`demokvarteret`), utan att initiera tjänsten."""
        if self._kartverktyg is not None:
            return self._kartverktyg.fragedir
        rot = self.konfig_fil.resolve().parent
        mapp_cfg = self._kartkonfig[0]
        if mapp_cfg is None:
            webb_cfg: dict[str, Any] = {}
            if self.konfig_fil.is_file():
                with self.konfig_fil.open("rb") as fh:
                    webb_cfg = dict(tomllib.load(fh).get("webb", {}))
            mapp_cfg = webb_cfg.get("kartverktygsmapp", STANDARD_KARTVERKTYGSMAPP)
        pp = Path(mapp_cfg).expanduser()
        bas = pp if pp.is_absolute() else rot / pp
        return bas / "fragor"

    @property
    def fragor(self) -> FragaTjanst:
        """Tjänsten för K20-frågor. Skapas vid första användning (inga kataloger vid start)."""
        with self._lock:
            if self._fragor is None:
                self._fragor = _skapa_fragetjanst(
                    self.konfig_fil, *self._fragekonfig, projektmapp=self.projektmapp
                )
            return self._fragor

    @property
    def forberaknad_lager(self) -> ForberaknadKommunLager | None:
        """Läs- och LRU-cache-klient för förberäknade kommunrutor i S3, eller None om ej aktiv."""
        with self._lock:
            if not self._forberaknad_lager_inlast:
                rot = self.konfig_fil.resolve().parent
                konfig_dict: Mapping[str, Any] | None = None
                if self.konfig_fil.is_file():
                    lokal = rot / "config.local.toml"
                    konfig_dict = las_konfig(self.konfig_fil, lokal)
                self._forberaknad_lager = forberaknad_lager_fran_miljo(
                    cache_rot=None,
                    konfig=konfig_dict,
                    bas_rot=rot,
                )
                self._forberaknad_lager_inlast = True
            return self._forberaknad_lager

    def forberaknade_geografier(self) -> dict[str, Any]:
        """Svar för `GET /api/geografi/forberaknade`: kommuner med förberäknade GPU-rutor."""
        lager = self.forberaknad_lager
        if lager is None:
            return {"s3_aktiv": False, "kommuner": []}
        try:
            kommuner = [
                {"kommun": kommun, "antal_rutor": len(lager.lista_rutor(kommun))}
                for kommun in lager.lista_kommuner()
            ]
        except (ForberaknadLagerFel, ObjektLagringFel) as exc:
            raise FlodenWebbFel(
                f"Kunde inte läsa förberäknade geografier: {exc}", status_kod=502
            ) from exc
        return {"s3_aktiv": True, "kommuner": kommuner}

    @property
    def kartverktyg(self) -> KartverktygTjanst:
        """Kartverktyget (rita planförslag). Skapas vid första användning."""
        fragor = self.fragor
        forb = self.forberaknad_lager
        with self._lock:
            if self._kartverktyg is None:
                self._kartverktyg = _skapa_kartverktyg(
                    self.konfig_fil,
                    fragor,
                    *self._kartkonfig,
                    geomapp=self.geomapp,
                    kraver_registerid=self.konto.aktiv,
                    forberaknad_lager=forb,
                    max_2d_celler=self._max_2d_celler,
                )
            return self._kartverktyg

    @property
    def vy3d(self) -> Vy3dTjanst:
        """3D-vyns buffertar (terräng, byggnader, resultat). Skapas vid första användning."""
        kv = self.kartverktyg
        fragor = self.fragor
        with self._lock:
            if self._vy3d is None:
                self._vy3d = Vy3dTjanst(fragor, kv)
            return self._vy3d

    @property
    def projekt_skapa(self) -> ProjektSkapaTjanst:
        """Geografier och nya projekt (`/api/geografier`, `POST /api/projekt`, MCP)."""
        with self._lock:
            if self._projektskapa is None:
                self._projektskapa = ProjektSkapaTjanst(
                    self, geomapp=self.geomapp, projektmapp=self.projektmapp
                )
            return self._projektskapa

    @property
    def projekt_installningar(self) -> ProjektInstallningarTjanst:
        """Byta namn på och radera ett projekt (`/api/projekt/<id>/namn` och `/radera`)."""
        with self._lock:
            if self._projektinst is None:
                self._projektinst = ProjektInstallningarTjanst(self)
            return self._projektinst

    @property
    def rapportjobb(self) -> RapportJobbTjanst:
        """Rapporter som skapas i webben, som jobb med status (K48)."""
        with self._lock:
            if self._rapportjobb is None:
                self._rapportjobb = RapportJobbTjanst(self)
            return self._rapportjobb

    def rapporter_for(self, projekt_id: str) -> list[dict[str, Any]]:
        """Projektets rapporter (R1) med kontrollens utfall och nedladdningsbara filer."""
        from rapport.skissrapport import RapportArkiv, sammanfattning

        arkiv = RapportArkiv(self.rapportmapp)
        return [sammanfattning(r, arkiv) for r in arkiv.lista(projekt_id)]

    def rapport_innehall(self, projekt_id: str, rapport_id: str) -> dict[str, Any]:
        """En rapports rubriker, påståenden och kontrollpunkter (förhandsvisning i webben)."""
        from rapport.skissrapport import RapportArkiv, RapportFel
        from webb.rapportvy import rapport_innehall

        arkiv = RapportArkiv(self.rapportmapp)
        try:
            r = arkiv.las(rapport_id)
        except RapportFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=404) from exc
        if r.projekt != projekt_id:
            raise FlodenWebbFel("Rapporten hör inte till projektet.", status_kod=404)
        return rapport_innehall(r, arkiv)

    def fragekatalog(self, query: Mapping[str, list[str]]) -> dict[str, Any]:
        """Svar för `GET /api/fragekatalog`: katalogens frågor med vad Floden kan belägga (R2).

        Filter (valfria): `omrade`, `villkor` (kommaseparerat), `text`, `ids` (kommaseparerat)."""
        from rapport.fragekatalog import Fragekatalog, FragekatalogFel, fraga_med_formaga

        fil = self.konfig_fil.resolve().parent / "docs" / "utredningar-stockholm" / "fragor.json"
        try:
            katalog = Fragekatalog.las_alla(fil) if fil.is_file() else Fragekatalog.las_alla()
        except FragekatalogFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=500) from exc

        def lista(namn: str) -> list[str] | None:
            v = [x.strip() for d in query.get(namn, []) for x in d.split(",") if x.strip()]
            return v or None

        text = (query.get("text") or [""])[0]
        fragor = katalog.sok(
            omrade=(query.get("omrade") or [""])[0] or None,
            villkor=lista("villkor"),
            text=text or None,
            ids=lista("ids"),
        )
        return {
            "antal": len(fragor),
            "granskningsdatum": katalog.granskningsdatum,
            "fragor": [fraga_med_formaga(f) for f in fragor],
            "anmarkning": "Katalogen är redaktionellt underlag sammanställt med AI-stöd och ska "
            "granskas; val av regel och bedömning avgörs per ärende.",
        }

    def rapportfil(
        self, projekt_id: str, rapport_id: str, fmt: str
    ) -> tuple[int, dict[str, str], bytes]:
        """Den senast exporterade Word- eller PDF-filen (oförändrad sedan exporten)."""
        from rapport.skissrapport import RapportArkiv, RapportFel

        typer = {
            "word": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "pdf": "application/pdf",
        }
        # `pdf-bilaga` och `word-bilaga` ger den tekniska bilagan, som är ett eget dokument
        bilaga = fmt.endswith("-bilaga")
        fmt = fmt.removesuffix("-bilaga")
        if fmt not in typer:
            raise FlodenWebbFel("Formatet ska vara 'word' eller 'pdf'.", status_kod=404)
        arkiv = RapportArkiv(self.rapportmapp)
        try:
            r = arkiv.las(rapport_id)
        except RapportFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=404) from exc
        if r.projekt != projekt_id:
            raise FlodenWebbFel("Rapporten hör inte till projektet.", status_kod=404)
        fil = arkiv.exportfil(r, fmt, bilaga=bilaga)
        if fil is None:
            raise FlodenWebbFel(
                f"Rapporten har ingen giltig {fmt}-export{' av bilagan' if bilaga else ''} "
                "(exportera efter en godkänd kontroll).",
                status_kod=404,
            )
        status, headers, kropp = _binart_svar(200, fil.read_bytes(), typer[fmt])
        headers["Content-Disposition"] = f'attachment; filename="{fil.name}"'
        return status, headers, kropp

    @property
    def projekt(self) -> ProjektTjanst:
        """Demokvarteret och geografiprojekt (ur demokörningarna och kartverktyget)."""
        return ProjektTjanst(self.fragor, kartverktyg=lambda: self.kartverktyg)

    def _demo_moduler(self) -> set[str]:
        """Domäner (modulnamn) som är förkörda i demon, ur demons översikt och frågornas lösare."""
        demo = self.fragor.demo()
        if not demo.get("finns"):
            return set()
        ut: set[str] = set()
        for ref, del_ in demo.get("delar", {}).items():
            if not isinstance(del_, dict) or "korning_id" not in del_:
                continue
            try:
                fraga = self.fragor.hamta_fraga(ref)
            except FlodenWebbFel:
                continue
            ut.update(a["doman"] for a in fraga.get("analyser", []) if a.get("doman"))
        return ut

    def hamta_sektioner(self) -> dict[str, Gatusektion]:
        """Läser gatusektioner från `config.toml` med separat lås och låsfri snabbväg."""
        cachad = self._sektioner_cache
        if cachad is not None:
            return cachad
        with self._sektioner_lock:
            if self._sektioner_cache is None:
                if self.konfig_fil.is_file():
                    sektioner = las_gatusektioner_fran_konfig(self.konfig_fil)
                else:
                    sektioner = {}
                self._sektioner_snapshot = [
                    sek.till_dict() for _, sek in sorted(sektioner.items())
                ]
                self._sektioner_cache = sektioner
            return self._sektioner_cache

    def _upptack_omraden(self) -> dict[str, Testfall]:
        try:
            fall_lista = hitta_testfall(self.testsvit_rot)
        except TestsvitFel as exc:
            raise FlodenWebbFel(f"Kunde inte läsa testsviten: {exc}", status_kod=500) from exc

        tillgangliga: dict[str, Testfall] = {}
        for fall in fall_lista:
            mark_fil = fall.mapp / "indata" / "mark.tif"
            if mark_fil.is_file():
                tillgangliga[fall.mapp.name] = fall
        return tillgangliga

    def ladda_omrade(self, omrade_id: str) -> LaddatOmrade:
        """Läser in och cachar K1-markmodell och sänkgraf för ett område."""
        with self._lock:
            if omrade_id in self._omrade_cache:
                return self._omrade_cache[omrade_id]

        katalog = self._upptack_omraden()
        fall = katalog.get(omrade_id)
        if fall is None:
            for kandidat in katalog.values():
                if kandidat.id.upper() == omrade_id.upper():
                    fall = kandidat
                    omrade_id = kandidat.mapp.name
                    break
        if fall is None:
            raise FlodenWebbFel(
                f"Okänt område '{omrade_id}'. Tillgängliga: {', '.join(sorted(katalog))}.",
                status_kod=404,
            )

        indata = fall.mapp / "indata"
        try:
            modell = _las_k1_markmodell(indata)
            regn_rader = las_regn_csv(indata / "regn.csv")
            regn_tid = tuple(float(r[0]) for r in regn_rader)
            regn_int = tuple(float(r[1]) for r in regn_rader)

            recept_fil = indata / "recept.json"
            if recept_fil.is_file():
                bas_sha = sha256_fil(recept_fil)
            else:
                bas_sha = sha256_bytes(omrade_id.encode("utf-8"))
        except (K1FormatFel, SankGrafFel, OSError) as exc:
            raise FlodenWebbFel(
                f"Kunde inte ladda område '{omrade_id}': {exc}",
                status_kod=500,
            ) from exc

        laddat = LaddatOmrade(
            omrade_id=omrade_id,
            fall=fall,
            mark_z=modell.mark_z,
            osakerhet_z=modell.osakerhet_z,
            markslag=modell.markslag,
            geo=modell.geo,
            brytlinjer=modell.brytlinjer,
            oppningar=modell.oppningar,
            regn_tid_s=regn_tid,
            regn_intensitet_mm_h=regn_int,
            bas_recept_sha256=bas_sha,
            kallor=DEFAULT_KALLOR,
            bas_graf=modell.bas_graf,
        )
        with self._lock:
            self._omrade_cache[omrade_id] = laddat
        return laddat

    def ladda_projektmodell(self, projekt_id: str) -> _K1Markmodell:
        """Projektets egen markmodell (en eller flera K1-rutor), cachad tills någon fil ändras.

        Oberoende av testsviten. Okänt projekt eller saknad markmodell ger 404; behörigheten
        kontrolleras av anroparen (`hantera_http`)."""
        rutor = self.projekt.markmodell_rutor(projekt_id)
        nyckel: tuple[str, tuple[tuple[str, int], ...]] = (
            projekt_id,
            tuple((str(m), (m / "mark.tif").stat().st_mtime_ns) for m in rutor),
        )
        with self._lock:
            cachad = self._projektmodell_cache.get(nyckel)
        if cachad is not None:
            return cachad
        try:
            modell = _las_k1_markmodell_rutor(rutor)
        except (K1FormatFel, SankGrafFel, OSError) as exc:
            raise FlodenWebbFel(
                f"Kunde inte ladda markmodellen för projektet '{projekt_id}': {exc}",
                status_kod=500,
            ) from exc
        with self._lock:
            self._projektmodell_cache = {
                k: v for k, v in self._projektmodell_cache.items() if k[0] != projekt_id
            }
            self._projektmodell_cache[nyckel] = modell
        return modell

    def halsa(self) -> dict[str, Any]:
        """Svar för `GET /api/halsa` (låsfri mot huvudlåset + ögonblicksbild av körkön)."""
        sektioner = self._sektioner_snapshot
        if sektioner is None:
            self.hamta_sektioner()
            sektioner = self._sektioner_snapshot or []
        fragor = self._fragor
        ko_status = (
            fragor.ko_status()
            if fragor is not None
            else {"koade": 0, "pagaende": 0, "max_ko": STANDARD_MAX_KO}
        )
        cachemapp = fragor.cachemapp if fragor is not None else self._cachemapp_sokvag
        if fragor is not None:
            exekutor_lage = fragor.exekutor_lage
        else:
            try:
                exekutor_lage = las_exekutor_lage()
            except ValueError:
                exekutor_lage = STANDARD_EXEKUTOR
        ledig_gb = disk_ledig_gb(cachemapp)
        varning_gb = las_disk_varning_gb()
        disk_varning = bool(
            ledig_gb is not None and math.isfinite(ledig_gb) and ledig_gb < varning_gb
        )
        return {
            "status": "ok",
            "version": API_VERSION,
            # Commiten avbildningen byggdes från (Dockerfile ARG FLODEN_COMMIT), annars null.
            "commit": os.environ.get("FLODEN_COMMIT") or None,
            "kontrakt": {
                "manifest": KONTRAKT_K0,
                "lapp": KONTRAKT_K3,
                "resultat": "K6/v1",
            },
            "epsg": EPSG_INTERN,
            "hojdsystem": HOJDSYSTEM,
            "kallor": list(DEFAULT_KALLOR),
            "gatusektioner": list(sektioner),
            "ko": ko_status,
            "minne_rss_mb": process_rss_mb(),
            "minne_grans_mb": cgroup_minne_grans_mb(),
            # Åtgärdsplan 2.2: budget för tunga jobb, platser, gräns per jobb och varningar.
            "minnesbudget": fragor.minnesbudget() if fragor is not None else None,
            "disk_ledig_gb": ledig_gb,
            "disk_varning": disk_varning,
            "exekutor": exekutor_lage,
            "mcp_utvecklingslage": os.environ.get("FLODEN_MCP_UTVECKLINGSLAGE") == "1",
        }

    def lista_omraden(self) -> dict[str, Any]:
        """Svar för `GET /api/omraden`."""
        katalog = self._upptack_omraden()
        poster: list[dict[str, Any]] = []
        for omrade_id, fall in sorted(katalog.items()):
            indata = fall.mapp / "indata"
            _, geo = las_geotiff(indata / "mark.tif")
            regn = las_regn_csv(indata / "regn.csv")
            bbox_3011 = [
                float(geo.x_min),
                float(geo.y_min),
                float(geo.x_max),
                float(geo.y_max),
            ]
            bbox_wgs84 = list(bbox_3011_till_wgs84(geo.x_min, geo.y_min, geo.x_max, geo.y_max))
            poster.append(
                {
                    "omrade_id": omrade_id,
                    "kod": fall.id,
                    "namn": fall.namn,
                    "grupp": fall.grupp,
                    "beskrivning": fall.beskrivning,
                    "bredd_px": int(geo.bredd),
                    "hojd_px": int(geo.hojd),
                    "upplosning_m": float(geo.pixelstorlek_x),
                    "bbox_3011": bbox_3011,
                    "bbox_wgs84": bbox_wgs84,
                    "standard_regn": {
                        "intensitet_mm_h": float(regn[0][1]),
                        "varaktighet_s": float(regn[-1][0] - regn[0][0]),
                    },
                    "kallor": list(DEFAULT_KALLOR),
                }
            )
        return {
            "epsg": EPSG_INTERN,
            "hojdsystem": HOJDSYSTEM,
            "omraden": poster,
        }

    def hamta_omrade_lager(self, omrade_id: str) -> dict[str, Any]:
        """Svar för `GET /api/omraden/<omrade_id>/lager`."""
        omrade = self.ladda_omrade(omrade_id)
        geo = omrade.geo

        hillshade = rendera_hillshade_png_base64(
            omrade.mark_z,
            omrade.markslag,
            pixelstorlek_m=geo.pixelstorlek_x,
        )
        bas_dyn = kor_dynamik_handelsestyrd(
            omrade.bas_graf,
            omrade.regn_tid_s,
            omrade.regn_intensitet_mm_h,
        )
        scenarier = _skapa_ensemble_scenarier(omrade.regn_tid_s, omrade.regn_intensitet_mm_h)
        bas_ens = kor_ensemble(omrade.bas_graf, scenarier, percentiler=(10.0, 50.0, 90.0))

        osak_giltig = omrade.osakerhet_z[np.isfinite(omrade.osakerhet_z)]
        osak_medel = float(np.mean(osak_giltig)) if osak_giltig.size > 0 else 0.0
        osak_max = float(np.max(osak_giltig)) if osak_giltig.size > 0 else 0.0

        bbox_3011 = [float(geo.x_min), float(geo.y_min), float(geo.x_max), float(geo.y_max)]
        bbox_wgs84 = list(bbox_3011_till_wgs84(geo.x_min, geo.y_min, geo.x_max, geo.y_max))
        max_skala = max(0.35, float(np.max(bas_ens.max_djup_percentiler_m[90.0])))

        return {
            "omrade_id": omrade.omrade_id,
            "kod": omrade.fall.id,
            "namn": omrade.fall.namn,
            "beskrivning": omrade.fall.beskrivning,
            "epsg": EPSG_INTERN,
            "hojdsystem": HOJDSYSTEM,
            "bas_recept_sha256": omrade.bas_recept_sha256,
            "upplosning_m": float(geo.pixelstorlek_x),
            "bredd_px": int(geo.bredd),
            "hojd_px": int(geo.hojd),
            "bbox_3011": bbox_3011,
            "bbox_wgs84": bbox_wgs84,
            "standard_regn": {
                "tid_s": list(omrade.regn_tid_s),
                "intensitet_mm_h": list(omrade.regn_intensitet_mm_h),
                "intensitet_mm_h_medel": float(omrade.regn_intensitet_mm_h[0]),
                "varaktighet_s": float(omrade.regn_tid_s[-1] - omrade.regn_tid_s[0]),
            },
            "hillshade": hillshade,
            "bas_max_djup": {
                **rendera_djup_png_base64(bas_dyn.max_djup_m, max_skala_m=max_skala),
                **_raster_statistik(bas_dyn.max_djup_m, geo),
            },
            "sankor": sankgraf_noder_till_geojson(omrade.bas_graf),
            "flodesvagar": sankgraf_flodesvagar_till_geojson(omrade.bas_graf),
            "brytlinjer": brytlinjer_till_geojson(omrade.brytlinjer),
            "byggnader": byggnader_till_geojson(omrade.markslag, geo),
            "osakerhet": {
                "mark_osakerhet_medel_m": osak_medel,
                "mark_osakerhet_max_m": osak_max,
                **_ensemble_payload(bas_ens, geo, max_skala_m=max_skala),
            },
            "gatusektioner": [sek.till_dict() for _, sek in sorted(self.hamta_sektioner().items())],
            "kallor": list(omrade.kallor),
        }

    kor_bifurkation_analys = _api_analys.kor_bifurkation_analys
    _tolka_intervall = _api_analys._tolka_intervall
    _ladda_analys_omrade = _api_analys._ladda_analys_omrade
    kor_intervall_analys = _api_analys.kor_intervall_analys
    kor_svf_intervall_analys = _api_analys.kor_svf_intervall_analys
    hamta_ekologi_analys = _api_analys.hamta_ekologi_analys
    kor_ekologi_analys = _api_analys.kor_ekologi_analys
    _kor_ekologi_geografi = _api_analys._kor_ekologi_geografi
    ekologi_natverk_lista = _api_analys.ekologi_natverk_lista
    kor_buller_optimering_analys = _api_analys.kor_buller_optimering_analys
    kor_luft_mkn_analys = _api_analys.kor_luft_mkn_analys
    _tolka_och_kor_celf = staticmethod(_api_analys._tolka_och_kor_celf)
    kor_ekologi_atgarder_celf = _api_analys.kor_ekologi_atgarder_celf
    kor_luft_atgarder_celf = _api_analys.kor_luft_atgarder_celf
    hamta_gyf_analys = _api_analys.hamta_gyf_analys
    kor_gyf_analys = _api_analys.kor_gyf_analys
    _validera_troskel_query = _api_analys._validera_troskel_query
    hamta_troskel_analys = _api_analys.hamta_troskel_analys
    hamta_troskel_bild = _api_analys.hamta_troskel_bild
    hamta_varmestress_analys = _api_analys.hamta_varmestress_analys
    kor_varmestress_analys = _api_analys.kor_varmestress_analys
    varmestress_lager_png = _api_analys.varmestress_lager_png
    varmestress_lager_tif = _api_analys.varmestress_lager_tif
    importera_cad = _api_analys.importera_cad
    exportera_cad = _api_analys.exportera_cad
    kor_buller_skiss_analys = _api_analys.kor_buller_skiss_analys
    buller_lager_png = _api_analys.buller_lager_png
    _projekt_mapp_eller_fel = _api_analys._projekt_mapp_eller_fel
    hamta_projekt_trafik_endpoint = _api_analys.hamta_projekt_trafik_endpoint
    spara_projekt_trafik_endpoint = _api_analys.spara_projekt_trafik_endpoint
    hamta_projekt_vader_luft_endpoint = _api_analys.hamta_projekt_vader_luft_endpoint
    hamta_luft_skiss_analys_endpoint = _api_analys.hamta_luft_skiss_analys_endpoint
    kor_luft_skiss_analys_endpoint = _api_analys.kor_luft_skiss_analys_endpoint
    hamta_projekt_ekologi_skrivbord_endpoint = _api_analys.hamta_projekt_ekologi_skrivbord_endpoint
    importera_projekt_ekologi_faltlager_endpoint = (
        _api_analys.importera_projekt_ekologi_faltlager_endpoint
    )

    kor_simulering = _api_simulering.kor_simulering
    lista_regn = _api_simulering.lista_regn
    kor_kumulativ_risk = _api_simulering.kor_kumulativ_risk
    generera_webb_rapport = _api_simulering.generera_webb_rapport
    kor_rutt_analys = _api_simulering.kor_rutt_analys

    projekt_for_fraga = _api_projekt.projekt_for_fraga
    konto_far_se_fraga = _api_projekt.konto_far_se_fraga
    fragor_for_konto = _api_projekt.fragor_for_konto
    _begart_projekt_ur_kropp = staticmethod(_api_projekt._begart_projekt_ur_kropp)
    projekt_for_start = _api_projekt.projekt_for_start
    _forhandsgranska_fraga_ref = _api_projekt._forhandsgranska_fraga_ref
    _rensa_cache_efter_flytt = _api_projekt._rensa_cache_efter_flytt
    flytta_projekt_endpoint = _api_projekt.flytta_projekt_endpoint
    _hantera_fragor = _api_projekt._hantera_fragor
    _hantera_kartverktyg = _api_projekt._hantera_kartverktyg
    _hantera_3d = _api_projekt._hantera_3d
    _hantera_korningar = _api_projekt._hantera_korningar
    projekt_for_korning = _api_projekt.projekt_for_korning
    korningsunderlag = _api_projekt.korningsunderlag
    konto_far_se_korning = _api_projekt.konto_far_se_korning
    korningar_for_konto = _api_projekt.korningar_for_konto
    projekt_lista_for = _api_projekt.projekt_lista_for
    _projekt_svar_for_konto = _api_projekt._projekt_svar_for_konto
    _hantera_projektflytt_http = _api_projekt._hantera_projektflytt_http
    _hantera_projektinstallning = _api_projekt._hantera_projektinstallning
    projekt_installningar_lokalt = _api_projekt.projekt_installningar_lokalt
    _hantera_skapa_projekt = _api_projekt._hantera_skapa_projekt
    _projekt_for_analys = _api_projekt._projekt_for_analys
    _registrerat_projekt = _api_projekt._registrerat_projekt

    hantera_forfragan = _api_http.hantera_forfragan
    hantera_http = _api_http.hantera_http
    snabbskiss_dagsljus = _api_snabbskiss.snabbskiss_dagsljus
    _hantera_arbetare_http = _api_arbetare.hantera_arbetare_http
    _statisk = _api_http._statisk



def skapa_http_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    testsvit_rot: str | Path | None = None,
    konfig_fil: str | Path = "config.toml",
    fragemappar: Sequence[str | Path] | None = None,
    cachemapp: str | Path | None = None,
    korningsmapp: str | Path | None = None,
    klientmapp: str | Path | None = None,
    konto: KontoAdapter | None = None,
) -> ThreadingHTTPServer:
    """Skapar en lokal `ThreadingHTTPServer` kopplad till `FlodenApiApp`.

    Klienten (`webb/dist`, om den är byggd) och API:t serveras från samma port; inloggningen styrs
    av `[konto]` i konfigurationen (standard `inloggning = "av"`, oförändrat beteende)."""
    app = FlodenApiApp(
        testsvit_rot=testsvit_rot,
        konfig_fil=konfig_fil,
        fragemappar=fragemappar,
        cachemapp=cachemapp,
        korningsmapp=korningsmapp,
        konto=konto,
        klientmapp=klientmapp,
    )
    return _api_http.bygg_http_server(app, host, port)


def main() -> None:
    """Startar Flodens lokala webb-API-server på http://127.0.0.1:8765 (utan inloggning)."""
    ap = argparse.ArgumentParser(prog="python -m webb.api", description=main.__doc__)
    ap.add_argument("--host", default="127.0.0.1", help="Standard 127.0.0.1 (bara den här datorn)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument(
        "--fragemapp",
        action="append",
        default=None,
        help="Mapp med K20-frågor (upprepa för flera). Standard: [webb] i config.toml.",
    )
    args = ap.parse_args()
    server = skapa_http_server(args.host, args.port, fragemappar=args.fragemapp)
    raw_host = server.server_address[0]
    host = raw_host.decode("utf-8") if isinstance(raw_host, bytes | bytearray) else str(raw_host)
    port = server.server_address[1]
    print(f"Floden API lyssnar på http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
