"""KL3: vindfält räknade i webbläsaren (`luft.klientfalt`) och den sammanslagna GPU-kärnan.

Testerna utan grafikkort använder ett påhittat fält (`klienthjalp`) och prövar protokollet:
nyckel, ramar, kontrollerna i `tolka_falt`, lagret (skrivet en gång) och vägen in i
`bygg_vindbibliotek`. Testerna med grafikkort (hoppas över annars) kör samma WGSL-kärna som
webbläsaren och jämför med tre-pass-referensen.
"""

from __future__ import annotations

import dataclasses
import gzip
import json
import struct
from pathlib import Path

import numpy as np
import pytest

from gemensamt.gpu import wgpu_tillganglig
from luft.geometri import voxelisera
from luft.kedja import Domanspec, bygg_vindbibliotek
from luft.klientfalt import (
    BERAKNINGSPLATS_KLIENT,
    SAKNAS_MARKOR,
    Klientfaltlager,
    KlientfaltSaknas,
    bytes_till_jobb,
    falt_till_bytes,
    jobb_till_bytes,
    jobbnyckel,
    kontrollera_klientkorning,
    packa_upp_gzip,
    tolka_falt,
    vindfalt_fran_klient,
)
from luft.lbm import LbmParametrar
from luft.typer import Inflode, LuftFel, Voxelgrid
from luft.wgpu_lbm import TAB_FAST, TAB_STUDS, bygg_tabell, forbered_lbm_jobb
from tests.luft.klienthjalp import syntetisk_uppladdning, syntetiska_ackumulatorer

INFL = Inflode(5.0, 10.0, 0.5)
PARAM = LbmParametrar(upprampning_genomstromningar=0.3, medel_genomstromningar=0.3)


def _grid(hus_hojd: float = 12.0, vegetation: bool = False) -> Voxelgrid:
    hojd = np.zeros((12, 10), dtype=np.float64)
    hojd[4:7, 3:7] = hus_hojd
    veg = np.zeros((12, 10), dtype=np.float64)
    if vegetation:
        veg[1:3, 2:5] = 8.0
    return voxelisera(
        hojd,
        dx_m=4.0,
        hojd_doman_m=28.0,
        raster_dx_m=4.0,
        raster_origo_x_m=0.0,
        raster_origo_y_m=40.0,
        buffert_uppstroms_m=12.0,
        buffert_nedstroms_m=24.0,
        buffert_sidor_m=8.0,
        vegetation_hojd_m=veg,
        lad_m2_m3=0.8,
    )


def _ny_ram(data: bytes, **andra: object) -> bytes:
    """Byter fält i en rams JSON-huvud (för att pröva kontrollerna)."""
    n = struct.unpack("<I", data[4:8])[0]
    huvud = json.loads(data[8 : 8 + n])
    huvud.update(andra)
    nytt = json.dumps(huvud).encode()
    nytt += b" " * (-len(nytt) % 4)
    return data[:4] + struct.pack("<I", len(nytt)) + nytt + data[8 + n :]


def test_tabellen_markerar_fasta_celler_och_studs() -> None:
    grid = _grid()
    fast = grid.fast.astype(np.bool_)
    tab, koef = bygg_tabell(fast, "ingen", None)
    assert koef is None
    assert tab.shape == (fast.size, 4) and tab.dtype == np.uint32
    np.testing.assert_array_equal((tab[:, 3] & np.uint32(TAB_FAST)) != 0, fast.reshape(-1))
    studs = ((tab[:, 3] & np.uint32(TAB_STUDS)) != 0).reshape(fast.shape)
    assert not bool(np.any(studs & fast))
    assert bool(np.all(studs[:, :, 0][~fast[:, :, 0]]))  # alla luftceller vid marken studsar
    assert not bool(np.any(studs[:, :, -1]))  # taket står inte i tabellen
    with pytest.raises(LuftFel):
        bygg_tabell(fast, "loglag", None)
    _tab2, koef2 = bygg_tabell(fast, "loglag", 0.125)
    assert koef2 is not None and float(koef2.max()) > 0.0


def test_nyckeln_foljer_allt_som_styr_rakningen() -> None:
    jobb = forbered_lbm_jobb(_grid(), INFL, PARAM)
    assert jobbnyckel(jobb) == jobbnyckel(forbered_lbm_jobb(_grid(), INFL, PARAM))
    andra = [
        forbered_lbm_jobb(_grid(16.0), INFL, PARAM),
        forbered_lbm_jobb(_grid(vegetation=True), INFL, PARAM),
        forbered_lbm_jobb(_grid(), Inflode(5.0, 10.0, 0.3), PARAM),
        forbered_lbm_jobb(_grid(), INFL, dataclasses.replace(PARAM, medel_genomstromningar=0.4)),
        forbered_lbm_jobb(_grid(), INFL, dataclasses.replace(PARAM, vaggmodell="loglag")),
    ]
    nycklar = {jobbnyckel(j) for j in andra} | {jobbnyckel(jobb)}
    assert len(nycklar) == 6


def test_jobbet_gar_runt_genom_ramen() -> None:
    for param in (PARAM, dataclasses.replace(PARAM, vaggmodell="loglag")):
        jobb = forbered_lbm_jobb(_grid(vegetation=True), INFL, param)
        nyckel = jobbnyckel(jobb)
        tillbaka, n2 = bytes_till_jobb(jobb_till_bytes(jobb, nyckel))
        assert n2 == nyckel == jobbnyckel(tillbaka)
        np.testing.assert_array_equal(tillbaka.tab, jobb.tab)
        assert tillbaka.cell_koef is not None and jobb.cell_koef is not None
        np.testing.assert_array_equal(tillbaka.cell_koef, jobb.cell_koef)
    with pytest.raises(LuftFel):
        bytes_till_jobb(b"XXXX" + jobb_till_bytes(jobb, nyckel)[4:])
    with pytest.raises(LuftFel):
        bytes_till_jobb(jobb_till_bytes(jobb, nyckel)[:-8])


def test_tolka_falt_avvisar_det_som_inte_hor_till_jobbet() -> None:
    jobb = forbered_lbm_jobb(_grid(), INFL, PARAM)
    nyckel = jobbnyckel(jobb)
    bra = syntetisk_uppladdning(jobb, nyckel)
    acc, extra = tolka_falt(jobb, nyckel, bra)
    assert acc.n_prov == jobb.n_prov
    # Grafikkortets beskrivning rensas och okända fält släpps inte in.
    assert extra["gpu"] == {"vendor": "test", "description": "Påhittat grafikkort script"}

    def acc_med(**kw: object) -> bytes:
        a = dataclasses.replace(syntetiska_ackumulatorer(jobb), **kw)  # type: ignore[arg-type]
        return falt_till_bytes(nyckel, a, {})

    fast = np.flatnonzero((jobb.tab[:, 3] & np.uint32(TAB_FAST)) != 0)
    luft = np.flatnonzero((jobb.tab[:, 3] & np.uint32(TAB_FAST)) == 0)
    m_nan = syntetiska_ackumulatorer(jobb).medel.copy()
    m_nan[luft[0], 1] = np.nan
    m_fast = syntetiska_ackumulatorer(jobb).medel.copy()
    m_fast[fast[0], 0] = 0.01
    m_snabb = syntetiska_ackumulatorer(jobb).medel.copy()
    m_snabb[luft[0], 0] = 0.5
    m_neg = syntetiska_ackumulatorer(jobb).medel.copy()
    m_neg[luft[0], 3] = -1.0
    fel = {
        "annat jobb": (_ny_ram(bra, nyckel="0" * 64), "annat jobb"),
        "annan kärna": (_ny_ram(bra, shader_sha256="0" * 64), "annan version"),
        "okänt format": (_ny_ram(bra, format="x"), "okänt format"),
        "avkortad": (bra[:-4], "fel storlek"),
        "nan": (acc_med(medel=m_nan), "NaN"),
        "ofullständig": (acc_med(n_prov=jobb.n_prov - 1), "inte fullständig"),
        "fast cell": (acc_med(medel=m_fast), "fasta celler"),
        "mach i fält": (acc_med(medel=m_snabb), "Machtal"),
        "mach i huvud": (acc_med(max_mach=0.9), "Machtal"),
        "negativ nu_t": (acc_med(medel=m_neg), "negativ"),
        "tid": (acc_med(tid_s=0.0), "ogiltiga tal"),
        "magi": (b"FLKJ" + bra[4:], ""),
    }
    for namn, (data, text) in fel.items():
        with pytest.raises(LuftFel, match=text):
            tolka_falt(jobb, nyckel, data)
        assert namn


def test_lagret_skrivs_en_gang_och_kontrollerar_summan(tmp_path: Path) -> None:
    grid = _grid()
    lager = Klientfaltlager(tmp_path / "lager")
    falt, nyckel, jobb = vindfalt_fran_klient(lager, grid, INFL, PARAM)
    assert falt is None and not lager.har_jobb(nyckel)
    with pytest.raises(LuftFel):
        lager.spara_falt(nyckel, syntetisk_uppladdning(jobb, nyckel))  # jobbet är inte upplagt
    lager.spara_jobb(jobb, nyckel, {"projekt": ["a"], "riktning_grad": 0.0})
    lager.spara_jobb(jobb, nyckel, {"projekt": ["b"], "riktning_grad": 0.0})
    assert lager.las_beskrivning(nyckel)["projekt"] == ["a", "b"]
    assert jobbnyckel(lager.las_jobb(nyckel)) == nyckel

    meta = lager.spara_falt(nyckel, syntetisk_uppladdning(jobb, nyckel))
    assert meta["fanns"] is False and meta["berakningsplats"] == BERAKNINGSPLATS_KLIENT
    assert meta["mlups"] == pytest.approx(jobb.n_celler * jobb.n_steg / 2.0 / 1e6)
    # En andra uppladdning (med andra tal) ersätter inte den första.
    igen = lager.spara_falt(nyckel, syntetisk_uppladdning(jobb, nyckel, skala=0.5))
    assert igen["fanns"] is True and igen["sha256"] == meta["sha256"]

    falt, n2, _ = vindfalt_fran_klient(lager, grid, INFL, PARAM)
    assert falt is not None and n2 == nyckel
    assert falt.metadata["berakningsplats"] == BERAKNINGSPLATS_KLIENT
    assert falt.metadata["backend"] == "klient"
    assert falt.metadata["klientfalt_sha256"] == meta["sha256"]
    assert falt.metadata["gpu_adapter"] == "Påhittat grafikkort script"
    luft = ~grid.fast.astype(np.bool_)
    z = grid.cellcentrum_z_m()
    vantat = np.broadcast_to(INFL.profil_m_s(z)[None, None, :], luft.shape)
    np.testing.assert_allclose(falt.u_m_s[0][luft], vantat[luft], rtol=1e-5)
    assert float(np.abs(falt.u_m_s[:, ~luft]).max()) == 0.0

    # Ett ändrat fält på disk upptäcks på kontrollsumman.
    fil = lager.mapp(nyckel) / "falt.bin.gz"
    fil.write_bytes(gzip.compress(syntetisk_uppladdning(jobb, nyckel, skala=0.5)))
    with pytest.raises(LuftFel, match="kontrollsumma"):
        vindfalt_fran_klient(lager, grid, INFL, PARAM)
    with pytest.raises(LuftFel, match="Ogiltig jobbnyckel"):
        lager.mapp("../../etc")


def test_gzip_med_tak() -> None:
    data = bytes(100_000)
    assert packa_upp_gzip(gzip.compress(data), 100_000) == data
    with pytest.raises(LuftFel, match="större än gränsen"):
        packa_upp_gzip(gzip.compress(data), 99_999)
    with pytest.raises(LuftFel, match="avkortad"):
        packa_upp_gzip(gzip.compress(data)[:-12], 100_000)
    with pytest.raises(LuftFel, match="inte giltig gzip"):
        packa_upp_gzip(b"\x1f\x8bskrap", 100)


def test_klientkorning_kraver_fast_profil() -> None:
    kontrollera_klientkorning(INFL, PARAM)
    with pytest.raises(LuftFel, match="inflödesturbulens"):
        kontrollera_klientkorning(Inflode(5.0, 10.0, 0.5, turbulensintensitet=0.1), PARAM)
    with pytest.raises(LuftFel, match="start='profil'"):
        kontrollera_klientkorning(INFL, dataclasses.replace(PARAM, start="vila"))


def test_vindbiblioteket_fragar_efter_alla_saknade_riktningar(tmp_path: Path) -> None:
    hojd = np.zeros((12, 12))
    hojd[4:7, 3:7] = 12.0
    spec = Domanspec(hojd, 4.0, 0.0, 48.0, 4.0, 28.0, 12.0, 24.0, 8.0)
    lager = Klientfaltlager(tmp_path / "lager")
    with pytest.raises(KlientfaltSaknas) as fel:
        bygg_vindbibliotek(spec, [0.0, 90.0], INFL, PARAM, backend="klient", klientfalt=lager)
    assert str(fel.value).startswith(SAKNAS_MARKOR)
    assert len(fel.value.nycklar) == 2 and fel.value.riktningar == [0.0, 90.0]
    with pytest.raises(LuftFel):
        bygg_vindbibliotek(spec, [0.0], INFL, PARAM, backend="klient")  # lagret måste anges

    from luft.kedja import voxelisera_for_riktning

    for r in (0.0, 90.0):
        grid = voxelisera_for_riktning(spec, r)
        _, nyckel, jobb = vindfalt_fran_klient(lager, grid, INFL, PARAM)
        lager.spara_jobb(jobb, nyckel, {"projekt": ["p"]})
        if r == 0.0:
            lager.spara_falt(nyckel, syntetisk_uppladdning(jobb, nyckel))
    with pytest.raises(KlientfaltSaknas) as fel2:
        bygg_vindbibliotek(spec, [0.0, 90.0], INFL, PARAM, backend="klient", klientfalt=lager)
    assert fel2.value.riktningar == [90.0]
    lager.spara_falt(nyckel, syntetisk_uppladdning(jobb, nyckel))
    bib = bygg_vindbibliotek(spec, [0.0, 90.0], INFL, PARAM, backend="klient", klientfalt=lager)
    assert [f.metadata["berakningsplats"] for f in bib.falt] == [BERAKNINGSPLATS_KLIENT] * 2


@pytest.mark.parametrize("vaggmodell", ["ingen", "loglag"])
def test_sammanslagen_karna_ger_samma_falt_som_tre_pass(vaggmodell: str) -> None:
    if not wgpu_tillganglig():
        pytest.skip("wgpu-hårdvara saknas i denna miljö")
    from luft.wgpu_lbm import kor_les_wgpu
    from luft.wgpu_lbm_referens import kor_les_wgpu_tre_pass

    grid = _grid(vegetation=True)
    param = dataclasses.replace(PARAM, vaggmodell=vaggmodell, z0_vagg_m=0.5)
    infl = Inflode(5.0, 10.0, 0.5, turbulensintensitet=0.08)
    ny = kor_les_wgpu(grid, infl, param)
    ref = kor_les_wgpu_tre_pass(grid, infl, param)
    np.testing.assert_allclose(ny.u_m_s, ref.u_m_s, rtol=0, atol=1e-6)
    assert ny.u_std_m_s is not None and ref.u_std_m_s is not None
    np.testing.assert_allclose(ny.u_std_m_s, ref.u_std_m_s, rtol=0, atol=1e-6)
    np.testing.assert_allclose(ny.nu_t_m2_s, ref.nu_t_m2_s, rtol=1e-4, atol=1e-7)


def test_klientvagen_med_gpu_start_ger_samma_falt_som_lokal_wgpu(tmp_path: Path) -> None:
    """Det webbläsaren gör (GPU räknar starttillståndet) mot serverns egen wgpu-körning."""
    if not wgpu_tillganglig():
        pytest.skip("wgpu-hårdvara saknas i denna miljö")
    from luft.wgpu_lbm import kor_lbm_jobb_wgpu, kor_les_wgpu

    grid = _grid(vegetation=True)
    param = dataclasses.replace(PARAM, vaggmodell="loglag", z0_vagg_m=0.5)
    lager = Klientfaltlager(tmp_path / "lager")
    _, nyckel, jobb = vindfalt_fran_klient(lager, grid, INFL, param)
    lager.spara_jobb(jobb, nyckel, {"projekt": ["p"]})
    hamtat, _ = bytes_till_jobb(gzip.decompress(lager.jobb_gzip(nyckel)))
    acc, adapter = kor_lbm_jobb_wgpu(hamtat)
    lager.spara_falt(nyckel, falt_till_bytes(nyckel, acc, dict(adapter)))
    falt, _, _ = vindfalt_fran_klient(lager, grid, INFL, param)
    ref = kor_les_wgpu(grid, INFL, param)
    assert falt is not None
    skala = float(np.abs(ref.u_m_s).max())
    np.testing.assert_allclose(falt.u_m_s, ref.u_m_s, rtol=0, atol=1e-4 * skala)
