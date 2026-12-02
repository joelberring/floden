# ruff: noqa: E501
"""Kommunkonfiguration (`data/kommuner/<id>.toml`, kontrakt `floden-kommun/v1`).

En kommun är konfigurerad, inte kodad: vilka källor som finns, deras licenser, vilket koordinatsystem
kommunen publicerar i, testområden och beräkningsparametrar står i en TOML-fil. Fler kommuner läggs till
med en ny fil, utan kodändring. Filen valideras strikt (okända nycklar och fel typer ger ett tydligt
`KommunKonfigFel`), eftersom en felstavad nyckel annars bara skulle tystas ned.

Intern beräkning är alltid EPSG:3011 (`AGENTS.md`, `docs/BESLUT.md`); `intern_epsg` finns i filen för
att det ska synas, och något annat än 3011 nekas tills ett beslut om lokalt koordinatsystem per kommun
finns (öppen fråga i `STATUS.md`).
"""

from __future__ import annotations

import math
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gemensamt.koordinater import EPSG_INTERN, SWEREF99_ZONER

KONTRAKT = "floden-kommun/v1"
KOMMUNMAPP_REL = Path("data") / "kommuner"
_ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
_PRODUKTER = ("laser", "orto")
_BYGGNADSKALLOR = ("filpaket", "wfs", "lantmateriet", "lokal_fil")
_LOKAL_HOJD_FRAN = ("takkontur_z", "laser")
_HOJDKALLOR = ("filpaket", "lantmateriet")
_REPO_ROT = Path(__file__).resolve().parents[2]


class KommunKonfigFel(Exception):
    """Kommunfilen saknas eller är ogiltig. Texten säger vad som ska rättas."""


@dataclass(frozen=True)
class Testomrade:
    id: str
    namn: str
    beskrivning: str
    bbox: tuple[float, float, float, float]  # (e_min, n_min, e_max, n_max) i publicering_epsg
    motivering: str

    @property
    def sida_m(self) -> float:
        e0, n0, e1, n1 = self.bbox
        return max(e1 - e0, n1 - n0)


@dataclass(frozen=True)
class LantmaterietKonfig:
    produkter: tuple[str, ...]
    marginal_m: float
    kontext_m: float
    upplosning_m: float
    licens: str
    licens_anmarkning: str


@dataclass(frozen=True)
class LokalBaskartaKonfig:
    """`[byggnader.lokal]` för `kalla = "lokal_fil"`: byggnader ur en baskartefil som inte är öppna data."""

    lagerprofil: str        # id för data/lagerprofiler/<id>.toml
    epsg: int               # filens koordinatsystem (förval: publicering_epsg)
    hojd_fran: str          # "takkontur_z" (baskartans z minus mark) eller "laser" (Lantmäteriets laser)
    z_tillagg_m: float      # läggs till baskartans z för att få RH 2000 (0 = z antas redan vara RH 2000)
    lager_monster: str      # tomt = lagerprofilens grammatik; annars uttryck mot lagernamn


@dataclass(frozen=True)
class ByggnadsKonfig:
    kalla: str
    wfs_url: str
    tillatna_varddomaner: tuple[str, ...]
    lager: str
    lager_monster: str
    max_objekt: int
    licens: str
    licens_anmarkning: str
    falt: Mapping[str, tuple[str, ...]]
    lokal: LokalBaskartaKonfig | None = None


@dataclass(frozen=True)
class HojdKonfig:
    """Varifrån markhöjden kommer. `reserv_lantmateriet`: använd Lantmäteriets laser om kommunens fil fallerar och kontot har nyckel."""

    kalla: str
    reserv_lantmateriet: bool


@dataclass(frozen=True)
class VattenKonfig:
    """Vattenytor ur baskartans strandlinjer (`[filpaket.baskarta.vatten]`): kommunens höjdmodell innehåller
    ofta bottnen i kanaler och sjöar, så celler under strandlinjens nivå som når strandlinjen sätts till
    vattennivån (plan yta, markslag vatten)."""

    lager_monster: str      # lagernamn (uttryck), t.ex. "(?i)^hydrografi_l$"
    objekt_falt: str        # attribut som väljer strandlinjer, t.ex. "typ"
    objekt_monster: str     # uttryck mot objekt_falt, t.ex. "(?i)^strandlinje"
    marginal_m: float = 0.2      # cellen ska ligga minst så här mycket under strandlinjens nivå
    max_avstand_m: float = 2.0   # cellen (frön) ska ligga högst så här långt från en strandlinje
    barriar_monster: str = ""    # valfritt uttryck mot objekt_falt för kaj/strandbarriärer som hindrar läckage in på land


@dataclass(frozen=True)
class BroarKonfig:
    """Broar ur baskartan (`[filpaket.baskarta.broar]`) som öppnar kanaler och klassar recipienter."""

    lager_monster: str
    objekt_falt: str
    objekt_monster: str
    vatten_lager_monster: str = "(?i)^hydrografi_l$"
    vatten_objekt_monster: str = "(?i)^(strandlinje|kaj|bäck|dike)"
    vatten_avstand_m: float = 5.0
    min_bredd_m: float = 2.0
    max_spann_m: float = 60.0
    recipient_min_yta_m2: float = 2500.0
    huvudvattendrag_monster: str = "(?i)^bäck"
    huvudvattendrag_avstand_m: float = 35.0
    kaj_koppling_monster: str = "(?i)^kaj"


@dataclass(frozen=True)
class BrytlinjeRegel:
    """En regel under `[[filpaket.baskarta.brytlinjer]]` för 3D-brytlinjer (t.ex. kantsten, mur)."""

    lager_monster: str
    objekt_falt: str
    objekt_monster: str
    roll: str
    standard_m: float


@dataclass(frozen=True)
class GatorRegel:
    """En regel under `[[filpaket.baskarta.vektorbakgrund.gator]]` för vektorbakgrund (`gator.gpkg`)."""

    lager_monster: str
    objekt_falt: str
    objekt_monster: str
    kategori: str


@dataclass(frozen=True)
class TradKonfig:
    """Trädpunkter under `[filpaket.baskarta.vektorbakgrund.trad]` för valfri `vegetation.tif`."""

    lager_monster: str
    objekt_falt: str
    objekt_monster: str
    kronradie_m: float = 3.5
    antagen_hojd_m: float = 8.0


@dataclass(frozen=True)
class VektorbakgrundKonfig:
    """Valfritt `[filpaket.baskarta.vektorbakgrund]` för gatuvektorer och trädpunkter."""

    gator: tuple[GatorRegel, ...] = ()
    trad: TradKonfig | None = None


@dataclass(frozen=True)
class PaketKalla:
    """Ett eller flera ZIP-paket på kommunens öppna datasida."""

    urlar: tuple[str, ...]
    index_url: str          # HTML-sida vars .zip-länkar används när `urlar` är tom ("" = ingen)
    epsg: int
    lager_monster: str      # bara baskartan: lagernamn (uttryck), t.ex. "(?i)^tak$"
    licens: str
    licens_anmarkning: str
    objekt_falt: str = ""   # bara baskartan (GeoPackage/Shapefile): attribut som väljer objekt, t.ex. "typ"
    objekt_monster: str = ""  # uttryck mot objekt_falt, t.ex. "(?i)^tak"; tomt = alla objekt i lagret
    vatten: VattenKonfig | None = None  # bara baskartan: strandlinjer som vattenytor (valfritt)
    broar: BroarKonfig | None = None    # bara baskartan: vattenkorsande broar & recipienter (valfritt)
    brytlinjer: tuple[BrytlinjeRegel, ...] = ()  # bara baskartan: 3D-brytlinjer (kantsten, mur)
    vektorbakgrund: VektorbakgrundKonfig | None = None  # bara baskartan: gator & träd


@dataclass(frozen=True)
class VmiFilpaketKonfig:
    """Valfritt `[filpaket.vmi]` för Naturvårdsverkets läns-ZIP (VMI, CC0)."""

    vmi_lan: str
    filnamn: str = ""
    licens: str = "CC0-1.0"
    licens_anmarkning: str = "Naturvårdsverket, Våtmarksinventeringen (VMI, 1981–2005, CC0)."


@dataclass(frozen=True)
class FilpaketKonfig:
    tillatna_varddomaner: tuple[str, ...]
    max_gib: float
    baskarta: PaketKalla | None
    hojdmodell: PaketKalla | None
    nmd: PaketKalla | None = None
    vmi: VmiFilpaketKonfig | None = None


@dataclass(frozen=True)
class BaskartaKonfig:
    lager: tuple[str, ...]
    licens: str


@dataclass(frozen=True)
class GeografiDef:
    id: str
    namn: str
    omrade: str
    tillrinning_cell_m: float
    max_buffert_m: float


@dataclass(frozen=True)
class EkologiForval:
    """`[ekologi]`: kommunens förval av habitatnätverk (K47, `data/ekologi/natverk/*.toml`).

    Nätverks-id kontrolleras mot nätverksfilerna i `ekologi.natverk.kommunforval`, inte här
    (kommunkonfigurationen känner inte till ekologimodulen).
    """

    forval_server: tuple[str, ...]      # NMD-nätverk som går att köra på servern med öppen data
    forval_lokalt: tuple[str, ...]      # kommunspecifika nätverk (stadens egen biotopdatabas): bara lokalt
    kvalitetskallor: Mapping[str, str]  # servernätverk -> lokal kvalitetskälla (visas, räknas inte)
    anmarkning: str


@dataclass(frozen=True)
class LuftKonfig:
    """Valfritt `[luft]`-avsnitt: underlag och parametrar för luftanalyser i geografiprojekt.

    `bakgrund_ug_m3` har inget förval (`None` = utelämnad): enligt `AGENTS.md` gissas aldrig
    bakgrundshalt, så `luft.mkn` skrivs bara i `luft.toml` när en explicit bakgrund finns angiven.
    """

    vader_fil: str
    vagar_fil: str = ""
    bakgrund_ug_m3: float | None = None
    bakgrund_kalla: str = ""
    dx_m: float = 4.0
    riktningar: int = 4
    genomstromningar: float = 2.0
    kriterium: str = "nen8100"
    amne: str = "PM10"
    utvardering_hojd_m: float = 2.0
    buffert_uppstroms_m: float = 80.0
    buffert_nedstroms_m: float = 160.0
    buffert_sidor_m: float = 60.0
    omsampling: str = "medel"
    vegetation: bool = False


@dataclass(frozen=True)
class TrafikKonfig:
    """Valfritt `[trafik]`-avsnitt: öppen kommunal lokalgatstrafik (t.ex. ÅMVD-CSV + `gator.gpkg`)."""

    referens_csv: str
    kalla: str = ""
    kalla_url: str = ""
    licens: str = "CC0-1.0"
    anmarkning: str = ""


@dataclass(frozen=True)
class KommunKonfig:
    id: str
    namn: str
    publicering_epsg: int
    standard_omrade: str
    omraden: Mapping[str, Testomrade]
    lantmateriet: LantmaterietKonfig
    byggnader: ByggnadsKonfig
    baskarta: BaskartaKonfig
    hojd: HojdKonfig
    filpaket: FilpaketKonfig | None
    dagsljus: Mapping[str, Any]
    skyfall: Mapping[str, Any]
    geografier: Mapping[str, GeografiDef]
    fil: Path = field(default=Path("."), compare=False)
    ekologi: EkologiForval | None = None
    luft: LuftKonfig | None = None
    trafik: TrafikKonfig | None = None

    def omrade(self, omrade_id: str | None) -> Testomrade:
        valt = omrade_id or self.standard_omrade
        if valt not in self.omraden:
            raise KommunKonfigFel(
                f"Okänt område '{valt}' i {self.id}. Tillgängliga: "
                f"{', '.join(sorted(self.omraden))}."
            )
        return self.omraden[valt]


# ---------------------------------------------------------------------------------- tolkning


def _tabell(d: Mapping[str, Any], namn: str, tillatna: Sequence[str]) -> Mapping[str, Any]:
    t = d.get(namn)
    if not isinstance(t, Mapping):
        raise KommunKonfigFel(f"Avsnittet [{namn}] saknas i kommunfilen.")
    return _stram(t, f"[{namn}]", tillatna)


def _stram(t: Mapping[str, Any], var: str, tillatna: Sequence[str]) -> Mapping[str, Any]:
    okanda = sorted(set(t) - set(tillatna))
    if okanda:
        raise KommunKonfigFel(f"{var}: okända nycklar {okanda}. Tillåtna: {sorted(tillatna)}.")
    return t


def _text(t: Mapping[str, Any], nyckel: str, var: str, *, tom_ok: bool = False) -> str:
    v = t.get(nyckel)
    if not isinstance(v, str) or (not tom_ok and not v.strip()):
        raise KommunKonfigFel(f"{var}: '{nyckel}' ska vara en text{'' if tom_ok else ' (inte tom)'}.")
    return v.strip()


def _tal(t: Mapping[str, Any], nyckel: str, var: str, *, minst: float = 0.0) -> float:
    v = t.get(nyckel)
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(float(v)):
        raise KommunKonfigFel(f"{var}: '{nyckel}' ska vara ett tal.")
    if float(v) < minst:
        raise KommunKonfigFel(f"{var}: '{nyckel}' ska vara minst {minst:g}, fick {v}.")
    return float(v)


def _textlista(t: Mapping[str, Any], nyckel: str, var: str) -> tuple[str, ...]:
    v = t.get(nyckel)
    if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
        raise KommunKonfigFel(f"{var}: '{nyckel}' ska vara en lista med texter.")
    return tuple(x.strip() for x in v)


_NATVERK_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,59}$")


def _natverkslista(t: Mapping[str, Any], nyckel: str, var: str) -> tuple[str, ...]:
    v = t.get(nyckel, [])
    if not isinstance(v, list) or not all(isinstance(x, str) and _NATVERK_ID_RE.match(x) for x in v):
        raise KommunKonfigFel(f"{var}: '{nyckel}' ska vara en lista med nätverks-id (a-z, 0-9, bindestreck).")
    if len(set(v)) != len(v):
        raise KommunKonfigFel(f"{var}: '{nyckel}' nämner samma nätverk flera gånger.")
    return tuple(v)


def _tolka_ekologi(e: Any) -> EkologiForval | None:
    """Valfritt avsnitt `[ekologi]`. Saknas det har kommunen inget förval (inte ett fel)."""
    if e is None:
        return None
    var = "[ekologi]"
    if not isinstance(e, Mapping):
        raise KommunKonfigFel(f"{var} ska vara ett avsnitt.")
    _stram(e, var, ("forval_server", "forval_lokalt", "kvalitetskallor", "anmarkning"))
    server = _natverkslista(e, "forval_server", var)
    lokalt = _natverkslista(e, "forval_lokalt", var)
    if not server and not lokalt:
        raise KommunKonfigFel(f"{var}: minst ett nätverk krävs i forval_server eller forval_lokalt.")
    dubbla = sorted(set(server) & set(lokalt))
    if dubbla:
        raise KommunKonfigFel(f"{var}: {dubbla} står i både forval_server och forval_lokalt.")
    kv = e.get("kvalitetskallor", {})
    if not isinstance(kv, Mapping) or not all(
        isinstance(a, str) and isinstance(b, str) and _NATVERK_ID_RE.match(a) and _NATVERK_ID_RE.match(b)
        for a, b in kv.items()
    ):
        raise KommunKonfigFel(f"{var}.kvalitetskallor ska vara nätverks-id till nätverks-id.")
    okanda = sorted(set(kv) - set(server))
    if okanda:
        raise KommunKonfigFel(f"{var}.kvalitetskallor: {okanda} finns inte i forval_server.")
    return EkologiForval(server, lokalt, dict(kv), _text(e, "anmarkning", var, tom_ok=True) if "anmarkning" in e else "")


def _tolka_luft(raw: Any) -> LuftKonfig | None:
    """Valfritt avsnitt `[luft]`. Saknas det skapas ingen `luft.toml` i projektet."""
    if raw is None:
        return None
    var = "[luft]"
    if not isinstance(raw, Mapping):
        raise KommunKonfigFel(f"{var} ska vara ett avsnitt.")
    _stram(
        raw,
        var,
        (
            "vader_fil",
            "vagar_fil",
            "bakgrund_ug_m3",
            "bakgrund_kalla",
            "dx_m",
            "riktningar",
            "genomstromningar",
            "kriterium",
            "amne",
            "utvardering_hojd_m",
            "buffert_uppstroms_m",
            "buffert_nedstroms_m",
            "buffert_sidor_m",
            "omsampling",
            "vegetation",
        ),
    )
    vader_fil = _text(raw, "vader_fil", var)
    vagar_fil = _text(raw, "vagar_fil", var, tom_ok=True) if "vagar_fil" in raw else ""
    bakgrund_ug_m3: float | None = None
    if "bakgrund_ug_m3" in raw:
        bakgrund_ug_m3 = _tal(raw, "bakgrund_ug_m3", var, minst=0.0)
        if not vagar_fil:
            raise KommunKonfigFel(
                f"{var}: 'bakgrund_ug_m3' för luft.mkn kräver även 'vagar_fil' (för luft.halt)."
            )
    bakgrund_kalla = (
        _text(raw, "bakgrund_kalla", var, tom_ok=True) if "bakgrund_kalla" in raw else ""
    )
    dx_m = _tal(raw, "dx_m", var, minst=0.25) if "dx_m" in raw else 4.0
    rikt = raw.get("riktningar", 4)
    if isinstance(rikt, bool) or not isinstance(rikt, int) or not 1 <= rikt <= 72:
        raise KommunKonfigFel(f"{var}: 'riktningar' ska vara ett heltal 1-72, fick {rikt!r}.")
    genom = _tal(raw, "genomstromningar", var, minst=0.0) if "genomstromningar" in raw else 2.0
    if genom <= 0.0:
        raise KommunKonfigFel(f"{var}: 'genomstromningar' ska vara > 0.")
    kriterium = _text(raw, "kriterium", var) if "kriterium" in raw else "nen8100"
    if kriterium not in ("nen8100", "lawson-lddc"):
        raise KommunKonfigFel(
            f"{var}: 'kriterium' ska vara 'nen8100' eller 'lawson-lddc', fick {kriterium!r}."
        )
    amne = _text(raw, "amne", var) if "amne" in raw else "PM10"
    utv_h = _tal(raw, "utvardering_hojd_m", var, minst=0.0) if "utvardering_hojd_m" in raw else 2.0
    if utv_h <= 0.0:
        raise KommunKonfigFel(f"{var}: 'utvardering_hojd_m' ska vara > 0.")
    oms = _text(raw, "omsampling", var) if "omsampling" in raw else "medel"
    if oms not in ("medel", "max"):
        raise KommunKonfigFel(f"{var}: 'omsampling' ska vara 'medel' eller 'max', fick {oms!r}.")
    veg = raw.get("vegetation", False)
    if not isinstance(veg, bool):
        raise KommunKonfigFel(f"{var}: 'vegetation' ska vara true eller false.")
    return LuftKonfig(
        vader_fil=vader_fil,
        vagar_fil=vagar_fil,
        bakgrund_ug_m3=bakgrund_ug_m3,
        bakgrund_kalla=bakgrund_kalla,
        dx_m=dx_m,
        riktningar=int(rikt),
        genomstromningar=genom,
        kriterium=kriterium,
        amne=amne,
        utvardering_hojd_m=utv_h,
        buffert_uppstroms_m=(
            _tal(raw, "buffert_uppstroms_m", var, minst=0.0)
            if "buffert_uppstroms_m" in raw
            else 80.0
        ),
        buffert_nedstroms_m=(
            _tal(raw, "buffert_nedstroms_m", var, minst=0.0)
            if "buffert_nedstroms_m" in raw
            else 160.0
        ),
        buffert_sidor_m=(
            _tal(raw, "buffert_sidor_m", var, minst=0.0) if "buffert_sidor_m" in raw else 60.0
        ),
        omsampling=oms,
        vegetation=veg,
    )


def _tolka_trafik(raw: Any) -> TrafikKonfig | None:
    """Valfritt avsnitt `[trafik]` för öppen kommunal lokalgatstrafik (t.ex. ÅMVD-CSV)."""
    if raw is None:
        return None
    var = "[trafik]"
    if not isinstance(raw, Mapping):
        raise KommunKonfigFel(f"{var} ska vara ett avsnitt.")
    _stram(raw, var, ("referens_csv", "kalla", "kalla_url", "licens", "anmarkning"))
    return TrafikKonfig(
        referens_csv=_text(raw, "referens_csv", var),
        kalla=_text(raw, "kalla", var, tom_ok=True) if "kalla" in raw else "",
        kalla_url=_text(raw, "kalla_url", var, tom_ok=True) if "kalla_url" in raw else "",
        licens=_text(raw, "licens", var) if "licens" in raw else "CC0-1.0",
        anmarkning=_text(raw, "anmarkning", var, tom_ok=True) if "anmarkning" in raw else "",
    )


def tolka_kommun(data: Mapping[str, Any], fil: Path = Path(".")) -> KommunKonfig:
    """Validerar en inläst kommunfil. Se `data/kommuner/goteborg.toml` för formatet."""
    _stram(
        data,
        "kommunfilen",
        (
            "kontrakt", "id", "namn", "publicering_epsg", "intern_epsg", "standard_omrade",
            "omraden", "geografier", "lantmateriet", "hojd", "filpaket", "byggnader", "baskarta", "dagsljus", "skyfall",
            "ekologi", "luft", "trafik",
        ),
    )  # fmt: skip
    if data.get("kontrakt") != KONTRAKT:
        raise KommunKonfigFel(f"kontrakt ska vara '{KONTRAKT}', fick {data.get('kontrakt')!r}.")
    kid = _text(data, "id", "kommunfilen")
    if not _ID_RE.match(kid):
        raise KommunKonfigFel(f"id '{kid}' ska vara små bokstäver, siffror och bindestreck.")
    epsg = data.get("publicering_epsg")
    if isinstance(epsg, bool) or not isinstance(epsg, int) or epsg not in SWEREF99_ZONER:
        raise KommunKonfigFel(
            f"publicering_epsg ska vara en SWEREF 99-zon (EPSG:3006-3018), fick {epsg!r}."
        )
    intern = data.get("intern_epsg", EPSG_INTERN)
    if intern != EPSG_INTERN:
        raise KommunKonfigFel(
            f"intern_epsg ska vara {EPSG_INTERN}: Floden räknar internt i EPSG:3011 (AGENTS.md). "
            "Lokalt koordinatsystem per kommun är en öppen fråga (STATUS.md), inte ett val här."
        )

    raa = data.get("omraden")
    if not isinstance(raa, Mapping) or not raa:
        raise KommunKonfigFel("Avsnittet [omraden.<id>] saknas: minst ett testområde krävs.")
    omraden: dict[str, Testomrade] = {}
    for oid, post in raa.items():
        var = f"[omraden.{oid}]"
        if not isinstance(post, Mapping) or not _ID_RE.match(str(oid)):
            raise KommunKonfigFel(f"{var}: ogiltigt område-id (små bokstäver, siffror, bindestreck).")
        _stram(post, var, ("namn", "beskrivning", "bbox", "motivering"))
        bb = post.get("bbox")
        if (
            not isinstance(bb, list)
            or len(bb) != 4
            or not all(isinstance(x, int | float) and not isinstance(x, bool) for x in bb)
        ):
            raise KommunKonfigFel(f"{var}: 'bbox' ska vara [e_min, n_min, e_max, n_max].")
        e0, n0, e1, n1 = (float(x) for x in bb)
        if not (e0 < e1 and n0 < n1):
            raise KommunKonfigFel(f"{var}: 'bbox' har min större än eller lika med max.")
        sida = max(e1 - e0, n1 - n0)
        if not 50.0 <= sida <= 50000.0:
            raise KommunKonfigFel(
                f"{var}: längsta sidan är {sida:g} m. Områden i kommunfilen tillåter 50-50000 m."
            )
        omraden[str(oid)] = Testomrade(
            id=str(oid),
            namn=_text(post, "namn", var),
            beskrivning=_text(post, "beskrivning", var),
            bbox=(e0, n0, e1, n1),
            motivering=_text(post, "motivering", var),
        )
    standard = _text(data, "standard_omrade", "kommunfilen")
    if standard not in omraden:
        raise KommunKonfigFel(f"standard_omrade '{standard}' finns inte under [omraden].")

    geos: dict[str, GeografiDef] = {}
    for gid, post in (data.get("geografier") or {}).items():
        var = f"[geografier.{gid}]"
        if not isinstance(post, Mapping) or not _ID_RE.match(str(gid)):
            raise KommunKonfigFel(f"{var}: ogiltigt geografi-id.")
        _stram(post, var, ("namn", "omrade", "tillrinning_cell_m", "max_buffert_m"))
        if _text(post, "omrade", var) not in omraden:
            raise KommunKonfigFel(f"{var}: området '{post.get('omrade')}' finns inte under [omraden].")
        geos[str(gid)] = GeografiDef(
            id=str(gid),
            namn=_text(post, "namn", var),
            omrade=_text(post, "omrade", var),
            tillrinning_cell_m=_tal(post, "tillrinning_cell_m", var, minst=1.0),
            max_buffert_m=_tal(post, "max_buffert_m", var, minst=100.0),
        )

    lm = _tabell(
        data, "lantmateriet",
        ("produkter", "marginal_m", "kontext_m", "upplosning_m", "licens", "licens_anmarkning"),
    )  # fmt: skip
    produkter = _textlista(lm, "produkter", "[lantmateriet]")
    if not produkter or any(p not in _PRODUKTER for p in produkter):
        raise KommunKonfigFel(f"[lantmateriet]: 'produkter' ska vara delmängd av {_PRODUKTER}.")

    hj = data.get("hojd", {})
    if not isinstance(hj, Mapping):
        raise KommunKonfigFel("[hojd] ska vara en tabell.")
    _stram(hj, "[hojd]", ("kalla", "reserv_lantmateriet"))
    hojd_kalla = _text(hj, "kalla", "[hojd]") if "kalla" in hj else "lantmateriet"
    if hojd_kalla not in _HOJDKALLOR:
        raise KommunKonfigFel(f"[hojd]: 'kalla' ska vara en av {_HOJDKALLOR}.")
    reserv = hj.get("reserv_lantmateriet", False)
    if not isinstance(reserv, bool):
        raise KommunKonfigFel("[hojd]: 'reserv_lantmateriet' ska vara true eller false.")
    if "laser" not in produkter and (hojd_kalla == "lantmateriet" or reserv):
        raise KommunKonfigFel("[lantmateriet]: 'laser' krävs när höjden hämtas från Lantmäteriet (kalla eller reserv).")

    fp_raa = data.get("filpaket")
    filpaket: FilpaketKonfig | None = None
    if fp_raa is not None:
        if not isinstance(fp_raa, Mapping):
            raise KommunKonfigFel("[filpaket] ska vara en tabell.")
        _stram(fp_raa, "[filpaket]", ("tillatna_varddomaner", "max_gib", "baskarta", "hojdmodell", "nmd", "vmi"))
        fdom = _textlista(fp_raa, "tillatna_varddomaner", "[filpaket]")
        if not fdom:
            raise KommunKonfigFel("[filpaket]: 'tillatna_varddomaner' får inte vara tom.")

        def _paket(namn: str, med_lager: bool) -> PaketKalla | None:
            t = fp_raa.get(namn)
            if t is None:
                return None
            var = f"[filpaket.{namn}]"
            if not isinstance(t, Mapping):
                raise KommunKonfigFel(f"{var} ska vara en tabell.")
            _stram(
                t, var,
                (
                    "urlar", "index_url", "epsg", "lager_monster", "licens", "licens_anmarkning", "objekt_falt",
                    "objekt_monster", *(("vatten", "broar", "brytlinjer", "vektorbakgrund") if med_lager else ()),
                ),
            )  # fmt: skip
            urlar = _textlista(t, "urlar", var)
            index_url = _text(t, "index_url", var, tom_ok=True)
            if not urlar and not index_url:
                raise KommunKonfigFel(f"{var}: ange 'urlar' eller 'index_url'.")
            monster_p = _text(t, "lager_monster", var, tom_ok=not med_lager) if med_lager else ""
            if med_lager:
                try:
                    re.compile(monster_p)
                except re.error as exc:
                    raise KommunKonfigFel(f"{var}: 'lager_monster' är inte ett giltigt uttryck: {exc}") from exc
            objekt_falt = _text(t, "objekt_falt", var, tom_ok=True) if "objekt_falt" in t else ""
            objekt_monster = _text(t, "objekt_monster", var, tom_ok=True) if "objekt_monster" in t else ""
            if bool(objekt_falt) != bool(objekt_monster):
                raise KommunKonfigFel(f"{var}: ange både 'objekt_falt' och 'objekt_monster', eller ingen av dem.")
            if objekt_monster:
                try:
                    re.compile(objekt_monster)
                except re.error as exc:
                    raise KommunKonfigFel(f"{var}: 'objekt_monster' är inte ett giltigt uttryck: {exc}") from exc
            vatten: VattenKonfig | None = None
            if med_lager and t.get("vatten") is not None:
                vt = t["vatten"]
                vvar = f"{var}.vatten"
                if not isinstance(vt, Mapping):
                    raise KommunKonfigFel(f"{vvar} ska vara en tabell.")
                _stram(
                    vt, vvar,
                    ("lager_monster", "objekt_falt", "objekt_monster", "marginal_m", "max_avstand_m", "barriar_monster"),
                )
                vm = {k: _text(vt, k, vvar) for k in ("lager_monster", "objekt_falt", "objekt_monster")}
                for k in ("lager_monster", "objekt_monster"):
                    try:
                        re.compile(vm[k])
                    except re.error as exc:
                        raise KommunKonfigFel(f"{vvar}: '{k}' är inte ett giltigt uttryck: {exc}") from exc
                barriar_m = _text(vt, "barriar_monster", vvar, tom_ok=True) if "barriar_monster" in vt else ""
                if barriar_m:
                    try:
                        re.compile(barriar_m)
                    except re.error as exc:
                        raise KommunKonfigFel(f"{vvar}: 'barriar_monster' är inte ett giltigt uttryck: {exc}") from exc
                vatten = VattenKonfig(
                    **vm,
                    marginal_m=_tal(vt, "marginal_m", vvar) if "marginal_m" in vt else 0.2,
                    max_avstand_m=_tal(vt, "max_avstand_m", vvar, minst=0.1) if "max_avstand_m" in vt else 2.0,
                    barriar_monster=barriar_m,
                )  # fmt: skip
            broar: BroarKonfig | None = None
            if med_lager and t.get("broar") is not None:
                bt = t["broar"]
                brvar = f"{var}.broar"
                if not isinstance(bt, Mapping):
                    raise KommunKonfigFel(f"{brvar} ska vara en tabell.")
                _stram(
                    bt, brvar,
                    (
                        "lager_monster", "objekt_falt", "objekt_monster",
                        "vatten_lager_monster", "vatten_objekt_monster",
                        "vatten_avstand_m", "min_bredd_m", "max_spann_m",
                        "recipient_min_yta_m2", "huvudvattendrag_monster",
                        "huvudvattendrag_avstand_m", "kaj_koppling_monster",
                    ),
                )
                bm = {k: _text(bt, k, brvar) for k in ("lager_monster", "objekt_falt", "objekt_monster")}
                vlm = _text(bt, "vatten_lager_monster", brvar) if "vatten_lager_monster" in bt else "(?i)^hydrografi_l$"
                vom = _text(bt, "vatten_objekt_monster", brvar) if "vatten_objekt_monster" in bt else "(?i)^(strandlinje|kaj|bäck|dike)"
                hvm = _text(bt, "huvudvattendrag_monster", brvar, tom_ok=True) if "huvudvattendrag_monster" in bt else "(?i)^bäck"
                kkm = _text(bt, "kaj_koppling_monster", brvar, tom_ok=True) if "kaj_koppling_monster" in bt else "(?i)^kaj"
                for k, expr in (
                    ("lager_monster", bm["lager_monster"]),
                    ("objekt_monster", bm["objekt_monster"]),
                    ("vatten_lager_monster", vlm),
                    ("vatten_objekt_monster", vom),
                    *((("huvudvattendrag_monster", hvm),) if hvm else ()),
                    *((("kaj_koppling_monster", kkm),) if kkm else ()),
                ):
                    try:
                        re.compile(expr)
                    except re.error as exc:
                        raise KommunKonfigFel(f"{brvar}: '{k}' är inte ett giltigt uttryck: {exc}") from exc
                broar = BroarKonfig(
                    **bm,
                    vatten_lager_monster=vlm,
                    vatten_objekt_monster=vom,
                    vatten_avstand_m=_tal(bt, "vatten_avstand_m", brvar, minst=0.0) if "vatten_avstand_m" in bt else 5.0,
                    min_bredd_m=_tal(bt, "min_bredd_m", brvar, minst=0.1) if "min_bredd_m" in bt else 2.0,
                    max_spann_m=_tal(bt, "max_spann_m", brvar, minst=0.5) if "max_spann_m" in bt else 60.0,
                    recipient_min_yta_m2=(
                        _tal(bt, "recipient_min_yta_m2", brvar, minst=0.0)
                        if "recipient_min_yta_m2" in bt
                        else 2500.0
                    ),
                    huvudvattendrag_monster=hvm,
                    huvudvattendrag_avstand_m=(
                        _tal(bt, "huvudvattendrag_avstand_m", brvar, minst=0.0)
                        if "huvudvattendrag_avstand_m" in bt
                        else 35.0
                    ),
                    kaj_koppling_monster=kkm,
                )  # fmt: skip
            brytlinjer_regler: list[BrytlinjeRegel] = []
            if med_lager and t.get("brytlinjer") is not None:
                bl_raa = t["brytlinjer"]
                bvar = f"{var}.brytlinjer"
                if not isinstance(bl_raa, list):
                    raise KommunKonfigFel(f"{bvar} ska vara en lista av tabeller ([[{bvar}]]).")
                for i, br in enumerate(bl_raa):
                    ivar = f"{bvar}[{i}]"
                    if not isinstance(br, Mapping):
                        raise KommunKonfigFel(f"{ivar} ska vara en tabell.")
                    _stram(br, ivar, ("lager_monster", "objekt_falt", "objekt_monster", "roll", "standard_m"))
                    lm_s = _text(br, "lager_monster", ivar)
                    of_s = _text(br, "objekt_falt", ivar)
                    om_s = _text(br, "objekt_monster", ivar)
                    for k, expr in (("lager_monster", lm_s), ("objekt_monster", om_s)):
                        try:
                            re.compile(expr)
                        except re.error as exc:
                            raise KommunKonfigFel(f"{ivar}: '{k}' är inte ett giltigt uttryck: {exc}") from exc
                    roll_s = _text(br, "roll", ivar)
                    std_m = _tal(br, "standard_m", ivar, minst=0.0)
                    brytlinjer_regler.append(
                        BrytlinjeRegel(
                            lager_monster=lm_s,
                            objekt_falt=of_s,
                            objekt_monster=om_s,
                            roll=roll_s,
                            standard_m=std_m,
                        )
                    )
            vektorbakgrund: VektorbakgrundKonfig | None = None
            if med_lager and t.get("vektorbakgrund") is not None:
                vb = t["vektorbakgrund"]
                vbvar = f"{var}.vektorbakgrund"
                if not isinstance(vb, Mapping):
                    raise KommunKonfigFel(f"{vbvar} ska vara en tabell.")
                _stram(vb, vbvar, ("gator", "trad"))
                gator_regler: list[GatorRegel] = []
                if vb.get("gator") is not None:
                    g_raa = vb["gator"]
                    if not isinstance(g_raa, list):
                        raise KommunKonfigFel(f"{vbvar}.gator ska vara en lista av tabeller.")
                    for i, gr in enumerate(g_raa):
                        gvar = f"{vbvar}.gator[{i}]"
                        if not isinstance(gr, Mapping):
                            raise KommunKonfigFel(f"{gvar} ska vara en tabell.")
                        _stram(gr, gvar, ("lager_monster", "objekt_falt", "objekt_monster", "kategori"))
                        lm_s = _text(gr, "lager_monster", gvar)
                        of_s = _text(gr, "objekt_falt", gvar)
                        om_s = _text(gr, "objekt_monster", gvar)
                        for k, expr in (("lager_monster", lm_s), ("objekt_monster", om_s)):
                            try:
                                re.compile(expr)
                            except re.error as exc:
                                raise KommunKonfigFel(f"{gvar}: '{k}' är inte ett giltigt uttryck: {exc}") from exc
                        gator_regler.append(
                            GatorRegel(
                                lager_monster=lm_s,
                                objekt_falt=of_s,
                                objekt_monster=om_s,
                                kategori=_text(gr, "kategori", gvar),
                            )
                        )
                trad_konfig: TradKonfig | None = None
                if vb.get("trad") is not None:
                    tr_raa = vb["trad"]
                    tvar = f"{vbvar}.trad"
                    if not isinstance(tr_raa, Mapping):
                        raise KommunKonfigFel(f"{tvar} ska vara en tabell.")
                    _stram(
                        tr_raa, tvar,
                        ("lager_monster", "objekt_falt", "objekt_monster", "kronradie_m", "antagen_hojd_m"),
                    )
                    lm_s = _text(tr_raa, "lager_monster", tvar)
                    of_s = _text(tr_raa, "objekt_falt", tvar)
                    om_s = _text(tr_raa, "objekt_monster", tvar)
                    for k, expr in (("lager_monster", lm_s), ("objekt_monster", om_s)):
                        try:
                            re.compile(expr)
                        except re.error as exc:
                            raise KommunKonfigFel(f"{tvar}: '{k}' är inte ett giltigt uttryck: {exc}") from exc
                    trad_konfig = TradKonfig(
                        lager_monster=lm_s,
                        objekt_falt=of_s,
                        objekt_monster=om_s,
                        kronradie_m=_tal(tr_raa, "kronradie_m", tvar, minst=0.5) if "kronradie_m" in tr_raa else 3.5,
                        antagen_hojd_m=_tal(tr_raa, "antagen_hojd_m", tvar, minst=0.5) if "antagen_hojd_m" in tr_raa else 8.0,
                    )
                vektorbakgrund = VektorbakgrundKonfig(gator=tuple(gator_regler), trad=trad_konfig)
            return PaketKalla(
                urlar=urlar, index_url=index_url, epsg=int(_tal(t, "epsg", var, minst=1.0)),
                lager_monster=monster_p, licens=_text(t, "licens", var),
                licens_anmarkning=_text(t, "licens_anmarkning", var),
                objekt_falt=objekt_falt, objekt_monster=objekt_monster, vatten=vatten, broar=broar,
                brytlinjer=tuple(brytlinjer_regler), vektorbakgrund=vektorbakgrund,
            )  # fmt: skip

        vmi_paket: VmiFilpaketKonfig | None = None
        if fp_raa.get("vmi") is not None:
            vt = fp_raa["vmi"]
            vvar = "[filpaket.vmi]"
            if not isinstance(vt, Mapping):
                raise KommunKonfigFel(f"{vvar} ska vara en tabell.")
            _stram(vt, vvar, ("vmi_lan", "filnamn", "licens", "licens_anmarkning"))
            vmi_lan_val = _text(vt, "vmi_lan", vvar)
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", vmi_lan_val):
                raise KommunKonfigFel(
                    f"{vvar}: ogiltigt 'vmi_lan' {vmi_lan_val!r} (tillåtet: bokstäver, siffror, _, -)."
                )
            vmi_paket = VmiFilpaketKonfig(
                vmi_lan=vmi_lan_val,
                filnamn=_text(vt, "filnamn", vvar, tom_ok=True) if "filnamn" in vt else "",
                licens=_text(vt, "licens", vvar) if "licens" in vt else "CC0-1.0",
                licens_anmarkning=(
                    _text(vt, "licens_anmarkning", vvar)
                    if "licens_anmarkning" in vt
                    else "Naturvårdsverket, Våtmarksinventeringen (VMI, 1981–2005, CC0)."
                ),
            )

        filpaket = FilpaketKonfig(
            tillatna_varddomaner=fdom,
            max_gib=_tal(fp_raa, "max_gib", "[filpaket]", minst=0.1),
            baskarta=_paket("baskarta", True),
            hojdmodell=_paket("hojdmodell", False),
            nmd=_paket("nmd", False),
            vmi=vmi_paket,
        )

    by = _tabell(
        data, "byggnader",
        (
            "kalla", "wfs_url", "tillatna_varddomaner", "lager", "lager_monster", "max_objekt",
            "licens", "licens_anmarkning", "falt", "lokal",
        ),
    )  # fmt: skip
    if (by.get("kalla") == "filpaket" and (filpaket is None or filpaket.baskarta is None)) or (
        hojd_kalla == "filpaket" and (filpaket is None or filpaket.hojdmodell is None)
    ):
        raise KommunKonfigFel("[byggnader]/[hojd] med kalla = filpaket kräver [filpaket.baskarta] resp. [filpaket.hojdmodell].")
    kalla = _text(by, "kalla", "[byggnader]")
    if kalla not in _BYGGNADSKALLOR:
        raise KommunKonfigFel(f"[byggnader]: 'kalla' ska vara en av {_BYGGNADSKALLOR}.")
    falt_raa = by.get("falt", {})
    if not isinstance(falt_raa, Mapping):
        raise KommunKonfigFel("[byggnader.falt] ska vara en tabell.")
    falt = {str(k): _textlista(falt_raa, str(k), "[byggnader.falt]") for k in falt_raa}
    monster = _text(by, "lager_monster", "[byggnader]")
    try:
        re.compile(monster)
    except re.error as exc:
        raise KommunKonfigFel(f"[byggnader]: 'lager_monster' är inte ett giltigt uttryck: {exc}") from exc
    wfs_url = _text(by, "wfs_url", "[byggnader]", tom_ok=True)
    domaner = _textlista(by, "tillatna_varddomaner", "[byggnader]")
    if kalla == "wfs" and not (wfs_url and domaner):
        raise KommunKonfigFel("[byggnader]: 'wfs_url' och 'tillatna_varddomaner' krävs för kalla = wfs.")

    lokal: LokalBaskartaKonfig | None = None
    if kalla == "lokal_fil":
        lr = by.get("lokal")
        if not isinstance(lr, Mapping):
            raise KommunKonfigFel("[byggnader.lokal] krävs för kalla = lokal_fil.")
        _stram(lr, "[byggnader.lokal]", ("lagerprofil", "epsg", "hojd_fran", "z_tillagg_m", "lager_monster"))
        profil = _text(lr, "lagerprofil", "[byggnader.lokal]")
        if not _ID_RE.match(profil.replace("_", "-")):
            raise KommunKonfigFel("[byggnader.lokal]: 'lagerprofil' är ett id (namnet på data/lagerprofiler/<id>.toml).")
        hf = _text(lr, "hojd_fran", "[byggnader.lokal]") if "hojd_fran" in lr else "takkontur_z"
        if hf not in _LOKAL_HOJD_FRAN:
            raise KommunKonfigFel(f"[byggnader.lokal]: 'hojd_fran' ska vara en av {_LOKAL_HOJD_FRAN}.")
        lepsg = lr.get("epsg", epsg)
        if isinstance(lepsg, bool) or not isinstance(lepsg, int) or lepsg not in SWEREF99_ZONER:
            raise KommunKonfigFel("[byggnader.lokal]: 'epsg' ska vara en SWEREF 99-zon (EPSG:3006-3018).")
        lmon = _text(lr, "lager_monster", "[byggnader.lokal]", tom_ok=True) if "lager_monster" in lr else ""
        if lmon:
            try:
                re.compile(lmon)
            except re.error as exc:
                raise KommunKonfigFel(f"[byggnader.lokal]: 'lager_monster' är inte ett giltigt uttryck: {exc}") from exc
        lokal = LokalBaskartaKonfig(
            lagerprofil=profil, epsg=int(lepsg), hojd_fran=hf,
            z_tillagg_m=_tal(lr, "z_tillagg_m", "[byggnader.lokal]", minst=-50.0) if "z_tillagg_m" in lr else 0.0,
            lager_monster=lmon,
        )  # fmt: skip
        if by.get("licens") != "intern":
            raise KommunKonfigFel("[byggnader]: kalla = lokal_fil är inte öppna data: licens ska vara \"intern\".")
    elif "lokal" in by:
        raise KommunKonfigFel("[byggnader.lokal] hör bara till kalla = lokal_fil.")

    bk = _tabell(data, "baskarta", ("lager", "licens"))
    sky = _tabell(data, "skyfall", ("regn_id", "takvatten"))
    if not isinstance(sky.get("takvatten"), bool):
        raise KommunKonfigFel("[skyfall]: 'takvatten' ska vara true eller false.")
    dag = _tabell(
        data, "dagsljus",
        (
            "datum", "steg_min", "azimutriktningar", "cellstorlek_m", "hojd_max_m", "h_min_grader",
            "fasad_steg_m", "vaningshojd_m",
        ),
    )  # fmt: skip
    _textlista(dag, "datum", "[dagsljus]")
    cell = _tal(dag, "cellstorlek_m", "[dagsljus]", minst=0.25)
    upp = _tal(lm, "upplosning_m", "[lantmateriet]", minst=0.25)
    if abs(cell / upp - round(cell / upp)) > 1e-9 or round(cell / upp) < 1:
        raise KommunKonfigFel(
            f"[dagsljus] cellstorlek_m ({cell:g}) ska vara en heltalsmultipel av [lantmateriet] upplosning_m "
            f"({upp:g}), annars kan dagsljuslösaren inte läsa markmodellen."
        )

    return KommunKonfig(
        id=kid,
        namn=_text(data, "namn", "kommunfilen"),
        publicering_epsg=int(epsg),
        standard_omrade=standard,
        omraden=omraden,
        lantmateriet=LantmaterietKonfig(
            produkter=produkter,
            marginal_m=_tal(lm, "marginal_m", "[lantmateriet]"),
            kontext_m=_tal(lm, "kontext_m", "[lantmateriet]"),
            upplosning_m=_tal(lm, "upplosning_m", "[lantmateriet]", minst=0.25),
            licens=_text(lm, "licens", "[lantmateriet]"),
            licens_anmarkning=_text(lm, "licens_anmarkning", "[lantmateriet]"),
        ),
        byggnader=ByggnadsKonfig(
            kalla=kalla,
            wfs_url=wfs_url,
            tillatna_varddomaner=domaner,
            lager=_text(by, "lager", "[byggnader]", tom_ok=True),
            lager_monster=monster,
            max_objekt=int(_tal(by, "max_objekt", "[byggnader]", minst=1.0)),
            licens=_text(by, "licens", "[byggnader]"),
            licens_anmarkning=_text(by, "licens_anmarkning", "[byggnader]"),
            falt=falt,
            lokal=lokal,
        ),
        baskarta=BaskartaKonfig(
            lager=_textlista(bk, "lager", "[baskarta]"), licens=_text(bk, "licens", "[baskarta]")
        ),
        hojd=HojdKonfig(kalla=hojd_kalla, reserv_lantmateriet=reserv),
        filpaket=filpaket,
        dagsljus=dict(dag),
        skyfall=dict(sky),
        geografier=geos,
        fil=fil,
        ekologi=_tolka_ekologi(data.get("ekologi")),
        luft=_tolka_luft(data.get("luft")),
        trafik=_tolka_trafik(data.get("trafik")),
    )


def kommunfil(kommun_id: str, *, rot: Path | None = None, fil: Path | None = None) -> Path:
    """Sökvägen till kommunens fil: `fil` om den anges, annars `data/kommuner/<id>.toml` i
    arbetsmappen eller repots rot (i avbildningen är båda `/app`)."""
    if fil is not None:
        return fil
    if not _ID_RE.match(kommun_id):
        raise KommunKonfigFel(f"Ogiltigt kommun-id '{kommun_id}'.")
    for bas in (rot, Path.cwd(), _REPO_ROT):
        if bas is not None and (bas / KOMMUNMAPP_REL / f"{kommun_id}.toml").is_file():
            return bas / KOMMUNMAPP_REL / f"{kommun_id}.toml"
    kanda = ", ".join(lista_kommuner(rot)) or "inga"
    raise KommunKonfigFel(
        f"Kommunen '{kommun_id}' finns inte: data/kommuner/{kommun_id}.toml saknas. "
        f"Konfigurerade kommuner: {kanda}."
    )


def lista_kommuner(rot: Path | None = None) -> list[str]:
    ut: set[str] = set()
    for bas in (rot, Path.cwd(), _REPO_ROT):
        if bas is not None and (bas / KOMMUNMAPP_REL).is_dir():
            ut.update(p.stem for p in (bas / KOMMUNMAPP_REL).glob("*.toml"))
    return sorted(ut)


def las_kommun(
    kommun_id: str, *, rot: Path | None = None, fil: Path | None = None
) -> KommunKonfig:
    sokvag = kommunfil(kommun_id, rot=rot, fil=fil)
    try:
        with sokvag.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise KommunKonfigFel(f"{sokvag.name} är inte giltig TOML: {exc}") from exc
    except OSError as exc:
        raise KommunKonfigFel(f"{sokvag} går inte att läsa: {exc.strerror}.") from exc
    kfg = tolka_kommun(data, sokvag)
    if kfg.id != sokvag.stem and fil is None:
        raise KommunKonfigFel(f"id '{kfg.id}' i filen ska vara filnamnet '{sokvag.stem}'.")
    return kfg


def hitta_kommun_for_geografi(
    geografi_id: str, *, rot: Path | None = None, kommunfil_sokvag: Path | None = None
) -> KommunKonfig:
    """Kommunen vars fil definierar geografin (`[geografier.<id>]`)."""
    if kommunfil_sokvag is None:
        for kid in lista_kommuner(rot):
            k = las_kommun(kid, rot=rot)
            if geografi_id in k.geografier:
                return k
        raise KommunKonfigFel(
            f"Ingen kommunfil definierar geografin '{geografi_id}' ([geografier.{geografi_id}] "
            f"i data/kommuner/<kommun>.toml). Konfigurerade kommuner: "
            f"{', '.join(lista_kommuner(rot)) or 'inga'}."
        )
    k = las_kommun("x", fil=kommunfil_sokvag)
    if geografi_id not in k.geografier:
        raise KommunKonfigFel(f"{kommunfil_sokvag.name} definierar inte geografin '{geografi_id}'.")
    return k
