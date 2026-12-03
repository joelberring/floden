"""Baslinjeurval och GIS-fri forskningsexport (`dataset.parquet`, `designrum.json`, `run.json`)."""

from __future__ import annotations

import importlib
import importlib.util
import json
import math
import statistics
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray
from scipy.stats import qmc

from gemensamt.hash import sha256_fil
from gemensamt.manifest import FilPost, ManifestFel, skapa_manifest, skriv_manifest
from surrogat.kontrakt import (
    ByggbarhetsVillkor,
    DesignRum,
    MotorResultat,
    Mottagare,
    ParameterSpec,
    SurrogatFel,
    _validera_andlig,
    _validera_text,
    _validera_ut_mapp,
)
from surrogat.param_lapp import (
    ParametriseradMall,
    _kontrollera_rollgrans,
    _normalisera_exakt_punkt,
    berakna_punkt_sha256,
    validera_byggbarhet,
)

HAR_PYARROW: bool = importlib.util.find_spec("pyarrow") is not None

_FORBJUDNA_GIS_KOLUMNER: frozenset[str] = frozenset(
    {"geom", "geometry", "wkb", "wkt", "polygon", "e_m", "n_m"}
)
_RESERVERADE_KOLUMNER: frozenset[str] = frozenset(
    {
        "punkt_sha256",
        "motor_namn",
        "kvalitet",
        "kortid_s",
        "volymfel_rel",
        "antal_varningar",
    }
)


def _normalisera_tal(varde: float) -> float:
    return 0.0 if varde == 0.0 else float(varde)


def _validera_heltal(varde: Any, namn: str, *, minst: int = 0) -> int:
    if isinstance(varde, bool | np.bool_) or not isinstance(varde, int | np.integer):
        raise SurrogatFel(f"{namn} måste vara ett heltal (inte bool/float), fick {varde!r}.")
    tal = int(varde)
    if tal < minst:
        raise SurrogatFel(f"{namn} måste vara >= {minst}, fick {tal}.")
    return tal


def _validera_designrum(mall: Any) -> tuple[ParameterSpec, ...]:
    if not isinstance(mall, DesignRum):
        raise SurrogatFel(
            f"mall måste uppfylla DesignRum-protokollet, fick {type(mall).__name__}."
        )
    raw_params = mall.parametrar
    if isinstance(raw_params, str | bytes) or not isinstance(raw_params, Sequence):
        raise SurrogatFel("mall.parametrar måste vara en sekvens av ParameterSpec.")
    if len(raw_params) == 0:
        raise SurrogatFel("mall.parametrar får inte vara tom.")

    specs: list[ParameterSpec] = []
    sedda_namn: set[str] = set()
    for idx, spec in enumerate(raw_params):
        if not isinstance(spec, ParameterSpec):
            raise SurrogatFel(
                f"mall.parametrar[{idx}] måste vara ParameterSpec, fick {type(spec).__name__}."
            )
        if spec.namn in sedda_namn:
            raise SurrogatFel(f"Duplicerat parameternamn i designrum: {spec.namn!r}.")
        sedda_namn.add(spec.namn)
        specs.append(spec)

    raw_villkor = mall.villkor
    if isinstance(raw_villkor, str | bytes) or not isinstance(raw_villkor, Sequence):
        raise SurrogatFel("mall.villkor måste vara en sekvens av ByggbarhetsVillkor.")
    for idx, v in enumerate(raw_villkor):
        if not isinstance(v, ByggbarhetsVillkor):
            raise SurrogatFel(
                f"mall.villkor[{idx}] måste vara ByggbarhetsVillkor, fick {type(v).__name__}."
            )

    return tuple(specs)


def _kontrollera_byggbarhet(
    mall: DesignRum,
    specs: tuple[ParameterSpec, ...],
    punkt: Mapping[str, float],
) -> tuple[bool, list[str]]:
    if isinstance(mall, ParametriseradMall):
        return validera_byggbarhet(mall, punkt)

    orsaker: list[str] = []
    spec_per_namn = {spec.namn: spec for spec in specs}
    norm_punkt: dict[str, float] = {}
    alla_giltiga = True

    for spec in specs:
        if spec.namn not in punkt:
            orsaker.append(f"Saknad parameter {spec.namn!r}.")
            alla_giltiga = False
            continue
        try:
            tal = _normalisera_tal(_validera_andlig(punkt[spec.namn], f"punkt[{spec.namn!r}]"))
        except SurrogatFel as exc:
            orsaker.append(str(exc))
            alla_giltiga = False
            continue
        norm_punkt[spec.namn] = tal
        if tal < spec.min_varde or tal > spec.max_varde:
            orsaker.append(
                f"Parameter {spec.namn!r}={tal} ligger utanför "
                f"[{spec.min_varde}, {spec.max_varde}]."
            )
        if spec.nivaer is not None and not any(
            math.isclose(tal, niv, rel_tol=0.0, abs_tol=1e-9) for niv in spec.nivaer
        ):
            orsaker.append(
                f"Parameter {spec.namn!r}={tal} matchar ingen tillåten nivå {list(spec.nivaer)}."
            )
        roll_fel = _kontrollera_rollgrans(spec, tal)
        if roll_fel is not None:
            orsaker.append(roll_fel)

    for nyckel in punkt:
        if nyckel not in spec_per_namn:
            orsaker.append(f"Okänd parameter i punkt: {nyckel!r}.")

    if alla_giltiga:
        for villkor in mall.villkor:
            try:
                if not villkor.utvardera(norm_punkt):
                    orsaker.append(
                        f"Byggbarhetsvillkor {villkor.namn!r} ej uppfyllt: {villkor.beskrivning}."
                    )
            except SurrogatFel as exc:
                orsaker.append(f"Byggbarhetsvillkor {villkor.namn!r} fel: {exc}")

    return (len(orsaker) == 0, orsaker)


class SlumpatUrval:
    """Likformigt slumpmässigt urval över ett begränsat designrum (`UrvalsStrategi`)."""

    def __init__(self, slumpfro: int = 42, max_forsok_faktor: int = 200) -> None:
        self._slumpfro = _validera_heltal(slumpfro, "slumpfro", minst=0)
        self._max_forsok_faktor = _validera_heltal(
            max_forsok_faktor, "max_forsok_faktor", minst=1
        )

    @property
    def namn(self) -> str:
        """Urvalsstrategins identifierare."""
        return "slumpat_urval"

    @property
    def slumpfro(self) -> int:
        """Deterministiskt slumpfrö."""
        return self._slumpfro

    @property
    def max_forsok_faktor(self) -> int:
        """Max antal utvärderingar per begärd byggbar punkt."""
        return self._max_forsok_faktor

    def valj_punkter(self, mall: DesignRum, antal: int) -> list[dict[str, float]]:
        """Väljer `antal` byggbara parameterpunkter deterministiskt med likformigt urval."""
        specs = _validera_designrum(mall)
        n_mal = _validera_heltal(antal, "antal", minst=1)
        rng = np.random.default_rng(self._slumpfro)
        max_forsok = n_mal * self._max_forsok_faktor

        godkanda: list[dict[str, float]] = []
        senaste_orsaker: list[str] = []

        for _ in range(max_forsok):
            kandidat: dict[str, float] = {}
            for spec in specs:
                if spec.nivaer is not None:
                    val = spec.nivaer[int(rng.integers(0, len(spec.nivaer)))]
                elif spec.min_varde == spec.max_varde:
                    val = spec.min_varde
                else:
                    val = float(rng.uniform(spec.min_varde, spec.max_varde))
                kandidat[spec.namn] = _normalisera_tal(val)

            ok, orsaker = _kontrollera_byggbarhet(mall, specs, kandidat)
            if ok:
                godkanda.append(kandidat)
                if len(godkanda) == n_mal:
                    return godkanda
            else:
                senaste_orsaker = orsaker

        detalj = f" Senaste avslag: {'; '.join(senaste_orsaker)}." if senaste_orsaker else ""
        raise SurrogatFel(
            f"SlumpatUrval hittade bara {len(godkanda)}/{n_mal} byggbara punkter inom "
            f"{max_forsok} försök.{detalj}"
        )


def _mappa_enhetskub(
    u_mat: NDArray[np.float64],
    specs: tuple[ParameterSpec, ...],
) -> list[dict[str, float]]:
    punkter: list[dict[str, float]] = []
    for rad in u_mat:
        punkt: dict[str, float] = {}
        for j, spec in enumerate(specs):
            u = float(rad[j])
            if spec.nivaer is not None:
                idx = min(len(spec.nivaer) - 1, max(0, math.floor(u * len(spec.nivaer))))
                val = spec.nivaer[idx]
            elif spec.min_varde == spec.max_varde:
                val = spec.min_varde
            else:
                spann = spec.max_varde - spec.min_varde
                val = min(spec.max_varde, max(spec.min_varde, spec.min_varde + u * spann))
            punkt[spec.namn] = _normalisera_tal(val)
        punkter.append(punkt)
    return punkter


class LatinHypercubeUrval:
    """Latin Hypercube-urval (`scipy.stats.qmc.LatinHypercube`) över byggbara rum."""

    def __init__(
        self,
        slumpfro: int = 42,
        max_forsok_faktor: int = 200,
        *,
        scramble: bool = True,
    ) -> None:
        self._slumpfro = _validera_heltal(slumpfro, "slumpfro", minst=0)
        self._max_forsok_faktor = _validera_heltal(
            max_forsok_faktor, "max_forsok_faktor", minst=1
        )
        if not isinstance(scramble, bool):
            raise SurrogatFel(f"scramble måste vara bool, fick {type(scramble).__name__}.")
        self._scramble = scramble

    @property
    def namn(self) -> str:
        """Urvalsstrategins identifierare."""
        return "latin_hypercube_urval"

    @property
    def slumpfro(self) -> int:
        """Deterministiskt slumpfrö."""
        return self._slumpfro

    @property
    def max_forsok_faktor(self) -> int:
        """Max antal utvärderingar per begärd byggbar punkt."""
        return self._max_forsok_faktor

    @property
    def scramble(self) -> bool:
        """Om LHS-strata slumpas internt."""
        return self._scramble

    def valj_punkter(self, mall: DesignRum, antal: int) -> list[dict[str, float]]:
        """Väljer `antal` byggbara LHS-punkter deterministiskt."""
        specs = _validera_designrum(mall)
        n_mal = _validera_heltal(antal, "antal", minst=1)
        dim = len(specs)
        max_forsok = n_mal * self._max_forsok_faktor

        godkanda: list[dict[str, float]] = []
        senaste_orsaker: list[str] = []
        anvanda_forsok = 0
        exakt_1d_unscrambled = (
            dim == 1
            and not self._scramble
            and specs[0].nivaer is None
            and specs[0].min_varde < specs[0].max_varde
        )
        anvanda_n_batch: set[int] = set()
        sedda_1d: set[float] = set()

        if len(mall.villkor) == 0:
            lhs = qmc.LatinHypercube(d=dim, scramble=self._scramble, seed=self._slumpfro)
            u_mat = np.asarray(lhs.random(n=n_mal), dtype=np.float64)
            anvanda_forsok += n_mal
            if exakt_1d_unscrambled:
                anvanda_n_batch.add(n_mal)
            for kandidat in _mappa_enhetskub(u_mat, specs):
                ok, orsaker = _kontrollera_byggbarhet(mall, specs, kandidat)
                if ok:
                    if exakt_1d_unscrambled:
                        v1d = kandidat[specs[0].namn]
                        if v1d in sedda_1d:
                            continue
                        sedda_1d.add(v1d)
                    godkanda.append(kandidat)
                else:
                    senaste_orsaker = orsaker
            if len(godkanda) == n_mal:
                return godkanda

        ss = np.random.SeedSequence(self._slumpfro)
        while len(godkanda) < n_mal and anvanda_forsok < max_forsok:
            kvar = max_forsok - anvanda_forsok
            if anvanda_forsok == 0:
                n_batch = min(kvar, max(n_mal * 4, 64))
            else:
                andel = max(len(godkanda) / anvanda_forsok, 0.05)
                behov = n_mal - len(godkanda)
                n_batch = min(kvar, max(n_mal, math.ceil((behov / andel) * 1.25)))

            if exakt_1d_unscrambled:
                if n_batch in anvanda_n_batch:
                    valt_n: int | None = None
                    for cand_n in range(n_batch - 1, 0, -1):
                        if cand_n not in anvanda_n_batch:
                            valt_n = cand_n
                            break
                    if valt_n is None:
                        for cand_n in range(n_batch + 1, kvar + 1):
                            if cand_n not in anvanda_n_batch:
                                valt_n = cand_n
                                break
                    if valt_n is None:
                        break
                    n_batch = valt_n
                anvanda_n_batch.add(n_batch)

            child_rng = np.random.default_rng(ss.spawn(1)[0])
            lhs = qmc.LatinHypercube(d=dim, scramble=self._scramble, seed=child_rng)
            u_mat = np.asarray(lhs.random(n=n_batch), dtype=np.float64)
            anvanda_forsok += n_batch

            for kandidat in _mappa_enhetskub(u_mat, specs):
                ok, orsaker = _kontrollera_byggbarhet(mall, specs, kandidat)
                if ok:
                    if exakt_1d_unscrambled:
                        v1d = kandidat[specs[0].namn]
                        if v1d in sedda_1d:
                            continue
                        sedda_1d.add(v1d)
                    godkanda.append(kandidat)
                    if len(godkanda) == n_mal:
                        return godkanda
                else:
                    senaste_orsaker = orsaker

        detalj = f" Senaste avslag: {'; '.join(senaste_orsaker)}." if senaste_orsaker else ""
        raise SurrogatFel(
            f"LatinHypercubeUrval hittade bara {len(godkanda)}/{n_mal} byggbara punkter inom "
            f"{max_forsok} utvärderingar.{detalj}"
        )


def _validera_och_normalisera_punkt(
    mall: ParametriseradMall,
    punkt: Mapping[str, float],
    idx_text: str,
) -> dict[str, float]:
    if not isinstance(punkt, Mapping):
        raise SurrogatFel(f"{idx_text} måste vara en Mapping.")
    ok, orsaker = validera_byggbarhet(mall, punkt)
    if not ok:
        raise SurrogatFel(f"Ogiltig parameterpunkt {idx_text}: {'; '.join(orsaker)}")
    return _normalisera_exakt_punkt(mall, punkt)


def _resolvera_punkter(
    resultat: Sequence[MotorResultat],
    mall: ParametriseradMall,
    punkter: Sequence[Mapping[str, float]] | Mapping[str, Mapping[str, float]],
    bas_recept_sha256: str | None,
) -> list[dict[str, float]]:
    if isinstance(punkter, Mapping):
        if len(punkter) == 0:
            raise SurrogatFel("punkter-lexikonet får inte vara tomt.")
        norm_map: dict[str, dict[str, float]] = {}
        for raw_sha, raw_p in punkter.items():
            sha_key = _validera_text(raw_sha, "punkter-nyckel")
            norm_p = _validera_och_normalisera_punkt(
                mall, raw_p, f"punkter[{sha_key!r}]"
            )
            forvantad_sha = berakna_punkt_sha256(
                mall, norm_p, bas_recept_sha256=bas_recept_sha256
            )
            if sha_key != forvantad_sha:
                raise SurrogatFel(
                    f"punkter[{sha_key!r}] matchar inte berakna_punkt_sha256 "
                    f"({forvantad_sha!r})."
                )
            norm_map[sha_key] = norm_p
        ut: list[dict[str, float]] = []
        for idx, res in enumerate(resultat):
            if res.punkt_sha256 not in norm_map:
                raise SurrogatFel(
                    f"resultat[{idx}] har punkt_sha256={res.punkt_sha256!r} som saknas i punkter."
                )
            ut.append(norm_map[res.punkt_sha256])
        return ut

    if isinstance(punkter, str | bytes) or not isinstance(punkter, Sequence):
        raise SurrogatFel("punkter måste vara en Sequence eller Mapping.")
    if len(punkter) == 0:
        raise SurrogatFel("punkter-sekvensen får inte vara tom.")

    sha_till_punkt: dict[str, dict[str, float]] = {}
    for idx, raw_p in enumerate(punkter):
        norm_p = _validera_och_normalisera_punkt(mall, raw_p, f"punkter[{idx}]")
        p_sha = berakna_punkt_sha256(mall, norm_p, bas_recept_sha256=bas_recept_sha256)
        sha_till_punkt[p_sha] = norm_p

    traffar = [res.punkt_sha256 in sha_till_punkt for res in resultat]
    if all(traffar):
        return [sha_till_punkt[res.punkt_sha256] for res in resultat]

    saknade = [
        res.punkt_sha256
        for res, traff in zip(resultat, traffar, strict=True)
        if not traff
    ]
    raise SurrogatFel(
        f"Kunde inte matcha alla resultat mot punkter via punkt_sha256 "
        f"(saknade: {saknade[:3]})."
    )


def _validera_kolumnnamn(
    param_namn: Sequence[str],
    djup_kolumner: Sequence[str],
) -> None:
    sedda: set[str] = set()
    for namn in (*param_namn, *djup_kolumner):
        if namn.lower() in _FORBJUDNA_GIS_KOLUMNER:
            raise SurrogatFel(
                f"Förbjudet GIS-kolumnnamn {namn!r} i GIS-fri forskningsparquet."
            )
        if namn.casefold() in _RESERVERADE_KOLUMNER:
            raise SurrogatFel(f"Kolumnnamn {namn!r} krockar med reserverad metadatakolumn.")
        if namn in sedda:
            raise SurrogatFel(f"Duplicerat kolumnnamn i dataset.parquet: {namn!r}.")
        sedda.add(namn)


def skriv_forskningsdataset(
    resultat: Sequence[MotorResultat],
    mall: ParametriseradMall,
    ut_mapp: str | Path,
    *,
    punkter: Sequence[Mapping[str, float]] | Mapping[str, Mapping[str, float]] | None = None,
    mottagare: Sequence[Mottagare] | None = None,
    bas_recept_sha256: str | None = None,
    inkludera_geometrier: bool = False,
    indata: Sequence[FilPost] | None = None,
    extra_parametrar: Mapping[str, Any] | None = None,
    kodversion: str | None = None,
    start: str | None = None,
) -> dict[str, Path]:
    """Exporterar GIS-fri `dataset.parquet`, `designrum.json` och `run.json` (`K0/v1`)."""
    if not HAR_PYARROW:
        raise SurrogatFel("pyarrow krävs för att skriva dataset.parquet men är inte installerat.")
    if not isinstance(mall, ParametriseradMall):
        raise SurrogatFel("mall måste vara en ParametriseradMall.")
    if not isinstance(inkludera_geometrier, bool):
        raise SurrogatFel(
            f"inkludera_geometrier måste vara bool, fick {type(inkludera_geometrier).__name__}."
        )
    if (
        isinstance(resultat, str | bytes)
        or not isinstance(resultat, Sequence)
        or len(resultat) == 0
    ):
        raise SurrogatFel("resultat måste vara en icke-tom sekvens av MotorResultat.")
    for idx, res in enumerate(resultat):
        if not isinstance(res, MotorResultat):
            raise SurrogatFel(
                f"resultat[{idx}] måste vara MotorResultat, fick {type(res).__name__}."
            )

    malmapp = _validera_ut_mapp(ut_mapp, "ut_mapp")

    eff_bas_sha = (
        _validera_text(bas_recept_sha256, "bas_recept_sha256")
        if bas_recept_sha256 is not None
        else mall.bas_recept_sha256
    )

    if indata is not None:
        if isinstance(indata, str | bytes) or not isinstance(indata, Sequence):
            raise SurrogatFel("indata måste vara en sekvens av FilPost.")
        for idx, post in enumerate(indata):
            if not isinstance(post, FilPost):
                raise SurrogatFel(
                    f"indata[{idx}] måste vara FilPost, fick {type(post).__name__}."
                )

    norm_extra_parametrar: dict[str, Any] = {}
    if extra_parametrar is not None:
        if not isinstance(extra_parametrar, Mapping):
            raise SurrogatFel("extra_parametrar måste vara en Mapping.")
        for k, v in extra_parametrar.items():
            norm_extra_parametrar[_validera_text(k, "extra_parametrar-nyckel")] = v
        try:
            json.dumps(norm_extra_parametrar, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise SurrogatFel(
                f"extra_parametrar måste vara JSON-serialiserbart med ändliga värden: {exc}"
            ) from exc

    mottagare_ids: list[str]
    if mottagare is not None:
        if (
            isinstance(mottagare, str | bytes)
            or not isinstance(mottagare, Sequence)
            or len(mottagare) == 0
        ):
            raise SurrogatFel("mottagare måste vara en icke-tom sekvens av Mottagare.")
        sedda_mid: set[str] = set()
        mottagare_ids = []
        for idx, m in enumerate(mottagare):
            if not isinstance(m, Mottagare):
                raise SurrogatFel(
                    f"mottagare[{idx}] måste vara Mottagare, fick {type(m).__name__}."
                )
            if m.mottagare_id in sedda_mid:
                raise SurrogatFel(f"Duplicerat mottagare_id: {m.mottagare_id!r}.")
            sedda_mid.add(m.mottagare_id)
            mottagare_ids.append(m.mottagare_id)
        for idx, res in enumerate(resultat):
            saknade_mid = [
                mid for mid in mottagare_ids if mid not in res.djup_per_mottagare_m
            ]
            if saknade_mid:
                raise SurrogatFel(
                    f"resultat[{idx}] saknar djup för mottagare {saknade_mid}."
                )
    else:
        forsta_ids = list(resultat[0].djup_per_mottagare_m.keys())
        if len(forsta_ids) == 0:
            raise SurrogatFel(
                "resultat[0].djup_per_mottagare_m är tom och ingen mottagare-lista angavs."
            )
        forsta_set = set(forsta_ids)
        for idx, res in enumerate(resultat[1:], start=1):
            if set(res.djup_per_mottagare_m.keys()) != forsta_set:
                raise SurrogatFel(
                    f"resultat[{idx}] har annan mottagaruppsättning än resultat[0]."
                )
        mottagare_ids = forsta_ids

    resolverade_punkter: list[dict[str, float]] | None = None
    param_kolumner: list[str] = []
    if punkter is not None:
        resolverade_punkter = _resolvera_punkter(resultat, mall, punkter, eff_bas_sha)
        param_kolumner = [spec.namn for spec in mall.parametrar]

    djup_kolumner = [f"djup_{mid}_m" for mid in mottagare_ids]
    _validera_kolumnnamn(param_kolumner, djup_kolumner)

    pa: Any = importlib.import_module("pyarrow")
    pq: Any = importlib.import_module("pyarrow.parquet")

    kol_data: dict[str, list[Any]] = {
        "punkt_sha256": [res.punkt_sha256 for res in resultat],
        "motor_namn": [res.motor_namn for res in resultat],
        "kvalitet": [res.kvalitet for res in resultat],
    }
    falten: list[Any] = [
        pa.field("punkt_sha256", pa.string(), nullable=False),
        pa.field("motor_namn", pa.string(), nullable=False),
        pa.field("kvalitet", pa.string(), nullable=False),
    ]

    if resolverade_punkter is not None:
        for p_namn in param_kolumner:
            kol_data[p_namn] = [float(p[p_namn]) for p in resolverade_punkter]
            falten.append(pa.field(p_namn, pa.float64(), nullable=False))

    for mid, kol_namn in zip(mottagare_ids, djup_kolumner, strict=True):
        kol_data[kol_namn] = [float(res.djup_per_mottagare_m[mid]) for res in resultat]
        falten.append(pa.field(kol_namn, pa.float64(), nullable=False))

    kol_data["kortid_s"] = [float(res.kortid_s) for res in resultat]
    kol_data["volymfel_rel"] = [
        float(res.volymfel_rel) if res.volymfel_rel is not None else None for res in resultat
    ]
    kol_data["antal_varningar"] = [len(res.varningar) for res in resultat]
    falten.extend(
        [
            pa.field("kortid_s", pa.float64(), nullable=False),
            pa.field("volymfel_rel", pa.float64(), nullable=True),
            pa.field("antal_varningar", pa.int64(), nullable=False),
        ]
    )

    try:
        malmapp.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as exc:
        raise SurrogatFel(f"Kunde inte skapa utdatakatalog {malmapp}: {exc}.") from exc
    parquet_fil = malmapp / "dataset.parquet"
    designrum_fil = malmapp / "designrum.json"
    run_fil = malmapp / "run.json"

    schema = pa.schema(falten)
    tabell = pa.Table.from_pydict(kol_data, schema=schema)
    pq.write_table(tabell, str(parquet_fil))

    designrum_data = mall.till_dict(inkludera_geometrier=inkludera_geometrier)
    designrum_data["gis_fri"] = not inkludera_geometrier
    if mottagare is not None:
        if inkludera_geometrier:
            designrum_data["mottagare"] = [m.till_dict() for m in mottagare]
        else:
            designrum_data["mottagare"] = [
                {
                    "mottagare_id": m.mottagare_id,
                    "namn": m.namn,
                    "gransvarde_m": m.gransvarde_m,
                    "radie_m": m.radie_m,
                    "kategori": m.kategori,
                }
                for m in mottagare
            ]
    else:
        designrum_data["mottagare"] = [{"mottagare_id": mid} for mid in mottagare_ids]

    designrum_data["kolumner"] = {
        "id_och_motor": ["punkt_sha256", "motor_namn", "kvalitet"],
        "parametrar": list(param_kolumner),
        "mal_djup_m": list(djup_kolumner),
        "metrik": ["kortid_s", "volymfel_rel", "antal_varningar"],
    }
    designrum_fil.write_text(
        json.dumps(designrum_data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    per_motor: dict[str, dict[str, Any]] = {}
    for motor_namn in sorted({res.motor_namn for res in resultat}):
        del_res = [res for res in resultat if res.motor_namn == motor_namn]
        tider = [float(res.kortid_s) for res in del_res]
        volfel = [float(res.volymfel_rel) for res in del_res if res.volymfel_rel is not None]
        per_motor[motor_namn] = {
            "antal": len(del_res),
            "kortid_median_s": float(statistics.median(tider)),
            "kortid_max_s": float(max(tider)),
            "volymfel_max_rel": float(max(volfel)) if volfel else None,
        }

    alla_tider = [float(res.kortid_s) for res in resultat]
    alla_volfel = [float(res.volymfel_rel) for res in resultat if res.volymfel_rel is not None]
    matvarden: dict[str, Any] = {
        "antal_korningar": len(resultat),
        "antal_punkter": len({res.punkt_sha256 for res in resultat}),
        "antal_mottagare": len(mottagare_ids),
        "motorer": sorted(per_motor.keys()),
        "kortid_median_s": float(statistics.median(alla_tider)),
        "kortid_max_s": float(max(alla_tider)),
        "volymfel_max_rel": float(max(alla_volfel)) if alla_volfel else None,
        "per_motor": per_motor,
    }

    varningar: list[str] = []
    if punkter is None:
        varningar.append(
            "punkter=None angavs vid export; designparameterkolumner utelämnades ur "
            "dataset.parquet."
        )
    icke_linjara = [v.namn for v in mall.villkor if v.koefficienter is None]
    if icke_linjara:
        varningar.append(
            "Funktionsvillkor utan linjära koefficienter kan inte serialiseras algebraiskt "
            f"i designrum.json: {icke_linjara}."
        )
    antal_motor_varn = sum(len(res.varningar) for res in resultat)
    if antal_motor_varn > 0:
        varningar.append(
            f"Motorer rapporterade sammanlagt {antal_motor_varn} varning(ar) över körningarna."
        )

    manifest_parametrar: dict[str, Any] = dict(norm_extra_parametrar)
    manifest_parametrar.update(
        {
            "mall_id": mall.mall_id,
            "bas_recept_sha256": eff_bas_sha,
            "inkludera_geometrier": inkludera_geometrier,
            "har_parametrar": punkter is not None,
        }
    )

    utdata_poster = [
        FilPost("dataset_parquet", "dataset.parquet", sha256_fil(parquet_fil)),
        FilPost("designrum_json", "designrum.json", sha256_fil(designrum_fil)),
    ]
    try:
        manifest = skapa_manifest(
            "surrogat.urval_bas",
            indata=list(indata) if indata is not None else None,
            parametrar=manifest_parametrar,
            utdata=utdata_poster,
            matvarden=matvarden,
            varningar=varningar,
            kodversion=kodversion,
            start=start,
        )
        skriv_manifest(manifest, run_fil)
    except (ManifestFel, OSError, TypeError, ValueError) as exc:
        raise SurrogatFel(f"Kunde inte skriva körmanifest {run_fil}: {exc}") from exc

    return {
        "dataset_parquet": parquet_fil,
        "designrum_json": designrum_fil,
        "run": run_fil,
    }
