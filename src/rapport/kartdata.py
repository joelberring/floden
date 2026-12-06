# ruff: noqa: E501
"""Kartans dataavtryck (paket 3.4, fynd R1/R12): vad en rapportkarta är ritad ur, inte hur den ser ut.

Kontrollen inför export (`rapport.skisskontroll`) jämförde tidigare kartbilden bildpunkt för bildpunkt
med en omritning med dagens kod. Varje ändring i ritningen (teckenförklaring, typsnitt) fällde då äldre
rapporter, fast talen och rastren var desamma. I stället sparas när kartan ritas ett avtryck av datan
den bygger på, och kontrollen räknar om avtrycket ur körningen:

- `raster`, `tak`, `osaker_data`: lagrets värden som kartan färgläggs efter (`FragaTjanst.lager_raster`),
- `lager`: lagrets id, roll, enhet, utbredning och cellstorlek,
- `byggnader`: byggnaderna som ritas i kartan (körningens resultat för scenariot),
- `vattenmask_kallor`: `markslag.tif`/`recipient.tif` som vatten- och recipientmasken läses ur (R12),
- `parametrar`: kartans typ, analys, scenario, roll, utsnitt och tröskel,
- för VSC på fasad: punktfilerna (`vsc.csv`); för UTCI, GYF och luftskiss: projektets sparade analys.

Avtrycket är sha256 över delarna; varje del har sin egen sha256 så att felet kan säga vad som ändrats.
Inga tal räknas om och inget ritas.

**Signatur.** Avtrycket ligger i `rapport.json`, som den som kan skriva i rapportmappen kan ändra. Därför
signeras avtrycket när kartan ritas (`signatur`, HMAC-SHA256) med en nyckel som härleds ur serverns
hemlighet `FLODEN_NYCKELHEMLIGHET` (`HMAC(hemlighet, "floden-kartdata-v1")`). Signaturen binder rapport-id,
kart-id, körning, lager, typ, analys, scenario, bildens sha256 och avtrycket, så den kan inte flyttas till
en annan karta eller rapport. Kontrollen godtar avtrycket (utan omritning) bara om signaturen stämmer
med någon av hemlighetens nycklar (kommaseparerade, som i `konto.nycklar`: den första signerar, alla
prövas, så ett byte enligt `docs/DRIFT.md` behåller giltigheten). Saknas hemligheten skrivs ingen
signatur, och kontrollen ritar om kartan och kräver samma bild, som före paket 3.4. Hemligheten loggas
aldrig och skrivs aldrig i rapporten.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import numpy as np

from gemensamt.hash import sha256_fil
from konto.nycklar import MIN_LANGD

if TYPE_CHECKING:
    from rapport.skissrapport import RapportTjanst

KARTDATA_VERSION: Final[int] = 1
SPECIALROLLER: Final[frozenset[str]] = frozenset({"vsc_fasad", "utci_c", "gyf", "luft_skiss"})
_PROJEKTANALYS_MAPP: Final[dict[str, str]] = {"utci_c": "utci", "gyf": "gyf", "luft_skiss": "luft_skiss"}
_LAGERFALT: Final[tuple[str, ...]] = (
    "id",
    "analys",
    "scenario",
    "roll",
    "typ",
    "enhet",
    "utbredning",
    "pixelstorlek_m",
    "fore",
    "efter",
    "troskel",
)
DELNAMN: Final[dict[str, str]] = {
    "raster": "rastrets värden",
    "tak": "takmasken",
    "osaker_data": "masken för osäker data",
    "lager": "lagrets utbredning, roll eller enhet",
    "byggnader": "byggnaderna",
    "vattenmask_kallor": "vatten- och recipientmaskens källor",
    "parametrar": "kartans parametrar",
    "punkter": "punktfilerna",
    "projektanalys": "projektets sparade analys",
}


HEMLIGHET_MILJOVARIABEL: Final[str] = "FLODEN_NYCKELHEMLIGHET"
_SIGNATURETIKETT: Final[bytes] = b"floden-kartdata-v1"


def _signeringsnycklar(miljo: Mapping[str, str] | None = None) -> list[bytes]:
    """Nycklar härledda ur serverns hemlighet (första signerar, alla prövas); tom lista utan hemlighet.

    Delar kortare än `konto.nycklar.MIN_LANGD` ger ingen nyckel: en kort hemlighet går att gissa fram
    offline ur signaturen i rapport.json, så då signeras inget och inget godtas.
    """
    raw = (os.environ if miljo is None else miljo).get(HEMLIGHET_MILJOVARIABEL) or ""
    return [
        hmac.new(d.strip().encode("utf-8"), _SIGNATURETIKETT, hashlib.sha256).digest()
        for d in raw.split(",")
        if len(d.strip()) >= MIN_LANGD
    ]


def _signaturinnehall(
    *, rapport_id: str, kart_id: str, korning_id: str, lager_id: str, typ: str, analys: str,
    scenario: str | None, png_sha256: str, avtryck: Mapping[str, Any],
) -> bytes:  # fmt: skip
    return json.dumps(
        {
            "rapport_id": rapport_id,
            "kart_id": kart_id,
            "korning_id": korning_id,
            "lager_id": lager_id,
            "typ": typ,
            "analys": analys,
            "scenario": scenario,
            "png_sha256": png_sha256,
            "version": avtryck.get("version"),
            "sha256": avtryck.get("sha256"),
            "delar": avtryck.get("delar"),
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def signera(innehall: Mapping[str, Any], miljo: Mapping[str, str] | None = None) -> str | None:
    """HMAC-signatur (hex) för `_signaturinnehall(**innehall)`, eller None utan hemlighet."""
    nycklar = _signeringsnycklar(miljo)
    if not nycklar:
        return None
    return hmac.new(nycklar[0], _signaturinnehall(**innehall), hashlib.sha256).hexdigest()


def signatur_stammer(
    signatur: Any, innehall: Mapping[str, Any], miljo: Mapping[str, str] | None = None
) -> bool:
    """Sant om `signatur` är giltig med någon av hemlighetens nycklar (tidskonstant jämförelse)."""
    if not isinstance(signatur, str) or not signatur:
        return False
    data = _signaturinnehall(**innehall)
    return any(
        hmac.compare_digest(hmac.new(n, data, hashlib.sha256).hexdigest(), signatur)
        for n in _signeringsnycklar(miljo)
    )


class KartdataFel(Exception):
    """Kartans data går inte att läsa ur körningen."""


def _h_array(a: Any) -> str | None:
    if a is None:
        return None
    arr = np.ascontiguousarray(np.asarray(a))
    h = hashlib.sha256(f"{arr.dtype.str}|{arr.shape}|".encode())
    h.update(arr.tobytes())
    return h.hexdigest()


def _h_json(o: Any) -> str:
    text = json.dumps(o, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _h_filer(filer: Sequence[Path], bas: Path | None = None) -> str:
    rader: list[str] = []
    for f in sorted({Path(f) for f in filer}, key=lambda p: p.as_posix()):
        namn = f.relative_to(bas).as_posix() if bas is not None and f.is_relative_to(bas) else f.name
        rader.append(f"{sha256_fil(f)}  {namn}")
    return hashlib.sha256("\n".join(rader).encode("utf-8")).hexdigest()


def _lagerdelar(tj: RapportTjanst, korning_id: str, lager_id: str) -> dict[str, str | None]:
    fragor = getattr(tj.tjanst, "fragor", None)
    if fragor is None or not hasattr(fragor, "lager_raster"):
        raise KartdataFel("körningens raster går inte att läsa")
    try:
        data = fragor.lager_raster(korning_id, lager_id)
    except Exception as exc:  # noqa: BLE001 - FlodenWebbFel m.fl.: lagret finns inte längre
        raise KartdataFel(f"lagret {lager_id} går inte att läsa: {exc}") from exc
    la = data["lager"]
    delar: dict[str, str | None] = {
        "raster": _h_array(data.get("raster")),
        "tak": _h_array(data.get("tak")),
        "osaker_data": _h_array(data.get("osaker_data")),
        "lager": _h_json({f: la.get(f) for f in _LAGERFALT}),
    }
    try:
        res = tj.tjanst._resultat(korning_id)  # noqa: SLF001 - samma källa som kartan ritas ur
    except Exception as exc:  # noqa: BLE001
        raise KartdataFel(f"körningens resultat går inte att läsa: {exc}") from exc
    sc = la.get("efter") if la.get("typ") == "skillnad" else la.get("scenario")
    byg = (res.get("byggnader") or {}).get("scenarier", {}).get(sc) if res.get("byggnader") else None
    delar["byggnader"] = _h_json(byg)
    rutor_fn = getattr(tj.tjanst, "_k1_rutor_for_korning", None)
    if callable(rutor_fn):
        try:
            rutor = list(rutor_fn(korning_id, la))
        except Exception as exc:  # noqa: BLE001
            raise KartdataFel(f"maskens rutor går inte att hitta: {exc}") from exc
        filer = [
            Path(r) / namn
            for r in rutor
            for namn in ("markslag.tif", "recipient.tif")
            if (Path(r) / namn).is_file()
        ]
        delar["vattenmask_kallor"] = _h_json(
            sorted(f"{sha256_fil(f)}  {f.parent.name}/{f.name}" for f in filer)
        )
    return delar


def _specialdelar(
    tj: RapportTjanst, korning_id: str, analys: str, roll: str, scenario: str | None
) -> dict[str, str | None]:
    fragor = getattr(tj.tjanst, "fragor", None)
    if roll == "vsc_fasad":
        k_obj = fragor.korning_eller_none(korning_id) if fragor is not None else None
        if k_obj is None:
            raise KartdataFel(f"körningen {korning_id} finns inte")
        scen_mapp = Path(k_obj.utmapp) / analys / str(scenario or "bas")
        filer = [f for f in (scen_mapp / "vsc.csv", *scen_mapp.glob("*/vsc.csv")) if f.is_file()]
        if not filer:
            raise KartdataFel(f"punktfilerna för {analys}/{scenario} saknas")
        delar: dict[str, str | None] = {"punkter": _h_filer(filer, scen_mapp)}
        res = tj.tjanst._resultat(korning_id)  # noqa: SLF001
        ref = next((la for la in res.get("lager", []) if la.get("typ") != "skillnad"), None)
        if ref is not None:
            delar.update(_lagerdelar(tj, korning_id, str(ref["id"])))
        return delar
    mappnamn = _PROJEKTANALYS_MAPP.get(roll) or _PROJEKTANALYS_MAPP.get(analys)
    if mappnamn is None:
        raise KartdataFel(f"okänd kartroll {roll}")
    app = tj.tjanst.app
    projekt_id = app.projekt_for_korning(korning_id)
    if not projekt_id and fragor is not None:
        k_obj = fragor.korning_eller_none(korning_id)
        projekt_id = getattr(k_obj, "projekt_id", None) if k_obj is not None else None
    pm = tj.tjanst.kv.projektmapp(str(projekt_id)) if projekt_id else None
    if pm is None:
        raise KartdataFel(f"projektmappen för körningen {korning_id} saknas")
    mapp = Path(pm) / "analys_resultat" / mappnamn
    if mapp.is_symlink() or not mapp.is_dir():
        raise KartdataFel(f"projektets sparade analys ({mappnamn}) saknas")
    filer = [f for f in mapp.rglob("*") if f.is_file() and not f.is_symlink()]
    return {"projektanalys": _h_filer(filer, mapp)}


def kartdata(
    tj: RapportTjanst,
    *,
    korning_id: str,
    analys: str,
    typ: str,
    scenario: str | None,
    lager_id: str,
    meta: Mapping[str, Any],
) -> dict[str, Any]:
    """Avtrycket `{version, sha256, delar}` för en karta. `KartdataFel` om datan inte går att läsa."""
    roll = str(meta.get("roll") or "")
    if roll in SPECIALROLLER or analys in ("utci_c", "gyf", "luft_skiss"):
        delar = _specialdelar(tj, korning_id, analys, roll or analys, scenario)
    else:
        delar = _lagerdelar(tj, korning_id, lager_id)
    delar["parametrar"] = _h_json(
        {
            "typ": typ,
            "analys": analys,
            "scenario": scenario,
            "roll": roll,
            "utsnitt": meta.get("utsnitt"),
            "troskel_m": meta.get("troskel_m"),
        }
    )
    return {"version": KARTDATA_VERSION, "sha256": _h_json(delar), "delar": delar}


def andrade_delar(lagrad: Mapping[str, Any], nu: Mapping[str, Any]) -> list[str]:
    """Namnen (i klartext) på delar som skiljer mellan sparat och nuvarande avtryck."""
    a_raw, b_raw = lagrad.get("delar"), nu.get("delar")
    a: Mapping[str, Any] = a_raw if isinstance(a_raw, Mapping) else {}
    b: Mapping[str, Any] = b_raw if isinstance(b_raw, Mapping) else {}
    namn = sorted(set(a) | set(b))
    return [DELNAMN.get(n, n) for n in namn if a.get(n) != b.get(n)]
