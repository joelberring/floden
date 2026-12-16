# SPDX-License-Identifier: MIT
"""Vindfält räknade i användarens webbläsare (WebGPU) – jobb, uppladdning och lager (KL3/v1).

Servern har inget grafikkort. Med `backend = "klient"` räknar i stället användarens dator
LBM-loopen: servern förbereder ett jobb per vindriktning (`luft.wgpu_lbm.forbered_lbm_jobb`),
webbläsaren kör samma WGSL-kärna som `luft.wgpu_lbm` och laddar upp medelvärdena, och servern
gör om dem till ett `Vindfalt` med samma kod som för ett lokalt grafikkort
(`vindfalt_ur_ackumulatorer`). All fysik utom själva tidsstegningen ligger alltså kvar här.

Jobbets nyckel är en kontrollsumma över allt som styr räkningen (rutnät, tabeller, profil,
parametrar, shaderns kontrollsumma och protokollet). Lagret är skrivet en gång per nyckel:
det första godkända fältet gäller, så att samma körning alltid läser samma fält. Fältets
kontrollsumma och grafikkortets namn följer med i vindfältets metadata.

Beslut: Joel 2026-12-16 (`docs/BESLUT.md`). Kontrakt: KL3/v1 i `docs/DATAKONTRAKT.md`.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import struct
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from numpy.typing import NDArray

from luft.typer import Inflode, LuftFel, Vindfalt, Voxelgrid
from luft.wgpu_lbm import (
    TAB_FAST,
    Ackumulatorer,
    LbmJobb,
    forbered_lbm_jobb,
    shader_sha256,
    vindfalt_ur_ackumulatorer,
)

if TYPE_CHECKING:
    from luft.lbm import LbmParametrar

KONTRAKT_KL3 = "KL3/v1"
JOBBPROTOKOLL = "floden-luft-klientjobb/v1"
FALTFORMAT = "floden-luft-klientfalt/v1"
BERAKNINGSPLATS_KLIENT = "klient_webgpu_f32"
BACKEND_KLIENT = "klient"
SAKNAS_MARKOR = "KLIENTFALT_SAKNAS"
"""Står först i felet när fält saknas, så att webben kan känna igen det."""

_MAGI_JOBB = b"FLKJ"
_MAGI_FALT = b"FLKF"
_NYCKEL_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_HUVUD_BYTES = 1 << 20
_SKALARER = (
    "nx",
    "ny",
    "nz",
    "tau0",
    "cs_smag2",
    "cd_dx",
    "n_ramp",
    "n_medel",
    "medel_intervall_steg",
    "kontroll_intervall_steg",
    "inflodesrand",
    "utflodesrand",
    "bruk_vagg_koef",
    "start_profil",
    "mach_max",
    "u_lattice",
    "dt_s",
    "z0_vagg_m",
    "n_luft",
)


class KlientfaltSaknas(LuftFel):
    """Minst ett vindfält är inte räknat än. `nycklar` är jobben som återstår."""

    def __init__(self, nycklar: list[str], riktningar: list[float]) -> None:
        self.nycklar = list(nycklar)
        self.riktningar = list(riktningar)
        rikt = ", ".join(f"{r:g}°" for r in riktningar)
        super().__init__(
            f"{SAKNAS_MARKOR}: vindfältet för {len(nycklar)} vindriktning(ar) ({rikt}) är inte "
            "räknat. Med backend 'klient' räknas vinden i webbläsaren (WebGPU): öppna projektet "
            "i webben, välj att räkna vinden på den här datorn och kör igen."
        )


def kontrollera_klientkorning(inflode: Inflode, param: LbmParametrar) -> None:
    """Det webbläsaren klarar: fast inflödesprofil och start med profilen i hela domänen."""
    if inflode.turbulensintensitet > 0:
        raise LuftFel(
            "backend='klient' stöder inte pålagd inflödesturbulens (turbulensintensitet > 0)."
        )
    if param.start != "profil":
        raise LuftFel("backend='klient' kräver start='profil'.")


def _sha(a: NDArray[Any]) -> str:
    return hashlib.sha256(np.ascontiguousarray(a).tobytes()).hexdigest()


def _skalarer(jobb: LbmJobb) -> dict[str, Any]:
    ut: dict[str, Any] = {}
    for namn in _SKALARER:
        v = getattr(jobb, namn)
        ut[namn] = bool(v) if isinstance(v, bool) else (int(v) if isinstance(v, int) else float(v))
    return ut


def jobbnyckel(jobb: LbmJobb) -> str:
    """Kontrollsumma över allt som styr räkningen. Samma nyckel betyder samma jobb."""
    objekt = {
        "protokoll": JOBBPROTOKOLL,
        "shader_sha256": shader_sha256(),
        **_skalarer(jobb),
        "tab_sha256": _sha(jobb.tab),
        "cell_koef_sha256": None if jobb.cell_koef is None else _sha(jobb.cell_koef),
        "u_in_sha256": _sha(jobb.u_in_vec4()),
    }
    text = json.dumps(objekt, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _ram(magi: bytes, huvud: dict[str, Any], delar: list[bytes]) -> bytes:
    h = json.dumps(huvud, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    h += b" " * (-len(h) % 4)
    return b"".join([magi, struct.pack("<I", len(h)), h, *delar])


def _las_ram(magi: bytes, data: bytes, vad: str) -> tuple[dict[str, Any], memoryview]:
    if len(data) < 8 or data[:4] != magi:
        raise LuftFel(f"{vad}: okänt format (fel inledning).")
    (hl,) = struct.unpack("<I", data[4:8])
    if hl > _MAX_HUVUD_BYTES or 8 + hl > len(data):
        raise LuftFel(f"{vad}: ogiltigt huvud.")
    try:
        huvud = json.loads(bytes(data[8 : 8 + hl]).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LuftFel(f"{vad}: huvudet är inte giltig JSON.") from exc
    if not isinstance(huvud, dict):
        raise LuftFel(f"{vad}: huvudet måste vara ett JSON-objekt.")
    return huvud, memoryview(data)[8 + hl :]


def jobb_till_bytes(jobb: LbmJobb, nyckel: str) -> bytes:
    """Jobbet som webbläsaren hämtar: huvud (JSON) följt av `tab`, `cell_koef` och `u_in`."""
    delar = [np.ascontiguousarray(jobb.tab, dtype="<u4").tobytes()]
    sektioner = [{"namn": "tab", "typ": "u32", "antal": int(jobb.tab.size)}]
    if jobb.cell_koef is not None:
        delar.append(np.ascontiguousarray(jobb.cell_koef, dtype="<f4").tobytes())
        sektioner.append({"namn": "cell_koef", "typ": "f32", "antal": int(jobb.cell_koef.size)})
    u_in = jobb.u_in_vec4()
    delar.append(np.ascontiguousarray(u_in, dtype="<f4").tobytes())
    sektioner.append({"namn": "u_in", "typ": "f32", "antal": int(u_in.size)})
    huvud = {
        "protokoll": JOBBPROTOKOLL,
        "nyckel": nyckel,
        "shader_sha256": shader_sha256(),
        **_skalarer(jobb),
        "n_prov": jobb.n_prov,
        "u_in_z": [float(v) for v in jobb.u_in_z],
        "sektioner": sektioner,
    }
    return _ram(_MAGI_JOBB, huvud, delar)


def bytes_till_jobb(data: bytes) -> tuple[LbmJobb, str]:
    """Läser ett jobb skrivet av `jobb_till_bytes`. Returnerar jobbet och dess nyckel."""
    huvud, rest = _las_ram(_MAGI_JOBB, data, "Klientjobb")
    if huvud.get("protokoll") != JOBBPROTOKOLL:
        raise LuftFel(f"Klientjobb: okänt protokoll {huvud.get('protokoll')!r}.")
    n = int(huvud["nx"]) * int(huvud["ny"]) * int(huvud["nz"])
    falt: dict[str, NDArray[Any]] = {}
    pos = 0
    for s in huvud["sektioner"]:
        antal = int(s["antal"])
        dtyp = "<u4" if s["typ"] == "u32" else "<f4"
        slut = pos + antal * 4
        if slut > len(rest):
            raise LuftFel("Klientjobb: filen är avkortad.")
        falt[str(s["namn"])] = np.frombuffer(rest[pos:slut], dtype=dtyp).copy()
        pos = slut
    if falt["tab"].size != n * 4:
        raise LuftFel("Klientjobb: tabellen har fel storlek.")
    koef = falt.get("cell_koef")
    jobb = LbmJobb(
        **{k: huvud[k] for k in _SKALARER},
        tab=falt["tab"].astype(np.uint32).reshape(n, 4),
        cell_koef=None if koef is None else koef.astype(np.float32).reshape(n, 4),
        u_in_z=np.asarray(huvud["u_in_z"], dtype=np.float64),
    )
    return jobb, str(huvud["nyckel"])


def falt_till_bytes(nyckel: str, acc: Ackumulatorer, gpu: dict[str, Any]) -> bytes:
    """Uppladdningen från klienten (samma som webbläsaren skriver): huvud och tre fält."""
    huvud = {
        "format": FALTFORMAT,
        "nyckel": nyckel,
        "shader_sha256": shader_sha256(),
        "n_prov": int(acc.n_prov),
        "max_mach": float(acc.max_mach),
        "tau_min": float(acc.tau_min),
        "tid_s": float(acc.tid_s),
        "gpu": gpu,
    }
    return _ram(
        _MAGI_FALT,
        huvud,
        [
            np.ascontiguousarray(acc.medel, dtype="<f4").tobytes(),
            np.ascontiguousarray(acc.var_summa, dtype="<f4").tobytes(),
            np.ascontiguousarray(acc.uh_var_summa, dtype="<f4").tobytes(),
        ],
    )


def _text(v: Any, max_len: int = 200) -> str:
    return re.sub(r"[^\w .,:;()/+\-]", "", str(v))[:max_len]


def tolka_falt(jobb: LbmJobb, nyckel: str, data: bytes) -> tuple[Ackumulatorer, dict[str, Any]]:
    """Kontrollerar en uppladdning mot jobbet. Kastar `LuftFel` hellre än att släppa igenom
    ett fält som inte hör till jobbet, har divergerat eller är ofullständigt."""
    huvud, rest = _las_ram(_MAGI_FALT, data, "Vindfält från klienten")
    if huvud.get("format") != FALTFORMAT:
        raise LuftFel(f"Vindfält från klienten: okänt format {huvud.get('format')!r}.")
    if huvud.get("nyckel") != nyckel:
        raise LuftFel("Vindfältet hör till ett annat jobb (nyckeln stämmer inte).")
    if huvud.get("shader_sha256") != shader_sha256():
        raise LuftFel(
            "Vindfältet är räknat med en annan version av beräkningskärnan än serverns. "
            "Ladda om sidan och räkna igen."
        )
    n = jobb.n_celler
    if len(rest) != n * 24:
        raise LuftFel(f"Vindfältet har fel storlek ({len(rest)} byte, väntade {n * 24}).")
    medel = np.frombuffer(rest[: n * 16], dtype="<f4").reshape(n, 4).astype(np.float32)
    var_summa = np.frombuffer(rest[n * 16 : n * 20], dtype="<f4").astype(np.float32)
    uh_var = np.frombuffer(rest[n * 20 :], dtype="<f4").astype(np.float32)
    if not (
        bool(np.all(np.isfinite(medel)))
        and bool(np.all(np.isfinite(var_summa)))
        and bool(np.all(np.isfinite(uh_var)))
    ):
        raise LuftFel("Vindfältet innehåller NaN/Inf – körningen har divergerat.")
    try:
        n_prov = int(huvud["n_prov"])
        max_mach = float(huvud["max_mach"])
        tau_min = float(huvud["tau_min"])
        tid_s = float(huvud["tid_s"])
    except (KeyError, TypeError, ValueError) as exc:
        raise LuftFel("Vindfältets huvud saknar n_prov, max_mach, tau_min eller tid_s.") from exc
    if n_prov != jobb.n_prov:
        raise LuftFel(
            f"Vindfältet har {n_prov} prov i medelvärdet, jobbet kräver {jobb.n_prov}: "
            "körningen är inte fullständig."
        )
    if not all(math.isfinite(v) for v in (max_mach, tau_min, tid_s)) or tid_s <= 0:
        raise LuftFel("Vindfältets huvud har ogiltiga tal.")
    fast = (jobb.tab[:, 3] & np.uint32(TAB_FAST)) != 0
    if bool(np.any(medel[fast] != 0.0)):
        raise LuftFel(
            "Vindfältet har hastighet i fasta celler: det hör inte till jobbets geometri."
        )
    fart2 = np.sum(medel[:, :3].astype(np.float64) ** 2, axis=1)
    mach_medel = float(np.sqrt(np.max(fart2)) * math.sqrt(3.0))
    if max(mach_medel, max_mach) > jobb.mach_max:
        raise LuftFel(
            f"Machtal {max(mach_medel, max_mach):.3f} > {jobb.mach_max}: körningen är instabil."
        )
    if bool(np.any(medel[:, 3] < 0.0)):
        raise LuftFel("Vindfältet har negativ turbulent viskositet.")
    gpu_ra = huvud.get("gpu")
    gpu = {
        k: _text(v)
        for k, v in (gpu_ra.items() if isinstance(gpu_ra, dict) else [])
        if k in ("vendor", "architecture", "device", "description")
    }
    acc = Ackumulatorer(
        medel=medel,
        var_summa=var_summa,
        uh_var_summa=uh_var,
        n_prov=n_prov,
        max_mach=max(max_mach, mach_medel),
        tau_min=tau_min,
        tid_s=tid_s,
    )
    return acc, {"gpu": gpu}


def packa_upp_gzip(data: bytes, max_bytes: int) -> bytes:
    """Packar upp en gzip-kropp med tak för den uppackade storleken (skydd mot zip-bomber)."""
    d = zlib.decompressobj(wbits=31)
    try:
        ut = d.decompress(data, max_bytes + 1)
    except zlib.error as exc:
        raise LuftFel(f"Uppladdningen är inte giltig gzip: {exc}") from exc
    if len(ut) > max_bytes or d.unconsumed_tail:
        raise LuftFel(f"Uppladdningen är större än gränsen ({max_bytes} byte uppackad).")
    if not d.eof:
        raise LuftFel("Uppladdningen är avkortad.")
    return ut


def _skriv_atomiskt(mal: Path, data: bytes) -> None:
    mal.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(mal.parent), prefix=f".{mal.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, mal)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class Jobbpost:
    """Beskrivning av ett sparat jobb (det som står i `jobb.json`)."""

    nyckel: str
    beskrivning: dict[str, Any]
    har_falt: bool


class Klientfaltlager:
    """Lagret för klientjobb och uppladdade fält: en mapp per nyckel.

    `<rot>/<nn>/<nyckel>/jobb.bin.gz` (jobbet), `jobb.json` (beskrivning och projekt),
    `falt.bin.gz` (det godkända fältet) och `falt.json` (kontrollsumma, grafikkort, tider).
    """

    def __init__(self, rot: Path | str) -> None:
        self.rot = Path(rot)

    def mapp(self, nyckel: str) -> Path:
        if not isinstance(nyckel, str) or not _NYCKEL_RE.match(nyckel):
            raise LuftFel("Ogiltig jobbnyckel.")
        return self.rot / nyckel[:2] / nyckel

    def har_jobb(self, nyckel: str) -> bool:
        return (self.mapp(nyckel) / "jobb.json").is_file()

    def har_falt(self, nyckel: str) -> bool:
        return (self.mapp(nyckel) / "falt.json").is_file()

    def spara_jobb(self, jobb: LbmJobb, nyckel: str, beskrivning: dict[str, Any]) -> None:
        """Sparar jobbet (om det inte finns) och lägger till `beskrivning["projekt"]` i listan
        över projekt som får hämta det."""
        m = self.mapp(nyckel)
        if not (m / "jobb.bin.gz").is_file():
            _skriv_atomiskt(
                m / "jobb.bin.gz", gzip.compress(jobb_till_bytes(jobb, nyckel), compresslevel=6)
            )
        projekt: list[str] = []
        fil = m / "jobb.json"
        if fil.is_file():
            projekt = list(self.las_beskrivning(nyckel).get("projekt", []))
        for p in beskrivning.get("projekt", []):
            if p not in projekt:
                projekt.append(str(p))
        ut = {**beskrivning, "kontrakt": KONTRAKT_KL3, "nyckel": nyckel, "projekt": sorted(projekt)}
        _skriv_atomiskt(
            fil, (json.dumps(ut, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode()
        )

    def las_beskrivning(self, nyckel: str) -> dict[str, Any]:
        fil = self.mapp(nyckel) / "jobb.json"
        if not fil.is_file():
            raise LuftFel("Okänt jobb.")
        d = json.loads(fil.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            raise LuftFel("Jobbets beskrivning är trasig.")
        return d

    def jobb_gzip(self, nyckel: str) -> bytes:
        fil = self.mapp(nyckel) / "jobb.bin.gz"
        if not fil.is_file():
            raise LuftFel("Okänt jobb.")
        return fil.read_bytes()

    def las_jobb(self, nyckel: str) -> LbmJobb:
        jobb, n = bytes_till_jobb(gzip.decompress(self.jobb_gzip(nyckel)))
        if n != nyckel:
            raise LuftFel("Jobbfilen hör till en annan nyckel.")
        return jobb

    def spara_falt(self, nyckel: str, data: bytes) -> dict[str, Any]:
        """Kontrollerar och sparar en uppladdning (`falt_till_bytes`-format, uppackad).

        Finns redan ett fält för nyckeln lämnas det orört (skrivet en gång) och dess metadata
        returneras med `fanns = True`.
        """
        if self.har_falt(nyckel):
            return {**self.las_faltmeta(nyckel), "fanns": True}
        jobb = self.las_jobb(nyckel)
        acc, extra = tolka_falt(jobb, nyckel, data)
        m = self.mapp(nyckel)
        _skriv_atomiskt(m / "falt.bin.gz", gzip.compress(data, compresslevel=1))
        meta = {
            "kontrakt": KONTRAKT_KL3,
            "format": FALTFORMAT,
            "nyckel": nyckel,
            "sha256": hashlib.sha256(data).hexdigest(),
            "byte": len(data),
            "n_prov": acc.n_prov,
            "max_mach": acc.max_mach,
            "tau_min": acc.tau_min,
            "tid_s": acc.tid_s,
            "mlups": jobb.n_celler * jobb.n_steg / max(acc.tid_s, 1e-9) / 1e6,
            "berakningsplats": BERAKNINGSPLATS_KLIENT,
            "shader_sha256": shader_sha256(),
            **extra,
        }
        _skriv_atomiskt(
            m / "falt.json",
            (json.dumps(meta, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode(),
        )
        return {**meta, "fanns": False}

    def las_faltmeta(self, nyckel: str) -> dict[str, Any]:
        fil = self.mapp(nyckel) / "falt.json"
        if not fil.is_file():
            raise LuftFel("Fältet finns inte.")
        d = json.loads(fil.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            raise LuftFel("Fältets metadata är trasig.")
        return d

    def las_falt(self, jobb: LbmJobb, nyckel: str) -> tuple[Ackumulatorer, dict[str, Any]]:
        """Läser det sparade fältet och kontrollerar det mot jobbet och kontrollsumman."""
        meta = self.las_faltmeta(nyckel)
        fil = self.mapp(nyckel) / "falt.bin.gz"
        if not fil.is_file():
            raise LuftFel("Fältets datafil saknas.")
        data = gzip.decompress(fil.read_bytes())
        if hashlib.sha256(data).hexdigest() != meta.get("sha256"):
            raise LuftFel("Det sparade vindfältet stämmer inte med sin kontrollsumma.")
        acc, _extra = tolka_falt(jobb, nyckel, data)
        return acc, meta


def vindfalt_fran_klient(
    lager: Klientfaltlager,
    grid: Voxelgrid,
    inflode: Inflode,
    param: LbmParametrar,
) -> tuple[Vindfalt | None, str, LbmJobb]:
    """Vindfältet för en riktning ur lagret, eller `None` om det inte är räknat än.

    Returnerar också jobbets nyckel och jobbet (för den som ska lägga upp det).
    """
    kontrollera_klientkorning(inflode, param)
    jobb = forbered_lbm_jobb(grid, inflode, param)
    nyckel = jobbnyckel(jobb)
    if not lager.har_falt(nyckel):
        return None, nyckel, jobb
    acc, meta = lager.las_falt(jobb, nyckel)
    gpu_ra = meta.get("gpu")
    gpu: dict[str, Any] = gpu_ra if isinstance(gpu_ra, dict) else {}
    falt = vindfalt_ur_ackumulatorer(
        grid,
        inflode,
        param,
        jobb,
        acc,
        {
            "backend": BACKEND_KLIENT,
            "berakningsplats": BERAKNINGSPLATS_KLIENT,
            "gpu_adapter": str(
                gpu.get("description") or gpu.get("device") or gpu.get("vendor") or ""
            ),
            "klientfalt_nyckel": nyckel,
            "klientfalt_sha256": str(meta.get("sha256", "")),
            "inflodesturbulens": None,
        },
    )
    return falt, nyckel, jobb
