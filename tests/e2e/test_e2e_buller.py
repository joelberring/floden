"""E2E Tiers 1 & 2 för M-E2E-4 (Features F10–F12: Spår 4A & 4B buller).

F10: Spår 4A Rust-bullerkärna (`rust/buller_karna` / `buller.rust_brygga`) med
     bit-ekvivalens mot Python (`< 0,05 dB` över 27 tersband), lyfta högupplösta
     webbgränser (`<= 5 m` mark / `2 m` fokus, `3 m` fasadsteg, `max_vaningar=None`,
     upp till `5 000` fasadpunkter, `reflexordning=1`), CX23-prestanda (`< 10 s` för
     `>= 2 000` fasadpunkter, `< 2 200 MB` RSS) och ren Python-fallback.
F11: Spår 4A `L_AFmax` (SP Rapport 2006:12), tyst sida per `(byggnad_id, vaning)` enligt
     SFS 2015:216, våningsväljare/API samt 2D/3D-UI med bevarad `SKISS`-markering,
     A18-radgräns och låsta flaggor.
F12: Spår 4B Nord2000 grupp N-konformitet (Uppdrag 1 & 2, `kor_alla`, `arsmedel.py`
     enligt `VTT-R-02530-06`, `delmodell3..6`) med fortsatt låsta rapportspärrar
     (`NORD2000_KONFORM = False`, `RAPPORT_SPARRAD = True`, `metodstatus.toml` `16/16 skiss`).
"""

from __future__ import annotations

import importlib
import json
import math
import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from buller.akustik.band import a_vagning_db
from buller.banor.banfinnare import bygg_banuppsattning
from buller.emission.modell import Trafikflode, Vagemission
from buller.lagen.korning import kor_buller
from buller.lagen.profil import las_inbyggd_profil
from buller.losare_k21 import (
    METODSTATUS,
    NORD2000_KONFORM,
    RAPPORT_SPARRAD,
    BullerK21Fel,
    BullerNord2000,
)
from buller.nord2000.arsmedel import (
    VaderklassBas,
    berakna_arsmedel_rak_vag,
    berakna_lden_db,
    las_met_statistik,
)
from buller.nord2000.atmosfar import homogen_atmosfar, som_atmosfar
from buller.nord2000.delmodell4 import skarmstralar
from buller.nord2000.karna import STORSTA_A0_BANDFORMEL_DB, Nord2000Karna
from buller.nord2000.sammansattning import Sammansattningsval, terrangeffekt
from buller.nord2000.terrang_skarmar import Skarmform
from buller.operator.lager import Overforingslager
from buller.scen.bullerscen import Bullerscen, Vag
from buller.testfall.format import (
    Facit,
    Facitserie,
    N2kFall,
    Terrangdata,
    Trafikpost,
    Vagdata,
    hitta_fall,
    skriv_fall,
)
from buller.testfall.jamforelse import Utfall
from buller.testfall.korare import berakna_rak_vag, kor_alla, sammanstallning_md
from buller.typer import (
    ANTAL_BAND,
    TERSBAND_HZ,
    BullerFel,
    Byggnad,
    Kallsegment,
    Mottagare,
    Terrangprofil,
    Vader,
)
from geografi.modell import KONTRAKT_GEOGRAFI, lagra, skriv_manifest
from karna.analyslosare import LosarKontext
from karna.rutscenario import Ruta, RutScenario
from markmodell.byggnadsregister import ByggnadsPost
from rapport.r2_domaner import skapa_r2_fleromans_sammanfattning
from rapport.samlad import buller_sparr_info
from tests.e2e._stod import (
    REPO_ROT,
    grupp_n_tillganglig,
    kontrollera_a18_och_sparrar,
    mat_resursbudget_subproc,
    skriv_syntetisk_k1_v2_ruta,
)
from tests.konto.conftest import ANNA, ORIGIN, Miljo, Webblasare
from webb.api import FlodenApiApp
from webb.projektkalla import KONTRAKT_PROJEKT

E0 = 150000.0
N0 = 6580000.0

_BO = {
    "sub": "sub-bo-e2e-b",
    "email": "bo@example.test",
    "email_verified": True,
    "name": "Bo Läsare",
}
_DI = {
    "sub": "sub-di-e2e-b",
    "email": "di@example.test",
    "email_verified": True,
    "name": "Di Utomstående",
}


# ---------------------------------------------------------------------------
# Hjälpare
# ---------------------------------------------------------------------------


def _bygg_post(
    byggnad_id: str,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    *,
    hojd_m: float = 9.0,
    mark_rh2000: float = 10.0,
) -> ByggnadsPost:
    return ByggnadsPost(
        byggnad_id=byggnad_id,
        polygon=((x0, y0), (x1, y0), (x1, y1), (x0, y1)),
        hal=(),
        takhojd_rh2000=mark_rh2000 + hojd_m,
        markhojd_rh2000=mark_rh2000,
        hojd_m=hojd_m,
        kalla="e2e_buller",
    )


def _bygg_rutscenario(
    k1_mapp: Path,
    *,
    sida_m: float,
    origo_x: float = E0,
    origo_y: float = N0,
    scenario_id: str = "e2e-buller",
) -> RutScenario:
    ruta = Ruta(
        ruta_id=k1_mapp.name,
        mapp=k1_mapp,
        hash="a" * 64,
        x_min=origo_x,
        y_min=origo_y,
        x_max=origo_x + sida_m,
        y_max=origo_y + sida_m,
    )
    return RutScenario(id=scenario_id, nyckel="b" * 64, rutor=(ruta,))


def _kor_k21_buller(
    k1_mapp: Path,
    utmapp: Path,
    parametrar: Mapping[str, Any],
    *,
    sida_m: float,
    origo_x: float = E0,
    origo_y: float = N0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    utmapp.mkdir(parents=True, exist_ok=True)
    scen = _bygg_rutscenario(
        k1_mapp, sida_m=sida_m, origo_x=origo_x, origo_y=origo_y
    )
    losare = BullerNord2000()
    losare.kor(
        LosarKontext(
            utmapp=utmapp,
            scenario=scen,
            parametrar=dict(parametrar),
            indata={},
            beroenden={},
        )
    )
    sam = json.loads((utmapp / "buller_sammanfattning.json").read_text(encoding="utf-8"))
    fasad = json.loads((utmapp / "fasad_buller.geojson").read_text(encoding="utf-8"))
    return sam, fasad


class _BullerApiSele:
    """Självständig E2E-harness för `POST /api/analys/buller` med `ANNA`/`BO`/`DI`."""

    def __init__(
        self,
        rot: Path,
        miljo: Miljo,
        *,
        sida_m: float = 80.0,
        pixel_m: float = 5.0,
        byggnader: Sequence[ByggnadsPost] = (),
        brytlinjer: Sequence[Any] = (),
        fokus_bbox: tuple[float, float, float, float] | None = None,
    ) -> None:
        self.rot = rot
        self.miljo = miljo
        self.reg = miljo.register
        self.geo_rot = rot / "geo"
        self.proj_rot = rot / "projekt"
        storlek = round(sida_m / pixel_m)
        ruta_namn = f"mm_{int(round(E0))}_{int(round(N0))}"

        k1_tmp = rot / "bygge_k1"
        skriv_syntetisk_k1_v2_ruta(
            k1_tmp / ruta_namn,
            storlek=storlek,
            upplosning_m=pixel_m,
            origo_x=E0,
            origo_y=N0,
            byggnader=byggnader,
            brytlinjer=brytlinjer,
        )
        self.pmapp = self.proj_rot / "buller-e2e-kvarter"
        shutil.copytree(k1_tmp, self.pmapp / "k1_vatten")
        k1_lager = lagra(self.geo_rot, k1_tmp)
        _, manifest_sha = skriv_manifest(
            self.geo_rot,
            {
                "kontrakt": KONTRAKT_GEOGRAFI,
                "id": "syntgeo-e2e-buller",
                "version": "v1",
                "kommun": "goteborg",
                "karna_3011": [E0, N0, E0 + sida_m, N0 + sida_m],
                "gransen_3011": [E0, N0, E0 + sida_m, N0 + sida_m],
                "lager": {"k1_rutnat": {"sha256": k1_lager.sha256}},
                "kallor": {
                    "hojd": {"licens": "CC0-1.0", "kalla": "Syntetisk E2E"},
                    "byggnader": {"licens": "CC0-1.0", "kalla": "Syntetisk E2E"},
                },
                "oppen_for_mcp": True,
            },
        )

        org1 = self.reg.skapa_organisation("Göteborg Buller E2E")
        org2 = self.reg.skapa_organisation("Grannkommun E2E")
        anna = self.reg.forbered_konto("anna@example.test")
        self.reg.gor_organisationsadmin(anna, org1)
        bo = self.reg.forbered_konto("bo@example.test")
        self.reg.lagg_till_medlem(bo, org1, None, "e2e")
        di = self.reg.forbered_konto("di@example.test")
        self.reg.gor_organisationsadmin(di, org2)

        self.projekt_id, _ = self.reg.registrera_projekt_for_konto(
            anna, org1, "Buller E2E Kvarter"
        )
        self.reg.bjud_in(anna, self.projekt_id, "bo@example.test", "lasare")

        avgr = (
            list(fokus_bbox)
            if fokus_bbox is not None
            else [E0, N0, E0 + sida_m, N0 + sida_m]
        )
        (self.pmapp / "oppenhet.toml").write_text(
            'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n',
            encoding="utf-8",
        )
        (self.pmapp / "projekt.json").write_text(
            json.dumps(
                {
                    "kontrakt": KONTRAKT_PROJEKT,
                    "projekt_id": "buller-e2e-kvarter",
                    "register_id": self.projekt_id,
                    "namn": "Buller E2E Kvarter",
                    "kommun": "goteborg",
                    "geografi": "syntgeo-e2e-buller@v1",
                    "geografi_manifest_sha256": manifest_sha,
                    "avgransning_3011": avgr,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        fdir = self.pmapp / "fragor"
        fdir.mkdir(parents=True, exist_ok=True)
        (fdir / "skyfall.toml").write_text(
            'kontrakt = "K20/v1"\n'
            'fraga_id = "buller-e2e-skyfall"\n'
            'beskrivning = "Skyfall Buller E2E"\n\n'
            '[scenarier.bas]\nbas = "../k1_vatten"\n\n'
            '[[analyser]]\nid = "skyfall"\nlosare = "vatten.statisk_fyllning"\n'
            "parametrar = { regn_mm = 40.0 }\n",
            encoding="utf-8",
        )

        self.webb: dict[str, Webblasare] = {}
        for namn, claims in (("anna", ANNA), ("bo", _BO), ("di", _DI)):
            w = miljo.webblasare()
            assert w.logga_in(miljo.idp, claims)[0] == 302
            self.webb[namn] = w

        konfig = rot / "config.toml"
        konfig.write_text(
            '[webb]\nfragemappar = ["fragor"]\ncachemapp = "cache"\nkorningsmapp = "korningar"\n',
            encoding="utf-8",
        )
        tom_ts = rot / "tom_ts"
        tom_ts.mkdir(exist_ok=True)
        self.app = FlodenApiApp(
            testsvit_rot=tom_ts,
            konfig_fil=konfig,
            konto=miljo.adapter,
            geomapp=self.geo_rot,
            projektmapp=self.proj_rot,
            kartverktygsmapp=rot / "kartverktyg",
        )

    def stang(self) -> None:
        self.app.stang()

    def http_raw(
        self,
        vem: str | None,
        metod: str,
        sokvag: str,
        kropp: bytes | Mapping[str, Any] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        rub: dict[str, str] = {}
        if vem is not None:
            w = self.webb[vem]
            rub["Cookie"] = "; ".join(f"{k}={v}" for k, v in w.kakor.items())
            if metod != "GET":
                rub["Origin"] = ORIGIN
                rub.update(w.csrf_headers())
        if kropp is None:
            data = b""
        elif isinstance(kropp, bytes):
            data = kropp
        else:
            data = json.dumps(kropp).encode("utf-8")
        status, headers, body = self.app.hantera_http(metod, sokvag, rub, lambda: data)
        return status, {k.lower(): v for k, v in headers}, body

    def http(
        self,
        vem: str | None,
        metod: str,
        sokvag: str,
        kropp: bytes | Mapping[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        status, _, body = self.http_raw(vem, metod, sokvag, kropp)
        return status, json.loads(body.decode("utf-8")) if body else {}


def _tat_kvartersstad_byggnader(
    *,
    n_x: int = 10,
    n_y: int = 10,
    hojd_m: float = 15.0,
    sida_m: float = 400.0,
    vag_e: float | None = None,
) -> tuple[ByggnadsPost, ...]:
    """Genererar > 80 flervåningsbyggnader med en fri gatuaxel längs `vag_e`."""
    mitt_e = E0 + sida_m / 2.0 if vag_e is None else vag_e
    dx = (sida_m - 40.0) / n_x
    dy = (sida_m - 40.0) / n_y
    w = min(14.0, dx * 0.62)
    h = min(14.0, dy * 0.62)
    poster: list[ByggnadsPost] = []
    for ix in range(n_x):
        for iy in range(n_y):
            cx = E0 + 20.0 + ix * dx
            cy = N0 + 20.0 + iy * dy
            if abs((cx + w / 2.0) - mitt_e) < 16.0:
                continue
            poster.append(
                _bygg_post(
                    f"b_tat_{len(poster) + 1}",
                    cx,
                    cy,
                    cx + w,
                    cy + h,
                    hojd_m=hojd_m,
                )
            )
    return tuple(poster)


def _rak_vag_fall(
    fall_id: str,
    *,
    terrang: Terrangdata,
    vader: Vader | None = None,
    vader_tillagg: Mapping[str, float] | None = None,
    mottagare_x_m: float = 50.0,
    mottagare_hojd_m: float = 1.5,
    hastighet_km_h: float = 70.0,
    antal_fordon: float = 10000.0,
    status: str = "redo",
    indata_fullstandig: bool = True,
) -> N2kFall:
    return N2kFall(
        id=fall_id,
        namn=f"Syntetiskt fall {fall_id}",
        typ="nord2000_rak_vag",
        beskrivning="Syntetiskt E2E-testfall för grupp N.",
        status=status,
        kalla={"dokument": "Syntetisk E2E-referens", "sida": 1},
        indata_fullstandig=indata_fullstandig,
        indata_saknas=() if indata_fullstandig else ("saknad_geometri",),
        vag=Vagdata(kalla_x_m=0.0, antal_kallpunkter=15, vinkelupplosning_grader=5.0),
        mottagare_x_m=mottagare_x_m,
        mottagare_hojd_m=mottagare_hojd_m,
        terrang=terrang,
        trafik=(Trafikpost(1, antal_fordon, hastighet_km_h, "T"),),
        perioder_h={"T": 24.0},
        vader=Vader() if vader is None else vader,
        vader_tillagg={} if vader_tillagg is None else dict(vader_tillagg),
    )


def _syntetisk_met_statistik_celler(
    *, m3_andel_pct: str = "60", m8_andel_pct: str = "40"
) -> list[list[str]]:
    """9 Direction-tabeller (andel, temperatur, RH × dag/kväll/natt) för `las_met_statistik`."""
    rader: list[list[str]] = []
    for _ in range(3):
        rader.append(["Direction", "0", "90", "180", "270"])
        rader.append(["M3", m3_andel_pct, m3_andel_pct, m3_andel_pct, m3_andel_pct])
        rader.append(["M8", m8_andel_pct, m8_andel_pct, m8_andel_pct, m8_andel_pct])
        rader.append([])
    for _ in range(3):
        rader.append(["Direction", "0", "90", "180", "270"])
        rader.append(["M3", "10", "12", "14", "8"])
        rader.append(["M8", "15", "15", "15", "15"])
        rader.append([])
    for _ in range(3):
        rader.append(["Direction", "0", "90", "180", "270"])
        rader.append(["M3", "70", "75", "80", "65"])
        rader.append(["M8", "80", "80", "80", "80"])
        rader.append([])
    return rader


def _skapa_kompakt_scen_med_tva_hus() -> tuple[
    Bullerscen, list[Mottagare], list[Kallsegment], np.ndarray
]:
    """Kompakt 2-hus-scen med reflekterande väggar för Rust/Python reflex=1-jämförelse."""
    n = 16
    terrang = np.full((n, n), 10.0, dtype=np.float64)
    markslag = np.full((n, n), 4, dtype=np.uint8)
    hus1 = Byggnad(
        id="b1",
        e_m=np.array([E0 + 30.0, E0 + 44.0, E0 + 44.0, E0 + 30.0]),
        n_m=np.array([N0 + 24.0, N0 + 24.0, N0 + 56.0, N0 + 56.0]),
        tak_rh2000_m=22.0,
    )
    hus2 = Byggnad(
        id="b2",
        e_m=np.array([E0 + 56.0, E0 + 70.0, E0 + 70.0, E0 + 56.0]),
        n_m=np.array([N0 + 24.0, N0 + 24.0, N0 + 56.0, N0 + 56.0]),
        tak_rh2000_m=22.0,
    )
    vag = Vag(id="vag1", e_m=np.array([E0 + 50.0, E0 + 50.0]), n_m=np.array([N0 + 10.0, N0 + 70.0]))
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=E0,
        n_max_m=N0 + 80.0,
        cell_m=5.0,
        byggnader=(hus1, hus2),
        vagar=(vag,),
    )
    mottagare = [
        Mottagare(id=1, e_m=E0 + 44.5, n_m=N0 + 40.0, hojd_over_mark_m=2.0, byggnad_id="b1"),
        Mottagare(id=2, e_m=E0 + 55.5, n_m=N0 + 40.0, hojd_over_mark_m=2.0, byggnad_id="b2"),
        Mottagare(id=3, e_m=E0 + 29.5, n_m=N0 + 40.0, hojd_over_mark_m=2.0, byggnad_id="b1"),
        Mottagare(id=4, e_m=E0 + 50.0, n_m=N0 + 40.0, hojd_over_mark_m=2.0),
    ]
    kallor = [
        Kallsegment(
            id=0, e_m=E0 + 50.0, n_m=N0 + 25.0, hojd_over_mark_m=0.3, langd_m=20.0, vag_id="vag1"
        ),
        Kallsegment(
            id=1, e_m=E0 + 50.0, n_m=N0 + 45.0, hojd_over_mark_m=0.3, langd_m=20.0, vag_id="vag1"
        ),
        Kallsegment(
            id=2, e_m=E0 + 50.0, n_m=N0 + 55.0, hojd_over_mark_m=0.75, langd_m=20.0, vag_id="vag1"
        ),
    ]
    emission = Vagemission()
    lw_db = emission.ljudeffekt_db([Trafikflode(1, 10000.0, 50.0)], 20.0, 86400.0)
    lw = np.vstack([lw_db[1, :], lw_db[1, :], lw_db[2, :]])
    return scen, mottagare, kallor, lw


# ===========================================================================
# Feature F10: Spår 4A Rust-kärna (`buller_karna`) & lyfta gränser
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.target_milestone("M4")
def test_f10_t1_p2p_27band_parity_rust_vs_python() -> None:
    """Rust `berakna_p2p_batch_rust` ska matcha Python `Nord2000Karna` (< 0,05 dB / 27 band)."""
    rust_brygga = importlib.import_module("buller.rust_brygga")
    karna = Nord2000Karna()
    profiler = [
        # Plan mjuk mark
        Terrangprofil(
            x_m=np.array([0.0, 50.0]),
            z_m=np.array([10.0, 10.0]),
            flodesresistivitet_kNsm4=np.array([200.0]),
            rahet_m=np.array([0.0]),
            kalla_hojd_m=0.3,
            mottagare_hojd_m=2.0,
        ),
        # Plan hård asfalt
        Terrangprofil(
            x_m=np.array([0.0, 40.0]),
            z_m=np.array([10.0, 10.0]),
            flodesresistivitet_kNsm4=np.array([20000.0]),
            rahet_m=np.array([0.0]),
            kalla_hojd_m=0.01,
            mottagare_hojd_m=4.0,
        ),
        # Enkel skärm (bullerplank)
        Terrangprofil(
            x_m=np.array([0.0, 12.0, 12.2, 40.0]),
            z_m=np.array([10.0, 10.0, 13.5, 10.0]),
            flodesresistivitet_kNsm4=np.array([20000.0, 20000.0, 200.0]),
            rahet_m=np.array([0.0, 0.0, 0.0]),
            kalla_hojd_m=0.3,
            mottagare_hojd_m=2.0,
        ),
        # Dal / blandad mark med >12 brytpunkter (TC-101327-förenkling)
        Terrangprofil(
            x_m=np.linspace(0.0, 120.0, 16),
            z_m=10.0 - 2.5 * np.sin(np.linspace(0.0, math.pi, 16)),
            flodesresistivitet_kNsm4=np.full(15, 200.0),
            rahet_m=np.zeros(15),
            kalla_hojd_m=0.75,
            mottagare_hojd_m=2.0,
        ),
    ]
    vader = Vader()
    h_rust, _ = rust_brygga.berakna_p2p_batch_rust(
        profiler, [vader], forenkla_tc_101327=False
    )
    assert h_rust.shape == (len(profiler), 1, len(TERSBAND_HZ))
    assert np.all(np.isfinite(h_rust))

    for i, profil in enumerate(profiler):
        h_py = karna.overforing_db(profil, vader)
        max_diff = float(np.max(np.abs(h_rust[i, 0, :] - h_py)))
        assert max_diff < 0.05, f"Profil {i} avvek {max_diff:.4f} dB (>= 0,05 dB)"

    # Kontrollera även med TC-101327-förenkling aktiv mot `forenkla_terrang`.
    from buller.nord2000.terrang_forenkling import REGLER_TC_101327, forenkla_terrang

    h_rust_tc, _ = rust_brygga.berakna_p2p_batch_rust(
        [profiler[3]], [vader], forenkla_tc_101327=True
    )
    h_py_tc = karna.overforing_db(forenkla_terrang(profiler[3], REGLER_TC_101327), vader)
    assert float(np.max(np.abs(h_rust_tc[0, 0, :] - h_py_tc))) < 0.05


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.target_milestone("M4")
def test_f10_t1_reflexordning1_parity_rust_vs_python() -> None:
    """`reflexordning=1` i `kor_scen_rust` matchar Python (< 0,05 dB) och ökar reflexnivå."""
    from buller.losare_k21 import _nord2000_ovre_grans, _Nord2000ForenkladKarna

    rust_brygga = importlib.import_module("buller.rust_brygga")
    scen, mottagare, kallor, lw = _skapa_kompakt_scen_med_tva_hus()
    vader = Vader()
    a_vagn = a_vagning_db()
    karna = _Nord2000ForenkladKarna()
    skiss_1 = las_inbyggd_profil("skiss")

    res_rust_1 = rust_brygga.kor_scen_rust(
        scen,
        mottagare,
        kallor,
        lw,
        vader,
        a_vagn,
        reflexordning=1,
        felgrans_db=skiss_1.klustring_felgrans_db,
    )
    res_rust_0 = rust_brygga.kor_scen_rust(
        scen,
        mottagare,
        kallor,
        lw,
        vader,
        a_vagn,
        reflexordning=0,
        felgrans_db=skiss_1.klustring_felgrans_db,
    )

    banor_py = bygg_banuppsattning(
        scen, mottagare, kallor, maxradie_m=2000.0, reflexordning=1, egen_fasad_reflex=False
    )
    korning_py = kor_buller(
        mottagare=mottagare,
        kallor=kallor,
        lw_db=lw,
        vaderklasser=(vader,),
        parberaknare=banor_py.parberaknare(karna, (vader,)),
        ovre_grans=banor_py.ovre_grans_par(_nord2000_ovre_grans),
        a_vagning_db=a_vagn,
        karna=karna,
        profil=skiss_1,
        reflexordning=1,
        antal_banor=len(banor_py.banor),
    )

    diff = np.abs(res_rust_1.niva_a_db - korning_py.resultat.niva_a_db)
    assert float(np.max(diff)) < 0.05, (
        f"Reflex=1-avvikelse Rust vs Python: {float(np.max(diff)):.4f} dB"
    )
    # På mottagare 1 och 2 (mellan två motstående fasader) måste reflexordning=1 >= reflexordning=0.
    assert float(res_rust_1.niva_a_db[0]) > float(res_rust_0.niva_a_db[0])
    assert float(res_rust_1.niva_a_db[1]) > float(res_rust_0.niva_a_db[1])


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.target_milestone("M4")
def test_f10_t1_cad_buller_api_dense_urban_lifted_caps(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """Tät kvartersstad (> 80 hus): lyfta gränser ger våning > 4, > 60 pkt och reflex=1."""
    sida_m = 400.0
    vag_e = E0 + 200.0
    byggnader = _tat_kvartersstad_byggnader(
        n_x=10, n_y=10, hojd_m=15.0, sida_m=sida_m, vag_e=vag_e
    )
    assert len(byggnader) > 80

    sele = _BullerApiSele(
        tmp_path,
        e2e_miljo,
        sida_m=sida_m,
        pixel_m=5.0,
        byggnader=byggnader,
        fokus_bbox=(E0 + 100.0, N0 + 100.0, E0 + 300.0, N0 + 300.0),
    )
    try:
        payload = {
            "omrade_id": sele.projekt_id,
            "metod": "nord2000",
            "mottagarhojd_m": 2.0,
            "vagsegment": [
                {
                    "id": "huvudgata",
                    "koordinater": [[vag_e, N0 + 20.0], [vag_e, N0 + 380.0]],
                    "adt_fordon_dygn": 14000.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 10.0,
                }
            ],
        }
        status, svar = sele.http("anna", "POST", "/api/analys/buller", payload)
        assert status == 200, svar
        sam = svar["sammanfattning"]
        feats = svar["fasad_buller"]["features"]

        assert sam["reflexordning"] == 1
        assert sam["raster_cell_m"] <= 5.0
        assert 120 < len(feats) <= 5000
        assert all(
            f["properties"]["laeq_24h_dba"] is not None
            and math.isfinite(float(f["properties"]["laeq_24h_dba"]))
            for f in feats
        )
        vaningar = {int(f["properties"]["vaning"]) for f in feats}
        assert max(vaningar) > 4
    finally:
        sele.stang()


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.target_milestone("M4")
def test_f10_t1_cad_buller_api_fokus_2m_och_dockerfile_rust(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """`fokus_2m` (`raster_cell_m=2.0`) ger 2 m-PNG och `Dockerfile` bygger `buller_karna`."""
    hus = _bygg_post("b_fokus_1", E0 + 36.0, N0 + 24.0, E0 + 54.0, N0 + 48.0, hojd_m=12.0)
    sele = _BullerApiSele(tmp_path, e2e_miljo, sida_m=80.0, pixel_m=2.0, byggnader=(hus,))
    try:
        payload = {
            "omrade_id": sele.projekt_id,
            "metod": "nord2000",
            "mottagarhojd_m": 2.0,
            "raster_cell_m": 2.0,
            "vagsegment": [
                {
                    "id": "gata_v",
                    "koordinater": [[E0 + 12.0, N0 + 8.0], [E0 + 12.0, N0 + 72.0]],
                    "adt_fordon_dygn": 9000.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 8.0,
                }
            ],
        }
        status, svar = sele.http("anna", "POST", "/api/analys/buller", payload)
        assert status == 200, svar
        assert svar["sammanfattning"]["raster_cell_m"] == pytest.approx(2.0)

        png_url = svar["lager"]["ekvivalent_ljudniva_dba_fore"]["png"]
        st_png, _, png_bytes = sele.http_raw("bo", "GET", png_url)
        assert st_png == 200
        rgba = np.asarray(Image.open(BytesIO(png_bytes)).convert("RGBA"))
        assert int(np.count_nonzero(rgba[..., 3] == 0)) > 0
        assert int(np.count_nonzero(rgba[..., 3] == 255)) > 0

        dockerfile = (REPO_ROT / "Dockerfile").read_text(encoding="utf-8")
        assert "buller_karna" in dockerfile and "FLODEN_BULLER_KARNA" in dockerfile
    finally:
        sele.stang()


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.target_milestone("M4")
def test_f10_t1_dense_2000_facade_pts_cx23_runtime_and_rss_budget(tmp_path: Path) -> None:
    """`>= 2 000` fasadpunkter med `reflexordning=1` klarar `< 10 s` och `<= 2 200 MB` RSS."""
    sida_m = 450.0
    vag_e = E0 + 225.0
    byggnader = _tat_kvartersstad_byggnader(
        n_x=10, n_y=10, hojd_m=15.0, sida_m=sida_m, vag_e=vag_e
    )
    k1_mapp = tmp_path / "k1_dense_2000" / f"mm_{int(round(E0))}_{int(round(N0))}"
    skriv_syntetisk_k1_v2_ruta(
        k1_mapp,
        storlek=round(sida_m / 5.0),
        upplosning_m=5.0,
        origo_x=E0,
        origo_y=N0,
        byggnader=byggnader,
    )
    utmapp = tmp_path / "ut_dense_2000"
    kod = f"""
import json, os
from pathlib import Path
from buller.losare_k21 import BullerNord2000
from karna.analyslosare import LosarKontext
from karna.rutscenario import Ruta, RutScenario

os.environ["FLODEN_BULLER_RUST"] = "1"
ruta = Ruta(
    ruta_id={k1_mapp.name!r},
    mapp=Path({k1_mapp.as_posix()!r}),
    hash="a" * 64,
    x_min={E0},
    y_min={N0},
    x_max={E0 + sida_m},
    y_max={N0 + sida_m},
)
scen = RutScenario(id="dense-2000", nyckel="b" * 64, rutor=(ruta,))
utmapp = Path({utmapp.as_posix()!r})
utmapp.mkdir(parents=True, exist_ok=True)
param = {{
    "vagsegment": [{{
        "id": "v1",
        "koordinater": [[{vag_e}, {N0 + 15.0}], [{vag_e}, {N0 + sida_m - 15.0}]],
        "adt_fordon_dygn": 15000.0,
        "hastighet_km_h": 50.0,
        "andel_tung_pct": 10.0,
    }}],
    "raster_cell_m": 5.0,
    "max_rasterceller": 10000,
    "fasad_steg_m": 3.0,
    "max_vaningar": None,
    "max_fasadpunkter": 5000,
    "reflexordning": 1,
}}
BullerNord2000().kor(
    LosarKontext(
        utmapp=utmapp,
        scenario=scen,
        parametrar=param,
        indata={{}},
        beroenden={{}},
    )
)
sam = json.loads((utmapp / "buller_sammanfattning.json").read_text(encoding="utf-8"))
assert sam["antal_fasadpunkter"] >= 2000, sam["antal_fasadpunkter"]
assert sam["reflexordning"] == 1
"""
    tidsfaktor = max(1.0, float(os.environ.get("FLODEN_TIDSFAKTOR", "1.0")))
    grans_s = 10.0 * tidsfaktor
    timeout_s = 30.0 * tidsfaktor
    try:
        res = mat_resursbudget_subproc(kod, cwd=REPO_ROT, timeout_s=timeout_s)
    except subprocess.TimeoutExpired:
        pytest.fail(
            f"BullerNord2000 med >= 2 000 fasadpunkter överskred {timeout_s:.1f} s timeout "
            f"(M4 kräver < {grans_s:.1f} s)."
        )

    assert res["returncode"] == 0, res["stderr"]
    assert float(res["tid_barn_s"]) < grans_s, (
        f"Körtid {res['tid_barn_s']:.2f} s (>= {grans_s:.1f} s CX23-gräns)"
    )
    assert float(res["rss_topp_mb"]) <= 2200.0, f"Topp-RAM {res['rss_topp_mb']:.1f} MB (> 2200 MB)"


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.target_milestone("baseline")
def test_f10_t1_python_fallback_and_baseline_solver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Med `FLODEN_BULLER_RUST='0'` fungerar Python-fallbacken deterministiskt med låsta flaggor."""
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    hus1 = _bygg_post("b_py_1", E0 + 20.0, N0 + 12.0, E0 + 32.0, N0 + 24.0, hojd_m=6.0)
    hus2 = _bygg_post("b_py_2", E0 + 20.0, N0 + 32.0, E0 + 32.0, N0 + 44.0, hojd_m=6.0)
    k1_mapp = tmp_path / "k1_py_fb" / f"mm_{int(round(E0))}_{int(round(N0))}"
    skriv_syntetisk_k1_v2_ruta(
        k1_mapp,
        storlek=12,
        upplosning_m=5.0,
        origo_x=E0,
        origo_y=N0,
        byggnader=(hus1, hus2),
    )
    sam, fasad = _kor_k21_buller(
        k1_mapp,
        tmp_path / "ut_py_fb",
        {
            "vagsegment": [
                {
                    "id": "v_py",
                    "koordinater": [[E0 + 6.0, N0 + 6.0], [E0 + 6.0, N0 + 54.0]],
                    "adt_fordon_dygn": 8000.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 10.0,
                }
            ],
            "raster_cell_m": 10.0,
            "fasad_steg_m": 10.0,
            "reflexordning": 1,
        },
        sida_m=60.0,
    )
    assert sam["laeq_max_dba"] > 45.0
    assert sam["antal_fasadpunkter"] > 0
    assert len(fasad["features"]) == sam["antal_fasadpunkter"]
    assert sam["nord2000_konform"] is False
    assert sam["rapport_sparrad"] is False


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.target_milestone("M4")
def test_f10_t2_cx23_caps_5000_facade_and_10000_raster(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """`> 5 000` fasadpunkter eller `> 10 000` rasterceller begränsas rent av CX23-tak utan OOM."""
    # 1. > 10 000 rasterceller (240x240 m @ 2 m = 14 400 celler) -> tydligt HTTP 400-tak.
    hus = _bygg_post("b_cap_1", E0 + 80.0, N0 + 80.0, E0 + 100.0, N0 + 100.0, hojd_m=12.0)
    sele_r = _BullerApiSele(
        tmp_path / "raster_cap", e2e_miljo, sida_m=240.0, pixel_m=5.0, byggnader=(hus,)
    )
    try:
        st_400, fel = sele_r.http(
            "anna",
            "POST",
            "/api/analys/buller",
            {
                "omrade_id": sele_r.projekt_id,
                "raster_cell_m": 2.0,
                "vagsegment": [
                    {
                        "id": "v_cap",
                        "koordinater": [[E0 + 20.0, N0 + 20.0], [E0 + 20.0, N0 + 220.0]],
                        "adt_fordon_dygn": 5000.0,
                        "hastighet_km_h": 50.0,
                        "andel_tung_pct": 5.0,
                    }
                ],
            },
        )
        assert st_400 == 400
        assert "10000" in fel["fel"] or "mottagarceller" in fel["fel"]
    finally:
        sele_r.stang()

    # 2. > 5 000 fasadpunkter (90 st 24 m-hus -> 8 våningar med fasad_steg_m=2 m) -> cap <= 5 000.
    sida_m = 450.0
    vag_e = E0 + 225.0
    sub_rot = tmp_path / "subproc_cap"
    sub_rot.mkdir(parents=True, exist_ok=True)
    kod = f"""
import math
from pathlib import Path
from tests.konto.conftest import Miljo, bygg_konfig
from tests.konto.fake_idp import FalskIdp, Klocka
from konto.adapter import KontoAdapter
from konto.leverantor import google
from tests.e2e.test_e2e_buller import _BullerApiSele, _tat_kvartersstad_byggnader, E0, N0

tmp = Path({sub_rot.as_posix()!r})
kl = Klocka()
idp = FalskIdp(kl)
lev = google(idp.klient_id, idp.hemlighet, discovery_url=idp.discovery_url, issuers=(idp.issuer,))
konf = bygg_konfig(tmp, databas=tmp / "k.sqlite")
adp = KontoAdapter(konf, hamtare=idp, klocka=kl, leverantorer={{"google": lev}})
miljo = Miljo(adp, adp.register, idp, kl)
bygg = _tat_kvartersstad_byggnader(n_x=10, n_y=10, hojd_m=24.0, sida_m={sida_m}, vag_e={vag_e})
sele = _BullerApiSele(tmp / "app", miljo, sida_m={sida_m}, pixel_m=5.0, byggnader=bygg)
try:
    st, svar = sele.http(
        "anna",
        "POST",
        "/api/analys/buller",
        {{
            "omrade_id": sele.projekt_id,
            "metod": "nord2000",
            "fasad_steg_m": 2.0,
            "max_fasadpunkter": 7000,
            "vagsegment": [{{
                "id": "v_5k",
                "koordinater": [[{vag_e}, {N0 + 15.0}], [{vag_e}, {N0 + sida_m - 15.0}]],
                "adt_fordon_dygn": 12000.0,
                "hastighet_km_h": 50.0,
                "andel_tung_pct": 10.0,
            }}],
        }},
    )
    assert st in (200, 400), svar
    if st == 200:
        feats = svar["fasad_buller"]["features"]
        n_fp = len(feats)
        assert 120 < n_fp <= 5000, f"Fasadpunkter blev {{n_fp}} (förväntade 120 < n <= 5000)"
        assert not any(
            f["properties"]["laeq_24h_dba"] is None
            or not math.isfinite(float(f["properties"]["laeq_24h_dba"]))
            for f in feats
        )
    else:
        fel_txt = str(svar.get("fel", "")).lower()
        assert any(
            nyckel in fel_txt
            for nyckel in ("5000", "fasad", "max_fasadpunkter", "tak", "cap")
        ), f"Oväntat HTTP 400-fel utan CX23-fasadtak: {{svar}}"
finally:
    sele.stang()
"""
    tidsfaktor = max(1.0, float(os.environ.get("FLODEN_TIDSFAKTOR", "1.0")))
    try:
        res = mat_resursbudget_subproc(kod, cwd=REPO_ROT, timeout_s=25.0 * tidsfaktor)
    except subprocess.TimeoutExpired:
        pytest.fail("CX23-tak för > 5 000 fasadpunkter överskred 25 s timeout (utan M4-tak/Rust).")
    assert res["returncode"] == 0, res["stderr"]
    assert float(res["rss_topp_mb"]) <= 2200.0


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.target_milestone("baseline")
def test_f10_t2_zero_road_segments_and_zero_traffic_or_zero_heavy(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """Tom `vagsegment` avvisas (`400`/`BullerK21Fel`); 0 ÅDT & 0 % tungt ger aldrig `NaN`."""
    hus = _bygg_post("b_trafik_1", E0 + 30.0, N0 + 20.0, E0 + 45.0, N0 + 35.0, hojd_m=6.0)
    with pytest.raises(BullerK21Fel):
        BullerNord2000().validera_parametrar({"vagsegment": []})

    sele = _BullerApiSele(tmp_path / "api", e2e_miljo, sida_m=60.0, pixel_m=5.0, byggnader=(hus,))
    try:
        st_empty, _ = sele.http(
            "anna",
            "POST",
            "/api/analys/buller",
            {"omrade_id": sele.projekt_id, "vagsegment": []},
        )
        assert st_empty == 400

        # 0 ÅDT -> 200 med tydlig varning, ingen påhittad trafik och inga NaN.
        st_0, svar_0 = sele.http(
            "anna",
            "POST",
            "/api/analys/buller",
            {
                "omrade_id": sele.projekt_id,
                "raster_cell_m": 10.0,
                "vagsegment": [
                    {
                        "id": "noll_adt",
                        "koordinater": [[E0 + 8.0, N0 + 8.0], [E0 + 8.0, N0 + 52.0]],
                        "adt_fordon_dygn": 0.0,
                        "hastighet_km_h": 50.0,
                        "andel_tung_pct": 0.0,
                    }
                ],
            },
        )
        assert st_0 == 200, svar_0
        assert svar_0["sammanfattning"]["laeq_max_dba"] is None
        assert any("0" in v for v in svar_0["varningar"])
        for f in svar_0["fasad_buller"]["features"]:
            assert f["properties"]["laeq_24h_dba"] is None

        # 0 % tung trafik -> giltig lättfordonsberäkning utan NaN.
        st_l, svar_l = sele.http(
            "anna",
            "POST",
            "/api/analys/buller",
            {
                "omrade_id": sele.projekt_id,
                "raster_cell_m": 10.0,
                "vagsegment": [
                    {
                        "id": "endast_latt",
                        "koordinater": [[E0 + 8.0, N0 + 8.0], [E0 + 8.0, N0 + 52.0]],
                        "adt_fordon_dygn": 5000.0,
                        "hastighet_km_h": 50.0,
                        "andel_tung_pct": 0.0,
                    }
                ],
            },
        )
        assert st_l == 200, svar_l
        assert math.isfinite(float(svar_l["sammanfattning"]["laeq_max_dba"]))
    finally:
        sele.stang()


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.target_milestone("M4")
def test_f10_t2_missing_binary_auto_fallback_and_strict_rust_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saknad binär: `'auto'` faller tillbaka till Python, `'1'` ger `BullerRustFel`."""
    rust_brygga = importlib.import_module("buller.rust_brygga")

    monkeypatch.setenv("FLODEN_BULLER_RUST", "ogiltig_flagga")
    with pytest.raises(ValueError):
        rust_brygga.rust_lage()

    monkeypatch.setenv("FLODEN_BULLER_KARNA", "/finns/inte/buller_karna")
    monkeypatch.setattr(rust_brygga, "hitta_buller_karna", lambda *_a, **_kw: None)

    hus = _bygg_post("b_fb_1", E0 + 25.0, N0 + 15.0, E0 + 38.0, N0 + 30.0, hojd_m=6.0)
    k1_mapp = tmp_path / "k1_missing_bin" / f"mm_{int(round(E0))}_{int(round(N0))}"
    skriv_syntetisk_k1_v2_ruta(
        k1_mapp, storlek=12, upplosning_m=5.0, origo_x=E0, origo_y=N0, byggnader=(hus,)
    )
    param = {
        "vagsegment": [
            {
                "id": "v_fb",
                "koordinater": [[E0 + 8.0, N0 + 8.0], [E0 + 8.0, N0 + 52.0]],
                "adt_fordon_dygn": 6000.0,
                "hastighet_km_h": 50.0,
                "andel_tung_pct": 5.0,
            }
        ],
        "raster_cell_m": 10.0,
        "fasad_steg_m": 10.0,
    }

    monkeypatch.setenv("FLODEN_BULLER_RUST", "auto")
    sam_auto, _ = _kor_k21_buller(k1_mapp, tmp_path / "ut_auto", param, sida_m=60.0)
    assert math.isfinite(float(sam_auto["laeq_max_dba"]))

    monkeypatch.setenv("FLODEN_BULLER_RUST", "1")
    with pytest.raises((rust_brygga.BullerRustFel, BullerK21Fel)):
        _kor_k21_buller(k1_mapp, tmp_path / "ut_strict", param, sida_m=60.0)


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.target_milestone("baseline")
def test_f10_t2_degenerate_geometry_short_building_close_road_and_road_inside(
    tmp_path: Path,
) -> None:
    """Låg byggnad (0,0 m / 1,0 m), väg 0,5 m från fasad och väg i byggnad hanteras rent."""
    # 1. Låg byggnad (0,0 m samt 1,0 m < 1,5 m golvhöjd) ger 0 fasadpunkter utan division med noll.
    vanlig = _bygg_post("b_nara", E0 + 30.0, N0 + 18.0, E0 + 42.0, N0 + 36.0, hojd_m=6.0)
    for hojd_lag in (0.0, 1.0):
        lag_hus = _bygg_post(
            f"b_lag_{int(hojd_lag)}", E0 + 18.0, N0 + 18.0, E0 + 24.0, N0 + 24.0, hojd_m=hojd_lag
        )
        k1_lag = tmp_path / f"k1_lag_{int(hojd_lag)}" / f"mm_{int(round(E0))}_{int(round(N0))}"
        skriv_syntetisk_k1_v2_ruta(
            k1_lag, storlek=12, upplosning_m=5.0, origo_x=E0, origo_y=N0, byggnader=(lag_hus,)
        )
        sam_lag, fasad_lag = _kor_k21_buller(
            k1_lag,
            tmp_path / f"ut_lag_{int(hojd_lag)}",
            {
                "vagsegment": [
                    {
                        "id": "v_lag",
                        "koordinater": [[E0 + 8.0, N0 + 8.0], [E0 + 8.0, N0 + 52.0]],
                        "adt_fordon_dygn": 5000.0,
                        "hastighet_km_h": 50.0,
                        "andel_tung_pct": 10.0,
                    }
                ],
                "raster_cell_m": 10.0,
            },
            sida_m=60.0,
        )
        assert sam_lag["antal_fasadpunkter"] == 0
        assert fasad_lag["features"] == []
        assert math.isfinite(float(sam_lag["laeq_max_dba"]))

    # 2. Väg 0,5 m från fasad (x = E0 + 29,5, hus x = E0 + 30,0) -> inga NaN / division med noll.
    k1_nara = tmp_path / "k1_nara" / f"mm_{int(round(E0))}_{int(round(N0))}"
    skriv_syntetisk_k1_v2_ruta(
        k1_nara, storlek=12, upplosning_m=5.0, origo_x=E0, origo_y=N0, byggnader=(vanlig,)
    )
    sam_nara, fasad_nara = _kor_k21_buller(
        k1_nara,
        tmp_path / "ut_nara",
        {
            "vagsegment": [
                {
                    "id": "v_nara",
                    "koordinater": [[E0 + 29.5, N0 + 10.0], [E0 + 29.5, N0 + 50.0]],
                    "adt_fordon_dygn": 5000.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 10.0,
                }
            ],
            "raster_cell_m": 10.0,
            "fasad_steg_m": 10.0,
        },
        sida_m=60.0,
    )
    assert sam_nara["antal_fasadpunkter"] > 0
    assert all(
        math.isfinite(float(f["properties"]["laeq_24h_dba"])) for f in fasad_nara["features"]
    )

    # 3. Vägsegment rakt genom byggnad -> tydligt BullerK21Fel (aldrig tyst gissning).
    with pytest.raises(BullerK21Fel):
        _kor_k21_buller(
            k1_nara,
            tmp_path / "ut_inuti",
            {
                "vagsegment": [
                    {
                        "id": "v_inuti",
                        "koordinater": [[E0 + 36.0, N0 + 10.0], [E0 + 36.0, N0 + 50.0]],
                        "adt_fordon_dygn": 5000.0,
                        "hastighet_km_h": 50.0,
                        "andel_tung_pct": 10.0,
                    }
                ],
                "raster_cell_m": 10.0,
            },
            sida_m=60.0,
        )


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.target_milestone("baseline")
def test_f10_t2_invalid_reflexordning_rejected(tmp_path: Path, e2e_miljo: Miljo) -> None:
    """Ogiltig `reflexordning` (`-1`, `2`) nekas i API, K21 och `banfinnare`."""
    hus = _bygg_post("b_ref_1", E0 + 25.0, N0 + 20.0, E0 + 38.0, N0 + 35.0, hojd_m=6.0)
    vag_spec = [
        {
            "id": "v_ref",
            "koordinater": [[E0 + 8.0, N0 + 8.0], [E0 + 8.0, N0 + 52.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
    ]
    for ogiltig in (-1, 2):
        with pytest.raises(BullerK21Fel):
            BullerNord2000().validera_parametrar(
                {"vagsegment": vag_spec, "reflexordning": ogiltig}
            )

    scen, mottagare, kallor, _ = _skapa_kompakt_scen_med_tva_hus()
    for ogiltig in (-1, 2):
        with pytest.raises(BullerFel):
            bygg_banuppsattning(
                scen, mottagare, kallor, maxradie_m=500.0, reflexordning=ogiltig
            )

    sele = _BullerApiSele(tmp_path, e2e_miljo, sida_m=60.0, pixel_m=5.0, byggnader=(hus,))
    try:
        for ogiltig in (-1, 2):
            st, _ = sele.http(
                "anna",
                "POST",
                "/api/analys/buller",
                {"omrade_id": sele.projekt_id, "vagsegment": vag_spec, "reflexordning": ogiltig},
            )
            assert st == 400
    finally:
        sele.stang()


# ===========================================================================
# Feature F11: Spår 4A `L_AFmax`, tyst sida per `(byggnad_id, vaning)` & 2D/3D-UI
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("M4")
def test_f11_t1_lafmax_module_and_sp2006_12_point_passby(tmp_path: Path) -> None:
    """`buller.lafmax` beräknar ändlig `lafmax_dba` (SP 2006:12) i `fasad_buller.geojson`."""
    importlib.import_module("buller.lafmax")

    hus = _bygg_post("b_max_1", E0 + 25.0, N0 + 20.0, E0 + 38.0, N0 + 36.0, hojd_m=6.0)
    k1_mapp = tmp_path / "k1_lafmax" / f"mm_{int(round(E0))}_{int(round(N0))}"
    skriv_syntetisk_k1_v2_ruta(
        k1_mapp, storlek=14, upplosning_m=5.0, origo_x=E0, origo_y=N0, byggnader=(hus,)
    )

    def _param(hast: float, tung_pct: float) -> dict[str, Any]:
        return {
            "vagsegment": [
                {
                    "id": "v_max",
                    "koordinater": [[E0 + 8.0, N0 + 5.0], [E0 + 8.0, N0 + 65.0]],
                    "adt_fordon_dygn": 4000.0,
                    "hastighet_km_h": hast,
                    "andel_tung_pct": tung_pct,
                }
            ],
            "raster_cell_m": 10.0,
            "fasad_steg_m": 10.0,
        }

    sam_40_0, fas_40_0 = _kor_k21_buller(
        k1_mapp, tmp_path / "ut_40_0", _param(40.0, 0.0), sida_m=70.0
    )
    sam_40_20, fas_40_20 = _kor_k21_buller(
        k1_mapp, tmp_path / "ut_40_20", _param(40.0, 20.0), sida_m=70.0
    )
    sam_70_20, _ = _kor_k21_buller(
        k1_mapp, tmp_path / "ut_70_20", _param(70.0, 20.0), sida_m=70.0
    )

    for feat in fas_40_20["features"]:
        lafmax = feat["properties"]["lafmax_dba"]
        laeq = feat["properties"]["laeq_24h_dba"]
        assert isinstance(lafmax, int | float) and math.isfinite(float(lafmax))
        assert float(lafmax) > float(laeq)

    max_40_0 = float(sam_40_0["fasad_lafmax_max_dba"])
    max_40_20 = float(sam_40_20["fasad_lafmax_max_dba"])
    max_70_20 = float(sam_70_20["fasad_lafmax_max_dba"])
    assert max_40_20 > max_40_0
    assert max_70_20 > max_40_20

    # Analytisk punktpassage (SP 2006:12): summera energi över samtliga delkällhöjder (16,5 m).
    emission = Vagemission()
    lw_tung = emission.ljudeffekt_per_fordon_db(3, 70.0)
    karna = Nord2000Karna()
    a_vagn = a_vagning_db()
    vader = Vader()
    total_energi = 0.0
    for j, kalla_hojd in enumerate(emission.delkallhojder_m):
        if not bool(np.any(np.isfinite(lw_tung[j, :]))):
            continue
        profil = Terrangprofil(
            x_m=np.array([0.0, 16.5]),
            z_m=np.array([10.0, 10.0]),
            flodesresistivitet_kNsm4=np.array([20000.0]),
            rahet_m=np.array([0.0]),
            kalla_hojd_m=float(kalla_hojd),
            mottagare_hojd_m=1.5,
        )
        h_db = karna.overforing_db(profil, vader)
        lp_band = lw_tung[j, :] + h_db + a_vagn
        giltiga = np.isfinite(lp_band)
        if bool(np.any(giltiga)):
            total_energi += float(np.sum(10.0 ** (lp_band[giltiga] / 10.0)))
    analytisk_db = float(10.0 * np.log10(total_energi))
    assert abs(max_70_20 - analytisk_db) < 3.0


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("M4")
def test_f11_t1_tyst_sida_module_and_quiet_side_per_building_floor(tmp_path: Path) -> None:
    """`buller.tyst_sida` redovisar tyst sida per `(byggnad_id, vaning)` enligt SFS 2015:216."""
    importlib.import_module("buller.tyst_sida")

    # Stort hus (16 m djupt, 3 våningar = 9 m) mellan stark väg och avskärmad baksida.
    hus = _bygg_post("b_tyst_1", E0 + 28.0, N0 + 18.0, E0 + 48.0, N0 + 42.0, hojd_m=9.0)
    k1_mapp = tmp_path / "k1_tyst" / f"mm_{int(round(E0))}_{int(round(N0))}"
    skriv_syntetisk_k1_v2_ruta(
        k1_mapp, storlek=14, upplosning_m=5.0, origo_x=E0, origo_y=N0, byggnader=(hus,)
    )
    sam, _ = _kor_k21_buller(
        k1_mapp,
        tmp_path / "ut_tyst",
        {
            "vagsegment": [
                {
                    "id": "v_stark",
                    "koordinater": [[E0 + 10.0, N0 + 5.0], [E0 + 10.0, N0 + 65.0]],
                    "adt_fordon_dygn": 20000.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 10.0,
                }
            ],
            "raster_cell_m": 10.0,
            "fasad_steg_m": 5.0,
            "max_vaningar": None,
            "reflexordning": 0,
        },
        sida_m=70.0,
    )
    ts = sam["tyst_sida"]
    assert ts["antal_byggnad_vaningar"] >= 3
    rader = ts["per_byggnad_vaning"]
    assert len(rader) == ts["antal_byggnad_vaningar"]
    for rad in rader:
        assert rad["byggnad_id"] == "b_tyst_1"
        assert int(rad["vaning"]) >= 1
        assert rad["laeq_max_dba"] > 60.0
        assert rad["laeq_min_dba"] <= 55.0
        assert rad["lafmax_max_dba"] is not None
        assert rad["har_tyst_sida"] is True
        assert rad["klarar_2015_216"] is True


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("M4")
def test_f11_t1_api_floor_height_selector_and_skiss_metadata(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """`POST /api/analys/buller` stöder `mottagarhojd_m=8.0` (Plan 3) med `tyst_sida` & `SKISS`."""
    hus = _bygg_post("b_plan3", E0 + 28.0, N0 + 18.0, E0 + 46.0, N0 + 42.0, hojd_m=12.0)
    sele = _BullerApiSele(tmp_path, e2e_miljo, sida_m=70.0, pixel_m=5.0, byggnader=(hus,))
    try:
        st, svar = sele.http(
            "anna",
            "POST",
            "/api/analys/buller",
            {
                "omrade_id": sele.projekt_id,
                "metod": "nord2000",
                "mottagarhojd_m": 8.0,
                "raster_cell_m": 10.0,
                "vagsegment": [
                    {
                        "id": "v_p3",
                        "koordinater": [[E0 + 8.0, N0 + 6.0], [E0 + 8.0, N0 + 64.0]],
                        "adt_fordon_dygn": 10000.0,
                        "hastighet_km_h": 50.0,
                        "andel_tung_pct": 8.0,
                    }
                ],
            },
        )
        assert st == 200, svar
        sam = svar["sammanfattning"]
        assert sam["mottagarhojd_m"] == pytest.approx(8.0)
        assert "tyst_sida" in sam
        rader = sam["tyst_sida"]["per_byggnad_vaning"]
        assert {int(r["vaning"]) for r in rader} == {1, 2, 3, 4}
        assert len(rader) == 4
        feats = svar["fasad_buller"]["features"]
        assert feats
        assert all(
            f["properties"]["lafmax_dba"] is not None
            and math.isfinite(float(f["properties"]["lafmax_dba"]))
            for f in feats
        )
        assert svar["nord2000_konform"] is False
        assert svar["metodstatus"] == "skiss"
        assert svar["rapport_sparrad"] is False
    finally:
        sele.stang()


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("baseline")
def test_f11_t1_locked_flags_and_metodstatus_untouched() -> None:
    """Invarianter (`NORD2000_KONFORM=False`, `RAPPORT_SPARRAD=False`, `18/18 skiss`) är intakta."""
    assert NORD2000_KONFORM is False
    assert RAPPORT_SPARRAD is False
    assert METODSTATUS == "skiss"
    status = kontrollera_a18_och_sparrar(REPO_ROT)
    assert status["sparrar_ok"] is True
    assert status["nord2000_konform"] is False
    assert status["rapport_sparrad"] is False
    assert status["alla_metoder_skiss"] is True
    assert len(status["metodstatusar"]) == 18


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("baseline")
def test_f11_t1_a18_and_webb_noise_ui_tests_pass() -> None:
    """A18-radgräns (< 2 000) uppfylls för `api*.py`/`webb/src/**/*.ts` och UI-tester passerar."""
    status = kontrollera_a18_och_sparrar(REPO_ROT)
    assert status["a18_ok"] is True, (
        f"A18-övertramp: api={status['overtramp_api']} ts={status['overtramp_ts']}"
    )
    proc = subprocess.run(
        [
            "node",
            "--test",
            "src/flode/buller-tabell.test.ts",
            "src/flode/bullerflik.test.ts",
            "src/vy3d/buller.test.ts",
        ],
        cwd=str(REPO_ROT / "webb"),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("M4")
def test_f11_t2_sfs_2015_216_boundaries_60_55_70(tmp_path: Path) -> None:
    """SFS 2015:216 exakta trösklar: `60,0/60,1`, `55,0/55,1`, `<=70/>70` och undantagsregler."""
    importlib.import_module("buller.tyst_sida")

    hus = _bygg_post("b_grans_1", E0 + 28.0, N0 + 18.0, E0 + 44.0, N0 + 44.0, hojd_m=6.0)
    k1_mapp = tmp_path / "k1_2015_216" / f"mm_{int(round(E0))}_{int(round(N0))}"
    skriv_syntetisk_k1_v2_ruta(
        k1_mapp, storlek=14, upplosning_m=5.0, origo_x=E0, origo_y=N0, byggnader=(hus,)
    )

    def _kor_param(
        namn: str, vagsegment: list[dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        return _kor_k21_buller(
            k1_mapp,
            tmp_path / namn,
            {
                "vagsegment": vagsegment,
                "raster_cell_m": 10.0,
                "fasad_steg_m": 10.0,
                "max_vaningar": 1,
                "reflexordning": 0,
            },
            sida_m=70.0,
        )

    # 1. Exakt 60,0 vs 60,1 utan tyst sida (två symmetriska vägar så min > 55 dBA):
    def _vagar_sym(adt: float) -> list[dict[str, Any]]:
        return [
            {
                "id": "v_vast_60",
                "koordinater": [[E0 + 10.0, N0 + 5.0], [E0 + 10.0, N0 + 65.0]],
                "adt_fordon_dygn": adt,
                "hastighet_km_h": 50.0,
                "andel_tung_pct": 10.0,
            },
            {
                "id": "v_ost_60",
                "koordinater": [[E0 + 62.0, N0 + 5.0], [E0 + 62.0, N0 + 65.0]],
                "adt_fordon_dygn": adt,
                "hastighet_km_h": 50.0,
                "andel_tung_pct": 10.0,
            },
        ]

    sam_ref60, _ = _kor_param("ut_ref60", _vagar_sym(10000.0))
    laeq_max_ref = float(sam_ref60["tyst_sida"]["per_byggnad_vaning"][0]["laeq_max_dba"])
    adt_59_95 = 10000.0 * 10.0 ** ((59.95 - laeq_max_ref) / 10.0)
    adt_60_10 = 10000.0 * 10.0 ** ((60.10 - laeq_max_ref) / 10.0)

    sam_59, _ = _kor_param("ut_59_95", _vagar_sym(adt_59_95))
    rad_59 = sam_59["tyst_sida"]["per_byggnad_vaning"][0]
    assert 59.90 <= rad_59["laeq_max_dba"] <= 60.00
    assert rad_59["laeq_min_dba"] > 55.0
    assert rad_59["klarar_2015_216"] is True

    sam_60_1, _ = _kor_param("ut_60_10", _vagar_sym(adt_60_10))
    rad_60_1 = sam_60_1["tyst_sida"]["per_byggnad_vaning"][0]
    assert 60.00 < rad_60_1["laeq_max_dba"] <= 60.15
    assert rad_60_1["laeq_min_dba"] > 55.0
    assert rad_60_1["har_tyst_sida"] is False
    assert rad_60_1["klarar_2015_216"] is False

    # 2. laeq_max <= 60,0 med lafmax > 70,0 -> klarar_2015_216 is True (tyst sida krävs ej).
    sam_low_eq_high_max, _ = _kor_param(
        "ut_low_eq_high_max",
        [
            {
                "id": "v_tung_gles",
                "koordinater": [[E0 + 10.0, N0 + 5.0], [E0 + 10.0, N0 + 65.0]],
                "adt_fordon_dygn": 150.0,
                "hastighet_km_h": 70.0,
                "andel_tung_pct": 100.0,
            }
        ],
    )
    rad_low_eq = sam_low_eq_high_max["tyst_sida"]["per_byggnad_vaning"][0]
    assert rad_low_eq["laeq_max_dba"] <= 60.0
    assert rad_low_eq["lafmax_max_dba"] > 70.0
    assert rad_low_eq["klarar_2015_216"] is True

    # 3. Exakt 55,0 vs 55,1 på tyst sida + (laeq_max > 60, laeq_min <= 55,
    #    lafmax_exposed > 70, lafmax_quiet <= 70) -> har_tyst_sida=True & klarar_2015_216=True.
    def _vagar_55(adt_ost: float) -> list[dict[str, Any]]:
        return [
            {
                "id": "v_vast_55",
                "koordinater": [[E0 + 10.0, N0 + 5.0], [E0 + 10.0, N0 + 65.0]],
                "adt_fordon_dygn": 15000.0,
                "hastighet_km_h": 40.0,
                "andel_tung_pct": 10.0,
            },
            {
                "id": "v_ost_55",
                "koordinater": [[E0 + 56.0, N0 + 5.0], [E0 + 56.0, N0 + 65.0]],
                "adt_fordon_dygn": adt_ost,
                "hastighet_km_h": 40.0,
                "andel_tung_pct": 0.0,
            },
        ]

    _, fas_w0 = _kor_param("ut_w0", _vagar_55(0.0))
    _, fas_eref = _kor_param("ut_eref", _vagar_55(5000.0))
    e0_per_fp = {
        f["properties"]["fasadpunkt_id"]: 10.0 ** (float(f["properties"]["laeq_24h_dba"]) / 10.0)
        for f in fas_w0["features"]
    }
    k_per_fp = {
        f["properties"]["fasadpunkt_id"]: (
            10.0 ** (float(f["properties"]["laeq_24h_dba"]) / 10.0)
            - e0_per_fp[f["properties"]["fasadpunkt_id"]]
        )
        / 5000.0
        for f in fas_eref["features"]
    }

    def _adt_for_min(mal_dba: float) -> float:
        e_mal = 10.0 ** (mal_dba / 10.0)
        return max(
            (e_mal - e0_per_fp[fid]) / k
            for fid, k in k_per_fp.items()
            if e0_per_fp[fid] < e_mal and k > 0.0
        )

    sam_54_95, fas_54_95 = _kor_param("ut_54_95", _vagar_55(_adt_for_min(54.95)))
    rad_54_95 = sam_54_95["tyst_sida"]["per_byggnad_vaning"][0]
    assert rad_54_95["laeq_max_dba"] > 60.0
    assert 54.90 <= rad_54_95["laeq_min_dba"] <= 55.00
    assert rad_54_95["lafmax_max_dba"] > 70.0
    tysta_54 = [
        f for f in fas_54_95["features"] if float(f["properties"]["laeq_24h_dba"]) <= 55.0
    ]
    assert tysta_54
    assert all(float(f["properties"]["lafmax_dba"]) <= 70.0 for f in tysta_54)
    assert rad_54_95["har_tyst_sida"] is True
    assert rad_54_95["klarar_2015_216"] is True

    sam_55_10, _ = _kor_param("ut_55_10", _vagar_55(_adt_for_min(55.10)))
    rad_55_10 = sam_55_10["tyst_sida"]["per_byggnad_vaning"][0]
    assert rad_55_10["laeq_max_dba"] > 60.0
    assert 55.00 < rad_55_10["laeq_min_dba"] <= 55.15
    assert rad_55_10["har_tyst_sida"] is False
    assert rad_55_10["klarar_2015_216"] is False

    # 4. Tyst-sida LAFmax > 70,0 (laeq_max > 60, laeq_min <= 55, lafmax_quiet > 70) -> False.
    sam_c, fas_c = _kor_param(
        "ut_c",
        [
            {
                "id": "v_vast_c",
                "koordinater": [[E0 + 10.0, N0 + 5.0], [E0 + 10.0, N0 + 65.0]],
                "adt_fordon_dygn": 20000.0,
                "hastighet_km_h": 50.0,
                "andel_tung_pct": 10.0,
            },
            {
                "id": "v_ost_tung",
                "koordinater": [[E0 + 56.0, N0 + 5.0], [E0 + 56.0, N0 + 65.0]],
                "adt_fordon_dygn": 15.0,
                "hastighet_km_h": 45.0,
                "andel_tung_pct": 100.0,
            },
        ],
    )
    rad_c = sam_c["tyst_sida"]["per_byggnad_vaning"][0]
    assert rad_c["laeq_max_dba"] > 60.0
    assert rad_c["laeq_min_dba"] <= 55.0
    assert all(float(f["properties"]["lafmax_dba"]) > 70.0 for f in fas_c["features"])
    assert rad_c["har_tyst_sida"] is False
    assert rad_c["klarar_2015_216"] is False


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("M4")
def test_f11_t2_single_facade_point_no_sheltered_side(tmp_path: Path) -> None:
    """Byggnad med endast 1 fasadpunkt (ingen tyst sida) kraschar inte i `tyst_sida`."""
    importlib.import_module("buller.tyst_sida")
    hus = _bygg_post("b_en_pkt", E0 + 25.0, N0 + 20.0, E0 + 38.0, N0 + 35.0, hojd_m=3.0)
    k1_mapp = tmp_path / "k1_en_pkt" / f"mm_{int(round(E0))}_{int(round(N0))}"
    skriv_syntetisk_k1_v2_ruta(
        k1_mapp, storlek=12, upplosning_m=5.0, origo_x=E0, origo_y=N0, byggnader=(hus,)
    )
    sam, _ = _kor_k21_buller(
        k1_mapp,
        tmp_path / "ut_en_pkt",
        {
            "vagsegment": [
                {
                    "id": "v_en",
                    "koordinater": [[E0 + 8.0, N0 + 8.0], [E0 + 8.0, N0 + 52.0]],
                    "adt_fordon_dygn": 12000.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 10.0,
                }
            ],
            "raster_cell_m": 10.0,
            "max_fasadpunkter": 1,
        },
        sida_m=60.0,
    )
    assert sam["antal_fasadpunkter"] == 1
    rader = sam["tyst_sida"]["per_byggnad_vaning"]
    assert len(rader) == 1
    assert rader[0]["antal_punkter"] == 1
    assert rader[0]["laeq_min_dba"] == pytest.approx(rader[0]["laeq_max_dba"])
    assert rader[0]["laeq_max_dba"] > 60.0
    assert rader[0]["har_tyst_sida"] is False
    assert rader[0]["klarar_2015_216"] is False


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("M4")
def test_f11_t2_zero_heavy_vehicles_lafmax_consistent(tmp_path: Path) -> None:
    """`andel_tung_pct=0.0` ger giltig lättfordons-`lafmax_dba` (eller `None`), aldrig `NaN`."""
    importlib.import_module("buller.lafmax")
    hus = _bygg_post("b_latt_1", E0 + 25.0, N0 + 20.0, E0 + 38.0, N0 + 35.0, hojd_m=6.0)
    k1_mapp = tmp_path / "k1_latt" / f"mm_{int(round(E0))}_{int(round(N0))}"
    skriv_syntetisk_k1_v2_ruta(
        k1_mapp, storlek=12, upplosning_m=5.0, origo_x=E0, origo_y=N0, byggnader=(hus,)
    )
    sam, fasad = _kor_k21_buller(
        k1_mapp,
        tmp_path / "ut_latt",
        {
            "vagsegment": [
                {
                    "id": "v_latt",
                    "koordinater": [[E0 + 8.0, N0 + 8.0], [E0 + 8.0, N0 + 52.0]],
                    "adt_fordon_dygn": 5000.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 0.0,
                }
            ],
            "raster_cell_m": 10.0,
            "fasad_steg_m": 10.0,
        },
        sida_m=60.0,
    )
    feats = fasad["features"]
    assert feats
    for feat in feats:
        v = feat["properties"]["lafmax_dba"]
        laeq = feat["properties"]["laeq_24h_dba"]
        assert v is not None and math.isfinite(float(v))
        assert float(v) > float(laeq)
    assert float(sam["fasad_lafmax_max_dba"]) > 55.0


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("baseline")
def test_f11_t2_lasare_role_rejected_403_on_post_buller(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """Rollen `lasare` (`BO`) nekas alltid `403` på `POST /api/analys/buller`."""
    hus = _bygg_post("b_rbac_bo", E0 + 25.0, N0 + 20.0, E0 + 38.0, N0 + 35.0, hojd_m=6.0)
    sele = _BullerApiSele(tmp_path, e2e_miljo, sida_m=60.0, pixel_m=5.0, byggnader=(hus,))
    try:
        st, _ = sele.http(
            "bo",
            "POST",
            "/api/analys/buller",
            {
                "omrade_id": sele.projekt_id,
                "vagsegment": [
                    {
                        "id": "v_bo",
                        "koordinater": [[E0 + 8.0, N0 + 8.0], [E0 + 8.0, N0 + 52.0]],
                        "adt_fordon_dygn": 5000.0,
                        "hastighet_km_h": 50.0,
                        "andel_tung_pct": 10.0,
                    }
                ],
            },
        )
        assert st == 403
    finally:
        sele.stang()


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("baseline")
def test_f11_t2_unauthenticated_and_outsider_rejected(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """Oinloggat anrop ger `401` och utomstående (`DI`) ger `403` på `POST /api/analys/buller`."""
    hus = _bygg_post("b_rbac_401", E0 + 25.0, N0 + 20.0, E0 + 38.0, N0 + 35.0, hojd_m=6.0)
    sele = _BullerApiSele(tmp_path, e2e_miljo, sida_m=60.0, pixel_m=5.0, byggnader=(hus,))
    try:
        payload = {
            "omrade_id": sele.projekt_id,
            "vagsegment": [
                {
                    "id": "v_401",
                    "koordinater": [[E0 + 8.0, N0 + 8.0], [E0 + 8.0, N0 + 52.0]],
                    "adt_fordon_dygn": 5000.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 10.0,
                }
            ],
        }
        assert sele.http(None, "POST", "/api/analys/buller", payload)[0] == 401
        assert sele.http("di", "POST", "/api/analys/buller", payload)[0] == 403
    finally:
        sele.stang()


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("baseline")
def test_f11_t2_2d_3d_ui_handles_null_lafmax_and_missing_floor() -> None:
    """2D-tabell och 3D-fasadbuller i TS hanterar `lafmax_dba: null` och tom våning utan krasch."""
    js = """
import { tolkaFasadBullerTabell } from "./src/flode/buller-tabell.ts";
import {
  byggBuller3dUnderlag,
  byggBullerPunktBuffert,
  formateraBullerHover,
} from "./src/vy3d/buller.ts";

const feats = [
  {
    type: "Feature",
    geometry: { type: "Point", coordinates: [150010, 6580010] },
    properties: {
      fasadpunkt_id: "fp1",
      byggnad_id: "b1",
      vaning: 1,
      laeq_24h_dba: 58.2,
      lafmax_dba: null,
      z_rh2000_m: null,
      hojd_over_mark_m: 1.5,
    },
  },
];
const rader = tolkaFasadBullerTabell(null, feats);
const underlag = byggBuller3dUnderlag({ features: feats }, null, "test");
const buf99 = byggBullerPunktBuffert(
  underlag,
  { e: 150010, n: 6580010, z: 10 },
  { matt: "lafmax", vaning: 99 },
);
const hover = formateraBullerHover(underlag.punkter[0]);
console.log(JSON.stringify({ rader: rader.length, urval: buf99.urval.length, hover }));
""".strip()
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js],
        cwd=str(REPO_ROT / "webb"),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    ut = json.loads(proc.stdout.strip())
    assert ut["rader"] == 1
    assert ut["urval"] == 0
    assert "— dBA max" in ut["hover"]


# ===========================================================================
# Feature F12: Spår 4B Nord2000 grupp N-konformitet (Uppdrag 1 & 2) + spärrar
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.target_milestone("M6")
@pytest.mark.nord2000_grupp_n
@pytest.mark.skipif(not grupp_n_tillganglig(), reason="testsvit/N_nord2000 saknas lokalt")
def test_f12_t1_grupp_n_uppdrag_1_och_2_konformitet() -> None:
    """Grupp N (`kor_alla`): Uppdrag 1 & 2 (`N18R*`, `N18A1..A4`) uppfylls och lås är orörda."""
    resultat = kor_alla(Nord2000Karna(), Vagemission(), REPO_ROT / "testsvit" / "N_nord2000")
    assert len(resultat) >= 80
    per_id = {r.fall_id: r for r in resultat}

    # Uppdrag 1: de fyra tidigare underkända fallen ska vara godkända eller utredas (ej ej körbar).
    for fall_id in ("N18R052", "N18R062", "N18R102", "N18R103"):
        assert fall_id in per_id
        assert per_id[fall_id].utfall in (Utfall.GODKAND, Utfall.SKA_UTREDAS)

    # Uppdrag 2: de 15 'ska utredas'-fallen ska inte vara underkända eller ej körbara/ej facit.
    uppdrag2_utredas = (
        "N18R031",
        "N18R032",
        "N18R033",
        "N18R041",
        "N18R042",
        "N18R043",
        "N18R083",
        "N18R111",
        "N18R112",
        "N18R113",
        "N18R114",
        "N18R121",
        "N18R122",
        "N18R123",
        "N18R124",
    )
    for fall_id in uppdrag2_utredas:
        assert fall_id in per_id
        assert per_id[fall_id].utfall in (Utfall.GODKAND, Utfall.SKA_UTREDAS)

    # Uppdrag 2: årsmedelfallen (N18A1..N18A4) ska finnas med och utvärderas utan underkännande.
    for fall_id in ("N18A1", "N18A2", "N18A3", "N18A4"):
        assert fall_id in per_id
        assert per_id[fall_id].utfall in (Utfall.GODKAND, Utfall.SKA_UTREDAS, Utfall.EJ_KORBAR)
        assert isinstance(per_id[fall_id].kommentar, str) and len(per_id[fall_id].kommentar) > 0

    assert NORD2000_KONFORM is False
    assert RAPPORT_SPARRAD is False


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.target_milestone("baseline")
def test_f12_t1_kor_alla_och_sammanstallning_syntetisk_grupp_n(tmp_path: Path) -> None:
    """`kor_alla` + `sammanstallning_md` kör syntetiska fall med GODKAND/EJ_FACIT/EJ_KORBAR."""
    karna = Nord2000Karna()
    emission = Vagemission()
    terrang = Terrangdata((0.0, 50.0), (0.0, 0.0), (200.0,), (0.0,))
    fall_ok = _rak_vag_fall("N_SYN_1", terrang=terrang)
    # Räkna exakt referens via enskild körning så facit ger GODKAND.
    ber_ref = berakna_rak_vag(karna, emission, fall_ok, a_vagning_db())
    ber_laeq = float(ber_ref.totalnivaer_db["LAeq_24h"])
    ber_leq = ber_ref.spektrum_db["Leq_24h"]

    res_single = tmp_path / "grupp_n"
    skriv_fall(
        fall_ok,
        res_single / "N_SYN_1",
        Facit(
            ar_facit=True,
            ar_facit_skal="syntetisk",
            metodversion="0.4.0",
            kalla={"dokument": "Syntetisk"},
            serier=(Facitserie("s1", {}, {"LAeq_24h": ber_laeq}, {"Leq_24h": ber_leq}),),
        ),
    )
    skriv_fall(
        _rak_vag_fall("N_SYN_2", terrang=terrang),
        res_single / "N_SYN_2",
        Facit(
            ar_facit=False,
            ar_facit_skal="äldre version",
            metodversion="old",
            kalla={"dokument": "Syntetisk"},
            serier=(Facitserie("s1", {}, {"LAeq_24h": 50.0}, {}),),
        ),
    )
    skriv_fall(
        _rak_vag_fall(
            "N_SYN_3",
            terrang=terrang,
            status="ofullstandig",
            indata_fullstandig=False,
            vader=Vader(vind_m_s=3.0),
            vader_tillagg={},  # Saknad vindriktning -> EJ_KORBAR
        ),
        res_single / "N_SYN_3",
        Facit(
            ar_facit=True,
            ar_facit_skal="syntetisk",
            metodversion="0.4.0",
            kalla={"dokument": "Syntetisk"},
            serier=(Facitserie("s1", {}, {"LAeq_24h": 50.0}, {}),),
        ),
    )

    resultat = kor_alla(karna, emission, res_single)
    per_id = {r.fall_id: r for r in resultat}
    assert per_id["N_SYN_1"].utfall is Utfall.GODKAND
    assert per_id["N_SYN_2"].utfall is Utfall.EJ_FACIT
    assert per_id["N_SYN_3"].utfall is Utfall.EJ_KORBAR
    assert all("Kärnan är inte Nord2000-konform." in r.kommentar for r in resultat)

    md = sammanstallning_md(resultat)
    assert "Antal fall: 3." in md
    assert "N_SYN_1" in md and "N_SYN_2" in md and "N_SYN_3" in md


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.target_milestone("baseline")
def test_f12_t1_uppdrag1_dal_och_dubbeldal_delmodell3_fysik() -> None:
    """Uppdrag 1-regim (dal & dubbeldal): `delmodell3` ger ändliga, ordnade band."""
    karna = Nord2000Karna()
    dal = Terrangprofil(
        x_m=np.array([0.0, 20.0, 50.0, 80.0, 100.0]),
        z_m=np.array([5.0, 0.0, 0.0, 0.0, 5.0]),
        flodesresistivitet_kNsm4=np.full(4, 200.0),
        rahet_m=np.zeros(4),
        kalla_hojd_m=0.3,
        mottagare_hojd_m=1.5,
    )
    dubbeldal = Terrangprofil(
        x_m=np.array([0.0, 15.0, 35.0, 50.0, 65.0, 85.0, 100.0]),
        z_m=np.array([4.0, 0.0, 0.0, 2.0, 0.0, 0.0, 4.0]),
        flodesresistivitet_kNsm4=np.full(6, 200.0),
        rahet_m=np.zeros(6),
        kalla_hojd_m=0.3,
        mottagare_hojd_m=1.5,
    )
    for prof in (dal, dubbeldal):
        res_med = karna.berakna(prof, Vader(vind_m_s=3.0))
        res_mot = karna.berakna(prof, Vader(vind_m_s=-3.0))
        assert "3" in res_med.delmodell
        assert "3" in res_mot.delmodell
        assert np.all(np.isfinite(res_med.overforing_db))
        assert np.all(np.isfinite(res_mot.overforing_db))
        # Nedåtböjning (medvind) dämpar mindre än stark skuggzon i motvind vid höga frekvenser.
        assert float(np.mean(res_med.overforing_db[-6:])) > float(
            np.mean(res_mot.overforing_db[-6:])
        )


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.target_milestone("baseline")
def test_f12_t1_uppdrag2_arsmedel_viktinvariant_och_lden() -> None:
    """Uppdrag 2 (`arsmedel.py`): vikter som summerar till `1,0` ger deterministisk `L_den`."""
    met = las_met_statistik(_syntetisk_met_statistik_celler())
    for riktning in (0.0, 45.0, 90.0, 180.0, 270.0):
        viktsumma = sum(v for v, _, _ in met.dag.for_riktning(riktning).values())
        assert viktsumma == pytest.approx(1.0, abs=1e-12)

    klasser = {
        "M3": VaderklassBas(
            "M3", vind_m_s=2.0, dt_dz_k_m=0.0, std_vind_m_s=0.3,
            std_dt_dz_k_m=0.01, cv2=0.02, ct2=0.01,
        ),
        "M8": VaderklassBas(
            "M8", vind_m_s=-2.0, dt_dz_k_m=0.02, std_vind_m_s=0.3,
            std_dt_dz_k_m=0.01, cv2=0.02, ct2=0.01,
        ),
    }
    fall = N2kFall(
        id="N18A1",
        namn="Syntetiskt årsmedel",
        typ="nord2000_arsmedel",
        beskrivning="Syntetisk årsmedelkörning",
        status="ofullstandig",
        kalla={"dokument": "Syntetisk VTT-R-02530-06"},
        indata_fullstandig=False,
        indata_saknas=("extern",),
        mottagare_x_m=50.0,
        mottagare_hojd_m=1.5,
        terrang=Terrangdata((0.0, 50.0), (0.0, 0.0), (200.0,), (0.0,)),
        ovrigt={
            "antal_fordon_dag": 8000.0,
            "antal_fordon_kvall": 1000.0,
            "antal_fordon_natt": 1000.0,
            "hastighet_km_h": 70.0,
        },
    )
    res1 = berakna_arsmedel_rak_vag(
        Nord2000Karna(),
        Vagemission(),
        fall,
        met,
        klasser,
        90.0,
        a_vagning_db(),
        antal_kallpunkter=11,
        vinkelupplosning_grader=5.0,
    )
    res2 = berakna_arsmedel_rak_vag(
        Nord2000Karna(),
        Vagemission(),
        fall,
        met,
        klasser,
        90.0,
        a_vagning_db(),
        antal_kallpunkter=11,
        vinkelupplosning_grader=5.0,
    )
    np.testing.assert_array_equal(res1.lden_spektrum_db, res2.lden_spektrum_db)
    vantat_lden = berakna_lden_db(
        res1.ldag_spektrum_db, res1.lkvall_spektrum_db, res1.lnatt_spektrum_db
    )
    np.testing.assert_allclose(res1.lden_spektrum_db, vantat_lden, atol=1e-10)


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.target_milestone("baseline")
def test_f12_t1_sparrar_och_metodstatus_ororda_efter_grupp_n() -> None:
    """`NORD2000_KONFORM=False`, `RAPPORT_SPARRAD=True` och `metodstatus.toml` förblir orörda."""
    assert NORD2000_KONFORM is False
    assert RAPPORT_SPARRAD is False
    assert Nord2000Karna.nord2000_konform is False
    assert buller_sparr_info()["sparrad"] is False
    assert buller_sparr_info()["skissrapport_tillaten"] is True
    status = kontrollera_a18_och_sparrar(REPO_ROT)
    assert status["sparrar_ok"] is True


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.target_milestone("baseline")
def test_f12_t2_saknad_grupp_n_katalog_hanteras_rent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saknad `testsvit/N_nord2000` ger `grupp_n_tillganglig() is False` och tydligt `BullerFel`."""
    import tests.e2e._stod as stod_mod

    monkeypatch.setattr(stod_mod, "REPO_ROT", tmp_path)
    assert stod_mod.grupp_n_tillganglig() is False

    with pytest.raises(BullerFel):
        hitta_fall(tmp_path / "N_nord2000")
    with pytest.raises(BullerFel):
        kor_alla(Nord2000Karna(), Vagemission(), tmp_path / "N_nord2000")

    tom = tmp_path / "tom_n"
    tom.mkdir()
    assert kor_alla(Nord2000Karna(), Vagemission(), tom) == []


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.target_milestone("baseline")
def test_f12_t2_overforingslager_avvisar_negativa_och_icke_ett_vikter() -> None:
    """`Overforingslager` och `arsmedel` avvisar felaktiga vikter och saknade VTT-klasser."""
    for ogiltiga_vikter in (np.array([-0.2, 1.2]), np.array([0.4, 0.4])):
        with pytest.raises(BullerFel):
            Overforingslager(
                mottagare_id=np.array([0], dtype=np.int64),
                mottagare_e_m=np.array([0.0]),
                mottagare_n_m=np.array([0.0]),
                kalla_id=np.array([0], dtype=np.int64),
                kalla_e_m=np.array([10.0]),
                kalla_n_m=np.array([0.0]),
                vaderklass_vikter=ogiltiga_vikter,
                par_mottagare_index=np.array([0], dtype=np.int64),
                par_kalla_index=np.array([0], dtype=np.int64),
                h_db=np.zeros((1, 2, ANTAL_BAND)),
                kall_ordning=np.array([0], dtype=np.int64),
                rest_mottagare_index=np.array([], dtype=np.int64),
                rest_start=np.array([], dtype=np.int64),
                rest_slut=np.array([], dtype=np.int64),
                rest_grans_db=np.zeros((0, ANTAL_BAND)),
            )

    with pytest.raises(BullerFel):
        berakna_lden_db(60.0, 60.0, 60.0, timmar=(12.0, 4.0, 9.0))

    met = las_met_statistik(_syntetisk_met_statistik_celler())
    fall = N2kFall(
        id="N18A1",
        namn="Saknad VTT",
        typ="nord2000_arsmedel",
        beskrivning="Saknar klass",
        status="ofullstandig",
        kalla={"dokument": "Syntetisk"},
        indata_fullstandig=False,
        indata_saknas=("VTT",),
        mottagare_x_m=50.0,
        mottagare_hojd_m=1.5,
        terrang=Terrangdata((0.0, 50.0), (0.0, 0.0), (200.0,), (0.0,)),
        ovrigt={
            "antal_fordon_dag": 1000.0,
            "antal_fordon_kvall": 200.0,
            "antal_fordon_natt": 300.0,
            "hastighet_km_h": 70.0,
        },
    )
    with pytest.raises(BullerFel, match="VTT-R-02530-06"):
        berakna_arsmedel_rak_vag(
            Nord2000Karna(), Vagemission(), fall, met, {}, 90.0, a_vagning_db()
        )


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.target_milestone("M6")
def test_f12_t2_arsmedel_avvisar_negativa_eller_icke_ett_periodvikter() -> None:
    """`arsmedel` avvisar negativa eller icke-ett-summerande riktningsvikter."""
    klasser = {
        "M3": VaderklassBas(
            "M3", vind_m_s=2.0, dt_dz_k_m=0.0, std_vind_m_s=0.3,
            std_dt_dz_k_m=0.01, cv2=0.02, ct2=0.01,
        ),
        "M8": VaderklassBas(
            "M8", vind_m_s=-2.0, dt_dz_k_m=0.02, std_vind_m_s=0.3,
            std_dt_dz_k_m=0.01, cv2=0.02, ct2=0.01,
        ),
    }
    fall = N2kFall(
        id="N18A1",
        namn="Ogiltiga vikter",
        typ="nord2000_arsmedel",
        beskrivning="Viktvalidering",
        status="ofullstandig",
        kalla={"dokument": "Syntetisk"},
        indata_fullstandig=False,
        indata_saknas=("extern",),
        mottagare_x_m=50.0,
        mottagare_hojd_m=1.5,
        terrang=Terrangdata((0.0, 50.0), (0.0, 0.0), (200.0,), (0.0,)),
        ovrigt={
            "antal_fordon_dag": 1000.0,
            "antal_fordon_kvall": 200.0,
            "antal_fordon_natt": 300.0,
            "hastighet_km_h": 70.0,
        },
    )
    # Halverad viktsumma (0,30 + 0,20 = 0,50 != 1,0) eller negativ vikt (-0,10).
    for m3_pct, m8_pct in (("30", "20"), ("-10", "110")):
        met = las_met_statistik(
            _syntetisk_met_statistik_celler(m3_andel_pct=m3_pct, m8_andel_pct=m8_pct)
        )
        with pytest.raises((BullerFel, ValueError)):
            berakna_arsmedel_rak_vag(
                Nord2000Karna(),
                Vagemission(),
                fall,
                met,
                klasser,
                90.0,
                a_vagning_db(),
                antal_kallpunkter=3,
                vinkelupplosning_grader=5.0,
            )


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.target_milestone("baseline")
def test_f12_t2_delmodell3_till_6_extremt_avstand_och_nollhojd() -> None:
    """`delmodell3..6`: `1 m` mot `2 000 m` och nollhöjd (`0,0 m` -> `0,01 m`) förblir ändliga."""
    karna = Nord2000Karna()
    vader = Vader()
    p_nara = Terrangprofil(
        x_m=np.array([0.0, 1.0]),
        z_m=np.array([0.0, 0.0]),
        flodesresistivitet_kNsm4=np.array([200.0]),
        rahet_m=np.array([0.0]),
        kalla_hojd_m=0.3,
        mottagare_hojd_m=1.5,
    )
    p_fjarran = Terrangprofil(
        x_m=np.array([0.0, 2000.0]),
        z_m=np.array([0.0, 0.0]),
        flodesresistivitet_kNsm4=np.array([200.0]),
        rahet_m=np.array([0.0]),
        kalla_hojd_m=0.3,
        mottagare_hojd_m=1.5,
    )
    h_nara = karna.overforing_db(p_nara, vader)
    h_fjarran = karna.overforing_db(p_fjarran, vader)
    assert np.all(np.isfinite(h_nara)) and np.all(np.isfinite(h_fjarran))
    assert bool(np.all(h_fjarran < h_nara))
    # Monoton klampning vid extremt avstånd (> STORSTA_A0_BANDFORMEL_DB).
    assert STORSTA_A0_BANDFORMEL_DB > 300.0

    # Nollhöjd (0,0 m) klampas deterministiskt till MINSTA_HOJD_M = 0,01 m.
    p_noll = Terrangprofil(
        x_m=np.array([0.0, 50.0]),
        z_m=np.array([0.0, 0.0]),
        flodesresistivitet_kNsm4=np.array([200.0]),
        rahet_m=np.array([0.0]),
        kalla_hojd_m=0.0,
        mottagare_hojd_m=0.0,
    )
    p_min = Terrangprofil(
        x_m=np.array([0.0, 50.0]),
        z_m=np.array([0.0, 0.0]),
        flodesresistivitet_kNsm4=np.array([200.0]),
        rahet_m=np.array([0.0]),
        kalla_hojd_m=0.01,
        mottagare_hojd_m=0.01,
    )
    np.testing.assert_allclose(
        karna.overforing_db(p_noll, vader), karna.overforing_db(p_min, vader), atol=1e-12
    )

    # Skärmkant med h_scr <= 0 ger tydligt BullerFel i delmodell4.
    p_skarm_noll = Terrangprofil(
        x_m=np.array([0.0, 20.0, 50.0]),
        z_m=np.array([0.0, 0.0, 0.0]),
        flodesresistivitet_kNsm4=np.array([200.0, 200.0]),
        rahet_m=np.array([0.0, 0.0]),
        kalla_hojd_m=0.3,
        mottagare_hojd_m=1.5,
    )
    with pytest.raises(BullerFel):
        skarmstralar(
            p_skarm_noll,
            Skarmform(index_w1=0, index_kant=1, index_w2=2),
            som_atmosfar(homogen_atmosfar(Vader())),
        )


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.target_milestone("baseline")
def test_f12_t2_ogiltiga_karnval_och_sammansattningsval() -> None:
    """Ogiltiga val i `Nord2000Karna` och `terrangeffekt` ger `BullerFel`."""
    with pytest.raises(BullerFel):
        Nord2000Karna(overgangshojd="ogiltig")  # type: ignore[arg-type]
    with pytest.raises(BullerFel):
        Nord2000Karna(delmodell8="ogiltig")  # type: ignore[arg-type]
    with pytest.raises(BullerFel):
        Nord2000Karna(viktregel="ogiltig")  # type: ignore[arg-type]

    blandad = Terrangprofil(
        x_m=np.array([0.0, 20.0, 50.0]),
        z_m=np.array([0.0, 0.0, 0.0]),
        flodesresistivitet_kNsm4=np.array([20000.0, 200.0]),
        rahet_m=np.array([0.0, 0.0]),
        kalla_hojd_m=0.3,
        mottagare_hojd_m=1.5,
    )
    with pytest.raises(BullerFel):
        terrangeffekt(
            np.asarray(TERSBAND_HZ, dtype=np.float64),
            blandad,
            som_atmosfar(homogen_atmosfar(Vader())),
            val=Sammansattningsval(fresnelzon="ogiltig"),  # type: ignore[arg-type]
        )


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.target_milestone("baseline")
def test_f12_t2_rapport_och_sammanfattning_nekar_upplasning(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """Försök att låsa upp rapportläge via `kor_buller`, `r2_domaner` eller HTTP-API avvisas."""
    scen, mottagare, kallor, lw = _skapa_kompakt_scen_med_tva_hus()
    vader = Vader()
    karna = Nord2000Karna()
    rapport_profil = las_inbyggd_profil("rapport")
    banor = bygg_banuppsattning(
        scen, mottagare, kallor, maxradie_m=500.0, reflexordning=1
    )

    with pytest.raises(BullerFel, match="Nord2000-konform"):
        kor_buller(
            mottagare=mottagare,
            kallor=kallor,
            lw_db=lw,
            vaderklasser=(vader,),
            parberaknare=banor.parberaknare(karna, (vader,)),
            ovre_grans=banor.ovre_grans_par(
                lambda r: np.full(ANTAL_BAND, -10.0 * math.log10(4.0 * math.pi * max(r, 0.5) ** 2))
            ),
            a_vagning_db=a_vagning_db(),
            karna=karna,
            profil=rapport_profil,
            reflexordning=rapport_profil.reflexordning,
        )

    sam_r2 = skapa_r2_fleromans_sammanfattning("E2E-test", inkludera_buller=True)
    assert sam_r2["domaner"]["buller"]["metodstatus"] == "skiss"
    assert sam_r2["domaner"]["buller"]["nord2000_konform"] is False
    assert "NORD2000_KONFORM = False" in sam_r2["domaner"]["buller"]["brasklapp"]

    hus = _bygg_post("b_sparr", E0 + 25.0, N0 + 20.0, E0 + 38.0, N0 + 35.0, hojd_m=6.0)
    sele = _BullerApiSele(tmp_path, e2e_miljo, sida_m=60.0, pixel_m=5.0, byggnader=(hus,))
    try:
        st, _ = sele.http(
            "anna",
            "POST",
            "/api/analys/buller",
            {
                "omrade_id": sele.projekt_id,
                "lage": "rapport",
                "vagsegment": [
                    {
                        "id": "v_sparr",
                        "koordinater": [[E0 + 8.0, N0 + 8.0], [E0 + 8.0, N0 + 52.0]],
                        "adt_fordon_dygn": 5000.0,
                        "hastighet_km_h": 50.0,
                        "andel_tung_pct": 10.0,
                    }
                ],
            },
        )
        assert st == 400
    finally:
        sele.stang()


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("M4")
def test_sparb_e2e_skiss_hybrid_och_saknat_trafiklager(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """E2E för Spår B2: `metod='skiss'` (förval), `metod='hybrid'` och L7 HTTP 400."""
    hus = _bygg_post("b_sparb", E0 + 26.0, N0 + 18.0, E0 + 42.0, N0 + 42.0, hojd_m=9.0)
    sele = _BullerApiSele(tmp_path / "sparb", e2e_miljo, sida_m=70.0, pixel_m=5.0, byggnader=(hus,))
    try:
        st_l7, fel_l7 = sele.http(
            "anna", "POST", "/api/analys/buller", {"omrade_id": sele.projekt_id}
        )
        assert st_l7 == 400
        assert "trafiklager" in fel_l7["fel"].lower() or "lager.trafik" in fel_l7["fel"].lower()

        vag = [
            {
                "id": "gata_sparb",
                "koordinater": [[E0 + 8.0, N0 + 6.0], [E0 + 8.0, N0 + 64.0]],
                "adt_fordon_dygn": 9000.0,
                "hastighet_km_h": 50.0,
                "andel_tung_pct": 8.0,
            }
        ]
        st_skiss, svar_skiss = sele.http(
            "anna",
            "POST",
            "/api/analys/buller",
            {"omrade_id": sele.projekt_id, "vagsegment": vag},
        )
        assert st_skiss == 200, svar_skiss
        assert svar_skiss["metod"] == "skiss"
        assert svar_skiss["nord2000_konform"] is False
        assert svar_skiss["metodstatus"] == "skiss"
        assert svar_skiss["rapport_sparrad"] is False
        assert svar_skiss["sammanfattning"]["fasad_lafmax_max_dba"] is None
        assert svar_skiss["sammanfattning"]["tyst_sida"] is not None
        assert isinstance(svar_skiss["sammanfattning"]["ljudniva_min_dba"], float)
        assert isinstance(svar_skiss["sammanfattning"]["ljudniva_max_dba"], float)

        st_hyb, svar_hyb = sele.http(
            "anna",
            "POST",
            "/api/analys/buller",
            {
                "omrade_id": sele.projekt_id,
                "metod": "hybrid",
                "vagsegment": vag,
                "max_kritiska_punkter": 20,
            },
        )
        assert st_hyb == 200, svar_hyb
        assert svar_hyb["metod"] == "hybrid"
        assert svar_hyb["nord2000_konform"] is False
        assert svar_hyb["sammanfattning"]["fasad_lafmax_max_dba"] is None
        feats = svar_hyb["fasad_buller"]["features"]
        assert feats and "topp_kallor" in feats[0]["properties"]
    finally:
        sele.stang()
