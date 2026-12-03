"""Floden-adapter (`FlodenMotor`) för statisk sänkgraf och dynamisk 2D-lösare."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from gemensamt.regn import RegnFel, RegnSerieK4, skapa_regn_fran_spec
from lapp.kontrakt import LappFel
from lapp.lokal_omrakning import uppdatera_sankgraf_lokalt
from mark_forluster.parametrar import ForlustFel
from sankgraf.fyllning import berakna_total_regn_m
from sankgraf.hierarki import _applicera_oppningar, bygg_sankgraf
from sankgraf.persistens import filtrera_persistens
from sankgraf.takvatten import (
    TakvattenFel,
    bygg_takvatten,
    med_takvatten_graf,
    takvatten_for_k1_mapp,
)
from sankgraf.typer import MARKSLAG_BYGGNAD, SankGraf, SankGrafFel, slutsanka_varningar
from surrogat.kontrakt import (
    MotorKvalitet,
    MotorResultat,
    Mottagare,
    RasterUnderlag,
    SurrogatFel,
    _ar_reell_heltals_dtype,
    _ar_reell_numerisk_dtype,
    _validera_andlig,
    _validera_geo,
    _validera_mottagarlista,
    _validera_text,
    extrahera_mottagardjup,
)
from tvad.kalltermer import Infiltration2D, Kalltermer, KalltermFel
from tvad.lokal_troghet import TvadFel, kor_2d_lokal_troghet, validera_regnserie
from vatten.blaytor import BlaytorFel, blaytor_vid_mm
from vatten.rimlighet import RimlighetsFel, kontrollera_skyfall_rimlighet


class FlodenMotor:
    """Adapter som uppfyller `SkyfallsMotor` ovanpå Flodens statiska och 2D-kärnor."""

    def __init__(
        self,
        kvalitet: MotorKvalitet = "statisk",
        *,
        persistens_faktor: float | None = None,
        takvatten: bool = True,
        takvatten_andel_ledning: float = 0.0,
        subgrid_faktor: int = 1,
        oppna_rander: bool = True,
        anvand_rust: bool | None = None,
        kontrollera_rimlighet: bool = True,
        namn: str | None = None,
    ) -> None:
        if kvalitet not in ("statisk", "2d"):
            raise SurrogatFel(f"Ogiltig kvalitet {kvalitet!r}, måste vara 'statisk' eller '2d'.")
        if persistens_faktor is not None:
            persistens_faktor = _validera_andlig(
                persistens_faktor, "persistens_faktor", minst=0.0, storre_an_minst=True
            )
        andel = _validera_andlig(takvatten_andel_ledning, "takvatten_andel_ledning", minst=0.0)
        if andel > 1.0:
            raise SurrogatFel(f"takvatten_andel_ledning måste ligga i [0, 1], fick {andel}.")
        if (
            isinstance(subgrid_faktor, bool)
            or not isinstance(subgrid_faktor, int)
            or subgrid_faktor < 1
        ):
            raise SurrogatFel(f"subgrid_faktor måste vara heltal >= 1, fick {subgrid_faktor!r}.")

        self._kvalitet: MotorKvalitet = kvalitet
        self._persistens_faktor = persistens_faktor
        self._takvatten = bool(takvatten)
        self._takvatten_andel_ledning = andel
        self._subgrid_faktor = subgrid_faktor
        self._oppna_rander = bool(oppna_rander)
        self._anvand_rust = anvand_rust
        self._kontrollera_rimlighet = bool(kontrollera_rimlighet)
        self._namn = _validera_text(namn, "namn") if namn is not None else f"floden_{kvalitet}"
        self._bas_graf_cache: dict[str, tuple[SankGraf, Path | None]] = {}

    @property
    def namn(self) -> str:
        """Motorns unika namn."""
        return self._namn

    @property
    def kvalitet(self) -> MotorKvalitet:
        """Motorns beräkningskvalitet (`"statisk"` eller `"2d"`)."""
        return self._kvalitet

    def forbered_bas(
        self,
        bas_indata: RasterUnderlag,
        *,
        bas_recept_sha256: str,
    ) -> SankGraf:
        """Bygger och cachar en ofiltrerad bassänkgraf för snabb lokal omräkning."""
        bas_sha = _validera_text(bas_recept_sha256, "bas_recept_sha256")
        if bas_sha in self._bas_graf_cache:
            return self._bas_graf_cache[bas_sha][0]

        mark_z, osakerhet_z, markslag, geo, brytlinjer, oppningar, recipient_mask, k1_mapp = (
            _extrahera_rasterindata(bas_indata)
        )
        try:
            bas_graf = bygg_sankgraf(
                mark_z,
                osakerhet_z,
                markslag,
                geo,
                brytlinjer=brytlinjer,
                oppningar=oppningar,
                anvand_rust=self._anvand_rust,
                recipient_mask=recipient_mask,
            )
        except SurrogatFel:
            raise
        except (SankGrafFel, ValueError, TypeError, AttributeError) as exc:
            raise SurrogatFel(str(exc)) from exc
        self._bas_graf_cache[bas_sha] = (bas_graf, k1_mapp)
        return bas_graf

    def kor(
        self,
        indata_eller_lapp: RasterUnderlag,
        regn_parametrar: Mapping[str, Any] | RegnSerieK4,
        mottagare: Sequence[Mottagare],
        punkt_sha256: str,
    ) -> MotorResultat:
        """Kör statisk sänkgraf eller 2D-lösare och returnerar mottagardjup."""
        sha = _validera_text(punkt_sha256, "punkt_sha256")
        mott_lista = _validera_mottagarlista(mottagare)
        t0 = time.perf_counter()

        if self._kvalitet == "statisk":
            djup_map, volymfel_rel, varningar = self._kor_statisk(
                indata_eller_lapp, regn_parametrar, mott_lista
            )
        else:
            djup_map, volymfel_rel, varningar = self._kor_2d(
                indata_eller_lapp, regn_parametrar, mott_lista
            )

        kortid_s = max(0.0, time.perf_counter() - t0)
        return MotorResultat(
            motor_namn=self._namn,
            kvalitet=self._kvalitet,
            punkt_sha256=sha,
            djup_per_mottagare_m=djup_map,
            kortid_s=kortid_s,
            volymfel_rel=volymfel_rel,
            varningar=tuple(dict.fromkeys(varningar)),
        )

    def _kor_statisk(
        self,
        indata_eller_lapp: RasterUnderlag,
        regn_parametrar: Mapping[str, Any] | RegnSerieK4,
        mottagare: Sequence[Mottagare],
    ) -> tuple[dict[str, float], float, list[str]]:
        mark_z, osakerhet_z, markslag, geo, brytlinjer, oppningar, recipient_mask, k1_mapp = (
            _extrahera_rasterindata(indata_eller_lapp)
        )
        regn_mm, initialforlust = _tolka_regn_statisk(regn_parametrar)

        bas_sha = getattr(indata_eller_lapp, "bas_recept_sha256", None)
        andrad_mask = getattr(indata_eller_lapp, "andrad_mask", None)
        ar_lappad = andrad_mask is not None

        try:
            if isinstance(bas_sha, str) and bas_sha in self._bas_graf_cache and ar_lappad:
                bas_graf, cached_k1_mapp = self._bas_graf_cache[bas_sha]
                if k1_mapp is None:
                    k1_mapp = cached_k1_mapp
                mask_arr = np.asarray(andrad_mask, dtype=np.bool_)
                if bool(np.any(mask_arr)):
                    graf = uppdatera_sankgraf_lokalt(
                        bas_graf,
                        mark_z,
                        osakerhet_z,
                        markslag,
                        mask_arr,
                        brytlinjer=brytlinjer,
                        oppningar=oppningar,
                        recipient_mask=recipient_mask,
                    ).ny_graf
                else:
                    graf = bas_graf
            else:
                if (
                    k1_mapp is None
                    and isinstance(bas_sha, str)
                    and bas_sha in self._bas_graf_cache
                ):
                    k1_mapp = self._bas_graf_cache[bas_sha][1]
                graf = bygg_sankgraf(
                    mark_z,
                    osakerhet_z,
                    markslag,
                    geo,
                    brytlinjer=brytlinjer,
                    oppningar=oppningar,
                    anvand_rust=self._anvand_rust,
                    recipient_mask=recipient_mask,
                )

            if self._persistens_faktor is not None:
                graf = filtrera_persistens(graf, faktor=self._persistens_faktor)

            if self._takvatten and k1_mapp is not None:
                graf = med_takvatten_graf(
                    graf,
                    k1_mapp,
                    andel_ledning=self._takvatten_andel_ledning,
                )

            eff_init = _normalisera_initialforlust_statisk(initialforlust, graf.markslag)
            res = blaytor_vid_mm(
                graf,
                regn_mm,
                initialforlust_mm=eff_init,
                takvatten=self._takvatten,
                takvatten_andel_ledning=self._takvatten_andel_ledning,
            )
        except SurrogatFel:
            raise
        except (
            BlaytorFel,
            SankGrafFel,
            TakvattenFel,
            LappFel,
            ValueError,
            TypeError,
            AttributeError,
        ) as exc:
            raise SurrogatFel(str(exc)) from exc

        varningar: list[str] = list(slutsanka_varningar(res.fyllning.slutsankor))
        if self._kontrollera_rimlighet:
            try:
                rim = kontrollera_skyfall_rimlighet(
                    res.djup_m,
                    graf.mark_z,
                    graf.markslag,
                    geo,
                    max_hastighet_m_s=None,
                    kasta_vid_fel=True,
                    recipient_mask=graf.recipient_mask,
                )
            except SurrogatFel:
                raise
            except (RimlighetsFel, ValueError, TypeError, AttributeError) as exc:
                raise SurrogatFel(str(exc)) from exc
            varningar.extend(rim.varningar)

        djup_map = extrahera_mottagardjup(res.djup_m, graf.markslag, geo, mottagare)
        return djup_map, float(res.volymfel_rel), varningar

    def _kor_2d(
        self,
        indata_eller_lapp: RasterUnderlag,
        regn_parametrar: Mapping[str, Any] | RegnSerieK4,
        mottagare: Sequence[Mottagare],
    ) -> tuple[dict[str, float], float, list[str]]:
        mark_z, _osakerhet_z, markslag, geo, brytlinjer, oppningar, recipient_mask, k1_mapp = (
            _extrahera_rasterindata(indata_eller_lapp)
        )
        regn_tid_s, regn_intens_mm_h, slut_tid_s, eff_subgrid, init_mm, jordart = _tolka_regn_2d(
            regn_parametrar, self._subgrid_faktor
        )

        raa_markslag = markslag
        try:
            eff_z, eff_slag = _applicera_oppningar(mark_z, markslag, geo, oppningar)
        except (SankGrafFel, ValueError, TypeError, AttributeError) as exc:
            raise SurrogatFel(str(exc)) from exc

        bas_sha = getattr(indata_eller_lapp, "bas_recept_sha256", None)
        if k1_mapp is None and isinstance(bas_sha, str) and bas_sha in self._bas_graf_cache:
            k1_mapp = self._bas_graf_cache[bas_sha][1]

        takvatten_obj = None
        if self._takvatten:
            try:
                if k1_mapp is not None:
                    takvatten_obj = takvatten_for_k1_mapp(
                        k1_mapp,
                        eff_z,
                        eff_slag,
                        geo,
                        andel_ledning=self._takvatten_andel_ledning,
                    )
                else:
                    oppning_mask = (
                        np.asarray(
                            (raa_markslag == MARKSLAG_BYGGNAD) & (eff_slag != MARKSLAG_BYGGNAD),
                            dtype=np.bool_,
                        )
                        if oppningar
                        else None
                    )
                    takvatten_obj = bygg_takvatten(
                        eff_z,
                        eff_slag,
                        geo,
                        andel_ledning=self._takvatten_andel_ledning,
                        oppning_mask=(
                            oppning_mask
                            if (oppning_mask is not None and bool(np.any(oppning_mask)))
                            else None
                        ),
                    )
            except SurrogatFel:
                raise
            except (TakvattenFel, SankGrafFel, ValueError, TypeError, AttributeError) as exc:
                raise SurrogatFel(str(exc)) from exc

        kalltermer: Kalltermer | None = None
        if init_mm is not None:
            if jordart is None:
                raise SurrogatFel("jordart krävs när initialforlust_mm anges i 2D-läge.")
            try:
                infiltration = Infiltration2D.fran_markslag(
                    eff_slag,
                    jordart,
                    initial_mm=init_mm,
                )
                kalltermer = Kalltermer(infiltration=infiltration)
            except SurrogatFel:
                raise
            except (ForlustFel, KalltermFel, ValueError, TypeError, AttributeError) as exc:
                raise SurrogatFel(str(exc)) from exc

        try:
            res = kor_2d_lokal_troghet(
                eff_z,
                eff_slag,
                geo,
                regn_tid_s,
                regn_intens_mm_h,
                slut_tid_s=slut_tid_s,
                subgrid_faktor=eff_subgrid,
                oppna_rander=self._oppna_rander,
                kalltermer=kalltermer,
                takvatten=takvatten_obj,
                brytlinjer=brytlinjer,
                recipient_mask=recipient_mask,
                anvand_rust=self._anvand_rust,
            )
        except SurrogatFel:
            raise
        except (
            TvadFel,
            TakvattenFel,
            SankGrafFel,
            KalltermFel,
            ValueError,
            TypeError,
            AttributeError,
        ) as exc:
            raise SurrogatFel(str(exc)) from exc

        varningar: list[str] = list(res.varningar)
        if self._kontrollera_rimlighet:
            try:
                rim = kontrollera_skyfall_rimlighet(
                    res.max_djup_m,
                    eff_z,
                    eff_slag,
                    geo,
                    max_hastighet_m_s=res.max_hastighet_m_s,
                    kasta_vid_fel=True,
                    recipient_mask=recipient_mask,
                )
            except SurrogatFel:
                raise
            except (RimlighetsFel, ValueError, TypeError, AttributeError) as exc:
                raise SurrogatFel(str(exc)) from exc
            varningar.extend(rim.varningar)

        djup_map = extrahera_mottagardjup(res.max_djup_m, eff_slag, geo, mottagare)
        return djup_map, float(res.volymfel_rel), varningar


def _extrahera_rasterindata(
    indata: RasterUnderlag,
) -> tuple[
    NDArray[np.float32],
    NDArray[np.float32],
    NDArray[np.uint8],
    Any,
    tuple[Any, ...],
    tuple[Any, ...],
    NDArray[np.bool_] | None,
    Path | None,
]:
    if not isinstance(indata, RasterUnderlag):
        raise SurrogatFel(
            "indata_eller_lapp uppfyller inte RasterUnderlag (mark_z, osakerhet_z, markslag, geo)."
        )
    try:
        raw_mz = np.asarray(indata.mark_z)
        if not _ar_reell_numerisk_dtype(raw_mz.dtype):
            raise SurrogatFel(
                "mark_z måste ha reell numerisk dtype (float/int, inte bool/complex/str/object), "
                f"fick {raw_mz.dtype}."
            )
        mark_z = np.asarray(raw_mz, dtype=np.float32)

        raw_oz = np.asarray(indata.osakerhet_z)
        if not _ar_reell_numerisk_dtype(raw_oz.dtype):
            raise SurrogatFel(
                "osakerhet_z måste ha reell numerisk dtype (float/int, inte "
                f"bool/complex/str/object), fick {raw_oz.dtype}."
            )
        osakerhet_z = np.asarray(raw_oz, dtype=np.float32)

        raw_slag = np.asarray(indata.markslag)
        if not _ar_reell_heltals_dtype(raw_slag.dtype):
            raise SurrogatFel(
                f"markslag måste ha heltalsdtype (inte bool/float/str), fick {raw_slag.dtype}."
            )
        markslag = np.asarray(raw_slag, dtype=np.uint8)
        geo = indata.geo
        hojd, bredd, _, _, _, _ = _validera_geo(geo)
        if mark_z.ndim != 2 or mark_z.shape != (hojd, bredd):
            raise SurrogatFel(
                f"mark_z har form {mark_z.shape}, matchar inte geo ({hojd}, {bredd})."
            )
        if osakerhet_z.shape != (hojd, bredd):
            raise SurrogatFel(
                f"osakerhet_z har form {osakerhet_z.shape}, matchar inte geo ({hojd}, {bredd})."
            )
        if markslag.shape != (hojd, bredd):
            raise SurrogatFel(
                f"markslag har form {markslag.shape}, matchar inte geo ({hojd}, {bredd})."
            )
        if hasattr(indata, "alla_brytlinjer"):
            raw_bryt = indata.alla_brytlinjer
        else:
            raw_bryt = getattr(indata, "brytlinjer", ())
        if isinstance(raw_bryt, str | bytes):
            raise SurrogatFel("brytlinjer får inte vara str/bytes.")
        brytlinjer = tuple(raw_bryt) if raw_bryt is not None else ()

        raw_opp = getattr(indata, "oppningar", ())
        if isinstance(raw_opp, str | bytes):
            raise SurrogatFel("oppningar får inte vara str/bytes.")
        oppningar = tuple(raw_opp) if raw_opp is not None else ()

        raw_rec = getattr(indata, "recipient_mask", None)
        recipient_mask: NDArray[np.bool_] | None = None
        if raw_rec is not None:
            rec_arr = np.asarray(raw_rec)
            if not np.issubdtype(rec_arr.dtype, np.bool_):
                raise SurrogatFel(
                    f"recipient_mask måste ha bool-dtype, fick {rec_arr.dtype}."
                )
            rec_mask_arr = np.asarray(rec_arr, dtype=np.bool_)
            if rec_mask_arr.shape != (hojd, bredd):
                raise SurrogatFel(
                    f"recipient_mask har form {rec_mask_arr.shape}, "
                    f"matchar inte geo ({hojd}, {bredd})."
                )
            recipient_mask = rec_mask_arr
        k1_mapp = getattr(indata, "k1_mapp", None)
        if k1_mapp is None and hasattr(indata, "filer"):
            filer = indata.filer
            if isinstance(filer, Mapping) and "mark" in filer:
                k1_mapp = Path(filer["mark"]).parent
        elif k1_mapp is not None:
            k1_mapp = Path(k1_mapp)
    except SurrogatFel:
        raise
    except (ValueError, TypeError, AttributeError) as exc:
        raise SurrogatFel(f"Ogiltiga rasterindata: {exc}") from exc
    return mark_z, osakerhet_z, markslag, geo, brytlinjer, oppningar, recipient_mask, k1_mapp


def _normalisera_initialforlust_statisk(
    initialforlust: Any,
    markslag: NDArray[np.uint8],
) -> Mapping[int, float] | None:
    if initialforlust is None:
        return None
    if isinstance(initialforlust, Mapping):
        ut: dict[int, float] = {}
        for kod, mm in initialforlust.items():
            if isinstance(kod, bool | np.bool_) or not isinstance(kod, int | np.integer):
                raise SurrogatFel(f"Markslagskod i initialforlust_mm måste vara int, fick {kod!r}.")
            ut[int(kod)] = _validera_andlig(mm, f"initialforlust_mm[{kod}]", minst=0.0)
        return ut
    val = _validera_andlig(initialforlust, "initialforlust_mm", minst=0.0)
    return {
        int(k): val
        for k in np.unique(markslag)
        if int(k) != MARKSLAG_BYGGNAD
    }


def _skapa_regnserie_fran_dict(regn: Mapping[str, Any]) -> RegnSerieK4:
    kw: dict[str, Any] = {}
    if "regn_id" in regn and regn["regn_id"] is not None:
        kw["regn_id"] = _validera_text(regn["regn_id"], "regn_id")
    if "aterkomsttid_ar" in regn and regn["aterkomsttid_ar"] is not None:
        kw["aterkomsttid_ar"] = _validera_andlig(
            regn["aterkomsttid_ar"], "aterkomsttid_ar", minst=0.0, storre_an_minst=True
        )
    if "klimatfaktor" in regn and regn["klimatfaktor"] is not None:
        kw["klimatfaktor"] = _validera_andlig(
            regn["klimatfaktor"], "klimatfaktor", minst=0.0, storre_an_minst=True
        )
    if "varaktighet_min" in regn and regn["varaktighet_min"] is not None:
        kw["varaktighet_min"] = _validera_andlig(
            regn["varaktighet_min"], "varaktighet_min", minst=0.0, storre_an_minst=True
        )
    if "typ" in regn and regn["typ"] is not None:
        kw["typ"] = _validera_text(regn["typ"], "typ")
    try:
        return skapa_regn_fran_spec(**kw)
    except (RegnFel, TvadFel, SankGrafFel, ValueError) as exc:
        raise SurrogatFel(str(exc)) from exc


def _tolka_tid_och_intensitet(regn: Mapping[str, Any]) -> tuple[list[float], list[float]]:
    raw_tid = regn.get("regn_tid_s")
    raw_int = regn.get("regn_intensitet_mm_h", regn.get("regn_mm_h"))
    if isinstance(raw_tid, str | bytes) or not isinstance(raw_tid, Sequence):
        raise SurrogatFel("regn_tid_s måste vara en sekvens av tal.")
    if isinstance(raw_int, str | bytes) or not isinstance(raw_int, Sequence):
        raise SurrogatFel("regn_intensitet_mm_h / regn_mm_h måste vara en sekvens av tal.")
    tider = [_validera_andlig(t, f"regn_tid_s[{i}]", minst=0.0) for i, t in enumerate(raw_tid)]
    intens = [
        _validera_andlig(v, f"regn_intensitet_mm_h[{i}]", minst=0.0)
        for i, v in enumerate(raw_int)
    ]
    return tider, intens


def _hamta_varaktighet_s(regn: Mapping[str, Any]) -> float | None:
    if regn.get("varaktighet_s") is not None:
        return _validera_andlig(
            regn["varaktighet_s"], "varaktighet_s", minst=0.0, storre_an_minst=True
        )
    if regn.get("varaktighet_min") is not None:
        return (
            _validera_andlig(
                regn["varaktighet_min"], "varaktighet_min", minst=0.0, storre_an_minst=True
            )
            * 60.0
        )
    if regn.get("regn_tid_slut_s") is not None:
        return _validera_andlig(
            regn["regn_tid_slut_s"], "regn_tid_slut_s", minst=0.0, storre_an_minst=True
        )
    if regn.get("slut_tid_s") is not None:
        return _validera_andlig(regn["slut_tid_s"], "slut_tid_s", minst=0.0, storre_an_minst=True)
    return None


def _tolka_regn_statisk(
    regn_parametrar: Mapping[str, Any] | RegnSerieK4,
) -> tuple[float, Any]:
    if isinstance(regn_parametrar, RegnSerieK4):
        return float(regn_parametrar.total_djup_mm), None
    if not isinstance(regn_parametrar, Mapping):
        raise SurrogatFel("regn_parametrar måste vara en Mapping eller RegnSerieK4.")

    initialforlust = regn_parametrar.get("initialforlust_mm")
    if regn_parametrar.get("regn_mm") is not None:
        regn_mm = _validera_andlig(regn_parametrar["regn_mm"], "regn_mm", minst=0.0)
        return regn_mm, initialforlust

    if regn_parametrar.get("regn_tid_s") is not None:
        tider, intens = _tolka_tid_och_intensitet(regn_parametrar)
        if len(tider) != len(intens):
            raise SurrogatFel(
                f"regn_tid_s ({len(tider)}) och regn_intensitet_mm_h ({len(intens)}) "
                "måste ha samma längd."
            )
        if len(tider) < 2:
            raise SurrogatFel("Regntidsserien måste innehålla minst två tidpunkter.")
        try:
            validera_regnserie(tider, intens, None)
            regn_mm = berakna_total_regn_m(list(zip(tider, intens, strict=True))) * 1000.0
        except (TvadFel, SankGrafFel, RegnFel, ValueError) as exc:
            raise SurrogatFel(str(exc)) from exc
        return regn_mm, initialforlust

    if (
        regn_parametrar.get("regn_mm_h") is not None
        or regn_parametrar.get("regn_intensitet_mm_h") is not None
    ):
        raw_i = regn_parametrar.get("regn_mm_h", regn_parametrar.get("regn_intensitet_mm_h"))
        intens_val = _validera_andlig(raw_i, "regn_mm_h", minst=0.0)
        dur_s = _hamta_varaktighet_s(regn_parametrar)
        if dur_s is None:
            raise SurrogatFel(
                "varaktighet_min / varaktighet_s krävs när regn_mm_h anges utan regn_tid_s."
            )
        return intens_val * (dur_s / 3600.0), initialforlust

    if (
        regn_parametrar.get("regn_id") is not None
        or regn_parametrar.get("aterkomsttid_ar") is not None
    ):
        serie = _skapa_regnserie_fran_dict(regn_parametrar)
        return float(serie.total_djup_mm), initialforlust

    raise SurrogatFel(
        "regn_parametrar saknar giltig regnbeskrivning "
        "(regn_mm, regn_tid_s+regn_intensitet_mm_h, regn_id eller aterkomsttid_ar)."
    )


def _tolka_regn_2d(
    regn_parametrar: Mapping[str, Any] | RegnSerieK4,
    standard_subgrid: int,
) -> tuple[list[float], list[float], float, int, float | None, str | int | None]:
    if isinstance(regn_parametrar, RegnSerieK4):
        tider = list(regn_parametrar.tid_s)
        intens = list(regn_parametrar.intensitet_mm_h)
        if len(tider) != len(intens) or len(tider) < 2:
            raise SurrogatFel(
                "RegnSerieK4 måste innehålla minst två lika långa tid/intensitet-punkter."
            )
        return tider, intens, float(tider[-1]), standard_subgrid, None, None

    if not isinstance(regn_parametrar, Mapping):
        raise SurrogatFel("regn_parametrar måste vara en Mapping eller RegnSerieK4.")

    eff_subgrid = standard_subgrid
    if regn_parametrar.get("subgrid_faktor") is not None:
        sg = regn_parametrar["subgrid_faktor"]
        if isinstance(sg, bool) or not isinstance(sg, int) or sg < 1:
            raise SurrogatFel(f"subgrid_faktor måste vara heltal >= 1, fick {sg!r}.")
        eff_subgrid = sg

    init_mm: float | None = None
    jordart: str | int | None = None
    if regn_parametrar.get("initialforlust_mm") is not None:
        raw_j = regn_parametrar.get("jordart")
        if raw_j is None or (isinstance(raw_j, str) and not raw_j.strip()):
            raise SurrogatFel(
                "initialforlust_mm i 2D-läge kräver 'jordart' för att bygga Infiltration2D."
            )
        if not isinstance(raw_j, str | int) or isinstance(raw_j, bool):
            raise SurrogatFel(f"jordart måste vara str eller int, fick {raw_j!r}.")
        init_mm = _validera_andlig(
            regn_parametrar["initialforlust_mm"], "initialforlust_mm", minst=0.0
        )
        jordart = raw_j

    if regn_parametrar.get("regn_tid_s") is not None:
        tider, intens = _tolka_tid_och_intensitet(regn_parametrar)
        if len(tider) != len(intens):
            raise SurrogatFel(
                f"regn_tid_s ({len(tider)}) och regn_intensitet_mm_h ({len(intens)}) "
                "måste ha samma längd."
            )
        if len(tider) < 2:
            raise SurrogatFel("Regntidsserien måste innehålla minst två tidpunkter.")
        raw_slut = regn_parametrar.get("slut_tid_s", regn_parametrar.get("regn_tid_slut_s"))
        slut_tid_s = (
            _validera_andlig(raw_slut, "slut_tid_s", minst=0.0, storre_an_minst=True)
            if raw_slut is not None
            else float(tider[-1])
        )
        try:
            validera_regnserie(tider, intens, slut_tid_s)
        except (TvadFel, SankGrafFel, RegnFel, ValueError) as exc:
            raise SurrogatFel(str(exc)) from exc
        if slut_tid_s < tider[-1]:
            raise SurrogatFel(
                f"slut_tid_s ({slut_tid_s}) får inte vara mindre än sista regntid ({tider[-1]})."
            )
        return tider, intens, slut_tid_s, eff_subgrid, init_mm, jordart

    if (
        regn_parametrar.get("regn_id") is not None
        or regn_parametrar.get("aterkomsttid_ar") is not None
    ):
        serie = _skapa_regnserie_fran_dict(regn_parametrar)
        tider = list(serie.tid_s)
        intens = list(serie.intensitet_mm_h)
        raw_slut = regn_parametrar.get("slut_tid_s", regn_parametrar.get("regn_tid_slut_s"))
        slut_tid_s = (
            _validera_andlig(raw_slut, "slut_tid_s", minst=0.0, storre_an_minst=True)
            if raw_slut is not None
            else float(tider[-1])
        )
        if slut_tid_s < tider[-1]:
            raise SurrogatFel(
                f"slut_tid_s ({slut_tid_s}) får inte vara mindre än sista regntid ({tider[-1]})."
            )
        return tider, intens, slut_tid_s, eff_subgrid, init_mm, jordart

    if regn_parametrar.get("regn_mm") is not None:
        regn_mm = _validera_andlig(regn_parametrar["regn_mm"], "regn_mm", minst=0.0)
        dur_s = _hamta_varaktighet_s(regn_parametrar)
        if dur_s is None:
            raise SurrogatFel(
                "2D-läge kräver varaktighet (varaktighet_min, varaktighet_s eller slut_tid_s) "
                "när enbart regn_mm anges."
            )
        intens_val = regn_mm / (dur_s / 3600.0)
        raw_slut = regn_parametrar.get("slut_tid_s", regn_parametrar.get("regn_tid_slut_s"))
        slut_tid_s = (
            _validera_andlig(raw_slut, "slut_tid_s", minst=0.0, storre_an_minst=True)
            if raw_slut is not None
            else dur_s
        )
        if slut_tid_s < dur_s:
            raise SurrogatFel(
                f"slut_tid_s ({slut_tid_s}) får inte vara mindre än regnvaraktighet ({dur_s})."
            )
        return [0.0, dur_s], [intens_val, intens_val], slut_tid_s, eff_subgrid, init_mm, jordart

    if (
        regn_parametrar.get("regn_mm_h") is not None
        or regn_parametrar.get("regn_intensitet_mm_h") is not None
    ):
        raw_i = regn_parametrar.get("regn_mm_h", regn_parametrar.get("regn_intensitet_mm_h"))
        intens_val = _validera_andlig(raw_i, "regn_mm_h", minst=0.0)
        dur_s = _hamta_varaktighet_s(regn_parametrar)
        if dur_s is None:
            raise SurrogatFel(
                "2D-läge kräver varaktighet (varaktighet_min, varaktighet_s eller slut_tid_s) "
                "när regn_mm_h anges utan regn_tid_s."
            )
        raw_slut = regn_parametrar.get("slut_tid_s", regn_parametrar.get("regn_tid_slut_s"))
        slut_tid_s = (
            _validera_andlig(raw_slut, "slut_tid_s", minst=0.0, storre_an_minst=True)
            if raw_slut is not None
            else dur_s
        )
        if slut_tid_s < dur_s:
            raise SurrogatFel(
                f"slut_tid_s ({slut_tid_s}) får inte vara mindre än regnvaraktighet ({dur_s})."
            )
        return [0.0, dur_s], [intens_val, intens_val], slut_tid_s, eff_subgrid, init_mm, jordart

    raise SurrogatFel(
        "regn_parametrar saknar giltig 2D-regnbeskrivning "
        "(regn_tid_s+regn_intensitet_mm_h, regn_mm+varaktighet, regn_id eller aterkomsttid_ar)."
    )
