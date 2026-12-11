"""Inbyggda referenslösare för kärnan (T20).

- `vatten.statisk_fyllning`: global; sänkgraf + statisk fyllning (T02) på en eller flera K1-rutor.
  Finns som referens för hur en befintlig domänmodul kopplas in. Vattendomänen kan
  ersätta eller komplettera den med egna lösare i `<paket>/floden_losare.py`.
- `vatten.dynamik`: global; händelsestyrd dynamik (T03) med takvatten och avtappning (en eller flera
  K1-rutor).
- `vatten.2d`: global; 2D lokal tröghet (Bates 2010 / de Almeida, T05) med automatisk Rust-dispatch
  och valfri 1D-rännstenskoppling.
- `luft.vindkomfort`, `luft.halt`: globala lösare på K1 v2 (`karna/luft_losare.py`; luftdelen är
  MIT).
- `luft.mkn`: global; monotont MKN-intervall (PM10) ur en given timserie och en bakgrund
  (`karna/luft_losare.py`; ingen spridningsberäkning; ger belägg för rapporttal).
- `ekologi.konnektivitet`: global; ekologisk konnektivitet (`karna/ekologi_losare.py`, K44/K45).
- `buller.nord2000`: global skisslösare för vägtrafikbuller (`buller/losare_k21.py`;
  `nord2000_konform=False`, formella bullerrapporter spärrade).
- `geometri.lutning`: rutvis med kort påverkansradie; lutning i grader ur markmodellen.
  Visar och testar den lokala omräkningen.
"""

from __future__ import annotations

import gc
import json
import math
import os
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
from numpy.typing import NDArray

from buller.losare_k21 import LOSARE as _BULLER_LOSARE  # bullerimporterna i den filen är lata
from karna.analyslosare import Analyslosare, LosarFel, LosarKontext, LosarUtdata
from karna.ekologi_losare import LOSARE as _EKOLOGI_LOSARE
from karna.luft_losare import LOSARE as _LUFT_LOSARE  # luftimporterna i den filen är lata


def _tal(parametrar: Mapping[str, Any], namn: str, *, minst: float | None = None) -> float:
    if namn not in parametrar:
        raise LosarFel(f"Parametern '{namn}' saknas.")
    v = parametrar[namn]
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(float(v)):
        raise LosarFel(f"Parametern '{namn}' måste vara ett ändligt tal, fick {v!r}.")
    if minst is not None and float(v) < minst:
        raise LosarFel(f"Parametern '{namn}' måste vara >= {minst}, fick {v}.")
    return float(v)


_IDF_PARAMETRAR = {"aterkomsttid_ar", "klimatfaktor", "varaktighet_min", "regntyp"}
_VATTEN_ANTAGANDEN = {
    "takvatten", "takvatten_andel_ledning", "avtappning_mm_h", "avtappning_omraden",
}
_UPPSTROMS_PARAMETRAR = {"uppstroms_forberakning", "uppstroms_projektruta"}
"""P1c (`docs/UPPSTROMS-METOD.md`): avstängt som förval. Utan de här parametrarna är lösarna
oförändrade; med dem räknas projektrutan med de yttre sänkorna ur en förberäkning inkopplade
som noder (`sankgraf.uppstroms`). Kräver beslut innan de används i frågor (se dokumentet)."""
_STATISK_PARAMETRAR = (
    {"regn_mm", "persistens_faktor", "idf"}
    | _IDF_PARAMETRAR
    | _VATTEN_ANTAGANDEN
    | _UPPSTROMS_PARAMETRAR
)


def validera_uppstroms(namn: str, parametrar: Mapping[str, Any]) -> dict[str, Any]:
    """Parametrarna för P1c-vägen; tom dict när ingen anges (förvalet, oförändrat beteende)."""
    givna = set(parametrar) & _UPPSTROMS_PARAMETRAR
    if not givna:
        return {}
    if givna != _UPPSTROMS_PARAMETRAR:
        raise LosarFel(
            f"{namn}: 'uppstroms_forberakning' och 'uppstroms_projektruta' måste anges tillsammans."
        )
    mapp = parametrar["uppstroms_forberakning"]
    if not isinstance(mapp, str) or not mapp:
        raise LosarFel(f"{namn}: 'uppstroms_forberakning' måste vara en sökväg som text.")
    ruta = parametrar["uppstroms_projektruta"]
    if not isinstance(ruta, list | tuple) or len(ruta) != 4:
        raise LosarFel(f"{namn}: 'uppstroms_projektruta' måste vara [x0, y0, x1, y1] (EPSG:3011).")
    xy = [_tal({"v": v}, "v") for v in ruta]
    if not (xy[0] < xy[2] and xy[1] < xy[3]):
        raise LosarFel(f"{namn}: 'uppstroms_projektruta' måste ha x0 < x1 och y0 < y1.")
    return {"uppstroms_forberakning": mapp, "uppstroms_projektruta": xy}


class _Uppstroms:
    """P1c-vägen för en körning: projektrutans graf med yttre noder ur förberäkningen."""

    def __init__(
        self, namn: str, p: Mapping[str, Any], persistens_faktor: float | None, regn_m: float
    ) -> None:
        from sankgraf.uppstroms import Forberakning, UppstromsFel

        if persistens_faktor is not None:
            raise LosarFel(f"{namn}: uppströmsmetoden kräver persistens_faktor utan värde.")
        self.namn = namn
        self.regn_m = regn_m
        try:
            self.f = Forberakning.las(str(p["uppstroms_forberakning"]))
            x0, y0, x1, y1 = (float(v) for v in p["uppstroms_projektruta"])
            self.prc = self.f.rc(x0, y0, x1, y1)
            self.rc = self.f.bbox(self.prc)
        except UppstromsFel as exc:
            raise LosarFel(f"{namn}: {exc}") from exc
        self.bbox_xy = self.f.xy(*self.rc)
        self.sk: Any = None
        self.noter: list[str] = []

    def kontrollera(
        self,
        *,
        regn_m: float,
        takvatten: bool,
        avtappning: bool,
        px: float,
        takvatten_andel_ledning: float | None = None,
    ) -> None:
        from sankgraf.uppstroms import UppstromsFel

        try:
            self.noter = self.f.kontrollera(
                regn_m=regn_m,
                takvatten=takvatten,
                avtappning=avtappning,
                cellstorlek_m=px,
                takvatten_andel_ledning=takvatten_andel_ledning,
            )
        except UppstromsFel as exc:
            raise LosarFel(f"{self.namn}: {exc}") from exc

    def kontrollera_k1(self, rutor: Sequence[Any]) -> None:
        """Förberäkningens K1-rutor mot underlaget: rotmapparna för frågans rutor."""
        from sankgraf.uppstroms import UppstromsFel, kontrollera_k1_rutor

        rotter = sorted({Path(r.mapp).resolve().parent for r in rutor})
        try:
            self.k1_info = kontrollera_k1_rutor(self.f, rotter, self.prc)
        except UppstromsFel as exc:
            raise LosarFel(f"{self.namn}: {exc}") from exc

    def bygg(
        self,
        geo: Any,
        mark: Any,
        slag: Any,
        rec: Any,
        bryt: Any,
        opp: Any,
        *,
        rutor: Sequence[Any] = (),
    ) -> Any:
        from sankgraf.uppstroms import UppstromsFel, skarva_med_utokning

        rotter = sorted({Path(r.mapp).resolve().parent for r in rutor}) if rutor else None
        try:
            self.sk = skarva_med_utokning(
                self.f, self.prc, np.asarray(mark, dtype=np.float32),
                np.asarray(slag, dtype=np.uint8), geo, self.regn_m,
                brytlinjer=tuple(bryt), oppningar=tuple(opp),
                recipient_mask=np.asarray(rec, dtype=bool) if rec is not None else None,
                k1_rotter=rotter,
                tillat_okontrollerad_k1=not bool(self.f.meta.get("k1_kontrollsummor")),
            )  # fmt: skip
        except UppstromsFel as exc:
            raise LosarFel(f"{self.namn}: {exc}") from exc
        self.k1_info = {
            k: self.sk.info[k]
            for k in ("k1_rutor_kontrollerade", "k1_rutor_i_projektrutan")
            if k in self.sk.info
        }
        return self.sk.graf

    def matvarden(self, nod_volym_m3: Mapping[int, float] | None, ut_m3: float) -> dict[str, Any]:
        sk = self.sk
        if nod_volym_m3 is None:
            info = {k: v for k, v in sk.info.items() if k != "virtuella_lov"}
            return {"uppstroms": {**info, "stangd_kant": list(sk.stangda), "noter": self.noter,
                                  **getattr(self, "k1_info", {})}}  # fmt: skip
        ef = sk.efter_fyllning(dict(nod_volym_m3), ut_m3)
        mv = {k: v for k, v in ef["matvarden"].items() if k != "virtuella_lov"}
        self._varn = ef["varningar"]
        return {"uppstroms": {**mv, "noter": self.noter, **getattr(self, "k1_info", {})}}

    def varningar(self) -> tuple[str, ...]:
        ut = list(getattr(self, "_varn", []))
        if self.sk is not None and self.sk.stangda and not ut:
            ut.append(
                "Uppströmsmetoden: en eller flera yttre sänkor kunde inte kopplas in; kanten är "
                "stängd där (vattnet stannar). Se mätvärdet uppstroms.stangd_kant."
            )
        return tuple(ut)


def validera_vattenantaganden(namn: str, parametrar: Mapping[str, Any]) -> dict[str, Any]:
    """Takvatten och avtappning (Joels och samordnarens beslut 2026-11-22), med standardvärden.

    `takvatten` (på/av, standard på), `takvatten_andel_ledning` (0–1, standard 0),
    `avtappning_mm_h` (standard 0: ledningsnätet antas fullt) och `avtappning_omraden`
    (valfri lista `{geometri, mm_h}`). Standardvärdena fylls i här så att de ingår i nyckeln och
    i manifestet.
    """
    from sankgraf.avtappning import AvtappningFel, validera_omraden

    tak = parametrar.get("takvatten", True)
    if not isinstance(tak, bool):
        raise LosarFel(f"{namn}: 'takvatten' måste vara true eller false, fick {tak!r}.")
    andel = (
        _tal(parametrar, "takvatten_andel_ledning", minst=0.0)
        if "takvatten_andel_ledning" in parametrar
        else 0.0
    )
    if andel > 1.0:
        raise LosarFel(f"{namn}: 'takvatten_andel_ledning' måste ligga i [0, 1], fick {andel}.")
    if not tak and "takvatten_andel_ledning" in parametrar:
        raise LosarFel(f"{namn}: 'takvatten_andel_ledning' kräver takvatten = true.")
    avt = (
        _tal(parametrar, "avtappning_mm_h", minst=0.0)
        if "avtappning_mm_h" in parametrar
        else 0.0
    )
    try:
        omr = validera_omraden(parametrar.get("avtappning_omraden"))
    except AvtappningFel as exc:
        raise LosarFel(f"{namn}: {exc}") from exc
    ut: dict[str, Any] = {
        "takvatten": tak,
        "takvatten_andel_ledning": andel,
        "avtappning_mm_h": avt,
        "avtappning_angiven": "avtappning_mm_h" in parametrar,
    }
    if omr:
        ut["avtappning_omraden"] = omr
    return ut


class StatiskFyllning(Analyslosare):
    """Sänkgraf och exakt volymbevarande statisk fyllning för ett regndjup."""

    namn: ClassVar[str] = "vatten.statisk_fyllning"
    doman: ClassVar[str] = "vatten"
    version: ClassVar[str] = "2"
    """v2 (2026-11-22): takvatten (standard på) och avtappning (standard 0 mm/h)."""
    beskrivning: ClassVar[str] = (
        "Statisk Fill–Spill–Merge-fyllning (T02) för ett regndjup i mm, direkt (regn_mm) eller "
        "ur en registrerad IDF-källa (idf, aterkomsttid_ar, klimatfaktor, varaktighet_min); "
        "takvatten (takvatten, takvatten_andel_ledning) och avtappning (avtappning_mm_h, "
        "avtappning_omraden eller indata avtappning_omraden)."
    )
    valfria_indataroller: ClassVar[tuple[str, ...]] = ("avtappning_omraden",)
    utdataroller: ClassVar[tuple[str, ...]] = ("max_djup",)

    def validera_parametrar(self, parametrar: Mapping[str, Any]) -> dict[str, Any]:
        okanda = sorted(set(parametrar) - _STATISK_PARAMETRAR)
        if okanda:
            raise LosarFel(f"{self.namn}: okända parametrar {okanda}.")
        vatten = validera_vattenantaganden(self.namn, parametrar)
        if "persistens_faktor" in parametrar:
            persistens: float | None = _tal(parametrar, "persistens_faktor", minst=0.0)
        else:
            persistens = None
        if "idf" not in parametrar:
            fel_idf = sorted(set(parametrar) & (_IDF_PARAMETRAR - {"varaktighet_min"}))
            if fel_idf:
                raise LosarFel(f"{self.namn}: {fel_idf} kräver parametern 'idf'.")
            ut0: dict[str, Any] = {
                "regn_mm": _tal(parametrar, "regn_mm", minst=0.0),
                "persistens_faktor": persistens,
                **vatten,
            }
            if "varaktighet_min" in parametrar:
                ut0["varaktighet_min"] = _tal(parametrar, "varaktighet_min", minst=0.0)
            ut0.update(validera_uppstroms(self.namn, parametrar))
            return ut0
        # Regn ur en registrerad IDF-källa eller `dahlstrom-2010` (gemensamt.regn): källa,
        # återkomsttid, varaktighet och klimatfaktor är uttryckliga parametrar i nyckel och K0.
        from gemensamt.regn import (
            DAHLSTROM_2010_STANDARD_KLIMATFAKTOR,
            IDF_DAHLSTROM_2010,
            RegnFel,
            dahlstrom_2010_manifest_parametrar,
            hamta_idf_kalla,
            skapa_regn_fran_idf_kalla,
        )

        if "regn_mm" in parametrar:
            raise LosarFel(f"{self.namn}: 'regn_mm' och 'idf' kan inte anges samtidigt.")
        kalla_id = parametrar["idf"]
        if not isinstance(kalla_id, str):
            raise LosarFel(f"Parametern 'idf' måste vara en källa som text, fick {kalla_id!r}.")
        typ = parametrar.get("regntyp", "block")
        if typ not in ("block", "cds"):
            raise LosarFel(f"Parametern 'regntyp' måste vara 'block' eller 'cds', fick {typ!r}.")
        try:
            aterkomst = _tal(parametrar, "aterkomsttid_ar", minst=0.0)
            varakt = (
                _tal(parametrar, "varaktighet_min", minst=0.0)
                if "varaktighet_min" in parametrar
                else 60.0
            )
            if kalla_id == IDF_DAHLSTROM_2010:
                kf = (
                    _tal(parametrar, "klimatfaktor", minst=0.0)
                    if "klimatfaktor" in parametrar
                    else DAHLSTROM_2010_STANDARD_KLIMATFAKTOR
                )
                skapa_regn_fran_idf_kalla(
                    kalla_id,
                    aterkomst,
                    klimatfaktor=kf,
                    typ=typ,
                    varaktighet_min=varakt,
                )
                manifest_idf = dahlstrom_2010_manifest_parametrar(kf)
            else:
                kalla = hamta_idf_kalla(kalla_id)
                kf = (
                    _tal(parametrar, "klimatfaktor", minst=0.0)
                    if "klimatfaktor" in parametrar
                    else kalla.standard_klimatfaktor
                )
                manifest_idf = kalla.manifest_parametrar(kf)
            ut: dict[str, Any] = {
                "persistens_faktor": persistens,
                "idf": kalla_id,
                "regntyp": typ,
                "aterkomsttid_ar": aterkomst,
                "varaktighet_min": varakt,
                "klimatfaktor": kf,
            }
            ut.update(manifest_idf)
        except RegnFel as exc:
            raise LosarFel(f"{self.namn}: {exc}") from exc
        ut.update(vatten)
        ut.update(validera_uppstroms(self.namn, parametrar))
        return ut

    @staticmethod
    def _regn_mm(parametrar: Mapping[str, Any]) -> tuple[float, dict[str, Any]]:
        """Regndjup (mm) och mätvärden om regnet: `regn_mm` direkt, annars ur IDF-källan."""
        if "idf" not in parametrar:
            return float(parametrar["regn_mm"]), {}
        from gemensamt.regn import RegnFel, skapa_regn_fran_idf_kalla

        try:
            serie = skapa_regn_fran_idf_kalla(
                str(parametrar["idf"]),
                float(parametrar["aterkomsttid_ar"]),
                klimatfaktor=float(parametrar["klimatfaktor"]),
                typ=str(parametrar["regntyp"]),
                varaktighet_min=float(parametrar["varaktighet_min"]),
            )
        except RegnFel as exc:
            raise LosarFel(f"vatten.statisk_fyllning: {exc}") from exc
        return float(serie.total_djup_mm), {
            "regn_mm": float(serie.total_djup_mm),
            "klimatfaktor": float(serie.klimatfaktor),
            "aterkomsttid_ar": float(parametrar["aterkomsttid_ar"]),
            "varaktighet_min": float(parametrar["varaktighet_min"]),
        }

    def kor(self, kontext: LosarKontext) -> LosarUtdata:
        from sankgraf.fyllning import statisk_fyllning
        from sankgraf.typer import slutsanka_matvarden, slutsanka_varningar
        from testsvit.k1_io import skriv_geotiff
        from vatten.rimlighet import RimlighetsFel, kontrollera_skyfall_rimlighet

        rutor = kontext.scenario.rutor
        p = kontext.parametrar
        regn_mm, regn_matvarden = self._regn_mm(p)
        upp = (
            _Uppstroms(self.namn, p, p["persistens_faktor"], regn_mm / 1000.0)
            if "uppstroms_forberakning" in p
            else None
        )
        graf, geo, sg_info = _bygg_sankgraf_for_rutor(
            self.namn,
            rutor,
            persistens_faktor=p["persistens_faktor"],
            takvatten=bool(p["takvatten"]),
            takvatten_andel_ledning=float(p["takvatten_andel_ledning"]),
            fokus=kontext.fokus,
            uppstroms=upp,
        )
        avt_raster, avt_info, varaktighet_s = avtappning_for_kontext(self.namn, kontext, geo)
        regn_in: Any = regn_mm / 1000.0
        extra_kw: dict[str, Any] = {}
        if upp is not None:
            upp.kontrollera(
                regn_m=regn_mm / 1000.0,
                takvatten=graf.takvatten is not None,
                avtappning=avt_raster is not None,
                px=float(geo.pixelstorlek_x),
                takvatten_andel_ledning=float(p["takvatten_andel_ledning"]),
            )
            regn_in = upp.sk.regn_raster(regn_mm / 1000.0)
            extra_kw["extra_lov_m3"] = upp.sk.extra_lov_m3
        res = statisk_fyllning(
            graf,
            regn_in,
            avtappning_mm_h=avt_raster,
            varaktighet_s=varaktighet_s,
            **extra_kw,
        )
        upp_matt: dict[str, Any] = {}
        upp_varn: tuple[str, ...] = ()
        if upp is not None:
            upp_matt = upp.matvarden(res.nod_volym_m3, res.ut_m3)
            upp_varn = upp.varningar()
        try:
            rim = kontrollera_skyfall_rimlighet(
                res.djup_m, graf.mark_z, graf.markslag, geo, max_hastighet_m_s=None
            )
        except RimlighetsFel as exc:
            raise LosarFel(f"{self.namn}: {exc}") from exc
        skriv_geotiff(
            kontext.utmapp / "max_djup.tif",
            np.asarray(res.djup_m, dtype=np.float32),
            x_min=geo.x_min,
            y_max=geo.y_max,
            pixelstorlek=geo.pixelstorlek_x,
        )
        filer = {"max_djup": "max_djup.tif"}
        # Slutna områden (K2/v2): flaggraster, mått och varning bara när de finns, så att
        # resultat utan slutsänkor är oförändrade (därför samma lösarversion).
        if res.slutsankor and res.slutsanka_mask is not None:
            from sankgraf.typer import SLUTSANKA_FIL, skriv_slutsanka_raster

            skriv_slutsanka_raster(kontext.utmapp / SLUTSANKA_FIL, res.slutsanka_mask, geo)
            filer["slutsanka"] = SLUTSANKA_FIL
        return LosarUtdata(
            filer=filer,
            matvarden={
                "max_djup_m": float(np.nanmax(res.djup_m)),
                "lagrat_m3": float(res.lagrat_m3),
                "ut_m3": float(res.ut_m3),
                "volymfel_rel": float(res.volymfel_rel),
                **regn_matvarden,
                **slutsanka_matvarden(res.slutsankor),
                **vattenantaganden_matvarden(graf.takvatten, avt_info),
                "avtappat_m3": float(res.avtappat_m3),
                "volymbalans": res.volymbalans(),
                **_sankgraf_info_matvarden(sg_info),
                **rim.till_matvarden(),
                **upp_matt,
            },
            varningar=(
                *slutsanka_varningar(res.slutsankor),
                *takvatten_varningar(graf.takvatten),
                *rim.varningar,
                *upp_varn,
            ),
        )


def avtappning_for_kontext(
    namn: str, kontext: LosarKontext, geo: Any
) -> tuple[Any, dict[str, Any], float | None]:
    """Avtappningsraster (None om 0 överallt), beskrivning för manifestet och varaktighet (s)."""
    from sankgraf.avtappning import AvtappningFel, avtappning_raster, beskrivning, las_omraden_fil

    p = kontext.parametrar
    omr = list(p.get("avtappning_omraden", []))
    fil = kontext.indata.get("avtappning_omraden")
    try:
        if fil is not None:
            omr += las_omraden_fil(fil)
        raster = avtappning_raster(geo, float(p["avtappning_mm_h"]), omr)
    except AvtappningFel as exc:
        raise LosarFel(f"{namn}: {exc}") from exc
    info = beskrivning(
        float(p["avtappning_mm_h"]), omr, angiven=bool(p["avtappning_angiven"]),
        fil=None if fil is None else Path(fil).name,
    )
    if not np.any(raster > 0.0):
        return None, info, None
    if p.get("varaktighet_min") is None:
        raise LosarFel(
            f"{namn}: avtappning i statisk fyllning kräver regnets varaktighet "
            "('varaktighet_min', eller IDF-regn)."
        )
    return raster, info, float(p["varaktighet_min"]) * 60.0


def vattenantaganden_matvarden(tak: Any, avt_info: Mapping[str, Any]) -> dict[str, Any]:
    """Takvattnets och avtappningens antaganden och mått (webbens Antaganden läser dem)."""
    from sankgraf.takvatten import TAKVATTEN_AV_ANTAGANDE

    ut: dict[str, Any] = dict(avt_info)
    if tak is None:
        ut.update({"takvatten": False, "takvatten_antagande": TAKVATTEN_AV_ANTAGANDE})
    else:
        ut.update(tak.sammanfattning())
    return ut


def takvatten_varningar(tak: Any) -> tuple[str, ...]:
    """Synliga flaggor när takvattnet fick ersättas (inga tysta fel)."""
    if tak is None:
        return ()
    f = dict(tak.flaggor)
    ut = []
    if f.get("prov_i_oppning_undvikna"):
        ut.append(
            "Takvatten: inget takvatten lagt i portar/öppningar; det gick till fasaderna intill."
        )
    if f.get("byggnader_via_grannbyggnad") or f.get("byggnader_takfot_saknas_alla_fasader"):
        ut.append(
            "Takvatten: några byggnader saknar takfot mot mark; vattnet gick till andra fasader "
            "eller via grannbyggnaden."
        )
    if f.get("okand_takform_text"):
        ut.append("Takvatten: okänd text i takform; räknad som brutet tak (sadeltak).")
    return tuple(ut)


_DYNAMIK_PARAMETRAR = (
    {"regn_tid_s", "regn_mm_h", "slut_tid_s", "persistens_faktor", "idf"}
    | _IDF_PARAMETRAR
    | _VATTEN_ANTAGANDEN
    | _UPPSTROMS_PARAMETRAR
)


class Dynamik(Analyslosare):
    """Händelsestyrd dynamik i sänkgrafen (T03) med takvatten och avtappning per område."""

    namn: ClassVar[str] = "vatten.dynamik"
    doman: ClassVar[str] = "vatten"
    version: ClassVar[str] = "3"
    """v3: exporterar även lättviktig `tidsserie.json` (floden-tidsserie/v1) och `tidssteg.npz`."""
    beskrivning: ClassVar[str] = (
        "Exakt händelsestyrd fyllning–överfall i sänkgrafen för ett regnförlopp (regn_tid_s + "
        "regn_mm_h, eller IDF-regn), med takvatten, avtappning (mm/h, per område), ankomsttider "
        "till 0,1 m och 0,2 m samt tidsserie och tidssteg."
    )
    valfria_indataroller: ClassVar[tuple[str, ...]] = ("avtappning_omraden",)
    utdataroller: ClassVar[tuple[str, ...]] = (
        "max_djup",
        "tid_till_0_1m",
        "tid_till_0_2m",
        "tidsserie",
        "tidssteg",
    )

    def validera_parametrar(self, parametrar: Mapping[str, Any]) -> dict[str, Any]:
        okanda = sorted(set(parametrar) - _DYNAMIK_PARAMETRAR)
        if okanda:
            raise LosarFel(f"{self.namn}: okända parametrar {okanda}.")
        ut: dict[str, Any] = validera_vattenantaganden(self.namn, parametrar)
        ut["persistens_faktor"] = (
            _tal(parametrar, "persistens_faktor", minst=0.0)
            if "persistens_faktor" in parametrar
            else None
        )
        if "slut_tid_s" in parametrar:
            ut["slut_tid_s"] = _tal(parametrar, "slut_tid_s", minst=0.0)
        if "idf" in parametrar:
            if "regn_tid_s" in parametrar or "regn_mm_h" in parametrar:
                raise LosarFel(f"{self.namn}: ange antingen idf eller regn_tid_s/regn_mm_h.")
            idf = StatiskFyllning().validera_parametrar(
                {k: v for k, v in parametrar.items() if k in _IDF_PARAMETRAR | {"idf"}}
            )
            for k in ("takvatten", "takvatten_andel_ledning", "avtappning_mm_h",
                      "avtappning_angiven", "persistens_faktor"):
                idf.pop(k, None)
            ut.update(idf)
            ut.update(validera_uppstroms(self.namn, parametrar))
            return ut
        tider = parametrar.get("regn_tid_s")
        mm_h = parametrar.get("regn_mm_h")
        if not isinstance(tider, list | tuple) or not isinstance(mm_h, list | tuple):
            raise LosarFel(f"{self.namn}: kräver idf eller listorna regn_tid_s och regn_mm_h.")
        if len(tider) != len(mm_h) or len(tider) < 2:
            raise LosarFel(f"{self.namn}: regn_tid_s och regn_mm_h måste vara lika långa (>= 2).")
        ut["regn_tid_s"] = [_tal({"t": t}, "t", minst=0.0) for t in tider]
        ut["regn_mm_h"] = [_tal({"i": i}, "i", minst=0.0) for i in mm_h]
        if "regntyp" in parametrar:
            typ = parametrar["regntyp"]
            if typ not in ("block", "cds"):
                raise LosarFel(
                    f"Parametern 'regntyp' måste vara 'block' eller 'cds', fick {typ!r}."
                )
            ut["regntyp"] = typ
        ut.update(validera_uppstroms(self.namn, parametrar))
        return ut

    def kor(self, kontext: LosarKontext) -> LosarUtdata:
        from dynamik.handelsestyrd import kor_dynamik_handelsestyrd
        from dynamik.nodmodell import DynamikFel
        from sankgraf.typer import SLUTSANKA_VARNING
        from testsvit.k1_io import skriv_geotiff

        rutor = kontext.scenario.rutor
        p = kontext.parametrar
        if "idf" in p:
            from gemensamt.regn import RegnFel, skapa_regn_fran_idf_kalla

            try:
                serie = skapa_regn_fran_idf_kalla(
                    str(p["idf"]), float(p["aterkomsttid_ar"]),
                    klimatfaktor=float(p["klimatfaktor"]), typ=str(p["regntyp"]),
                    varaktighet_min=float(p["varaktighet_min"]),
                )
            except RegnFel as exc:
                raise LosarFel(f"{self.namn}: {exc}") from exc
            tider, mm_h = list(serie.tid_s), list(serie.intensitet_mm_h)
            regntyp = str(p["regntyp"])
            varaktighet_min = float(p["varaktighet_min"])
        else:
            tider, mm_h = list(p["regn_tid_s"]), list(p["regn_mm_h"])
            if "regntyp" in p:
                regntyp = str(p["regntyp"])
            else:
                regntyp = "block" if (max(mm_h) - min(mm_h)) <= 1e-9 else "anpassad"
            varaktighet_min = float(tider[-1] - tider[0]) / 60.0
        upp = None
        if "uppstroms_forberakning" in p:
            from sankgraf.fyllning import berakna_total_regn_m

            upp = _Uppstroms(
                self.namn, p, p["persistens_faktor"],
                berakna_total_regn_m(list(zip(tider, mm_h, strict=True))),
            )  # fmt: skip
        graf, geo, sg_info = _bygg_sankgraf_for_rutor(
            self.namn,
            rutor,
            persistens_faktor=p["persistens_faktor"],
            takvatten=bool(p["takvatten"]),
            takvatten_andel_ledning=float(p["takvatten_andel_ledning"]),
            fokus=kontext.fokus,
            uppstroms=upp,
        )
        upp_matt: dict[str, Any] = {}
        if upp is not None:
            # De yttre lövnoderna får avrinningsyta = deras vatten utifrån / regnet (samma
            # regnförlopp; överfall från sänkor längre bort kommer in utan fördröjning).
            regn_tot_m = upp.regn_m
            upp.kontrollera(
                regn_m=regn_tot_m,
                takvatten=graf.takvatten is not None,
                avtappning=False,
                px=float(geo.pixelstorlek_x),
                takvatten_andel_ledning=float(p["takvatten_andel_ledning"]),
            )
            graf = upp.sk.dynamik_graf(graf, regn_tot_m)
            upp_matt = upp.matvarden(None, 0.0)
        # Avtappningen i dynamiken behöver ingen varaktighet; den gäller hela förloppet.
        p_avt = dict(p)
        p_avt.setdefault("varaktighet_min", 1.0)
        avt_raster, avt_info, _ = avtappning_for_kontext(
            self.namn, LosarKontext(
                utmapp=kontext.utmapp, scenario=kontext.scenario, parametrar=p_avt,
                indata=kontext.indata, beroenden=kontext.beroenden,
            ), geo,
        )
        try:
            res = kor_dynamik_handelsestyrd(
                graf, tider, mm_h, slut_tid_s=p.get("slut_tid_s"), avtappning_mm_h=avt_raster
            )
        except DynamikFel as exc:
            raise LosarFel(f"{self.namn}: {exc}") from exc
        from gemensamt.cog import skriv_komprimerad_cog

        skriv_geotiff(
            kontext.utmapp / "max_djup.tif", np.asarray(res.max_djup_m, dtype=np.float32),
            x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=geo.pixelstorlek_x,
        )
        skriv_komprimerad_cog(
            kontext.utmapp / "tid_till_0_1m.tif",
            np.asarray(res.tid_till_0_1m_s, dtype=np.float32),
            x_min=geo.x_min,
            y_max=geo.y_max,
            pixelstorlek=geo.pixelstorlek_x,
            epsg=geo.epsg,
            nodata=float("nan"),
        )
        skriv_komprimerad_cog(
            kontext.utmapp / "tid_till_0_2m.tif",
            np.asarray(res.tid_till_0_2m_s, dtype=np.float32),
            x_min=geo.x_min,
            y_max=geo.y_max,
            pixelstorlek=geo.pixelstorlek_x,
            epsg=geo.epsg,
            nodata=float("nan"),
        )
        total_regn_mm = _skriv_dynamik_tidsserie_och_tidssteg(
            kontext.utmapp,
            graf,
            res,
            tider,
            mm_h,
            slut_tid_s=p.get("slut_tid_s"),
            regntyp=regntyp,
            varaktighet_min=varaktighet_min,
            losare=self.namn,
        )
        from vatten.rimlighet import RimlighetsFel, kontrollera_skyfall_rimlighet

        try:
            rim = kontrollera_skyfall_rimlighet(
                res.max_djup_m, graf.mark_z, graf.markslag, geo, max_hastighet_m_s=None
            )
        except RimlighetsFel as exc:
            raise LosarFel(f"{self.namn}: {exc}") from exc
        return LosarUtdata(
            filer={
                "max_djup": "max_djup.tif",
                "tid_till_0_1m": "tid_till_0_1m.tif",
                "tid_till_0_2m": "tid_till_0_2m.tif",
                "tidsserie": "tidsserie.json",
                "tidssteg": "tidssteg.npz",
            },
            matvarden={
                "max_djup_m": float(np.nanmax(res.max_djup_m)),
                "regn_mm": float(total_regn_mm),
                "in_m3": float(res.in_m3),
                "lagrat_m3": float(res.lagrat_m3),
                "ut_m3": float(res.ut_m3),
                "avtappat_m3": float(res.avtappat_m3),
                "volymfel_rel": float(res.volymfel_rel),
                "slut_tid_s": float(res.tider_s[-1]) if res.tider_s else 0.0,
                **vattenantaganden_matvarden(graf.takvatten, avt_info),
                "volymbalans": res.volymbalans(),
                **_sankgraf_info_matvarden(sg_info),
                **rim.till_matvarden(),
                **upp_matt,
            },
            varningar=(
                *(upp.varningar() if upp is not None else ()),
                *((SLUTSANKA_VARNING,) if res.slutsankor else ()),
                *takvatten_varningar(graf.takvatten),
                *rim.varningar,
            ),
        )


_TIDSSERIE_KONTRAKT = "floden-tidsserie/v1"
_TIDSSERIE_BAS_PUNKTER = 41
_TIDSSTEG_BAS_ANTAL = 12
_TIDSSTEG_MAX_PX = 1024


def _skriv_dynamik_tidsserie_och_tidssteg(
    utmapp: Path,
    graf: Any,
    res: Any,
    tider: list[float],
    mm_h: list[float],
    *,
    slut_tid_s: float | None,
    regntyp: str,
    varaktighet_min: float,
    losare: str,
) -> float:
    """Skriver `tidsserie.json` (floden-tidsserie/v1) och kvantiserad `tidssteg.npz` (uint16 mm).

    All beräkning är deterministisk och vektoriserad (inga pixelloopar). Returnerar totalt
    regndjup i mm.
    """
    from dynamik.nodmodell import berakna_doman_areor, skapa_regn_intervall
    from sankgraf.typer import MARKSLAG_BYGGNAD

    raw_iv, total_regn_m = skapa_regn_intervall(tider, mm_h, slut_tid_s=slut_tid_s)
    total_regn_mm = float(total_regn_m) * 1000.0
    t_start = float(res.tider_s[0]) if res.tider_s else float(tider[0])
    t_slut = (
        float(res.tider_s[-1])
        if res.tider_s
        else (float(slut_tid_s) if slut_tid_s is not None else float(tider[-1]))
    )

    # 1. Välj 25–60 samplade tidpunkter över [t_start, t_slut] inkl. regntopp
    regn_topp_s: float | None = None
    if raw_iv:
        topp_iv = max(
            raw_iv, key=lambda iv: max(iv.intensitet_start_mm_h, iv.intensitet_slut_mm_h)
        )
        if topp_iv.ar_konstant:
            regn_topp_s = 0.5 * (topp_iv.t_start_s + topp_iv.t_slut_s)
        elif topp_iv.intensitet_start_mm_h >= topp_iv.intensitet_slut_mm_h:
            regn_topp_s = topp_iv.t_start_s
        else:
            regn_topp_s = topp_iv.t_slut_s

    if t_slut > t_start:
        bas_t = [float(x) for x in np.linspace(t_start, t_slut, _TIDSSERIE_BAS_PUNKTER)]
        if (
            regn_topp_s is not None
            and t_start <= regn_topp_s <= t_slut
            and all(abs(regn_topp_s - x) > 1e-6 for x in bas_t)
        ):
            bas_t.append(regn_topp_s)
            bas_t.sort()
    else:
        bas_t = [t_start]
    samp_t = np.asarray(bas_t, dtype=np.float64)

    def _regn_vid(t_val: float) -> tuple[float, float]:
        """Returnerar `(intensitet_mm_h, kumulativt_regn_mm)` exakt ur `raw_iv`."""
        kum_m = 0.0
        intens = 0.0
        hittad = False
        for iv in raw_iv:
            if t_val >= iv.t_slut_s:
                kum_m += iv.regn_m
                continue
            if t_val <= iv.t_start_s:
                if not hittad and abs(t_val - iv.t_start_s) <= 1e-12:
                    intens = iv.intensitet_start_mm_h
                    hittad = True
                break
            dt = iv.dt_s
            andel = (t_val - iv.t_start_s) / dt if dt > 0.0 else 0.0
            i_t = iv.intensitet_start_mm_h + andel * (
                iv.intensitet_slut_mm_h - iv.intensitet_start_mm_h
            )
            kum_m += (0.5 * (iv.intensitet_start_mm_h + i_t) / 1000.0 / 3600.0) * (
                t_val - iv.t_start_s
            )
            intens = i_t
            hittad = True
            break
        if not hittad and raw_iv:
            if abs(t_val - raw_iv[-1].t_slut_s) <= 1e-9:
                intens = raw_iv[-1].intensitet_slut_mm_h
            elif t_val < raw_iv[0].t_start_s:
                intens = 0.0
        return float(intens), float(kum_m) * 1000.0

    # 2. Vektoriserad nod-nivåmatris w_lov[sample_idx, nod_id]
    z64 = np.asarray(graf.mark_z, dtype=np.float64)
    h, b = z64.shape
    aktiv = (graf.markslag != MARKSLAG_BYGGNAD) & np.isfinite(z64)
    ct = graf.cell_till_nod
    har_nod = aktiv & (ct >= 0)
    ct_valid = ct[har_nod]
    z_valid = z64[har_nod]
    cell_area_m2 = float(graf.geo.pixelstorlek_x) * float(graf.geo.pixelstorlek_y)
    total_aktiv_area_m2, _, _ = berakna_doman_areor(graf)

    har_noder = bool(graf.noder) and bool(res.tider_s) and bool(har_nod.any())
    res_t = (
        np.asarray(res.tider_s, dtype=np.float64)
        if res.tider_s
        else np.zeros(0, dtype=np.float64)
    )
    w_lov: np.ndarray[Any, Any] | None = None
    if har_noder:
        max_nid = max(graf.noder)
        w_lov = np.full((len(samp_t), max_nid + 1), -np.inf, dtype=np.float64)
        for lov in graf.lovnoder():
            serie = res.noder.get(lov.nod_id)
            if serie is not None and serie.niva_rh2000:
                w_lov[:, lov.nod_id] = np.interp(
                    samp_t, res_t, np.asarray(serie.niva_rh2000, dtype=np.float64)
                )

    in_serie = getattr(res, "in_kum_m3_serie", ())
    lagrat_serie = getattr(res, "lagrat_m3_serie", ())
    utflode_serie = getattr(res, "utflode_kum_m3_serie", ())
    avtapp_serie = getattr(res, "avtappning_kum_m3_serie", ())
    har_balans_serie = (
        res_t.size > 0
        and len(in_serie) == res_t.size
        and len(lagrat_serie) == res_t.size
        and len(utflode_serie) == res_t.size
        and len(avtapp_serie) == res_t.size
    )
    in_kum_arr = (
        np.interp(samp_t, res_t, np.asarray(in_serie, dtype=np.float64))
        if har_balans_serie
        else None
    )
    lagrat_arr = (
        np.interp(samp_t, res_t, np.asarray(lagrat_serie, dtype=np.float64))
        if har_balans_serie
        else None
    )
    utflode_arr = (
        np.interp(samp_t, res_t, np.asarray(utflode_serie, dtype=np.float64))
        if har_balans_serie
        else None
    )
    avtapp_arr = (
        np.interp(samp_t, res_t, np.asarray(avtapp_serie, dtype=np.float64))
        if har_balans_serie
        else None
    )

    punkter: list[dict[str, Any]] = []
    for i, t_val in enumerate(bas_t):
        i_mm_h, kum_mm = _regn_vid(t_val)
        if har_noder and w_lov is not None:
            djup = np.maximum(0.0, w_lov[i, ct_valid] - z_valid)
            max_djup_m = float(djup.max()) if djup.size else 0.0
            vat_01 = float(np.count_nonzero(djup >= 0.10)) * cell_area_m2
            vat_03 = float(np.count_nonzero(djup >= 0.30)) * cell_area_m2
            volym_raster_m3 = float(djup.sum()) * cell_area_m2
        else:
            max_djup_m = 0.0
            vat_01 = 0.0
            vat_03 = 0.0
            volym_raster_m3 = 0.0
        if (
            har_balans_serie
            and in_kum_arr is not None
            and lagrat_arr is not None
            and utflode_arr is not None
            and avtapp_arr is not None
        ):
            in_kum_m3 = float(in_kum_arr[i])
            volym_m3 = float(lagrat_arr[i])
            utflode_kum_m3 = float(utflode_arr[i])
            avtappning_kum_m3 = float(avtapp_arr[i])
        else:
            in_kum_m3 = total_aktiv_area_m2 * (kum_mm / 1000.0)
            volym_m3 = volym_raster_m3
            avtappning_kum_m3 = 0.0
            utflode_kum_m3 = max(0.0, in_kum_m3 - volym_m3)
        punkter.append(
            {
                "tid_min": round(t_val / 60.0, 4),
                "regn_mm_h": round(i_mm_h, 4),
                "kumulativt_regn_mm": round(kum_mm, 4),
                "max_djup_m": round(max_djup_m, 4),
                "vat_yta_01m_m2": round(vat_01, 2),
                "vat_yta_03m_m2": round(vat_03, 2),
                "in_kum_m3": round(in_kum_m3, 4),
                "volym_m3": round(volym_m3, 4),
                "utflode_kum_m3": round(utflode_kum_m3, 4),
                "avtappning_kum_m3": round(avtappning_kum_m3, 4),
                "max_hastighet_m_s": None,
            }
        )

    # Topp-tidpunkt: punkt med störst lagrad volym (därefter maxdjup, därefter regnintensitet)
    topp_idx = max(
        range(len(punkter)),
        key=lambda i: (
            punkter[i]["volym_m3"],
            punkter[i]["max_djup_m"],
            punkter[i]["regn_mm_h"],
        ),
    )
    topp_tid_min = float(punkter[topp_idx]["tid_min"])

    # 3. Välj 12–16 tidssteg för tidssteg.npz (alltid inkl. t=0, topp_tid_min och slut_tid_min)
    n_p = len(bas_t)
    if n_p <= 16:
        steg_idx = list(range(n_p))
    else:
        valda = {int(x) for x in np.rint(np.linspace(0, n_p - 1, _TIDSSTEG_BAS_ANTAL))}
        valda.update((0, topp_idx, n_p - 1))
        if regn_topp_s is not None and len(valda) < 16:
            regn_idx = min(range(n_p), key=lambda i: abs(bas_t[i] - regn_topp_s))
            valda.add(regn_idx)
        steg_idx = sorted(valda)

    tidssteg_tid_min = [float(punkter[i]["tid_min"]) for i in steg_idx]
    tidssteg_tider_s = np.asarray([bas_t[i] for i in steg_idx], dtype=np.float64)

    # 4. Bygg kvantiserad uint16-stack (millimeter), nedsamplad endast om max(H, W) > 1024
    faktor = max(1, math.ceil(max(h, b) / _TIDSSTEG_MAX_PX))
    h_ut = (h + faktor - 1) // faktor
    b_ut = (b + faktor - 1) // faktor
    stack_u16 = np.zeros((len(steg_idx), h_ut, b_ut), dtype=np.uint16)
    for k, idx in enumerate(steg_idx):
        djup_2d = np.zeros((h, b), dtype=np.float32)
        if har_noder and w_lov is not None:
            djup_2d[har_nod] = np.maximum(0.0, w_lov[idx, ct_valid] - z_valid).astype(np.float32)
        if faktor > 1:
            djup_2d = djup_2d[::faktor, ::faktor]
        stack_u16[k] = np.clip(np.rint(djup_2d * 1000.0), 0.0, 65535.0).astype(np.uint16)

    np.savez_compressed(
        utmapp / "tidssteg.npz",
        djup_mm=stack_u16,
        tider_s=tidssteg_tider_s,
        nedsampling=np.int32(faktor),
    )

    tidsserie_data = {
        "kontrakt": _TIDSSERIE_KONTRAKT,
        "losare": losare,
        "regntyp": regntyp,
        "varaktighet_min": round(float(varaktighet_min), 4),
        "slut_tid_min": round(t_slut / 60.0, 4),
        "total_regn_mm": round(total_regn_mm, 4),
        "topp_tid_min": topp_tid_min,
        "tidssteg_tid_min": tidssteg_tid_min,
        "punkter": punkter,
    }
    (utmapp / "tidsserie.json").write_text(
        json.dumps(tidsserie_data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return total_regn_mm


class Lutning(Analyslosare):
    """Marklutning i grader (centrala differenser). Påverkansradie: en cell."""

    namn: ClassVar[str] = "geometri.lutning"
    doman: ClassVar[str] = "geometri"
    version: ClassVar[str] = "1"
    beskrivning: ClassVar[str] = "Marklutning i grader ur K1 mark.tif, rutvis."
    utdataroller: ClassVar[tuple[str, ...]] = ("lutning",)

    def paverkansradie_m(self, parametrar: Mapping[str, Any]) -> float | None:
        # Centrala differenser ser en cell åt varje håll. K1-rutor har 25 m överlapp, så
        # rutan räcker själv; radien 0 gör att grannrutor inte ingår i nyckeln.
        return 0.0

    def kor(self, kontext: LosarKontext) -> LosarUtdata:
        from testsvit.k1_io import las_geotiff, skriv_geotiff

        if kontext.ruta is None:
            raise LosarFel(f"{self.namn} körs rutvis men fick ingen ruta.")
        z_raw, geo = las_geotiff(kontext.ruta.mapp / "mark.tif")
        z = np.asarray(z_raw, dtype=np.float64)
        dz_dy, dz_dx = np.gradient(z, geo.pixelstorlek_y, geo.pixelstorlek_x)
        grader = np.degrees(np.arctan(np.hypot(dz_dx, dz_dy)))
        skriv_geotiff(
            kontext.utmapp / "lutning.tif",
            np.asarray(grader, dtype=np.float32),
            x_min=geo.x_min,
            y_max=geo.y_max,
            pixelstorlek=geo.pixelstorlek_x,
        )
        return LosarUtdata(
            filer={"lutning": "lutning.tif"},
            matvarden={"max_lutning_grader": float(np.nanmax(grader))},
        )


def _bestam_overlapp_m(rutor: Sequence[Any], geos: Sequence[Any]) -> float:
    """Bestämmer gemensamt rutöverlapp (m) ur `recept.json` eller rutornas överlappande ränder."""
    recept_varden: list[float] = []
    for ruta in rutor:
        recept = ruta.mapp / "recept.json"
        if not recept.is_file():
            continue
        try:
            data = json.loads(recept.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and "overlapp_m" in data:
            ov = data["overlapp_m"]
            if (
                not isinstance(ov, bool)
                and isinstance(ov, int | float)
                and math.isfinite(float(ov))
            ):
                if float(ov) < 0.0:
                    raise LosarFel(f"Ogiltigt overlapp_m ({ov}) i {recept}.")
                recept_varden.append(float(ov))
    if len(recept_varden) == len(rutor) and recept_varden:
        for ov in recept_varden[1:]:
            if not math.isclose(ov, recept_varden[0], rel_tol=0.0, abs_tol=1e-6):
                raise LosarFel(
                    f"Oförenliga overlapp_m i rutornas recept.json: {sorted(set(recept_varden))}."
                )
        return recept_varden[0]

    kandidater: list[float] = []
    tol = 1e-6
    for i in range(len(geos)):
        ga = geos[i]
        for j in range(i + 1, len(geos)):
            gb = geos[j]
            if min(ga.y_max, gb.y_max) > max(ga.y_min, gb.y_min) + tol:
                v, o = (ga, gb) if ga.x_min <= gb.x_min else (gb, ga)
                if v.x_min < o.x_min - tol and v.x_max >= o.x_min - tol and v.x_max < o.x_max - tol:
                    kandidater.append(max(0.0, 0.5 * (v.x_max - o.x_min)))
            if min(ga.x_max, gb.x_max) > max(ga.x_min, gb.x_min) + tol:
                s, n = (ga, gb) if ga.y_min <= gb.y_min else (gb, ga)
                if s.y_min < n.y_min - tol and s.y_max >= n.y_min - tol and s.y_max < n.y_max - tol:
                    kandidater.append(max(0.0, 0.5 * (s.y_max - n.y_min)))

    if not kandidater:
        return 0.0
    for ov in kandidater[1:]:
        if not math.isclose(ov, kandidater[0], rel_tol=0.0, abs_tol=1e-6):
            raise LosarFel(
                f"Oförenliga rutöverlapp mellan angränsande K1-rutor: {sorted(set(kandidater))}."
            )
    return kandidater[0]


def _las_sammanfogade_rutor_med_recipient(
    namn: str,
    rutor: Sequence[Any],
) -> tuple[
    Any,
    NDArray[np.float32],
    NDArray[np.float32],
    NDArray[np.uint8],
    list[Any],
    list[Any],
    NDArray[np.bool_] | None,
]:
    """Sammanfogar K1-rutor med `sammanfoga_rutor` (inkl. valfri `recipient.tif`)."""
    from sankgraf.hierarki import sammanfoga_rutor
    from sankgraf.typer import SankGrafFel, las_brytlinjer_fran_gpkg, las_oppningar_fran_gpkg
    from testsvit.k1_io import las_geotiff

    if not rutor:
        raise LosarFel(f"{namn}: scenariot saknar K1-rutor.")

    rut_data: list[tuple[Any, NDArray[np.float32], NDArray[np.float32], NDArray[np.uint8]]] = []
    rec_lista: list[NDArray[np.bool_] | None] = []
    har_recipient = False
    geos: list[Any] = []
    brytlinjer: list[Any] = []
    oppningar: list[Any] = []
    sedda_bryt: set[Any] = set()
    sedda_opp: set[Any] = set()

    for ruta in rutor:
        mark_raw, geo = las_geotiff(ruta.mapp / "mark.tif")
        osak_raw, _ = las_geotiff(ruta.mapp / "osakerhet.tif")
        slag_raw, _ = las_geotiff(ruta.mapp / "markslag.tif")
        geos.append(geo)
        rut_data.append(
            (
                geo,
                np.asarray(mark_raw, dtype=np.float32),
                np.asarray(osak_raw, dtype=np.float32),
                np.asarray(slag_raw, dtype=np.uint8),
            )
        )
        rec_fil = ruta.mapp / "recipient.tif"
        if rec_fil.is_file():
            rec_raw, _ = las_geotiff(rec_fil)
            rec_lista.append(np.asarray(rec_raw, dtype=np.uint8) > 0)
            har_recipient = True
        else:
            rec_lista.append(None)
        bryt_fil = ruta.mapp / "brytlinjer.gpkg"
        if bryt_fil.is_file():
            for b in las_brytlinjer_fran_gpkg(bryt_fil):
                nyckel = (b.typ, b.hojd_m, tuple(b.koordinater), b.z_kron_rh2000)
                if nyckel not in sedda_bryt:
                    sedda_bryt.add(nyckel)
                    brytlinjer.append(b)
        opp_fil = ruta.mapp / "oppningar.gpkg"
        if opp_fil.is_file():
            for o in las_oppningar_fran_gpkg(opp_fil):
                nyckel_o = (o.typ, o.bredd_m, o.botten_rh2000, tuple(o.koordinater))
                if nyckel_o not in sedda_opp:
                    sedda_opp.add(nyckel_o)
                    oppningar.append(o)

    if len(rut_data) == 1:
        geo0, mz0, oz0, ms0 = rut_data[0]
        return geo0, mz0, oz0, ms0, brytlinjer, oppningar, (rec_lista[0] if har_recipient else None)

    overlapp_m = _bestam_overlapp_m(rutor, geos)
    try:
        glob_geo, glob_mark, glob_osak, glob_slag = sammanfoga_rutor(
            rut_data, overlapp_m=overlapp_m
        )
        glob_rec: NDArray[np.bool_] | None = None
        if har_recipient:
            rec_rutor = [
                (
                    g,
                    np.zeros_like(mz, dtype=np.float32),
                    np.zeros_like(oz, dtype=np.float32),
                    (
                        rm.astype(np.uint8)
                        if rm is not None
                        else np.zeros(mz.shape, dtype=np.uint8)
                    ),
                )
                for (g, mz, oz, _), rm in zip(rut_data, rec_lista, strict=True)
            ]
            _, _, _, glob_rec_u8 = sammanfoga_rutor(rec_rutor, overlapp_m=overlapp_m)
            glob_rec = np.asarray(glob_rec_u8 > 0, dtype=np.bool_)
    except SankGrafFel as exc:
        raise LosarFel(f"{namn}: kunde inte sammanfoga {len(rutor)} K1-rutor: {exc}") from exc
    del rut_data
    return glob_geo, glob_mark, glob_osak, glob_slag, brytlinjer, oppningar, glob_rec


def _las_sammanfogade_rutor(
    namn: str,
    rutor: Sequence[Any],
) -> tuple[
    Any,
    NDArray[np.float32],
    NDArray[np.float32],
    NDArray[np.uint8],
    list[Any],
    list[Any],
]:
    """Läser en eller flera K1-rutor och sammanfogar med `sankgraf.hierarki.sammanfoga_rutor`."""
    geo, mz, oz, ms, bryt, opp, _ = _las_sammanfogade_rutor_med_recipient(namn, rutor)
    return geo, mz, oz, ms, bryt, opp


STANDARD_MAX_SANKGRAF_CELLER = 4_500_000
_FLODEN_MAX_SANKGRAF_CELLER_ENV = "FLODEN_MAX_SANKGRAF_CELLER"
_SANKGRAF_CACHE_MAX = 16
_SANKGRAF_CACHE_MAX_CELLER = 1_500_000
_SANKGRAF_GC_TROSKEL_CELLER = 500_000
_SANKGRAF_MAX_ANDRAD_ANDEL = 0.50


def max_sankgraf_celler() -> int:
    """Läser celltaket för sänkgrafbygge ur `FLODEN_MAX_SANKGRAF_CELLER`.

    Tomt eller `0` ger standard (`STANDARD_MAX_SANKGRAF_CELLER` = 4 500 000 celler).
    Ogiltigt värde (icke-heltal eller negativt) ger `LosarFel` (inga tysta fel).
    """
    raw = os.environ.get(_FLODEN_MAX_SANKGRAF_CELLER_ENV)
    if raw is None or not raw.strip():
        return STANDARD_MAX_SANKGRAF_CELLER
    text = raw.strip()
    try:
        val = int(text)
    except ValueError as exc:
        raise LosarFel(
            f"Ogiltigt värde i {_FLODEN_MAX_SANKGRAF_CELLER_ENV}={raw!r}: "
            "ange ett icke-negativt heltal (0 eller tomt = standard)."
        ) from exc
    if val < 0:
        raise LosarFel(
            f"Ogiltigt värde i {_FLODEN_MAX_SANKGRAF_CELLER_ENV}={raw!r}: "
            "värdet får inte vara negativt (0 eller tomt = standard)."
        )
    return STANDARD_MAX_SANKGRAF_CELLER if val == 0 else val


def kontrollera_sankgraf_celler(
    n_celler: int, antal_rutor: int, max_celler: int | None = None
) -> None:
    """Fail-fast kontroll av cellantalet innan `bygg_sankgraf()` körs (skydd mot cgroup OOM)."""
    grans = max_sankgraf_celler() if max_celler is None else max_celler
    if n_celler > grans:
        rut_txt = "ruta" if antal_rutor == 1 else "rutor"
        raise LosarFel(
            f"Området omfattar {n_celler} celler ({antal_rutor} {rut_txt}), vilket överstiger "
            f"serverns minnesgräns på {grans} celler ({_FLODEN_MAX_SANKGRAF_CELLER_ENV}). "
            "Välj en mindre avgränsning eller kör på en maskin med mer RAM."
        )


def _uppskatta_mosaik_celler(rutor: Sequence[Any]) -> int | None:
    """Beräknar exakt mosaikcellantal ur `mark.tif`-huvuden (O(1), utan pixelinläsning)."""
    import rasterio

    @dataclass(frozen=True)
    class _HuvudGeo:
        bredd: int
        hojd: int
        x_min: float
        x_max: float
        y_min: float
        y_max: float
        pixelstorlek_x: float
        pixelstorlek_y: float

    geos: list[_HuvudGeo] = []
    for ruta in rutor:
        fil = Path(ruta.mapp) / "mark.tif"
        if not fil.is_file():
            return None
        try:
            with rasterio.open(fil) as ds:
                b = ds.bounds
                px = abs(float(ds.transform.a))
                py = abs(float(ds.transform.e))
                geos.append(
                    _HuvudGeo(
                        bredd=int(ds.width),
                        hojd=int(ds.height),
                        x_min=float(b.left),
                        x_max=float(b.right),
                        y_min=float(b.bottom),
                        y_max=float(b.top),
                        pixelstorlek_x=px,
                        pixelstorlek_y=py,
                    )
                )
        except (OSError, rasterio.errors.RasterioError):
            return None
    if not geos:
        return None
    if len(geos) == 1:
        return geos[0].hojd * geos[0].bredd
    dx = geos[0].pixelstorlek_x
    dy = geos[0].pixelstorlek_y
    if dx <= 0.0 or dy <= 0.0:
        return None
    try:
        overlapp_m = _bestam_overlapp_m(rutor, geos)
    except LosarFel:
        return None
    inre_x_min = min(g.x_min + overlapp_m for g in geos)
    inre_x_max = max(g.x_max - overlapp_m for g in geos)
    inre_y_min = min(g.y_min + overlapp_m for g in geos)
    inre_y_max = max(g.y_max - overlapp_m for g in geos)
    if inre_x_max <= inre_x_min or inre_y_max <= inre_y_min:
        return None
    return max(1, round((inre_y_max - inre_y_min) / dy)) * max(
        1, round((inre_x_max - inre_x_min) / dx)
    )


@dataclass(frozen=True)
class _SankgrafCachePost:
    """Cachad ofiltrerad bas-`SankGraf` (utan persistensfilter och takvatten) för en K1-ruta."""

    graf: Any
    brytlinjer: tuple[Any, ...]
    oppningar: tuple[Any, ...]
    celler: int = 0


@dataclass(frozen=True)
class _SankgrafByggInfo:
    """Telemetri om hur sänkgrafen byggdes (förberäknad, inkrementell eller full omräkning)."""

    inkrementell: bool
    orsak: str
    ateranvanda_noder: int
    omraknade_celler: int
    forberaknad_ateranvand: bool = False


_SANKGRAF_LOCK = threading.Lock()
_SANKGRAF_CACHE: OrderedDict[str, _SankgrafCachePost] = OrderedDict()


def _sankgraf_cache_celler_locked() -> int:
    """Totalt antal unika rasterceller i `_SANKGRAF_CACHE` (anropas med `_SANKGRAF_LOCK`)."""
    sedda: set[int] = set()
    totalt = 0
    for post in _SANKGRAF_CACHE.values():
        pid = id(post)
        if pid not in sedda:
            sedda.add(pid)
            totalt += post.celler
    return totalt


def sankgraf_cache_celler() -> int:
    """Totalt antal rasterceller som för närvarande hålls i `_SANKGRAF_CACHE`."""
    with _SANKGRAF_LOCK:
        return _sankgraf_cache_celler_locked()


def rensa_sankgraf_cache() -> None:
    """Rensar modulens minnescache för bas-sänkgrafer (används i tester/benchmarks)."""
    with _SANKGRAF_LOCK:
        _SANKGRAF_CACHE.clear()


def _sankgraf_info_matvarden(info: _SankgrafByggInfo) -> dict[str, Any]:
    return {
        "inkrementell": info.inkrementell,
        "inkrementell_orsak": info.orsak,
        "ateranvanda_noder": info.ateranvanda_noder,
        "omraknade_celler": info.omraknade_celler,
        "forberaknad_ateranvand": info.forberaknad_ateranvand,
    }


def _las_ruta_nycklar(ruta: Any) -> tuple[list[str], list[str]]:
    """Returnerar `(egna_nycklar, bas_nycklar)` för en K1-ruta (recept-sha256 + mapp-hash)."""
    from gemensamt.hash import sha256_fil

    egna: list[str] = []
    bas: list[str] = []
    ruta_hash = getattr(ruta, "hash", None)
    if isinstance(ruta_hash, str) and ruta_hash:
        egna.append(ruta_hash)

    mapp = Path(ruta.mapp)
    recept_fil = mapp / "recept.json"
    if recept_fil.is_file():
        try:
            egna.append(sha256_fil(recept_fil))
            recept_data = json.loads(recept_fil.read_text(encoding="utf-8"))
            if isinstance(recept_data, dict):
                bas_sha = recept_data.get("bas_recept_sha256")
                if isinstance(bas_sha, str) and bas_sha:
                    bas.append(bas_sha)
        except (OSError, ValueError):
            pass

    klar_fil = mapp.parent / ".klar"
    if klar_fil.is_file():
        try:
            klar_data = json.loads(klar_fil.read_text(encoding="utf-8"))
            if isinstance(klar_data, dict):
                bas_h = klar_data.get("bas")
                if isinstance(bas_h, str) and bas_h:
                    bas.append(bas_h)
        except (OSError, ValueError):
            pass

    egna_set = set(egna)
    bas_unika = [k for k in dict.fromkeys(bas) if k not in egna_set]
    return list(dict.fromkeys(egna)), bas_unika


def _hamta_bas_sankgraf(bas_nycklar: Sequence[str]) -> _SankgrafCachePost | None:
    if not bas_nycklar:
        return None
    with _SANKGRAF_LOCK:
        for nyckel in bas_nycklar:
            post = _SANKGRAF_CACHE.get(nyckel)
            if post is not None:
                _SANKGRAF_CACHE.move_to_end(nyckel)
                return post
    return None


def _spara_sankgraf_i_cache(nycklar: Sequence[str], post: _SankgrafCachePost) -> None:
    if not nycklar:
        return
    celler = post.celler
    if celler <= 0 and hasattr(post.graf, "mark_z"):
        celler = int(post.graf.mark_z.size)
        post = replace(post, celler=celler)
    if celler > _SANKGRAF_CACHE_MAX_CELLER:
        return
    with _SANKGRAF_LOCK:
        for nyckel in nycklar:
            _SANKGRAF_CACHE[nyckel] = post
            _SANKGRAF_CACHE.move_to_end(nyckel)
        while _SANKGRAF_CACHE and (
            len(_SANKGRAF_CACHE) > _SANKGRAF_CACHE_MAX
            or _sankgraf_cache_celler_locked() > _SANKGRAF_CACHE_MAX_CELLER
        ):
            _, borttagen = _SANKGRAF_CACHE.popitem(last=False)
            bort_id = id(borttagen)
            for alias in [k for k, v in _SANKGRAF_CACHE.items() if id(v) == bort_id]:
                _SANKGRAF_CACHE.pop(alias, None)


def _las_takpolygoner_for_rutor(rutor: Sequence[Any]) -> tuple[Any, ...]:
    """Läser och sammanfogar `byggnader.gpkg` över K1-rutor, deduplicerat på `byggnad_id`."""
    from sankgraf.takvatten import las_takpolygoner

    sedda: dict[str, Any] = {}
    for ruta in rutor:
        gpkg = Path(ruta.mapp) / "byggnader.gpkg"
        if gpkg.is_file():
            for tp in las_takpolygoner(gpkg):
                sedda.setdefault(tp.byggnad_id, tp)
    return tuple(sedda[bid] for bid in sorted(sedda))


def _beskar_mosaik_till_fokus(
    geo: Any,
    mark_z: NDArray[np.float32],
    osak_z: NDArray[np.float32] | None,
    markslag: NDArray[np.uint8],
    rec_mask: NDArray[np.bool_] | None,
    fokus: tuple[float, float, float, float] | None,
) -> tuple[
    Any,
    NDArray[np.float32],
    NDArray[np.float32] | None,
    NDArray[np.uint8],
    NDArray[np.bool_] | None,
]:
    """Beskär en sammanfogad K1-mosaik deterministiskt till pixeljusterat snitt med `fokus`.

    Förhindrar att en liten överlappning mot grannrutor (t.ex. 50 m buffert in i 4 grannrutor)
    blåser upp minnes- och beräkningskravet för `vatten.dynamik` och `vatten.2d` flera gånger om.
    """
    if fokus is None:
        return geo, mark_z, osak_z, markslag, rec_mask
    fx0, fy0, fx1, fy1 = (float(c) for c in fokus)
    px = float(geo.pixelstorlek_x)
    py = float(geo.pixelstorlek_y)
    hojd, bredd = mark_z.shape
    if px <= 0.0 or py <= 0.0 or hojd <= 0 or bredd <= 0:
        return geo, mark_z, osak_z, markslag, rec_mask

    c0 = max(0, int(math.floor((fx0 - float(geo.x_min)) / px)))
    c1 = min(bredd, int(math.ceil((fx1 - float(geo.x_min)) / px)))
    r0 = max(0, int(math.floor((float(geo.y_max) - fy1) / py)))
    r1 = min(hojd, int(math.ceil((float(geo.y_max) - fy0) / py)))
    if c1 <= c0 or r1 <= r0 or (r0 == 0 and r1 == hojd and c0 == 0 and c1 == bredd):
        return geo, mark_z, osak_z, markslag, rec_mask

    ny_geo = replace(
        geo,
        bredd=int(c1 - c0),
        hojd=int(r1 - r0),
        x_min=float(geo.x_min) + float(c0) * px,
        y_max=float(geo.y_max) - float(r0) * py,
    )
    ny_mark = np.ascontiguousarray(mark_z[r0:r1, c0:c1])
    ny_osak = np.ascontiguousarray(osak_z[r0:r1, c0:c1]) if osak_z is not None else None
    ny_slag = np.ascontiguousarray(markslag[r0:r1, c0:c1])
    ny_rec = np.ascontiguousarray(rec_mask[r0:r1, c0:c1]) if rec_mask is not None else None
    return ny_geo, ny_mark, ny_osak, ny_slag, ny_rec


def _bygg_sankgraf_for_rutor(
    namn: str,
    rutor: Sequence[Any],
    *,
    persistens_faktor: float | None,
    takvatten: bool,
    takvatten_andel_ledning: float,
    fokus: tuple[float, float, float, float] | None = None,
    uppstroms: _Uppstroms | None = None,
) -> tuple[Any, Any, _SankgrafByggInfo]:
    """Bygger en global `SankGraf` för en eller flera K1-rutor (inkrementellt för 1 ruta).

    Med `uppstroms` (P1c, avstängt som förval) går byggandet alltid flerrutsvägen: mosaiken
    beskärs till den hydrologiska rutans omslutande rektangel och förbereds (`_Uppstroms`).
    """
    from lapp.kontrakt import LappFel
    from lapp.lokal_omrakning import uppdatera_sankgraf_lokalt
    from sankgraf.hierarki import _applicera_oppningar, bygg_sankgraf
    from sankgraf.persistens import filtrera_persistens
    from sankgraf.takvatten import bygg_takvatten, med_takvatten_graf
    from sankgraf.typer import SankGrafFel

    if not rutor:
        raise LosarFel(f"{namn}: scenariot saknar K1-rutor.")

    max_celler = max_sankgraf_celler()
    uppskattade = _uppskatta_mosaik_celler(rutor)
    if uppskattade is not None and not (len(rutor) > 1 and fokus is not None):
        kontrollera_sankgraf_celler(uppskattade, len(rutor), max_celler)

    if len(rutor) == 1 and uppstroms is None:
        ruta = rutor[0]
        egna_nycklar, bas_nycklar = _las_ruta_nycklar(ruta)

        # 1. Utan K9/K3-ändringar: återanvänd förberäknat `lager.sankgraf_k2` vid exakt
        #    K1-SHA256-match (0 omräkning, bitidentiskt resultat mot `bygg_sankgraf`).
        if not bas_nycklar:
            from sankgraf.k2_las import las_sankgraf_k2
            from sankgraf.typer import las_brytlinjer_fran_gpkg, las_oppningar_fran_gpkg
            from vatten.blaytor import BlaytorFel, k1_filer
            from vatten.losare import _hitta_forberaknad_sankgraf_k2

            try:
                k1_map = k1_filer(ruta.mapp)
            except BlaytorFel:
                k1_map = {}
            traff = (
                _hitta_forberaknad_sankgraf_k2(k1_map, persistens_faktor)
                if k1_map
                else None
            )
            if traff is not None:
                k2_dir, _, meta_pf = traff
                try:
                    graf_forb = las_sankgraf_k2(k2_dir)
                except (SankGrafFel, OSError, ValueError):
                    graf_forb = None
                if graf_forb is not None:
                    n_celler_forb = int(graf_forb.mark_z.size)
                    kontrollera_sankgraf_celler(n_celler_forb, 1, max_celler)
                    if meta_pf is None:
                        bryt_fil = Path(ruta.mapp) / "brytlinjer.gpkg"
                        opp_fil = Path(ruta.mapp) / "oppningar.gpkg"
                        bryt_forb = (
                            tuple(las_brytlinjer_fran_gpkg(bryt_fil))
                            if bryt_fil.is_file()
                            else ()
                        )
                        opp_forb = (
                            tuple(las_oppningar_fran_gpkg(opp_fil))
                            if opp_fil.is_file()
                            else ()
                        )
                        _spara_sankgraf_i_cache(
                            egna_nycklar,
                            _SankgrafCachePost(
                                graf=graf_forb,
                                brytlinjer=bryt_forb,
                                oppningar=opp_forb,
                                celler=n_celler_forb,
                            ),
                        )
                    try:
                        graf = graf_forb
                        if meta_pf is None and persistens_faktor is not None:
                            graf = filtrera_persistens(graf, faktor=persistens_faktor)
                        if takvatten:
                            graf = med_takvatten_graf(
                                graf, ruta.mapp, andel_ledning=takvatten_andel_ledning
                            )
                    except SankGrafFel as exc:
                        raise LosarFel(f"{namn}: {exc}") from exc
                    return (
                        graf,
                        graf.geo,
                        _SankgrafByggInfo(
                            inkrementell=True,
                            orsak="forberaknad_geografi",
                            ateranvanda_noder=len(graf_forb.noder),
                            omraknade_celler=0,
                            forberaknad_ateranvand=True,
                        ),
                    )

        geo, mark_z, osak_z, markslag, brytlinjer, oppningar, rec_mask = (
            _las_sammanfogade_rutor_med_recipient(namn, rutor)
        )
        bas_post = _hamta_bas_sankgraf(bas_nycklar)
        bryt_tup = tuple(brytlinjer)
        opp_tup = tuple(oppningar)
        n_celler = int(mark_z.shape[0] * mark_z.shape[1])
        kontrollera_sankgraf_celler(n_celler, 1, max_celler)

        graf_raw: Any = None
        info: _SankgrafByggInfo | None = None
        fallback_orsak = "bas_saknas"

        if bas_post is not None:
            if bas_post.graf.geo != geo:
                fallback_orsak = "olika_geometri"
            elif bas_post.brytlinjer != bryt_tup:
                fallback_orsak = "brytlinjer_andrade"
            else:
                eff_z, eff_slag = _applicera_oppningar(mark_z, markslag, geo, oppningar)
                z_lika = (eff_z == bas_post.graf.mark_z) | (
                    np.isnan(eff_z) & np.isnan(bas_post.graf.mark_z)
                )
                eff_andrad = np.asarray(
                    ~(z_lika & (eff_slag == bas_post.graf.markslag)), dtype=np.bool_
                )
                andrad_andel = (
                    float(np.count_nonzero(eff_andrad)) / float(n_celler)
                    if n_celler > 0
                    else 0.0
                )
                if andrad_andel > _SANKGRAF_MAX_ANDRAD_ANDEL:
                    fallback_orsak = "for_stor_andring"
                else:
                    try:
                        if rec_mask is not None:
                            lokal_res = uppdatera_sankgraf_lokalt(
                                bas_post.graf,
                                mark_z,
                                osak_z,
                                markslag,
                                eff_andrad,
                                brytlinjer=brytlinjer,
                                oppningar=oppningar,
                                recipient_mask=rec_mask,
                            )
                        else:
                            lokal_res = uppdatera_sankgraf_lokalt(
                                bas_post.graf,
                                mark_z,
                                osak_z,
                                markslag,
                                eff_andrad,
                                brytlinjer=brytlinjer,
                                oppningar=oppningar,
                            )
                        graf_raw = lokal_res.ny_graf
                        if lokal_res.full_omrakning:
                            info = _SankgrafByggInfo(
                                inkrementell=False,
                                orsak=lokal_res.orsak,
                                ateranvanda_noder=0,
                                omraknade_celler=n_celler,
                            )
                        else:
                            info = _SankgrafByggInfo(
                                inkrementell=True,
                                orsak=lokal_res.orsak,
                                ateranvanda_noder=lokal_res.antal_ateranvanda_noder,
                                omraknade_celler=lokal_res.antal_omraknade_celler,
                            )
                    except LappFel:
                        fallback_orsak = "fallback_lappfel"
                    except SankGrafFel as exc:
                        raise LosarFel(f"{namn}: {exc}") from exc

        if graf_raw is None or info is None:
            try:
                if rec_mask is not None:
                    graf_raw = bygg_sankgraf(
                        mark_z,
                        osak_z,
                        markslag,
                        geo,
                        brytlinjer=brytlinjer,
                        oppningar=oppningar,
                        recipient_mask=rec_mask,
                    )
                else:
                    graf_raw = bygg_sankgraf(
                        mark_z,
                        osak_z,
                        markslag,
                        geo,
                        brytlinjer=brytlinjer,
                        oppningar=oppningar,
                    )
            except SankGrafFel as exc:
                raise LosarFel(f"{namn}: {exc}") from exc
            info = _SankgrafByggInfo(
                inkrementell=False,
                orsak=fallback_orsak,
                ateranvanda_noder=0,
                omraknade_celler=n_celler,
            )

        _spara_sankgraf_i_cache(
            egna_nycklar,
            _SankgrafCachePost(
                graf=graf_raw, brytlinjer=bryt_tup, oppningar=opp_tup, celler=n_celler
            ),
        )

        try:
            graf = graf_raw
            if persistens_faktor is not None:
                graf = filtrera_persistens(graf, faktor=persistens_faktor)
            if takvatten:
                graf = med_takvatten_graf(
                    graf, ruta.mapp, andel_ledning=takvatten_andel_ledning
                )
        except SankGrafFel as exc:
            raise LosarFel(f"{namn}: {exc}") from exc
        return graf, graf.geo, info

    glob_geo, glob_mark, glob_osak, glob_slag, brytlinjer, oppningar, glob_rec = (
        _las_sammanfogade_rutor_med_recipient(namn, rutor)
    )
    if uppstroms is not None:
        uppstroms.kontrollera_k1(rutor)
        glob_geo, glob_mark, glob_osak_ny, glob_slag, glob_rec = _beskar_mosaik_till_fokus(
            glob_geo, glob_mark, glob_osak, glob_slag, glob_rec, uppstroms.bbox_xy
        )
        assert glob_osak_ny is not None
        glob_osak = glob_osak_ny
    elif fokus is not None:
        glob_geo, glob_mark, glob_osak_ny, glob_slag, glob_rec = _beskar_mosaik_till_fokus(
            glob_geo, glob_mark, glob_osak, glob_slag, glob_rec, fokus
        )
        assert glob_osak_ny is not None
        glob_osak = glob_osak_ny
    n_celler_flerrut = int(glob_mark.shape[0] * glob_mark.shape[1])
    kontrollera_sankgraf_celler(n_celler_flerrut, len(rutor), max_celler)
    try:
        if uppstroms is not None:
            graf = uppstroms.bygg(
                glob_geo, glob_mark, glob_slag, glob_rec, brytlinjer, oppningar, rutor=rutor
            )
        elif glob_rec is not None:
            graf = bygg_sankgraf(
                glob_mark,
                glob_osak,
                glob_slag,
                glob_geo,
                brytlinjer=brytlinjer,
                oppningar=oppningar,
                recipient_mask=glob_rec,
            )
        else:
            graf = bygg_sankgraf(
                glob_mark,
                glob_osak,
                glob_slag,
                glob_geo,
                brytlinjer=brytlinjer,
                oppningar=oppningar,
            )
        if persistens_faktor is not None:
            graf = filtrera_persistens(graf, faktor=persistens_faktor)
        if takvatten:
            from sankgraf.typer import MARKSLAG_BYGGNAD

            takpolygoner = _las_takpolygoner_for_rutor(rutor)
            oppning_mask = np.asarray(
                (glob_slag == MARKSLAG_BYGGNAD) & (graf.markslag != MARKSLAG_BYGGNAD),
                dtype=np.bool_,
            )
            tv = bygg_takvatten(
                graf.mark_z,
                graf.markslag,
                graf.geo,
                byggnader=takpolygoner,
                andel_ledning=takvatten_andel_ledning,
                oppning_mask=oppning_mask if np.any(oppning_mask) else None,
            )
            if uppstroms is not None:
                uppstroms.sk = uppstroms.sk.med_takvatten(tv, uppstroms.regn_m)
                graf = uppstroms.sk.graf
            else:
                graf = replace(graf, takvatten=tv)
            del oppning_mask
    except SankGrafFel as exc:
        raise LosarFel(f"{namn}: {exc}") from exc
    finally:
        del glob_mark, glob_osak, glob_slag
        if n_celler_flerrut >= _SANKGRAF_GC_TROSKEL_CELLER:
            gc.collect()
    return (
        graf,
        glob_geo,
        _SankgrafByggInfo(
            inkrementell=False,
            orsak="flerruta",
            ateranvanda_noder=0,
            omraknade_celler=n_celler_flerrut,
        ),
    )


_TVAD_PARAMETRAR = (
    {
        "regn_mm",
        "regn_tid_s",
        "regn_mm_h",
        "slut_tid_s",
        "subgrid_faktor",
        "oppna_rander",
        "anvand_rust",
        "enhet",
        "precision",
        "vattenniva_rh2000_m",
        "recipient_vattenniva_rh2000_m",
        "brunnar_igensatta_andel",
        "infiltration",
        "rannsten_1d",
        "rannstenar",
        "rannsten_korbana_sida",
        "uppstroms_inflode",
        "max_fysikalisk_hastighet_m_s",
        "idf",
    }
    | _IDF_PARAMETRAR
    | _VATTEN_ANTAGANDEN
)

_UPPSTROMS_KONFIG_NYCKLAR: frozenset[str] = frozenset(
    {
        "aktiv",
        "metod",
        "min_tillrinning_m2",
        "dt_hydrograf_s",
        "grov_subgrid_faktor",
        "buffert_rutor",
        "yttre_k1_mapp",
        "yttre_rutor",
    }
)


def _validera_uppstroms_inflode_param(namn: str, raw: Any) -> dict[str, Any]:
    """Validerar och normaliserar `uppstroms_inflode` till kanoniskt JSON-objekt."""
    from sankgraf.avrinningsnat import STANDARD_MIN_YTA_M2
    from tvad.uppstroms_inflode import RandInflode

    if isinstance(raw, RandInflode):
        return raw.till_dict()
    if isinstance(raw, bool):
        if not raw:
            return {"aktiv": False}
        return {
            "aktiv": True,
            "metod": "tid_area_manning",
            "min_tillrinning_m2": float(STANDARD_MIN_YTA_M2),
            "dt_hydrograf_s": 10.0,
            "grov_subgrid_faktor": 4,
            "buffert_rutor": 1,
        }
    if not isinstance(raw, Mapping):
        raise LosarFel(
            f"{namn}: 'uppstroms_inflode' måste vara bool, konfig-objekt eller RandInflode, "
            f"fick {type(raw).__name__}."
        )
    if "punkter" in raw or raw.get("metod") == "manuell":
        try:
            return RandInflode.fran_dict(raw).till_dict()
        except (KeyError, TypeError, ValueError) as exc:
            raise LosarFel(f"{namn}: ogiltig 'uppstroms_inflode': {exc}") from exc

    okanda = sorted(set(raw) - _UPPSTROMS_KONFIG_NYCKLAR)
    if okanda:
        raise LosarFel(f"{namn}: okända fält i 'uppstroms_inflode': {okanda}.")
    aktiv = raw.get("aktiv", True)
    if not isinstance(aktiv, bool):
        raise LosarFel(f"{namn}: 'uppstroms_inflode.aktiv' måste vara true eller false.")
    if not aktiv:
        return {"aktiv": False}
    metod = raw.get("metod", "tid_area_manning")
    if metod not in ("tid_area_manning", "grov_2d"):
        raise LosarFel(
            f"{namn}: 'uppstroms_inflode.metod' måste vara 'tid_area_manning' eller "
            f"'grov_2d', fick {metod!r}."
        )
    min_yta = (
        _tal(raw, "min_tillrinning_m2", minst=0.0)
        if "min_tillrinning_m2" in raw and raw["min_tillrinning_m2"] is not None
        else float(STANDARD_MIN_YTA_M2)
    )
    dt_hyd = (
        _tal(raw, "dt_hydrograf_s", minst=0.0)
        if "dt_hydrograf_s" in raw and raw["dt_hydrograf_s"] is not None
        else 10.0
    )
    if dt_hyd <= 0.0:
        raise LosarFel(
            f"{namn}: 'uppstroms_inflode.dt_hydrograf_s' måste vara > 0, fick {dt_hyd}."
        )
    grov_f = raw.get("grov_subgrid_faktor", 4)
    if isinstance(grov_f, bool) or not isinstance(grov_f, int) or grov_f < 1:
        raise LosarFel(
            f"{namn}: 'uppstroms_inflode.grov_subgrid_faktor' måste vara heltal >= 1, "
            f"fick {grov_f!r}."
        )
    buffert = raw.get("buffert_rutor", 1)
    if isinstance(buffert, bool) or not isinstance(buffert, int) or buffert < 1:
        raise LosarFel(
            f"{namn}: 'uppstroms_inflode.buffert_rutor' måste vara heltal >= 1, fick {buffert!r}."
        )
    ut: dict[str, Any] = {
        "aktiv": True,
        "metod": metod,
        "min_tillrinning_m2": min_yta,
        "dt_hydrograf_s": dt_hyd,
        "grov_subgrid_faktor": grov_f,
        "buffert_rutor": buffert,
    }
    if raw.get("yttre_k1_mapp") is not None:
        ut["yttre_k1_mapp"] = str(raw["yttre_k1_mapp"])
    if raw.get("yttre_rutor") is not None:
        yr = raw["yttre_rutor"]
        if not isinstance(yr, list | tuple):
            raise LosarFel(f"{namn}: 'uppstroms_inflode.yttre_rutor' måste vara en lista.")
        ut["yttre_rutor"] = [str(x) for x in yr]
    return ut


def _hitta_yttre_k1_rutor(
    namn: str,
    scenario_rutor: Sequence[Any],
    mal_geo: Any,
    spec: Mapping[str, Any],
) -> list[Path]:
    """Hittar angränsande yttre K1-rutor runt scenariot för `extrahera_uppstroms_inflode`."""
    import rasterio

    scenario_abs = {Path(r.mapp).resolve() for r in scenario_rutor}
    scenario_ider = {str(r.ruta_id) for r in scenario_rutor}
    yttre_rot_raw = spec.get("yttre_k1_mapp")
    yttre_rot = Path(str(yttre_rot_raw)) if yttre_rot_raw is not None else None
    if yttre_rot is not None and not yttre_rot.is_dir():
        raise LosarFel(f"{namn}: 'uppstroms_inflode.yttre_k1_mapp' finns inte: {yttre_rot}.")

    if "yttre_rutor" in spec:
        valda: list[Path] = []
        for post in spec["yttre_rutor"]:
            p = Path(str(post))
            if not p.is_dir() and yttre_rot is not None:
                p = yttre_rot / str(post)
            if not (p.is_dir() and (p / "mark.tif").is_file()):
                raise LosarFel(f"{namn}: yttre K1-ruta saknar mark.tif: {p}.")
            p_abs = p.resolve()
            if p_abs not in scenario_abs and p.name not in scenario_ider:
                valda.append(p)
        return sorted(dict.fromkeys(valda), key=lambda x: x.name)

    kandidat_rotter: list[Path] = []
    if yttre_rot is not None:
        kandidat_rotter.append(yttre_rot)
    else:
        for r in scenario_rutor:
            par = Path(r.mapp).parent
            if par.is_dir() and not (par / ".klar").is_file() and par not in kandidat_rotter:
                kandidat_rotter.append(par)

    if not kandidat_rotter:
        return []

    ov_m = 0.0
    if len(scenario_rutor) > 1:
        ov_m = _bestam_overlapp_m(scenario_rutor, [mal_geo])
    else:
        rec = Path(scenario_rutor[0].mapp) / "recept.json"
        if rec.is_file():
            try:
                rd = json.loads(rec.read_text(encoding="utf-8"))
                if isinstance(rd, dict) and isinstance(rd.get("overlapp_m"), int | float):
                    ov_m = max(0.0, float(rd["overlapp_m"]))
            except (OSError, ValueError):
                pass

    bredder = [max(1.0, (float(r.x_max) - float(r.x_min)) - 2.0 * ov_m) for r in scenario_rutor]
    hojder = [max(1.0, (float(r.y_max) - float(r.y_min)) - 2.0 * ov_m) for r in scenario_rutor]
    steg_x = max(bredder) if bredder else float(mal_geo.x_max - mal_geo.x_min)
    steg_y = max(hojder) if hojder else float(mal_geo.y_max - mal_geo.y_min)
    buffert = int(spec.get("buffert_rutor", 1))
    max_gap_x = (buffert - 0.5) * steg_x + 1e-3
    max_gap_y = (buffert - 0.5) * steg_y + 1e-3

    funna: list[Path] = []
    sedda: set[Path] = set()
    for rot in kandidat_rotter:
        for cand in sorted(rot.iterdir()):
            if not (cand.is_dir() and (cand / "mark.tif").is_file()):
                continue
            cand_abs = cand.resolve()
            if cand_abs in scenario_abs or cand_abs in sedda or cand.name in scenario_ider:
                continue
            try:
                with rasterio.open(cand / "mark.tif") as ds:
                    if ds.crs is not None and ds.crs.to_epsg() != int(mal_geo.epsg):
                        continue
                    px = abs(float(ds.transform.a))
                    py = abs(float(ds.transform.e))
                    if (
                        abs(px - float(mal_geo.pixelstorlek_x)) > 1e-6
                        or abs(py - float(mal_geo.pixelstorlek_y)) > 1e-6
                    ):
                        continue
                    b = ds.bounds
                    gap_x = max(
                        0.0,
                        float(b.left) - float(mal_geo.x_max),
                        float(mal_geo.x_min) - float(b.right),
                    )
                    gap_y = max(
                        0.0,
                        float(b.bottom) - float(mal_geo.y_max),
                        float(mal_geo.y_min) - float(b.top),
                    )
            except (OSError, rasterio.errors.RasterioError):
                continue
            if gap_x <= max_gap_x and gap_y <= max_gap_y:
                sedda.add(cand_abs)
                funna.append(cand)
    return funna


def _extrahera_uppstroms_for_k21(
    namn: str,
    *,
    scenario_rutor: Sequence[Any],
    mal_mark_z: NDArray[np.float32],
    mal_markslag: NDArray[np.uint8],
    mal_geo: Any,
    mal_brytlinjer: Sequence[Any],
    tider: Sequence[float],
    mm_h: Sequence[float],
    slut_tid_s: float | None,
    spec: Mapping[str, Any],
    avtappning_mm_h: float,
    infiltration_spec: Mapping[str, Any] | None,
    takvatten_aktiv: bool,
    takvatten_andel_ledning: float,
    mal_recipient_mask: NDArray[np.bool_] | None = None,
) -> Any:
    """Bygger yttre K1-mosaik och anropar `tvad.uppstroms_inflode.extrahera_uppstroms_inflode`."""
    from mark_forluster.parametrar import effektiv_markparametrar
    from sankgraf.hierarki import _applicera_oppningar
    from sankgraf.takvatten import bygg_takvatten, las_takpolygoner
    from sankgraf.typer import las_brytlinjer_fran_gpkg, las_oppningar_fran_gpkg
    from testsvit.k1_io import GeoTransformInfo, las_geotiff
    from tvad.uppstroms_inflode import (
        UPPSTROMS_RAND_OPPEN_VARNING,
        RandInflode,
        extrahera_uppstroms_inflode,
    )

    metod = spec["metod"]
    min_yta = float(spec["min_tillrinning_m2"])
    yttre_mappar = _hitta_yttre_k1_rutor(namn, scenario_rutor, mal_geo, spec)

    dx = float(mal_geo.pixelstorlek_x)
    dy = float(mal_geo.pixelstorlek_y)
    epsg = int(mal_geo.epsg)
    yttre_delar: list[
        tuple[GeoTransformInfo, NDArray[np.float32], NDArray[np.uint8], NDArray[np.bool_] | None]
    ] = []
    scenario_delar: list[
        tuple[GeoTransformInfo, NDArray[np.float32], NDArray[np.uint8], NDArray[np.bool_] | None]
    ] = []
    har_yttre_rec = mal_recipient_mask is not None
    alla_bryt: list[Any] = list(mal_brytlinjer)
    sedda_bryt = {
        (b.typ, b.hojd_m, tuple(b.koordinater), b.z_kron_rh2000) for b in mal_brytlinjer
    }
    tak_karta: dict[str, Any] = {}
    if takvatten_aktiv:
        for tp in _las_takpolygoner_for_rutor(scenario_rutor):
            tak_karta.setdefault(tp.byggnad_id, tp)

    def _las_och_samla(
        mapp: Path,
        mal_lista: list[tuple[
            GeoTransformInfo, NDArray[np.float32], NDArray[np.uint8], NDArray[np.bool_] | None
        ]],
    ) -> None:
        nonlocal har_yttre_rec
        z_r, g_r = las_geotiff(mapp / "mark.tif")
        ms_r, _ = las_geotiff(mapp / "markslag.tif")
        z_arr = np.asarray(z_r, dtype=np.float32)
        ms_arr = np.asarray(ms_r, dtype=np.uint8)
        if (
            g_r.epsg != epsg
            or abs(g_r.pixelstorlek_x - dx) > 1e-6
            or abs(g_r.pixelstorlek_y - dy) > 1e-6
        ):
            return
        off_c = (float(g_r.x_min) - float(mal_geo.x_min)) / dx
        off_r = (float(mal_geo.y_max) - float(g_r.y_max)) / dy
        if abs(off_c - round(off_c)) > 1e-3 or abs(off_r - round(off_r)) > 1e-3:
            return
        opp_fil = mapp / "oppningar.gpkg"
        if opp_fil.is_file():
            opp_r = las_oppningar_fran_gpkg(opp_fil)
            if opp_r:
                z_arr, ms_arr = _applicera_oppningar(z_arr, ms_arr, g_r, opp_r)
        rec_r_arr: NDArray[np.bool_] | None = None
        rec_fil_r = mapp / "recipient.tif"
        if rec_fil_r.is_file():
            rec_raw_r, _ = las_geotiff(rec_fil_r)
            rec_r_arr = np.asarray(rec_raw_r, dtype=np.uint8) > 0
            har_yttre_rec = True
        mal_lista.append((g_r, z_arr, ms_arr, rec_r_arr))
        bryt_fil = mapp / "brytlinjer.gpkg"
        if bryt_fil.is_file():
            for b in las_brytlinjer_fran_gpkg(bryt_fil):
                nyckel = (b.typ, b.hojd_m, tuple(b.koordinater), b.z_kron_rh2000)
                if nyckel not in sedda_bryt:
                    sedda_bryt.add(nyckel)
                    alla_bryt.append(b)
        if takvatten_aktiv:
            bygg_fil = mapp / "byggnader.gpkg"
            if bygg_fil.is_file():
                for tp in las_takpolygoner(bygg_fil):
                    tak_karta.setdefault(tp.byggnad_id, tp)

    for mapp in yttre_mappar:
        _las_och_samla(mapp, yttre_delar)

    # Bugg E-rättelse: inkludera projektets egna scenario_rutor som sträcker sig utanför fokus.
    for r in scenario_rutor:
        if (
            float(r.x_min) < float(mal_geo.x_min) - 1e-6
            or float(r.x_max) > float(mal_geo.x_max) + 1e-6
            or float(r.y_min) < float(mal_geo.y_min) - 1e-6
            or float(r.y_max) > float(mal_geo.y_max) + 1e-6
        ):
            _las_och_samla(Path(r.mapp), scenario_delar)

    alla_delar = yttre_delar + scenario_delar
    if not alla_delar:
        return RandInflode(
            punkter=(),
            nar_yttre_kant=True,
            metod=metod,
            min_tillrinning_m2=min_yta,
            varningar=(UPPSTROMS_RAND_OPPEN_VARNING,),
        )

    ux_min = min(float(mal_geo.x_min), min(float(g.x_min) for g, _, _, _ in alla_delar))
    ux_max = max(float(mal_geo.x_max), max(float(g.x_max) for g, _, _, _ in alla_delar))
    uy_min = min(float(mal_geo.y_min), min(float(g.y_min) for g, _, _, _ in alla_delar))
    uy_max = max(float(mal_geo.y_max), max(float(g.y_max) for g, _, _, _ in alla_delar))

    ub = int(round((ux_max - ux_min) / dx))
    uh = int(round((uy_max - uy_min) / dy))
    z_yttre = np.full((uh, ub), np.nan, dtype=np.float32)
    ms_yttre = np.zeros((uh, ub), dtype=np.uint8)
    rec_yttre: NDArray[np.bool_] | None = (
        np.zeros((uh, ub), dtype=np.bool_) if har_yttre_rec else None
    )

    # Strikt överlappsordning: (1) yttre_mappar, (2) utskjutande scenario_rutor (bevarar K3/K9),
    # (3) mal_* över fokus.
    for g_r, z_r, ms_r, rec_r in alla_delar:
        c0 = int(round((float(g_r.x_min) - ux_min) / dx))
        r0 = int(round((uy_max - float(g_r.y_max)) / dy))
        h_r, b_r = z_r.shape
        giltig = np.isfinite(z_r)
        vy_z = z_yttre[r0 : r0 + h_r, c0 : c0 + b_r]
        vy_ms = ms_yttre[r0 : r0 + h_r, c0 : c0 + b_r]
        vy_z[giltig] = z_r[giltig]
        vy_ms[giltig] = ms_r[giltig]
        if rec_yttre is not None and rec_r is not None:
            vy_rec = rec_yttre[r0 : r0 + h_r, c0 : c0 + b_r]
            vy_rec[giltig] = rec_r[giltig]

    # Målfönstret skrivs sist så att K3/K9-ändringar och öppningar i scenariot alltid råder.
    mc0 = int(round((float(mal_geo.x_min) - ux_min) / dx))
    mr0 = int(round((uy_max - float(mal_geo.y_max)) / dy))
    mh, mb = mal_mark_z.shape
    z_yttre[mr0 : mr0 + mh, mc0 : mc0 + mb] = mal_mark_z
    ms_yttre[mr0 : mr0 + mh, mc0 : mc0 + mb] = mal_markslag
    if rec_yttre is not None and mal_recipient_mask is not None:
        rec_yttre[mr0 : mr0 + mh, mc0 : mc0 + mb] = mal_recipient_mask

    yttre_geo = GeoTransformInfo(
        bredd=ub,
        hojd=uh,
        x_min=ux_min,
        y_max=uy_max,
        pixelstorlek_x=dx,
        pixelstorlek_y=dy,
        epsg=epsg,
        dtype="float32",
    )

    tak_extra_m2: NDArray[np.float64] | None = None
    if takvatten_aktiv:
        tak_yttre = bygg_takvatten(
            z_yttre,
            ms_yttre,
            yttre_geo,
            byggnader=tuple(tak_karta[bid] for bid in sorted(tak_karta)),
            andel_ledning=takvatten_andel_ledning,
        )
        tak_extra_m2 = tak_yttre.extra_area_m2

    init_per_kod: dict[int, float] | None = None
    if infiltration_spec is not None:
        bas_init = float(infiltration_spec["initial_mm"])
        jordart = str(infiltration_spec["jordart"])
        hog_fukt = bool(infiltration_spec.get("hog_markfukt", False))
        tjale = bool(infiltration_spec.get("tjale", False))
        init_per_kod = {}
        for kod in np.unique(ms_yttre):
            ki = int(kod)
            mp = effektiv_markparametrar(ki, jordart, hog_markfukt=hog_fukt, tjale=tjale)
            init_per_kod[ki] = bas_init * mp.initial_faktor

    return extrahera_uppstroms_inflode(
        z_yttre,
        ms_yttre,
        yttre_geo,
        mal_geo,
        tider,
        mm_h,
        slut_tid_s=slut_tid_s,
        min_tillrinning_m2=min_yta,
        metod=metod,
        avtappning_mm_h=avtappning_mm_h,
        initialforlust_mm=init_per_kod,
        takvatten_extra_area_m2=tak_extra_m2,
        brytlinjer=alla_bryt,
        dt_hydrograf_s=float(spec["dt_hydrograf_s"]),
        grov_subgrid_faktor=int(spec["grov_subgrid_faktor"]),
        recipient_mask=rec_yttre,
    )


class TvadLokalTroghet(Analyslosare):
    """2D lokal tröghet (Bates 2010 / de Almeida) med automatisk Rust-dispatch och 1D-rännsten."""

    namn: ClassVar[str] = "vatten.2d"
    doman: ClassVar[str] = "vatten"
    version: ClassVar[str] = "2"
    """v2: sann tidssammanfallande `fara.tif`, `uppstroms_inflode` och rättad subgrid-sänka."""
    beskrivning: ClassVar[str] = (
        "2D ytvattenberäkning med lokal tröghetsformulering (T05), automatisk bitidentisk "
        "Rust-dispatch, sann tidssammanfallande fara (h·v), valfri 1D-rännstenskoppling och "
        "uppströms randinflöde."
    )
    valfria_indataroller: ClassVar[tuple[str, ...]] = ("avtappning_omraden",)
    utdataroller: ClassVar[tuple[str, ...]] = ("max_djup", "hastighet", "fara", "ankomsttid")

    def validera_parametrar(self, parametrar: Mapping[str, Any]) -> dict[str, Any]:
        okanda = sorted(set(parametrar) - _TVAD_PARAMETRAR)
        if okanda:
            raise LosarFel(f"{self.namn}: okända parametrar {okanda}.")
        ut: dict[str, Any] = validera_vattenantaganden(self.namn, parametrar)

        har_idf = "idf" in parametrar
        har_mm = "regn_mm" in parametrar
        har_serie = "regn_tid_s" in parametrar or "regn_mm_h" in parametrar
        if sum((har_idf, har_mm, har_serie)) != 1:
            raise LosarFel(
                f"{self.namn}: ange exakt en regnkälla: 'idf', 'regn_mm' eller "
                "'regn_tid_s'+'regn_mm_h'."
            )
        if har_idf:
            idf = StatiskFyllning().validera_parametrar(
                {k: v for k, v in parametrar.items() if k in _IDF_PARAMETRAR | {"idf"}}
            )
            for k in (
                "takvatten",
                "takvatten_andel_ledning",
                "avtappning_mm_h",
                "avtappning_angiven",
                "persistens_faktor",
            ):
                idf.pop(k, None)
            ut.update(idf)
        elif har_mm:
            fel_idf = sorted(set(parametrar) & (_IDF_PARAMETRAR - {"varaktighet_min"}))
            if fel_idf:
                raise LosarFel(f"{self.namn}: {fel_idf} kräver parametern 'idf'.")
            ut["regn_mm"] = _tal(parametrar, "regn_mm", minst=0.0)
            varakt = (
                _tal(parametrar, "varaktighet_min", minst=0.0)
                if "varaktighet_min" in parametrar
                else 60.0
            )
            if varakt <= 0.0:
                raise LosarFel(
                    f"{self.namn}: 'varaktighet_min' måste vara > 0 vid regn_mm, fick {varakt}."
                )
            ut["varaktighet_min"] = varakt
        else:
            tider = parametrar.get("regn_tid_s")
            mm_h = parametrar.get("regn_mm_h")
            if not isinstance(tider, list | tuple) or not isinstance(mm_h, list | tuple):
                raise LosarFel(f"{self.namn}: kräver listorna regn_tid_s och regn_mm_h.")
            if len(tider) != len(mm_h) or len(tider) < 2:
                raise LosarFel(
                    f"{self.namn}: regn_tid_s och regn_mm_h måste vara lika långa (>= 2)."
                )
            ut["regn_tid_s"] = [_tal({"t": t}, "t", minst=0.0) for t in tider]
            ut["regn_mm_h"] = [_tal({"i": i}, "i", minst=0.0) for i in mm_h]

        if "slut_tid_s" in parametrar:
            ut["slut_tid_s"] = _tal(parametrar, "slut_tid_s", minst=0.0)

        subgrid = parametrar.get("subgrid_faktor", 1)
        if isinstance(subgrid, bool) or not isinstance(subgrid, int) or subgrid < 1:
            raise LosarFel(
                f"{self.namn}: 'subgrid_faktor' måste vara ett heltal >= 1, fick {subgrid!r}."
            )
        ut["subgrid_faktor"] = subgrid

        oppna = parametrar.get("oppna_rander", True)
        if not isinstance(oppna, bool):
            raise LosarFel(
                f"{self.namn}: 'oppna_rander' måste vara true eller false, fick {oppna!r}."
            )
        ut["oppna_rander"] = oppna

        rust_val = parametrar.get("anvand_rust", None)
        if rust_val is not None and not isinstance(rust_val, bool):
            raise LosarFel(
                f"{self.namn}: 'anvand_rust' måste vara true, false eller null, fick {rust_val!r}."
            )
        ut["anvand_rust"] = rust_val

        enhet = parametrar.get("enhet", "cpu")
        if not isinstance(enhet, str) or enhet not in ("cpu", "cuda", "auto"):
            raise LosarFel(
                f"{self.namn}: 'enhet' måste vara 'cpu', 'cuda' eller 'auto', fick {enhet!r}."
            )
        ut["enhet"] = enhet

        precision = parametrar.get("precision", "f64")
        if precision not in ("f64", "f32"):
            raise LosarFel(
                f"{self.namn}: 'precision' måste vara 'f64' eller 'f32', fick {precision!r}."
            )
        ut["precision"] = precision

        if "vattenniva_rh2000_m" in parametrar and parametrar["vattenniva_rh2000_m"] is not None:
            ut["vattenniva_rh2000_m"] = _tal(parametrar, "vattenniva_rh2000_m")
        if (
            "recipient_vattenniva_rh2000_m" in parametrar
            and parametrar["recipient_vattenniva_rh2000_m"] is not None
        ):
            ut["recipient_vattenniva_rh2000_m"] = _tal(parametrar, "recipient_vattenniva_rh2000_m")

        brunnar = (
            _tal(parametrar, "brunnar_igensatta_andel", minst=0.0)
            if "brunnar_igensatta_andel" in parametrar
            else 0.0
        )
        if brunnar > 1.0:
            raise LosarFel(
                f"{self.namn}: 'brunnar_igensatta_andel' måste ligga i [0, 1], fick {brunnar}."
            )
        ut["brunnar_igensatta_andel"] = brunnar

        if "infiltration" in parametrar and parametrar["infiltration"] is not None:
            inf = parametrar["infiltration"]
            if not isinstance(inf, Mapping) or "jordart" not in inf or "initial_mm" not in inf:
                raise LosarFel(
                    f"{self.namn}: 'infiltration' måste vara ett objekt med 'jordart' och "
                    "'initial_mm'."
                )
            ut["infiltration"] = {
                "jordart": str(inf["jordart"]),
                "initial_mm": _tal(inf, "initial_mm", minst=0.0),
                "hog_markfukt": bool(inf.get("hog_markfukt", False)),
                "tjale": bool(inf.get("tjale", False)),
            }

        rannsten_val = parametrar.get("rannstenar", parametrar.get("rannsten_1d", "auto"))
        if (
            "rannstenar" in parametrar
            and "rannsten_1d" in parametrar
            and parametrar["rannstenar"] != parametrar["rannsten_1d"]
        ):
            raise LosarFel(
                f"{self.namn}: ange inte olika värden för 'rannstenar' och 'rannsten_1d'."
            )
        if rannsten_val not in ("auto", True, False):
            raise LosarFel(
                f"{self.namn}: 'rannsten_1d'/'rannstenar' måste vara 'auto', true eller false, "
                f"fick {rannsten_val!r}."
            )
        ut["rannsten_1d"] = rannsten_val

        sida = parametrar.get("rannsten_korbana_sida", "vanster")
        if sida not in ("vanster", "hoger"):
            raise LosarFel(
                f"{self.namn}: 'rannsten_korbana_sida' måste vara 'vanster' eller 'hoger', "
                f"fick {sida!r}."
            )
        ut["rannsten_korbana_sida"] = sida

        if "uppstroms_inflode" in parametrar and parametrar["uppstroms_inflode"] is not None:
            ut["uppstroms_inflode"] = _validera_uppstroms_inflode_param(
                self.namn, parametrar["uppstroms_inflode"]
            )

        if (
            "max_fysikalisk_hastighet_m_s" in parametrar
            and parametrar["max_fysikalisk_hastighet_m_s"] is not None
        ):
            max_v = _tal(parametrar, "max_fysikalisk_hastighet_m_s", minst=0.0)
            if max_v <= 0.0:
                raise LosarFel(
                    f"{self.namn}: 'max_fysikalisk_hastighet_m_s' måste vara > 0, fick {max_v}."
                )
            ut["max_fysikalisk_hastighet_m_s"] = max_v
        return ut

    def kor(self, kontext: LosarKontext) -> LosarUtdata:
        from gemensamt.cog import skriv_komprimerad_cog
        from sankgraf.hierarki import _applicera_oppningar
        from sankgraf.takvatten import bygg_takvatten
        from sankgraf.typer import MARKSLAG_BYGGNAD
        from tvad.kalltermer import Avtappning, Infiltration2D, Kalltermer
        from tvad.lokal_troghet import TvadFel, kor_2d_lokal_troghet
        from tvad.rannsten_1d import (
            RannstenFel,
            diskretisera_rannsten_1d,
            exportera_rannsten_flode_geojson,
            kor_kopplad_1d_2d,
        )

        p = kontext.parametrar
        geo, mark_z, _, markslag, brytlinjer, oppningar, rec_mask = (
            _las_sammanfogade_rutor_med_recipient(self.namn, kontext.scenario.rutor)
        )
        if kontext.fokus is not None:
            geo, mark_z, _, markslag, rec_mask = _beskar_mosaik_till_fokus(
                geo, mark_z, None, markslag, rec_mask, kontext.fokus
            )
        raa_markslag = markslag
        if oppningar:
            mark_z, markslag = _applicera_oppningar(mark_z, markslag, geo, oppningar)

        regn_matvarden: dict[str, Any] = {}
        if "idf" in p:
            from gemensamt.regn import RegnFel, skapa_regn_fran_idf_kalla

            try:
                serie = skapa_regn_fran_idf_kalla(
                    str(p["idf"]),
                    float(p["aterkomsttid_ar"]),
                    klimatfaktor=float(p["klimatfaktor"]),
                    typ=str(p["regntyp"]),
                    varaktighet_min=float(p["varaktighet_min"]),
                )
            except RegnFel as exc:
                raise LosarFel(f"{self.namn}: {exc}") from exc
            tider, mm_h = list(serie.tid_s), list(serie.intensitet_mm_h)
            regn_matvarden = {
                "regn_mm": float(serie.total_djup_mm),
                "klimatfaktor": float(serie.klimatfaktor),
                "aterkomsttid_ar": float(p["aterkomsttid_ar"]),
                "varaktighet_min": float(p["varaktighet_min"]),
            }
        elif "regn_mm" in p:
            regn_mm = float(p["regn_mm"])
            varakt_min = float(p["varaktighet_min"])
            intens = regn_mm / (varakt_min / 60.0)
            tider = [0.0, varakt_min * 60.0]
            mm_h = [intens, intens]
            regn_matvarden = {"regn_mm": regn_mm, "varaktighet_min": varakt_min}
        else:
            tider = [float(t) for t in p["regn_tid_s"]]
            mm_h = [float(i) for i in p["regn_mm_h"]]

        p_avt = dict(p)
        p_avt.setdefault("varaktighet_min", 1.0)
        avt_raster, avt_info, _ = avtappning_for_kontext(
            self.namn,
            LosarKontext(
                utmapp=kontext.utmapp,
                scenario=kontext.scenario,
                parametrar=p_avt,
                indata=kontext.indata,
                beroenden=kontext.beroenden,
            ),
            geo,
        )
        avtappning = None
        if avt_raster is not None and np.any(avt_raster > 0.0):
            avtappning = Avtappning(
                avt_raster,
                brunnar_igensatta_andel=float(p["brunnar_igensatta_andel"]),
                kalla=str(avt_info["avtappning_kalla"]),
            )

        infiltration = None
        if p.get("infiltration") is not None:
            inf = p["infiltration"]
            infiltration = Infiltration2D.fran_markslag(
                markslag,
                str(inf["jordart"]),
                initial_mm=float(inf["initial_mm"]),
                hog_markfukt=bool(inf.get("hog_markfukt", False)),
                tjale=bool(inf.get("tjale", False)),
            )

        kalltermer = (
            Kalltermer(avtappning=avtappning, infiltration=infiltration)
            if (avtappning is not None or infiltration is not None)
            else None
        )
        takvatten = None
        if bool(p["takvatten"]):
            takpolygoner = _las_takpolygoner_for_rutor(kontext.scenario.rutor)
            oppning_mask = (
                np.asarray(
                    (raa_markslag == MARKSLAG_BYGGNAD) & (markslag != MARKSLAG_BYGGNAD),
                    dtype=np.bool_,
                )
                if oppningar
                else None
            )
            takvatten = bygg_takvatten(
                mark_z,
                markslag,
                geo,
                byggnader=takpolygoner,
                andel_ledning=float(p["takvatten_andel_ledning"]),
                oppning_mask=(
                    oppning_mask
                    if (oppning_mask is not None and np.any(oppning_mask))
                    else None
                ),
            )

        rannsten_lage = p["rannsten_1d"]
        kantstenar_3d = [
            b
            for b in brytlinjer
            if b.typ in ("kantsten", "sankt_kantsten") and b.z_kron_rh2000 is not None
        ]
        kor_1d = bool(
            (
                rannsten_lage is True
                and any(b.typ in ("kantsten", "sankt_kantsten") for b in brytlinjer)
            )
            or (rannsten_lage == "auto" and kantstenar_3d)
        )
        subgrid_faktor = int(p["subgrid_faktor"])
        extra_varningar: list[str] = []
        rand_inflode: Any = None
        uppstroms_spec = p.get("uppstroms_inflode")
        if isinstance(uppstroms_spec, Mapping):
            from tvad.uppstroms_inflode import RandInflode

            if "punkter" in uppstroms_spec or uppstroms_spec.get("metod") == "manuell":
                try:
                    rand_inflode = RandInflode.fran_dict(uppstroms_spec)
                except (KeyError, TypeError, ValueError) as exc:
                    raise LosarFel(f"{self.namn}: ogiltigt uppstroms_inflode: {exc}") from exc
            elif bool(uppstroms_spec.get("aktiv", False)):
                avt_yttre_mm_h = float(p["avtappning_mm_h"]) * (
                    1.0 - float(p["brunnar_igensatta_andel"])
                )
                if avt_yttre_mm_h == 0.0 and avt_raster is not None and np.any(avt_raster > 0.0):
                    akt_mask = (markslag != MARKSLAG_BYGGNAD) & np.isfinite(mark_z)
                    if bool(np.any(akt_mask)):
                        avt_yttre_mm_h = float(np.mean(avt_raster[akt_mask])) * (
                            1.0 - float(p["brunnar_igensatta_andel"])
                        )
                try:
                    rand_inflode = _extrahera_uppstroms_for_k21(
                        self.namn,
                        scenario_rutor=kontext.scenario.rutor,
                        mal_mark_z=mark_z,
                        mal_markslag=markslag,
                        mal_geo=geo,
                        mal_brytlinjer=brytlinjer,
                        tider=tider,
                        mm_h=mm_h,
                        slut_tid_s=p.get("slut_tid_s"),
                        spec=uppstroms_spec,
                        avtappning_mm_h=avt_yttre_mm_h,
                        infiltration_spec=p.get("infiltration"),
                        takvatten_aktiv=bool(p["takvatten"]),
                        takvatten_andel_ledning=float(p["takvatten_andel_ledning"]),
                        mal_recipient_mask=rec_mask,
                    )
                except (ValueError, TvadFel) as exc:
                    raise LosarFel(f"{self.namn}: {exc}") from exc

        if kor_1d and subgrid_faktor > 1:
            if rannsten_lage is True:
                raise LosarFel(
                    f"{self.namn}: 1D-rännstenskoppling (rannsten_1d=true) kräver "
                    f"subgrid_faktor=1, fick {subgrid_faktor}."
                )
            kor_1d = False
            extra_varningar.append(
                f"1D-rännstenskoppling ej tillgänglig med subgrid_faktor={subgrid_faktor}; "
                "körde 2D utan 1D-rännsten."
            )

        if kor_1d and rand_inflode is not None and not rand_inflode.tom:
            if rannsten_lage is True:
                raise LosarFel(
                    f"{self.namn}: uppstroms_inflode stöds ännu inte tillsammans med "
                    "rannsten_1d=true; sätt rannsten_1d=false."
                )
            kor_1d = False
            extra_varningar.append(
                "1D-rännstenskoppling inaktiverades i auto-läge eftersom uppstroms_inflode angavs."
            )

        filer: dict[str, str] = {
            "max_djup": "max_djup.tif",
            "hastighet": "hastighet.tif",
            "fara": "fara.tif",
            "ankomsttid": "ankomsttid.tif",
        }
        rannsten_info: dict[str, Any] = {"rannsten_1d_aktiv": False}
        oppna_rander = bool(p["oppna_rander"])

        try:
            if kor_1d:
                if str(p["enhet"]) != "cpu":
                    extra_varningar.append(
                        f"1D-rännstenskoppling körs på CPU f64; enhet={p['enhet']!r} "
                        "föll tillbaka till 'cpu'."
                    )
                if str(p["precision"]) != "f64":
                    extra_varningar.append(
                        f"1D-rännstenskoppling körs i f64; precision={p['precision']!r} "
                        "föll tillbaka till 'f64'."
                    )
                if p["anvand_rust"] is True:
                    extra_varningar.append(
                        "1D-rännstenskoppling körs i Python CPU f64; anvand_rust=true "
                        "stöds inte för kopplad 1D/2D och föll tillbaka till Python."
                    )
                if rand_inflode is not None and rand_inflode.varningar:
                    extra_varningar.extend(rand_inflode.varningar)
                lank_linjer = kantstenar_3d or [
                    b for b in brytlinjer if b.typ in ("kantsten", "sankt_kantsten")
                ]
                lank = diskretisera_rannsten_1d(
                    lank_linjer,
                    mark_z,
                    markslag,
                    geo,
                    korbana_sida=str(p["rannsten_korbana_sida"]),
                    oppen_nedstroms=oppna_rander,
                )
                if lank.hoppade_segment > 0:
                    extra_varningar.append(
                        f"1D-rännstenskoppling hoppade över {lank.hoppade_segment} "
                        "kantstenssegment utan aktiv körbanecell eller z_botten_rh2000."
                    )
                res_1d = kor_kopplad_1d_2d(
                    mark_z,
                    markslag,
                    geo,
                    tider,
                    mm_h,
                    lank,
                    brytlinjer=brytlinjer,
                    slut_tid_s=p.get("slut_tid_s"),
                    oppna_rander=oppna_rander,
                    kalltermer=kalltermer,
                    takvatten=takvatten,
                    vattenniva_rh2000_m=p.get("vattenniva_rh2000_m"),
                    recipient_mask=rec_mask,
                    recipient_vattenniva_rh2000_m=p.get("recipient_vattenniva_rh2000_m"),
                )
                res = res_1d.till_tvad_resultat()
                gj_fil = exportera_rannsten_flode_geojson(
                    res_1d, kontext.utmapp / "rannsten_flode.geojson"
                )
                filer["rannsten_flode"] = gj_fil.name
                rannsten_info = {
                    "rannsten_1d_aktiv": True,
                    "rannsten_1d_fil": gj_fil.name,
                    "rannsten_1d_segment": lank.antal,
                    "rannsten_1d_kedjor": lank.antal_kedjor,
                    "rannsten_1d_max_djup_m": float(np.max(res_1d.max_djup_1d_m)),
                    "rannsten_1d_overfall_sankt_m3": float(res_1d.overfall_sankt_m3),
                    "rannsten_1d_overfall_hog_m3": float(res_1d.overfall_hog_m3),
                    "rannsten_1d_volymfel_rel": float(res_1d.volymfel_rel),
                }
            else:
                res = kor_2d_lokal_troghet(
                    mark_z,
                    markslag,
                    geo,
                    tider,
                    mm_h,
                    slut_tid_s=p.get("slut_tid_s"),
                    subgrid_faktor=subgrid_faktor,
                    oppna_rander=oppna_rander,
                    kalltermer=kalltermer,
                    takvatten=takvatten,
                    brytlinjer=brytlinjer,
                    enhet=str(p["enhet"]),
                    precision=p["precision"],
                    vattenniva_rh2000_m=p.get("vattenniva_rh2000_m"),
                    recipient_mask=rec_mask,
                    recipient_vattenniva_rh2000_m=p.get("recipient_vattenniva_rh2000_m"),
                    anvand_rust=p["anvand_rust"],
                    rand_inflode=rand_inflode,
                )
                extra_varningar.extend(res.varningar)
        except (TvadFel, RannstenFel) as exc:
            raise LosarFel(f"{self.namn}: {exc}") from exc

        from vatten.rimlighet import (
            MAX_FYSIKALISK_HASTIGHET_M_S,
            RimlighetsFel,
            kontrollera_skyfall_rimlighet,
        )

        max_v_grans = float(p.get("max_fysikalisk_hastighet_m_s", MAX_FYSIKALISK_HASTIGHET_M_S))
        try:
            rim = kontrollera_skyfall_rimlighet(
                res.max_djup_m,
                mark_z,
                markslag,
                geo,
                max_hastighet_m_s=res.max_hastighet_m_s,
                max_fysikalisk_hastighet_m_s=max_v_grans,
                recipient_mask=rec_mask,
            )
        except RimlighetsFel as exc:
            raise LosarFel(f"{self.namn}: {exc}") from exc

        skriv_komprimerad_cog(
            kontext.utmapp / "max_djup.tif",
            np.asarray(res.max_djup_m, dtype=np.float32),
            x_min=geo.x_min,
            y_max=geo.y_max,
            pixelstorlek=geo.pixelstorlek_x,
            epsg=geo.epsg,
        )
        skriv_komprimerad_cog(
            kontext.utmapp / "hastighet.tif",
            np.asarray(res.max_hastighet_m_s, dtype=np.float32),
            x_min=geo.x_min,
            y_max=geo.y_max,
            pixelstorlek=geo.pixelstorlek_x,
            epsg=geo.epsg,
        )
        skriv_komprimerad_cog(
            kontext.utmapp / "fara.tif",
            np.asarray(res.fara_m2_s, dtype=np.float32),
            x_min=geo.x_min,
            y_max=geo.y_max,
            pixelstorlek=geo.pixelstorlek_x,
            epsg=geo.epsg,
        )
        skriv_komprimerad_cog(
            kontext.utmapp / "ankomsttid.tif",
            np.asarray(res.tid_till_0_1m_s, dtype=np.float32),
            x_min=geo.x_min,
            y_max=geo.y_max,
            pixelstorlek=geo.pixelstorlek_x,
            epsg=geo.epsg,
            nodata=float("nan"),
        )

        uppstroms_matvarden: dict[str, Any] = {"rand_in_m3": float(res.rand_in_m3)}
        if rand_inflode is not None:
            slut_t_sam = float(p["slut_tid_s"]) if p.get("slut_tid_s") is not None else tider[-1]
            uppstroms_matvarden["uppstroms_nar_yttre_kant"] = bool(rand_inflode.nar_yttre_kant)
            uppstroms_matvarden["uppstroms_inflode"] = rand_inflode.sammanfattning(
                tider[0], slut_t_sam
            )

        alla_varningar = tuple(
            dict.fromkeys((*takvatten_varningar(takvatten), *extra_varningar, *rim.varningar))
        )

        return LosarUtdata(
            filer=filer,
            matvarden={
                "max_djup_m": float(np.nanmax(res.max_djup_m)),
                "max_hastighet_m_s": float(np.nanmax(res.max_hastighet_m_s)),
                "max_fara_m2_s": float(np.nanmax(res.fara_m2_s)),
                "massbalans_fel": float(res.volymfel_rel),
                "volymfel_rel": float(res.volymfel_rel),
                "in_m3": float(res.in_m3),
                "lagrat_m3": float(res.lagrat_m3),
                "ut_m3": float(res.ut_m3),
                "avtappat_m3": float(res.avtappat_m3),
                "infiltrerat_m3": float(res.infiltrerat_m3),
                "initial_forlust_m3": float(res.initial_forlust_m3),
                "antal_tidssteg": int(res.antal_tidssteg),
                "anvande_rust": bool(res.anvande_rust),
                "berakningsplats": str(res.berakningsplats),
                **uppstroms_matvarden,
                **regn_matvarden,
                **vattenantaganden_matvarden(takvatten, avt_info),
                **rannsten_info,
                **rim.till_matvarden(),
                "volymbalans": res.volymbalans(),
            },
            varningar=alla_varningar,
        )


LOSARE: list[Analyslosare] = [
    StatiskFyllning(),
    Dynamik(),
    TvadLokalTroghet(),
    Lutning(),
    *_LUFT_LOSARE,
    *_EKOLOGI_LOSARE,
    *_BULLER_LOSARE,
]
