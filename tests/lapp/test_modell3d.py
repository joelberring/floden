"""Tester för import av detaljerade 3D-modeller (`lapp.modell3d`): fall med kända svar."""

from __future__ import annotations

import base64
import json
import struct
import sys
from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import Polygon

from lapp.cad_bim import (
    CadBimFel,
    K50Byggnad,
    exportera_3d_glb,
    importera_gpkg_till_k50,
)
from lapp.modell3d import (
    Del3D,
    Georeferens,
    Last3D,
    foresla_lagerroller,
    importera_3d,
    las_gltf,
    roll_for_lager,
    skatta_forskjutning,
    tolka_lagerroller,
)

E0, N0 = 150_000.0, 6_575_000.0


# ---------------------------------------------------------------------------
# Hjälpare: enkla mesh med kända mått
# ---------------------------------------------------------------------------


def _lada(
    x0: float, y0: float, x1: float, y1: float, z0: float, z1: float
) -> tuple[np.ndarray, np.ndarray]:
    """Sluten låda (12 trianglar)."""
    h = np.array(
        [
            [x0, y0, z0],
            [x1, y0, z0],
            [x1, y1, z0],
            [x0, y1, z0],
            [x0, y0, z1],
            [x1, y0, z1],
            [x1, y1, z1],
            [x0, y1, z1],
        ],
        dtype=float,
    )
    t = np.array(
        [
            [0, 2, 1],
            [0, 3, 2],
            [4, 5, 6],
            [4, 6, 7],
            [0, 1, 5],
            [0, 5, 4],
            [1, 2, 6],
            [1, 6, 5],
            [2, 3, 7],
            [2, 7, 6],
            [3, 0, 4],
            [3, 4, 7],
        ]
    )
    return h, t


def _vaggar(
    x0: float, y0: float, x1: float, y1: float, z0: float, z1: float
) -> tuple[np.ndarray, np.ndarray]:
    """Bara de fyra lodräta väggarna (ett öppet skal utan tak och golv)."""
    h, t = _lada(x0, y0, x1, y1, z0, z1)
    return h, t[4:]


def _sadeltak(
    x0: float, y0: float, x1: float, y1: float, z_takfot: float, z_nock: float
) -> tuple[np.ndarray, np.ndarray]:
    """Sadeltak med nock längs x mitt i y-led (två lutande plan, 4 trianglar)."""
    ym = 0.5 * (y0 + y1)
    h = np.array(
        [
            [x0, y0, z_takfot],
            [x1, y0, z_takfot],
            [x1, ym, z_nock],
            [x0, ym, z_nock],
            [x1, y1, z_takfot],
            [x0, y1, z_takfot],
        ],
        dtype=float,
    )
    t = np.array([[0, 1, 2], [0, 2, 3], [3, 2, 4], [3, 4, 5]])
    return h, t


def _del(lager: str, grupp: str, ht: tuple[np.ndarray, np.ndarray]) -> Del3D:
    return Del3D(lager=lager, grupp=grupp, horn_m=ht[0], trianglar=ht[1])


def _last(*delar: Del3D, georef: Georeferens | None = None) -> Last3D:
    lager: dict[str, int] = {}
    for d in delar:
        lager[d.lager] = lager.get(d.lager, 0) + d.antal_trianglar
    return Last3D(filtyp="test", delar=tuple(delar), lager=lager, georeferens=georef)


GEO = Georeferens(E0, N0, 10.0)


# ---------------------------------------------------------------------------
# Lagerroller
# ---------------------------------------------------------------------------


def test_lagerroller_tolkas_och_forsta_traffen_galler() -> None:
    regler = tolka_lagerroller(["02 Byggnader=byggnad", "0? *=ignorera", "Mark::*=terrang"])
    assert roll_for_lager("02 Byggnader", regler) == "byggnad"
    assert roll_for_lager("03 kurvor", regler) == "ignorera"
    # Rhino-lagrets nivåer matchas var för sig.
    assert roll_for_lager("Mark::Terräng", regler) == "terrang"
    assert roll_for_lager("Hus::02 byggnader", regler) == "byggnad"
    assert roll_for_lager("Annat", regler) is None
    with pytest.raises(CadBimFel, match="Okänd roll"):
        tolka_lagerroller({"x": "vagg"})
    with pytest.raises(CadBimFel, match="saknar '='"):
        tolka_lagerroller(["bara-namn"])


def test_forslag_ar_bara_forslag() -> None:
    f = foresla_lagerroller(
        [
            "01 Terräng",
            "02 Byggnader",
            "23 Takytor",
            "25 Fönster",
            "08 Lövkronor",
            "09 Stammar och grenar",
            "10 Trädbevuxen natur",
            "11 Trädpunkter DWG",
            "Okänt",
        ]
    )
    assert f["01 Terräng"] == "terrang"
    assert f["02 Byggnader"] == "byggnad"
    assert f["23 Takytor"] == "byggnad"
    assert f["25 Fönster"] == "ignorera"
    assert f["08 Lövkronor"] == "trad"
    assert f["09 Stammar och grenar"] == "trad"
    assert f["10 Trädbevuxen natur"] is None
    assert f["11 Trädpunkter DWG"] is None
    assert f["Okänt"] is None


# ---------------------------------------------------------------------------
# Byggnader
# ---------------------------------------------------------------------------


def test_vaggar_och_sadeltak_i_olika_mesh_blir_ett_hus_med_kanda_hojder() -> None:
    last = _last(
        _del("Väggar", "hus_a_vagg", _vaggar(0, 0, 10, 8, 0, 6)),
        _del("Tak", "hus_a_tak", _sadeltak(0, 0, 10, 8, 6, 10)),
    )
    res = importera_3d(last, lagerroller={"Väggar": "byggnad", "Tak": "byggnad"}, georeferens=GEO)
    assert len(res.modell.byggnader) == 1
    b = res.modell.byggnader[0]
    assert b.area_m2 == pytest.approx(80.0, abs=1e-3)
    assert b.fotavtryck.bounds == pytest.approx((E0, N0, E0 + 10, N0 + 8), abs=1e-3)
    assert b.z_bas_rh2000_m == pytest.approx(10.0)
    # Förval: takhöjden är nocken (max), 10 + 10 m RH 2000.
    assert b.z_tak_rh2000_m == pytest.approx(20.0)
    assert b.egenskaper["tak_medel_rh2000_m"] == pytest.approx(18.0)  # medel av 6 och 10, + 10

    medel = importera_3d(
        last, lagerroller={"Väggar": "byggnad", "Tak": "byggnad"}, georeferens=GEO, takhojd="medel"
    ).modell.byggnader[0]
    assert medel.byggnadshojd_m == pytest.approx(8.0)


def test_bara_vaggar_ger_fotavtryck_ur_vaggarnas_kanter() -> None:
    last = _last(_del("V", "v", _vaggar(0, 0, 6, 4, 0, 3)))
    b = importera_3d(last, lagerroller=["V=byggnad"], georeferens=GEO).modell.byggnader
    assert len(b) == 1
    assert b[0].area_m2 == pytest.approx(24.0, abs=1e-3)
    assert b[0].byggnadshojd_m == pytest.approx(3.0)


def test_hus_som_delar_vagg_halls_isar_och_far_egna_hojder() -> None:
    last = _last(
        _del("B", "lag", _lada(0, 0, 10, 10, 0, 9)),
        _del("B", "hog", _lada(10, 0, 20, 10, 0, 30)),
    )
    b = sorted(
        importera_3d(last, lagerroller=["B=byggnad"], georeferens=GEO).modell.byggnader,
        key=lambda x: x.byggnadshojd_m,
    )
    assert [x.objekt_id for x in b] == ["lag", "hog"]
    assert [x.byggnadshojd_m for x in b] == pytest.approx([9.0, 30.0])
    assert [x.area_m2 for x in b] == pytest.approx([100.0, 100.0], abs=1e-3)


def test_ignorerade_och_omappade_lager_las_inte_men_redovisas() -> None:
    last = _last(
        _del("Hus", "h", _lada(0, 0, 10, 10, 0, 5)),
        _del("Fönster", "f", _lada(-1, -1, 30, 30, 0, 50)),
        _del("Okänt", "o", _lada(-1, -1, 30, 30, 0, 50)),
    )
    res = importera_3d(last, lagerroller=["Hus=byggnad", "Fönster=ignorera"], georeferens=GEO)
    assert len(res.modell.byggnader) == 1
    assert res.modell.byggnader[0].byggnadshojd_m == pytest.approx(5.0)
    rap = res.rapport()
    assert rap["lager"]["Fönster"]["roll"] == "ignorera"
    assert rap["lager"]["Okänt"]["roll"] is None
    assert any("saknar roll" in v and "Okänt" in v for v in rap["varningar"])


def test_georeferens_kravs_och_gissas_aldrig() -> None:
    last = _last(_del("Hus", "h", _lada(0, 0, 10, 10, 0, 5)))
    with pytest.raises(CadBimFel, match="saknar georeferens"):
        importera_3d(last, lagerroller=["Hus=byggnad"])
    with pytest.raises(CadBimFel, match="minst en lagerroll"):
        importera_3d(last, lagerroller=[], georeferens=GEO)


# ---------------------------------------------------------------------------
# Terräng och träd
# ---------------------------------------------------------------------------


def _plan_terrang(storlek: float = 40.0, steg: float = 4.0) -> tuple[np.ndarray, np.ndarray]:
    """Triangulerat plan z = 2 + 0,1 x + 0,05 y på [0, storlek]²."""
    n = int(storlek / steg) + 1
    xs, ys = np.meshgrid(np.linspace(0, storlek, n), np.linspace(0, storlek, n))
    h = np.c_[xs.ravel(), ys.ravel(), 2 + 0.1 * xs.ravel() + 0.05 * ys.ravel()]
    t = []
    for j in range(n - 1):
        for i in range(n - 1):
            a, b, c, d = j * n + i, j * n + i + 1, (j + 1) * n + i + 1, (j + 1) * n + i
            t += [[a, b, c], [a, c, d]]
    return h, np.array(t)


def test_terrang_interpoleras_exakt_i_cellmitt() -> None:
    res = importera_3d(
        _last(_del("Mark", "m", _plan_terrang())),
        lagerroller=["Mark=terrang"],
        georeferens=GEO,
        terrang_upplosning_m=0.5,
    )
    t = res.terrang
    assert t is not None
    assert t.hojd_m.shape == (80, 80)
    assert t.antal_tomma_celler == 0
    dx, _, x0, _, ndy, y0 = t.transform
    assert (x0, y0, dx, ndy) == (E0, N0 + 40.0, 0.5, -0.5)
    kol = np.arange(80)
    rad = np.arange(80)
    xc = (kol + 0.5) * 0.5
    yc = 40.0 - (rad + 0.5) * 0.5
    facit = 10.0 + 2 + 0.1 * xc[None, :] + 0.05 * yc[:, None]
    assert np.max(np.abs(t.hojd_m - facit)) < 1e-4
    assert t.hojd_vid(E0 + 10.25, N0 + 20.25) == pytest.approx(10 + 2 + 1.025 + 1.0125, abs=1e-4)


def test_krona_och_stam_blir_ett_trad_som_star_pa_terrangen() -> None:
    krona = _lada(17, 17, 23, 23, 6, 14)  # 6 m bred, topp 14 m
    stam = _lada(19.8, 19.8, 20.2, 20.2, 3, 7)
    last = _last(
        _del("Mark", "m", _plan_terrang()),
        _del("Kronor", "k1", krona),
        _del("Stammar", "s1", stam),
    )
    res = importera_3d(
        last, lagerroller=["Mark=terrang", "Kronor=trad", "Stammar=trad"], georeferens=GEO
    )
    assert len(res.modell.trad) == 1
    t = res.modell.trad[0]
    # Terrängen i cellen under trädet (cellmitt x = 20,25 m, y = 19,75 m): 10 + 2 + 2,025 + 0,9875.
    z_mark = 15.0125
    assert t.position.x == pytest.approx(E0 + 20)
    assert t.position.y == pytest.approx(N0 + 20)
    assert t.z_mark_rh2000_m == pytest.approx(z_mark, abs=1e-4)
    assert t.krondiameter_m == pytest.approx(6.0)
    assert t.tradhojd_m == pytest.approx(24.0 - t.z_mark_rh2000_m, abs=1e-6)
    assert t.egenskaper["z_mark_kalla"] == "terrang"


def test_stammar_i_ett_enda_mesh_delas_och_kopplas_till_sina_kronor() -> None:
    s1h, s1t = _lada(0, 0, 0.4, 0.4, 0, 4)
    s2h, s2t = _lada(60, 0, 60.4, 0.4, 0, 3)
    stammar = Del3D("Stammar", "alla", np.r_[s1h, s2h], np.r_[s1t, s2t + len(s1h)])
    last = _last(
        stammar,
        _del("Kronor", "k1", _lada(-2.8, -2.8, 3.2, 3.2, 3, 12)),
        _del("Kronor", "k2", _lada(58.2, -1.8, 62.2, 2.2, 2, 8)),
    )
    res = importera_3d(last, lagerroller=["Kronor=trad", "Stammar=trad"], georeferens=GEO)
    trad = sorted(res.modell.trad, key=lambda t: t.position.x)
    assert len(trad) == 2
    assert [t.tradhojd_m for t in trad] == pytest.approx([12.0, 8.0])
    assert [t.z_mark_rh2000_m for t in trad] == pytest.approx([10.0, 10.0])
    assert [t.krondiameter_m for t in trad] == pytest.approx([6.0, 4.0])


# ---------------------------------------------------------------------------
# Läge ur kontrollpunkter
# ---------------------------------------------------------------------------


def test_skatta_forskjutning_aterfinner_kant_lage() -> None:
    rng = np.random.default_rng(7)
    karta = rng.uniform([E0, N0], [E0 + 800, N0 + 800], size=(400, 2))
    sann = np.array([E0 + 400.3, N0 + 399.7])
    modell = karta[:350] - sann + rng.normal(0, 0.05, size=(350, 2))
    modell = np.r_[modell, rng.uniform(-400, 400, size=(20, 2))]  # punkter utan motsvarighet
    rng.shuffle(modell)
    s = skatta_forskjutning(modell, karta)
    assert s.dx_m == pytest.approx(sann[0], abs=0.02)
    assert s.dy_m == pytest.approx(sann[1], abs=0.02)
    assert s.median_avvikelse_m < 0.1
    assert s.antal_par >= 340


# ---------------------------------------------------------------------------
# glTF
# ---------------------------------------------------------------------------


def test_glb_fran_flodens_egen_export_tillbaka_med_kand_geometri(tmp_path: Path) -> None:
    lag = K50Byggnad(
        "lag",
        Polygon([(E0 + 10, N0 + 10), (E0 + 30, N0 + 10), (E0 + 30, N0 + 22), (E0 + 10, N0 + 22)]),
        15.0,
        12.5,
    )
    l_form = Polygon(
        [
            (E0 + 50, N0 + 10),
            (E0 + 70, N0 + 10),
            (E0 + 70, N0 + 20),
            (E0 + 60, N0 + 20),
            (E0 + 60, N0 + 40),
            (E0 + 50, N0 + 40),
        ]
    )
    hog = K50Byggnad("hog", l_form, 40.0, 13.0)
    hojd = np.fromfunction(lambda r, c: 12.0 + 0.02 * c + 0.01 * r, (40, 80), dtype=float).astype(
        np.float32
    )
    transform = (1.0, 0.0, E0, 0.0, -1.0, N0 + 40.0)
    fil = tmp_path / "forslag.glb"
    exportera_3d_glb(fil, hojd_raster_m=hojd, transform=transform, byggnader=[lag, hog])

    res = importera_3d(fil, lagerroller=["terrang=terrang", "*=byggnad"])
    assert res.georeferens.kalla == "fil (asset.extras)"
    b = sorted(res.modell.byggnader, key=lambda x: x.area_m2)
    assert len(b) == 2
    assert b[0].fotavtryck.symmetric_difference(lag.fotavtryck).area < 0.01
    assert b[1].fotavtryck.symmetric_difference(hog.fotavtryck).area < 0.01
    assert b[0].z_bas_rh2000_m == pytest.approx(12.5, abs=1e-3)
    assert b[0].z_tak_rh2000_m == pytest.approx(27.5, abs=1e-3)
    assert b[1].z_tak_rh2000_m == pytest.approx(53.0, abs=1e-3)
    assert res.terrang is not None
    # Rastret kommer tillbaka (den exporterade terrängen har hörn i cellmitt).
    assert res.terrang.hojd_vid(E0 + 20.5, N0 + 30.5) == pytest.approx(
        12.0 + 0.02 * 20 + 0.01 * 9, abs=0.01
    )


def _gltf_dokument(extra: dict | None = None) -> dict:
    # En kvadrat 4 x 2 m på höjden 3 m, utan index, i glTF:s Y-upp. Noden flyttas +5 m i x och
    # roteras 90° kring Y (vilket i Z-upp är en rotation kring Z).
    pos = np.array(
        [[0, 3, 0], [4, 3, 0], [4, 3, -2], [0, 3, 0], [4, 3, -2], [0, 3, -2]], dtype="<f4"
    )
    data = pos.tobytes()
    s = np.sin(np.pi / 4)
    dok = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [
            {"name": "Tak", "children": [1]},
            {"name": "hus1", "mesh": 0, "translation": [5, 0, 0], "rotation": [0, s, 0, s]},
        ],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": 6,
                "type": "VEC3",
                "min": pos.min(0).tolist(),
                "max": pos.max(0).tolist(),
            }
        ],
        "bufferViews": [{"buffer": 0, "byteLength": len(data)}],
        "buffers": [
            {
                "byteLength": len(data),
                "uri": "data:application/octet-stream;base64," + base64.b64encode(data).decode(),
            }
        ],
    }
    if extra:
        dok.update(extra)
    return dok


def test_gltf_nodtransform_och_axlar(tmp_path: Path) -> None:
    fil = tmp_path / "tak.gltf"
    fil.write_text(json.dumps(_gltf_dokument()), encoding="utf-8")
    last = las_gltf(fil)
    assert [d.lager for d in last.delar] == ["Tak"]
    assert last.delar[0].grupp == "hus1"
    h = last.delar[0].horn_m
    # glTF (x, y, z) -> modell (x, -z, y); rotation 90° kring glTF-Y tar +x till -z,
    # alltså +y i modellen.
    assert h[:, 2] == pytest.approx(np.full(6, 3.0), abs=1e-6)
    res = importera_3d(last, lagerroller=["Tak=byggnad"], georeferens=Georeferens(0, 0, 0))
    b = res.modell.byggnader[0]
    assert b.fotavtryck.bounds == pytest.approx((3.0, 0.0, 5.0, 4.0), abs=1e-5)


def test_gltf_med_kravt_tillagg_avvisas(tmp_path: Path) -> None:
    fil = tmp_path / "komprimerad.gltf"
    fil.write_text(
        json.dumps(_gltf_dokument({"extensionsRequired": ["KHR_draco_mesh_compression"]})),
        encoding="utf-8",
    )
    with pytest.raises(CadBimFel, match="KHR_draco_mesh_compression"):
        las_gltf(fil)


def test_glb_binar_lases(tmp_path: Path) -> None:
    dok = _gltf_dokument()
    data = base64.b64decode(dok["buffers"][0].pop("uri").split(",")[1])
    data += b"\0" * ((4 - len(data) % 4) % 4)
    js = json.dumps(dok).encode()
    js += b" " * ((4 - len(js) % 4) % 4)
    glb = struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(js) + 8 + len(data))
    glb += (
        struct.pack("<II", len(js), 0x4E4F534A)
        + js
        + struct.pack("<II", len(data), 0x004E4942)
        + data
    )
    fil = tmp_path / "tak.glb"
    fil.write_bytes(glb)
    last = las_gltf(fil)
    assert last.filtyp == "glb"
    assert last.lager == {"Tak": 2}


# ---------------------------------------------------------------------------
# Rhino .3dm
# ---------------------------------------------------------------------------


def test_3dm_med_block_enhet_och_lager(tmp_path: Path) -> None:
    rhino3dm = pytest.importorskip("rhino3dm")
    fil3dm = rhino3dm.File3dm()
    fil3dm.Settings.ModelUnitSystem = rhino3dm.UnitSystem.Millimeters
    i_hus = fil3dm.Layers.AddLayer("02 Byggnader", (200, 80, 60, 255))
    i_fonster = fil3dm.Layers.AddLayer("25 Fönster", (0, 0, 255, 255))
    i_block = fil3dm.Layers.AddLayer("01 Hus", (0, 0, 0, 255))

    def mesh(ht: tuple[np.ndarray, np.ndarray]):
        m = rhino3dm.Mesh()
        for x, y, z in ht[0]:
            m.Vertices.Add(float(x), float(y), float(z))
        for a, b, c in ht[1]:
            m.Faces.AddFace(int(a), int(b), int(c))
        return m

    def attr(lager: int):
        a = rhino3dm.ObjectAttributes()
        a.LayerIndex = lager
        return a

    # Blockdefinition i mm: ett hus 10 x 8 m, 12 m högt, och ett fönster.
    idx = fil3dm.InstanceDefinitions.Add(
        "H001",
        "",
        rhino3dm.Point3d(0, 0, 0),
        [mesh(_lada(0, 0, 10_000, 8_000, 0, 12_000)), mesh(_lada(-500, 100, 0, 900, 1_000, 2_000))],
        [attr(i_hus), attr(i_fonster)],
    )
    # Två instanser, flyttade 100 m respektive 200 m österut (i mm).
    for dx in (100_000.0, 200_000.0):
        fil3dm.Objects.AddInstanceObject(
            idx, rhino3dm.Transform.Translation(dx, 50_000.0, 3_000.0), attr(i_block)
        )
    # Ett fristående hus (inte block) i lagret med byggnader.
    fil3dm.Objects.AddMesh(mesh(_lada(0, 0, 5_000, 5_000, 0, 4_000)), attr(i_hus))
    sokvag = tmp_path / "modell.3dm"
    assert fil3dm.Write(str(sokvag), 7)

    res = importera_3d(
        sokvag,
        lagerroller=["02 Byggnader=byggnad", "25 Fönster=ignorera"],
        georeferens=Georeferens(E0, N0, 20.0),
    )
    b = sorted(res.modell.byggnader, key=lambda x: x.fotavtryck.bounds[0])
    assert len(b) == 3
    assert b[0].area_m2 == pytest.approx(25.0)
    assert b[1].fotavtryck.bounds == pytest.approx((E0 + 100, N0 + 50, E0 + 110, N0 + 58))
    assert b[2].fotavtryck.bounds == pytest.approx((E0 + 200, N0 + 50, E0 + 210, N0 + 58))
    assert b[1].z_bas_rh2000_m == pytest.approx(23.0)
    assert b[1].byggnadshojd_m == pytest.approx(12.0)
    assert b[1].objekt_id == "H001"
    assert b[2].objekt_id == "H001_2"
    rap = res.rapport()
    assert rap["lager"]["25 Fönster"]["inlasta_mesh"] == 0
    assert rap["lager"]["02 Byggnader"]["inlasta_mesh"] == 3


# ---------------------------------------------------------------------------
# Verktyget (tools/importera_3d.py): fil -> GeoPackage som Floden läser
# ---------------------------------------------------------------------------


def test_verktyget_skriver_gpkg_som_floden_laser(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
    try:
        import importera_3d as verktyg
    finally:
        sys.path.pop(0)
    hus = K50Byggnad(
        "hus", Polygon([(E0, N0), (E0 + 12, N0), (E0 + 12, N0 + 9), (E0, N0 + 9)]), 18.0, 14.0
    )
    glb = tmp_path / "hus.glb"
    exportera_3d_glb(glb, byggnader=[hus])

    assert verktyg.main([str(glb), "--lista-lager"]) == 0
    assert "Georeferens i filen" in capsys.readouterr().out

    ut = tmp_path / "hus.gpkg"
    assert (
        verktyg.main(
            [
                str(glb),
                "--roll",
                "*=byggnad",
                "--ut",
                str(ut),
                "--rapport",
                str(tmp_path / "r.json"),
            ]
        )
        == 0
    )
    modell = importera_gpkg_till_k50(ut)
    assert len(modell.byggnader) == 1
    assert modell.byggnader[0].area_m2 == pytest.approx(108.0, abs=1e-2)
    assert modell.byggnader[0].z_tak_rh2000_m == pytest.approx(32.0, abs=1e-3)
    rapport = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert rapport["format"] == "floden-import3d/v1"
    assert rapport["antal"] == {"byggnader": 1, "trad": 0}


# ---------------------------------------------------------------------------
# Wavefront OBJ och zip
# ---------------------------------------------------------------------------


def test_obj_fran_flodens_egen_export_tillbaka_med_kand_geometri(tmp_path: Path) -> None:
    from lapp.cad_bim import exportera_3d_obj
    from lapp.modell3d import las_obj

    hus = K50Byggnad(
        "hus",
        Polygon([(E0 + 10, N0 + 10), (E0 + 30, N0 + 10), (E0 + 30, N0 + 22), (E0 + 10, N0 + 22)]),
        15.0,
        12.5,
    )
    fil = tmp_path / "forslag.obj"
    exportera_3d_obj(fil, byggnader=[hus])
    last = las_obj(fil)
    assert last.filtyp == "obj"
    assert last.georeferens is not None
    assert last.georeferens.kalla == "fil (OBJ-kommentar)"
    res = importera_3d(fil, lagerroller=["*=byggnad"])
    assert len(res.modell.byggnader) == 1
    b = res.modell.byggnader[0]
    assert b.fotavtryck.symmetric_difference(hus.fotavtryck).area < 0.01
    assert b.z_bas_rh2000_m == pytest.approx(12.5, abs=1e-3)
    assert b.z_tak_rh2000_m == pytest.approx(27.5, abs=1e-3)


def _obj_lada_y_upp(x0: float, z0: float, b: float, d: float, h: float, start: int) -> list[str]:
    """Låda i en Y-upp-OBJ (som Blender): planet är (x, -z), höjden y."""
    horn = [
        (x0, 0, -z0), (x0 + b, 0, -z0), (x0 + b, 0, -(z0 + d)), (x0, 0, -(z0 + d)),
        (x0, h, -z0), (x0 + b, h, -z0), (x0 + b, h, -(z0 + d)), (x0, h, -(z0 + d)),
    ]  # fmt: skip
    ytor = [(1, 2, 3, 4), (5, 6, 7, 8), (1, 2, 6, 5), (2, 3, 7, 6), (3, 4, 8, 7), (4, 1, 5, 8)]
    rader = [f"v {x} {y} {z}" for x, y, z in horn]
    rader += ["f " + " ".join(f"{start + i - 1}/1/1" for i in yta) for yta in ytor]
    return rader


def test_obj_y_upp_grupper_och_lager(tmp_path: Path) -> None:
    from lapp.modell3d import las_obj

    rader = ["# Blender", "o Hus_A", "g Byggnader"]
    rader += _obj_lada_y_upp(0.0, 0.0, 10.0, 8.0, 12.0, 1)
    rader += ["o Fonster_A", "g Fonster"]
    rader += _obj_lada_y_upp(0.0, -0.5, 10.0, 0.5, 2.0, 9)
    rader += ["o Hus_B", "g Byggnader"]
    rader += _obj_lada_y_upp(30.0, 0.0, 6.0, 6.0, 20.0, 17)
    rader += ["l 1 2"]
    fil = tmp_path / "blender.obj"
    fil.write_text("\n".join(rader) + "\n", encoding="utf-8")

    lista = las_obj(fil, roller=[("*", "ignorera")])
    assert lista.lager == {"Byggnader": 24, "Fonster": 12}
    assert lista.delar == ()
    assert lista.ej_mesh == {"OBJ 'l'": 1}

    res = importera_3d(
        las_obj(fil, upp="y"),
        lagerroller=["Byggnader=byggnad", "Fonster=ignorera"],
        georeferens=Georeferens(E0, N0, 10.0),
    )
    b = sorted(res.modell.byggnader, key=lambda x: x.area_m2)
    assert [round(x.area_m2, 6) for x in b] == [36.0, 80.0]
    assert b[1].fotavtryck.bounds == pytest.approx((E0, N0, E0 + 10, N0 + 8))
    assert b[0].byggnadshojd_m == pytest.approx(20.0)
    assert b[1].z_bas_rh2000_m == pytest.approx(10.0)
    # Fel uppaxel ger platta "hus" på höjden 0: därför väljs den uttryckligen.
    with pytest.raises(CadBimFel, match="upp"):
        las_obj(fil, upp="x")


def test_zip_med_gltf_och_bin_packas_upp_saker(tmp_path: Path) -> None:
    import zipfile

    from lapp.modell3d import las_3d, packa_upp_3d_zip

    dok = _gltf_dokument()
    binar = base64.b64decode(dok["buffers"][0]["uri"].split(",", 1)[1])
    dok["buffers"][0]["uri"] = "modell.bin"
    z = tmp_path / "modell.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("export/modell.gltf", json.dumps(dok))
        zf.writestr("export/modell.bin", binar)
        zf.writestr("__MACOSX/export/._modell.gltf", b"skrap")
    modellfil = packa_upp_3d_zip(z, tmp_path / "ut")
    assert modellfil.name == "modell.gltf"
    assert las_3d(modellfil).lager

    farlig = tmp_path / "farlig.zip"
    with zipfile.ZipFile(farlig, "w") as zf:
        zf.writestr("modell.glb", b"glTF")
        zf.writestr("../utanfor.txt", b"x")
    with pytest.raises(CadBimFel, match="otillåten"):
        packa_upp_3d_zip(farlig, tmp_path / "ut2")
    assert not (tmp_path / "utanfor.txt").exists()

    tva = tmp_path / "tva.zip"
    with zipfile.ZipFile(tva, "w") as zf:
        zf.writestr("a.glb", b"glTF")
        zf.writestr("b.obj", b"v 0 0 0")
    with pytest.raises(CadBimFel, match="exakt en"):
        packa_upp_3d_zip(tva, tmp_path / "ut3")
