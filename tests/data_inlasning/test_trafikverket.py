"""Nätverksfria enhets-, säkerhets- och filinläsningstester för `data_inlasning.trafikverket`."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import LineString, MultiLineString, Point

from data_inlasning.cache import DataInlasningFel
from data_inlasning.trafikverket import (
    TRAFIKVERKET_API_URL,
    TrafikLank,
    bygg_trafikverket_xml_fraga,
    hamta_trafikverket_vagnat,
    kontrollera_trafikverket_url,
    las_kommunal_trafik_fil,
    las_lastkajen_trafik_gpkg,
    normalisera_gatunamn,
    tolka_trafikverket_svar,
)
from gemensamt.koordinater import EPSG_INTERN, EPSG_LANTMATERIET, transformera

# Centralt område i Stockholm (EPSG:3011)
BBOX_3011 = (150000.0, 6580000.0, 150400.0, 6580400.0)


def _linje_3011_till_3006_wkt(pts_3011: list[tuple[float, float]]) -> str:
    pts_3006 = [transformera(e, n, EPSG_INTERN, EPSG_LANTMATERIET) for e, n in pts_3011]
    koord = ", ".join(f"{e:.3f} {n:.3f}" for e, n in pts_3006)
    return f"LINESTRING ({koord})"


def test_trafikverket_url_allowlist_och_ssrf_skydd() -> None:
    """Strikt HTTPS + värd-allowlist blockerar HTTP, okända värdar och inloggningsuppgifter."""
    kontrollera_trafikverket_url(TRAFIKVERKET_API_URL)

    for dalig_url in (
        "http://api.trafikinfo.trafikverket.se/v2/data.json",
        "https://evil.example.com/v2/data.json",
        "https://api.trafikinfo.trafikverket.se.evil.com/v2/data.json",
        "https://user:pass@api.trafikinfo.trafikverket.se/v2/data.json",
        "file:///etc/passwd",
    ):
        with pytest.raises(DataInlasningFel):
            kontrollera_trafikverket_url(dalig_url)


def test_trafikverket_api_klient_nätverksfri_omprojicering_och_inga_pahittade_adt() -> None:
    """Hämtar NVDB via injicerad hamtare, omprojicerar 3006->3011 och lämnar saknad ÅDT som None."""
    anrop: list[tuple[str, bytes, Mapping[str, str]]] = []
    wkt_gata1 = _linje_3011_till_3006_wkt([(150050.0, 6580100.0), (150350.0, 6580100.0)])
    wkt_gata2 = _linje_3011_till_3006_wkt([(150100.0, 6580050.0), (150100.0, 6580350.0)])
    # Länk utanför bbox ska filtreras bort
    wkt_utanfor = _linje_3011_till_3006_wkt([(152000.0, 6582000.0), (152200.0, 6582000.0)])

    svar_json = {
        "RESPONSE": {
            "RESULT": [
                {
                    "RoadData": [
                        {
                            "LinkId": "nvdb_1",
                            "StreetName": "Sveavägen",
                            "RoadMainNumber": "73",
                            "RoadOwner": "Kommunal",
                            "SpeedLimit": 50,
                            "NumberOfLanes": 4,
                            "Geometry": {"SWEREF99TM": wkt_gata1},
                        },
                        {
                            "LinkId": "nvdb_2",
                            "StreetName": "Drottninggatan",
                            "RoadOwner": "Kommunal",
                            "SpeedLimit": 30,
                            "NumberOfLanes": 2,
                            "AverageDailyTraffic": 4200,
                            "HeavyVehiclePercentage": 6.5,
                            "MeasurementYear": 2024,
                            "Geometry": {"SWEREF99TM": wkt_gata2},
                        },
                        {
                            "LinkId": "nvdb_utanfor",
                            "StreetName": "Fjärrgatan",
                            "SpeedLimit": 70,
                            "Geometry": {"SWEREF99TM": wkt_utanfor},
                        },
                    ]
                }
            ]
        }
    }

    def fake_hamtare(url: str, body: bytes, headers: Mapping[str, str]) -> bytes:
        anrop.append((url, body, headers))
        return json.dumps(svar_json).encode("utf-8")

    hemlig_nyckel = "tv-super-secret-key-987654"
    lankar = hamta_trafikverket_vagnat(
        BBOX_3011,
        api_nyckel=hemlig_nyckel,
        hamtare=fake_hamtare,
    )

    assert len(anrop) == 1
    assert anrop[0][0] == TRAFIKVERKET_API_URL
    assert b'objecttype="Trafik"' in anrop[0][1]
    assert b'namespace="V\xc3\xa4gdata.TRAFIK_DK_O"' in anrop[0][1] or b"TRAFIK_DK_O" in anrop[0][1]
    assert b'schemaversion="1.2"' in anrop[0][1]
    assert b'name="Deleted" value="false"' in anrop[0][1]
    assert b"Geometry.WKT-SWEREF99TM-3D" in anrop[0][1]
    assert hemlig_nyckel.encode("utf-8") in anrop[0][1]

    assert [lk.lank_id for lk in lankar] == ["nvdb_1", "nvdb_2"]
    lk1, lk2 = lankar

    # Sveavägen saknar ÅDT -> hård regel: ALLA tre trafikfält är None (aldrig påhittat!).
    assert lk1.gatunamn == "Sveavägen"
    assert lk1.vagnummer == "73"
    assert lk1.vaghallare == "Kommunal"
    assert lk1.hastighet_km_h == 50.0
    assert lk1.korfalt == 4
    assert lk1.adt_fordon_dygn is None
    assert lk1.andel_tung_pct is None
    assert lk1.adt_kalla is None
    assert lk1.koordinater_3011[0][0] == pytest.approx(150050.0, abs=0.05)
    assert lk1.koordinater_3011[0][1] == pytest.approx(6580100.0, abs=0.05)

    # Drottninggatan har ÅDT och tung andel.
    assert lk2.adt_fordon_dygn == 4200.0
    assert lk2.andel_tung_pct == 6.5
    assert lk2.matar == 2024
    assert lk2.adt_kalla == "Trafikverket NVDB"
    assert hemlig_nyckel not in repr(lankar)


def test_trafikverket_nyckel_lacker_aldrig_i_felmeddelanden() -> None:
    """API-nyckeln saneras alltid ur felmeddelanden även om hämtaren kastar nyckeln i felet."""
    hemlig = "tv-secret-token-xyz-123"

    def krasch_hamtare(url: str, body: bytes, headers: Mapping[str, str]) -> bytes:
        raise RuntimeError(f"HTTP 401 för nyckel {hemlig} på {url}")

    with pytest.raises(DataInlasningFel) as exc_info:
        hamta_trafikverket_vagnat(BBOX_3011, api_nyckel=hemlig, hamtare=krasch_hamtare)
    assert hemlig not in str(exc_info.value)
    assert "***" in str(exc_info.value)

    # XML-escaping förhindrar XML-injektion i nyckel/parametrar.
    xml_bytes = bygg_trafikverket_xml_fraga(BBOX_3011, api_nyckel='nyckel"<>&')
    assert b"&quot;" in xml_bytes and b"&lt;" in xml_bytes

    # API ERROR-block ger tydligt DataInlasningFel.
    with pytest.raises(DataInlasningFel, match="Ogiltig fråga"):
        tolka_trafikverket_svar({"RESPONSE": {"RESULT": [{"ERROR": {"MESSAGE": "Ogiltig fråga"}}]}})


def test_las_lastkajen_trafik_gpkg_och_geojson(tmp_path: Path) -> None:
    """Läser Lastkajen GPKG (3006 -> 3011), räknar tung % och bevarar saknad ÅDT som None."""
    p1 = [
        transformera(e, n, EPSG_INTERN, EPSG_LANTMATERIET)
        for e, n in ((150020.0, 6580150.0), (150380.0, 6580150.0))
    ]
    p2 = [
        transformera(e, n, EPSG_INTERN, EPSG_LANTMATERIET)
        for e, n in ((150200.0, 6580020.0), (150200.0, 6580500.0))
    ]
    p3 = [
        transformera(e, n, EPSG_INTERN, EPSG_LANTMATERIET)
        for e, n in ((150050.0, 6580250.0), (150150.0, 6580250.0))
    ]

    gdf = gpd.GeoDataFrame(
        {
            "RLID": ["rlid_1", "rlid_2", "rlid_3"],
            "gatunamn": ["Haga Nygata", "Sprängkullsgatan", "Skolgatan"],
            "väghållare": ["kommunal", "statlig", "kommunal"],
            "HTHAST": [30, 50, 30],
            "antal_körfält": [2, 4, 2],
            "ÅDT_total": [10000.0, 8000.0, None],
            "ÅDT_tung": [1250.0, None, 300.0],  # rlid_3 saknar ÅDT_total -> tung måste bli None!
            "mätår": [2025, 2023, None],
            "mätmetod": ["slangmätning", None, None],
        },
        geometry=[LineString(p1), LineString(p2), MultiLineString([LineString(p3)])],
        crs=f"EPSG:{EPSG_LANTMATERIET}",
    )
    gpkg_fil = tmp_path / "lastkajen_utdrag.gpkg"
    gdf.to_file(gpkg_fil, driver="GPKG")

    lankar = las_lastkajen_trafik_gpkg(gpkg_fil, bbox_3011=BBOX_3011)
    assert [lk.lank_id for lk in lankar] == ["rlid_1", "rlid_2", "rlid_3"]

    lk1, lk2, lk3 = lankar
    assert lk1.adt_fordon_dygn == 10000.0
    assert lk1.andel_tung_pct == pytest.approx(12.5, abs=0.01)
    assert lk1.matar == 2025
    assert lk1.adt_kalla == "Trafikverket Lastkajen (slangmätning)"
    assert lk1.hastighet_km_h == 30.0
    assert lk1.korfalt == 2

    # rlid_2 klipptes vid n_max = 6580400 och saknar ÅDT_tung -> andel_tung_pct är None!
    assert lk2.adt_fordon_dygn == 8000.0
    assert lk2.andel_tung_pct is None
    assert lk2.adt_kalla == "Trafikverket Lastkajen"
    assert max(n for _, n in lk2.koordinater_3011) == pytest.approx(6580400.0, abs=0.05)

    # rlid_3 saknar ÅDT_total -> hård regel: adt, andel_tung_pct och adt_kalla ALLA None!
    assert lk3.adt_fordon_dygn is None
    assert lk3.andel_tung_pct is None
    assert lk3.adt_kalla is None

    # GeoPackage utan CRS utan kall_epsg ger tydligt DataInlasningFel (aldrig gissning).
    utan_crs = gpd.GeoDataFrame(
        {"RLID": ["x"], "ÅDT_total": [1000.0]},
        geometry=[LineString([(150050.0, 6580050.0), (150150.0, 6580050.0)])],
    )
    gpkg_utan_crs = tmp_path / "utan_crs.gpkg"
    utan_crs.to_file(gpkg_utan_crs, driver="GPKG")
    with pytest.raises(DataInlasningFel, match="saknar koordinatsystem"):
        las_lastkajen_trafik_gpkg(gpkg_utan_crs)


def test_las_kommunal_trafik_fil_csv_och_geojson_matchning_med_osakerhet(tmp_path: Path) -> None:
    """Matchar kommunala CSV/GeoJSON deterministiskt och flaggar tvetydighet med osaker=True."""
    assert normalisera_gatunamn("  Södra Allégatan - 12 ") == "södra allégatan 12"

    bas_lankar = [
        TrafikLank(
            lank_id="v_1",
            koordinater_3011=((150020.0, 6580100.0), (150180.0, 6580100.0)),
            gatunamn="Södra Allégatan",
            hastighet_km_h=40.0,
        ),
        TrafikLank(
            lank_id="v_2",
            koordinater_3011=((150020.0, 6580200.0), (150180.0, 6580200.0)),
            gatunamn="Vasagatan",
            hastighet_km_h=None,
        ),
        TrafikLank(
            lank_id="v_3",
            koordinater_3011=((150020.0, 6580300.0), (150180.0, 6580300.0)),
            gatunamn="Lilla Torggränd",
            hastighet_km_h=30.0,
        ),
    ]

    # 1. CSV med Göteborgs trafikmängdskatalog (ÅMVD, tung %, hastighet):
    #    - Södra Allégatan: entydig matchning -> osaker=False
    #    - Vasagatan: två motstridiga poster utan koordinater -> tvetydig matchning -> osaker=True!
    #    - Lilla Torggränd: saknas i CSV -> adt/tung/kalla = None
    csv_fil = tmp_path / "goteborg_trafik.csv"
    csv_fil.write_text(
        "gatunamn;ÅMVD;tung_pct;hastighet_km_h;mätår\n"
        "Södra Allégatan;14500;8,5;40;2025\n"
        "Vasagatan;9200;5,0;30;2024\n"
        "Vasagatan;11800;6,0;30;2025\n",
        encoding="utf-8",
    )

    matchade = las_kommunal_trafik_fil(
        csv_fil,
        vagnat_lankar=bas_lankar,
        bbox_3011=BBOX_3011,
        adt_kalla="Göteborgs Stad trafikmängdskatalog",
    )
    per_id = {lk.lank_id: lk for lk in matchade}
    assert per_id["v_1"].adt_fordon_dygn == 14500.0
    assert per_id["v_1"].andel_tung_pct == 8.5
    assert per_id["v_1"].osaker is False
    assert per_id["v_1"].adt_kalla == "Göteborgs Stad trafikmängdskatalog"

    assert per_id["v_2"].adt_fordon_dygn == 11800.0  # nyaste mätår deterministiskt
    assert per_id["v_2"].hastighet_km_h == 30.0  # fylldes från kommunfil när väglänken saknade
    assert per_id["v_2"].osaker is True  # tvetydig matchning tydligt flaggad!

    assert per_id["v_3"].adt_fordon_dygn is None
    assert per_id["v_3"].andel_tung_pct is None
    assert per_id["v_3"].adt_kalla is None

    # 2. Rumslig GeoJSON med mätpunkter: två punkter nära samma gata med olika ÅMVD -> osaker=True
    gdf_pkt = gpd.GeoDataFrame(
        {
            "id": ["m_a", "m_b"],
            "gatunamn": ["Södra Allégatan", "Södra Allégatan"],
            "ÅMVD": [14000.0, 15500.0],
            "tung_pct": [8.0, 9.0],
            "mätår": [2025, 2025],
        },
        geometry=[Point(150100.0, 6580102.0), Point(150105.0, 6580103.0)],
        crs=f"EPSG:{EPSG_INTERN}",
    )
    geojson_fil = tmp_path / "matpunkter.geojson"
    gdf_pkt.to_file(geojson_fil, driver="GeoJSON")
    matchade_pkt = las_kommunal_trafik_fil(
        geojson_fil,
        vagnat_lankar=[bas_lankar[0]],
        kall_epsg=EPSG_INTERN,
    )
    assert len(matchade_pkt) == 1
    assert matchade_pkt[0].osaker is True
    assert matchade_pkt[0].adt_fordon_dygn in (14000.0, 15500.0)

    # 3. Direkt inläsning av kommunal linje-GeoPackage utan vagnat_lankar
    gdf_linje = gpd.GeoDataFrame(
        {"lank_id": ["k_1"], "gatunamn": ["Linnégatan"], "ÅMVD": [12300.0], "tung_pct": [7.5]},
        geometry=[LineString([(150050.0, 6580050.0), (150250.0, 6580050.0)])],
        crs=f"EPSG:{EPSG_INTERN}",
    )
    linje_gpkg = tmp_path / "kommun_linjer.gpkg"
    gdf_linje.to_file(linje_gpkg, driver="GPKG")
    direkt = las_kommunal_trafik_fil(linje_gpkg, bbox_3011=BBOX_3011)
    assert len(direkt) == 1
    assert direkt[0].gatunamn == "Linnégatan"
    assert direkt[0].adt_fordon_dygn == 12300.0
    assert direkt[0].vaghallare == "kommunal"


def test_trafikverket_quadtree_sub_tiling_goteborg_och_deduplicering() -> None:
    """Delar upp 8x8 km Göteborgsyta i 4 kvadranter, deduplicerar gränslänkar och klipper."""
    import xml.etree.ElementTree as ET

    from shapely.geometry import box

    # goteborg-centrum kärna [-212461.09, 6411565.29, -207461.09, 6416565.29] + 1.5 km buffert
    gbg_extent = (-213961.09, 6410065.29, -205961.09, 6418065.29)
    mid_e = 0.5 * (gbg_extent[0] + gbg_extent[2])  # -209961.09
    mid_n = 0.5 * (gbg_extent[1] + gbg_extent[3])  # 6414065.29

    # 12 väglänkar: SV, SO, NV, NO, gränsöverskridande med/utan ID samt länk utanför yttre bbox.
    def _post(
        link_id: str | None, pts_3011: list[tuple[float, float]], namn: str
    ) -> dict[str, object]:
        obj: dict[str, object] = {
            "StreetName": namn,
            "SpeedLimit": 50,
            "Geometry": {"SWEREF99TM": _linje_3011_till_3006_wkt(pts_3011)},
        }
        if link_id is not None:
            obj["LinkId"] = link_id
        return obj

    sv1 = (-213500.0, 6410500.0), (-212500.0, 6410500.0)
    sv2 = (-213000.0, 6411000.0), (-212000.0, 6411000.0)
    sv3 = (-213200.0, 6411500.0), (-212200.0, 6411500.0)
    so1 = (-209000.0, 6410500.0), (-208000.0, 6410500.0)
    so2 = (-209000.0, 6411200.0), (-208000.0, 6411200.0)
    nv1 = (-213500.0, 6415000.0), (-212500.0, 6415000.0)
    nv2 = (-213000.0, 6416000.0), (-212000.0, 6416000.0)
    no1 = (-209000.0, 6415000.0), (-208000.0, 6415000.0)
    no2 = (-209000.0, 6416000.0), (-208000.0, 6416000.0)
    # Gränsöverskridande över mittlinjen e = -209961.09
    kors_id = (mid_e - 400.0, mid_n - 500.0), (mid_e + 400.0, mid_n - 500.0)
    kors_utan_id = (mid_e - 300.0, mid_n + 500.0), (mid_e + 300.0, mid_n + 500.0)
    # Sträcker sig utanför yttre gräns i NO
    yttre = (-206500.0, 6417000.0), (-205000.0, 6417000.0)

    alla_poster: list[tuple[LineString, dict[str, object]]] = []
    for lid, pts, namn in (
        ("sv_1", list(sv1), "SV 1"),
        ("sv_2", list(sv2), "SV 2"),
        ("sv_3", list(sv3), "SV 3"),
        ("so_1", list(so1), "SO 1"),
        ("so_2", list(so2), "SO 2"),
        ("nv_1", list(nv1), "NV 1"),
        ("nv_2", list(nv2), "NV 2"),
        ("no_1", list(no1), "NO 1"),
        ("no_2", list(no2), "NO 2"),
        ("kors_med_id", list(kors_id), "Allén"),
        (None, list(kors_utan_id), "Namnlös Bro"),
        ("yttre_1", list(yttre), "Utfart"),
    ):
        pts_3006 = [transformera(e, n, EPSG_INTERN, EPSG_LANTMATERIET) for e, n in pts]
        alla_poster.append((LineString(pts_3006), _post(lid, pts, namn)))

    queried_boxes: list[tuple[float, float, float, float]] = []

    def fake_hamtare(_url: str, body: bytes, _headers: Mapping[str, str]) -> bytes:
        rot = ET.fromstring(body.decode("utf-8"))
        q = rot.find("QUERY")
        assert q is not None
        limit_val = int(q.attrib["limit"])
        within = q.find(".//WITHIN")
        assert within is not None
        p0_str, p1_str = within.attrib["value"].split(",")
        e0_q, n0_q = (float(v) for v in p0_str.strip().split())
        e1_q, n1_q = (float(v) for v in p1_str.strip().split())
        queried_boxes.append((e0_q, n0_q, e1_q, n1_q))
        q_box = box(e0_q, n0_q, e1_q, n1_q)
        traffar = [post for geom, post in alla_poster if geom.intersects(q_box)][:limit_val]
        return json.dumps({"RESPONSE": {"RESULT": [{"RoadData": traffar}]}}).encode("utf-8")

    lankar = hamta_trafikverket_vagnat(
        gbg_extent,
        api_nyckel="tv-test-key",
        hamtare=fake_hamtare,
        limit=5,
    )

    # 1 yttre anrop (fick 5 == limit) + 4 kvadranter (alla < 5)
    assert len(queried_boxes) == 5
    assert len(lankar) == 12

    per_id = {lk.lank_id: lk for lk in lankar}
    assert "kors_med_id" in per_id
    # Gränsöverskridande länk får inte delas vid mid_e och inte dupliceras!
    kors_lank = per_id["kors_med_id"]
    assert kors_lank.koordinater_3011[0][0] == pytest.approx(mid_e - 400.0, abs=0.05)
    assert kors_lank.koordinater_3011[-1][0] == pytest.approx(mid_e + 400.0, abs=0.05)

    # ID-lös gränsöverskridande länk får ett enda unikt nvdb_*-ID utan kollision och är odelad!
    idlosa = [lk for lk in lankar if lk.gatunamn == "Namnlös Bro"]
    assert len(idlosa) == 1
    assert idlosa[0].lank_id.startswith("nvdb_")
    assert idlosa[0].koordinater_3011[0][0] == pytest.approx(mid_e - 300.0, abs=0.05)
    assert idlosa[0].koordinater_3011[-1][0] == pytest.approx(mid_e + 300.0, abs=0.05)

    # Yttre länk klipps mot yttre bbox e_max = -205961.09
    max_e = max(e for e, _ in per_id["yttre_1"].koordinater_3011)
    assert max_e == pytest.approx(gbg_extent[2], abs=0.05)


def test_trafikverket_oaterkallig_grans_ger_tydligt_fel_utan_nyckellackage() -> None:
    """Om även minsta delruta når limit kastas tydligt DataInlasningFel utan API-nyckel."""
    hemlig_raw = "  tv-secret-key-999  "
    hemlig_strip = hemlig_raw.strip()
    wkt = _linje_3011_till_3006_wkt([(-210000.0, 6414000.0), (-209900.0, 6414000.0)])

    def alltid_full(_url: str, _body: bytes, _headers: Mapping[str, str]) -> bytes:
        poster = [
            {
                "LinkId": f"id_{i}",
                "Geometry": {"SWEREF99TM": wkt},
                "ErrorHint": hemlig_strip,
            }
            for i in range(5)
        ]
        return json.dumps({"RESPONSE": {"RESULT": [{"RoadData": poster}]}}).encode("utf-8")

    with pytest.raises(DataInlasningFel) as exc_info:
        hamta_trafikverket_vagnat(
            (-213961.09, 6410065.29, -205961.09, 6418065.29),
            api_nyckel=hemlig_raw,
            hamtare=alltid_full,
            limit=5,
            max_djup=1,
        )
    msg = str(exc_info.value)
    assert "trunkerades" in msg
    assert "limit=5" in msg
    assert "djup=1" in msg
    assert hemlig_strip not in msg
    assert hemlig_raw not in msg

    # Även min_rut_m-gräns ska utlösa tydligt fel
    with pytest.raises(DataInlasningFel, match="trunkerades"):
        hamta_trafikverket_vagnat(
            (-210040.0, 6414000.0, -210000.0, 6414040.0),
            api_nyckel=hemlig_strip,
            hamtare=alltid_full,
            limit=5,
            max_djup=6,
            min_rut_m=50.0,
        )


def test_trafikverket_klippta_linkid_over_rutor_skarvas_och_garanterar_unika_lank_id() -> None:
    """Delruteklippta fragment med samma LinkId skarvas eller disambigueras för unika lank_id."""
    import xml.etree.ElementTree as ET

    gbg_extent = (-213961.09, 6410065.29, -205961.09, 6418065.29)
    mid_e = 0.5 * (gbg_extent[0] + gbg_extent[2])  # -209961.09
    mid_n = 0.5 * (gbg_extent[1] + gbg_extent[3])  # 6414065.29

    # 1. L_CLIP: angränsande fragment mellan SV och SO (vänd riktning + 0.002 m glapp)
    wkt_clip_sv = _linje_3011_till_3006_wkt(
        [(mid_e - 300.0, mid_n - 500.0), (mid_e, mid_n - 500.0)]
    )
    wkt_clip_so_rev = _linje_3011_till_3006_wkt(
        [(mid_e + 300.0, mid_n - 500.0), (mid_e + 0.002, mid_n - 500.0)]
    )

    # 2. L_DISJOINT: två åtskilda fragment med samma LinkId -> ska ge #0 och #1
    wkt_disj_sv = _linje_3011_till_3006_wkt(
        [(mid_e - 400.0, mid_n - 700.0), (mid_e - 200.0, mid_n - 700.0)]
    )
    wkt_disj_so = _linje_3011_till_3006_wkt(
        [(mid_e + 200.0, mid_n - 700.0), (mid_e + 400.0, mid_n - 700.0)]
    )

    # 3. L_ATTR_DIFF: två fragment med olika hastighet/attribut -> ska ge #0 och #1
    wkt_attr_nv = _linje_3011_till_3006_wkt(
        [(mid_e - 200.0, mid_n + 700.0), (mid_e, mid_n + 700.0)]
    )
    wkt_attr_no = _linje_3011_till_3006_wkt(
        [(mid_e, mid_n + 700.0), (mid_e + 200.0, mid_n + 700.0)]
    )

    # 4. L_DUP_REV: identisk geometri i omvänd riktning från två rutor -> ska kollapsa till 1
    wkt_dup_fwd = _linje_3011_till_3006_wkt(
        [(mid_e - 100.0, mid_n + 200.0), (mid_e + 100.0, mid_n + 200.0)]
    )
    wkt_dup_rev = _linje_3011_till_3006_wkt(
        [(mid_e + 100.0, mid_n + 200.0), (mid_e - 100.0, mid_n + 200.0)]
    )

    def _tv_post(link_id: str, namn: str, hast: int, wkt: str) -> dict[str, object]:
        return {
            "LinkId": link_id,
            "StreetName": namn,
            "SpeedLimit": hast,
            "Geometry": {"SWEREF99TM": wkt},
        }

    def fake_hamtare(_url: str, body: bytes, _headers: Mapping[str, str]) -> bytes:
        rot = ET.fromstring(body.decode("utf-8"))
        within = rot.find(".//WITHIN")
        assert within is not None
        p0_str, p1_str = within.attrib["value"].split(",")
        e0_q, n0_q = (float(v) for v in p0_str.strip().split())
        e1_q, n1_q = (float(v) for v in p1_str.strip().split())
        # Rotanrop (> 6 km i 3006) returnerar >= limit=3 poster för att utlösa kvadträd
        if (e1_q - e0_q) > 6000.0:
            poster = [
                _tv_post("L_CLIP", "Skarvgatan", 50, wkt_clip_sv),
                _tv_post("L_DISJOINT", "Avbrottsgatan", 40, wkt_disj_sv),
                _tv_post("L_DUP_REV", "Dubbelgatan", 50, wkt_dup_fwd),
            ]
            return json.dumps({"RESPONSE": {"RESULT": [{"RoadData": poster}]}}).encode("utf-8")

        mid_3006_e, mid_3006_n = transformera(mid_e, mid_n, EPSG_INTERN, EPSG_LANTMATERIET)
        ar_vast = e1_q <= mid_3006_e + 500.0
        ar_syd = n1_q <= mid_3006_n + 500.0
        if ar_vast and ar_syd:  # SV
            poster = [
                _tv_post("L_CLIP", "Skarvgatan", 50, wkt_clip_sv),
                _tv_post("L_DISJOINT", "Avbrottsgatan", 40, wkt_disj_sv),
            ]
        elif (not ar_vast) and ar_syd:  # SO
            poster = [
                _tv_post("L_CLIP", "Skarvgatan", 50, wkt_clip_so_rev),
                _tv_post("L_DISJOINT", "Avbrottsgatan", 40, wkt_disj_so),
            ]
        elif ar_vast and (not ar_syd):  # NV
            poster = [
                _tv_post("L_ATTR_DIFF", "Skyltgatan", 30, wkt_attr_nv),
                _tv_post("L_DUP_REV", "Dubbelgatan", 50, wkt_dup_fwd),
            ]
        else:  # NO
            poster = [
                _tv_post("L_ATTR_DIFF", "Skyltgatan", 50, wkt_attr_no),
                _tv_post("L_DUP_REV", "Dubbelgatan", 50, wkt_dup_rev),
            ]
        return json.dumps({"RESPONSE": {"RESULT": [{"RoadData": poster}]}}).encode("utf-8")

    lankar = hamta_trafikverket_vagnat(
        gbg_extent,
        api_nyckel="tv-clip-key",
        hamtare=fake_hamtare,
        limit=3,
    )

    assert len({lk.lank_id for lk in lankar}) == len(lankar)
    per_id = {lk.lank_id: lk for lk in lankar}

    # L_CLIP ska vara sammanskarvad till en enda sammanhängande länk med full längd (600 m)
    assert "L_CLIP" in per_id
    clip_linje = LineString(per_id["L_CLIP"].koordinater_3011)
    assert clip_linje.length == pytest.approx(600.0, abs=0.1)

    # L_DUP_REV ska kollapsa identiska omvända koordinatsekvenser till en enda länk
    assert "L_DUP_REV" in per_id
    assert LineString(per_id["L_DUP_REV"].koordinater_3011).length == pytest.approx(200.0, abs=0.1)

    # L_DISJOINT och L_ATTR_DIFF ska behålla båda delgeometrierna med disambiguerade unika ID:n
    assert "L_DISJOINT#0" in per_id and "L_DISJOINT#1" in per_id
    assert "L_ATTR_DIFF#0" in per_id and "L_ATTR_DIFF#1" in per_id
    hast_diff = {per_id["L_ATTR_DIFF#0"].hastighet_km_h, per_id["L_ATTR_DIFF#1"].hastighet_km_h}
    assert hast_diff == {30.0, 50.0}


def test_trafikverket_trafik_v12_schema_wkt_3d_och_nvdb_berikning() -> None:
    """Tolkar Trafik v1.2 (WKT-SWEREF99TM-3D, Element_Id, ÅDT, Mätårsperiod, dict) + NVDB."""
    import xml.etree.ElementTree as ET

    p3006 = [
        transformera(e, n, EPSG_INTERN, EPSG_LANTMATERIET)
        for e, n in ((150050.0, 6580120.0), (150350.0, 6580120.0))
    ]
    wkt_3d = (
        f"LINESTRING Z ({p3006[0][0]:.3f} {p3006[0][1]:.3f} 12.5, "
        f"{p3006[1][0]:.3f} {p3006[1][1]:.3f} 13.0)"
    )
    p_wgs84 = [
        transformera(e, n, EPSG_INTERN, 4326)
        for e, n in ((150100.0, 6580220.0), (150250.0, 6580220.0))
    ]
    wkt_wgs84_3d = (
        f"LINESTRING Z ({p_wgs84[0][0]:.6f} {p_wgs84[0][1]:.6f} 8.0, "
        f"{p_wgs84[1][0]:.6f} {p_wgs84[1][1]:.6f} 9.0)"
    )

    anropade_objekt: list[str] = []

    def fake_hamtare(_url: str, body: bytes, _headers: Mapping[str, str]) -> bytes:
        rot = ET.fromstring(body.decode("utf-8"))
        q = rot.find("QUERY")
        assert q is not None
        obj = q.attrib["objecttype"]
        anropade_objekt.append(obj)
        if obj == "Trafik":
            assert q.attrib["namespace"] == "Vägdata.TRAFIK_DK_O"
            assert q.attrib["schemaversion"] == "1.2"
            assert q.find("FILTER/AND/EQ[@name='Deleted'][@value='false']") is not None
            return json.dumps(
                {
                    "RESPONSE": {
                        "RESULT": [
                            {
                                "Trafik": [
                                    {
                                        "GID": 9001,
                                        "Element_Id": "el-gbg-1",
                                        "Feature_Oid": "feat-1",
                                        "ÅDT_fordon": 12000,
                                        "ÅDT_lastbilar": 960,
                                        "Mätårsperiod": 202405,
                                        "Mätmetod": {"Code": "1", "Value": "Slangmätning"},
                                        "Osäkerhet_fordon": 120,
                                        "Geometry": {"WKT-SWEREF99TM-3D": wkt_3d},
                                    },
                                    {
                                        "GID": 9002,
                                        "Feature_Oid": "feat-2",
                                        "AADT": 5000,
                                        "AADTHeavyVehicles": 250,
                                        "Mätårsperiod": 202311,
                                        "Körfältsantal": 2,
                                        "Högsta_tillåtna_hastighet": 40,
                                        "Väghållarnamn": {"Code": "K", "Value": "Göteborgs Stad"},
                                        "Geometry": {"WKT-WGS84-3D": wkt_wgs84_3d},
                                    },
                                ]
                            }
                        ]
                    }
                }
            ).encode("utf-8")
        if obj == "Gatunamn":
            return json.dumps(
                {
                    "RESPONSE": {
                        "RESULT": [
                            {"Gatunamn": [{"Element_Id": "el-gbg-1", "Namn": "Kungsportsavenyen"}]}
                        ]
                    }
                }
            ).encode("utf-8")
        if obj == "Hastighetsgräns":
            return json.dumps(
                {
                    "RESPONSE": {
                        "RESULT": [
                            {
                                "Hastighetsgräns": [
                                    {"Element_Id": "el-gbg-1", "Högsta_tillåtna_hastighet": 50}
                                ]
                            }
                        ]
                    }
                }
            ).encode("utf-8")
        if obj == "Väghållare":
            raise RuntimeError("simulerat fel i valfri Väghållare-berikning")
        if obj == "Vägnummer":
            return json.dumps(
                {
                    "RESPONSE": {
                        "RESULT": [{"Vägnummer": [{"Element_Id": "el-gbg-1", "Huvudnummer": 45}]}]
                    }
                }
            ).encode("utf-8")
        raise AssertionError(f"Oväntat objecttype: {obj}")

    lankar = hamta_trafikverket_vagnat(
        BBOX_3011,
        api_nyckel="tv-v12-key",
        hamtare=fake_hamtare,
        hamta_nvdb_attribut=True,
    )
    assert anropade_objekt == ["Trafik", "Gatunamn", "Hastighetsgräns", "Väghållare", "Vägnummer"]
    per_id = {lk.lank_id: lk for lk in lankar}
    assert set(per_id) == {"el-gbg-1", "feat-2"}

    lk1 = per_id["el-gbg-1"]
    assert lk1.adt_fordon_dygn == 12000.0
    assert lk1.andel_tung_pct == pytest.approx(8.0, abs=0.01)
    assert lk1.matar == 2024
    assert lk1.adt_kalla == "Trafikverket NVDB (Slangmätning)"
    assert lk1.osaker is True
    assert lk1.gatunamn == "Kungsportsavenyen"
    assert lk1.hastighet_km_h == 50.0
    assert lk1.vagnummer == "45"
    assert lk1.vaghallare is None

    lk2 = per_id["feat-2"]
    assert lk2.adt_fordon_dygn == 5000.0
    assert lk2.andel_tung_pct == pytest.approx(5.0, abs=0.01)
    assert lk2.matar == 2023
    assert lk2.korfalt == 2
    assert lk2.hastighet_km_h == 40.0
    assert lk2.vaghallare == "Göteborgs Stad"


def test_trafikverket_http_error_laser_felbody_saneras_och_intersects_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_standard_post_hamtare läser/sanerar HTTP 400-body; INTERSECTS används som fallback."""
    import email.message
    import io
    import urllib.error
    import urllib.request

    hemlig = "tv-http400-secret"
    wkt_3d = _linje_3011_till_3006_wkt([(150050.0, 6580120.0), (150350.0, 6580120.0)])

    class _FakeResp:
        def __init__(self, data: bytes) -> None:
            self._data = data

        def read(self) -> bytes:
            return self._data

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    anrop_xml: list[bytes] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 25.0) -> _FakeResp:  # noqa: ARG001
        kropp = req.data if isinstance(req.data, bytes) else b""
        anrop_xml.append(kropp)
        if b"<WITHIN " in kropp:
            err_json = json.dumps(
                {
                    "RESPONSE": {
                        "RESULT": [
                            {
                                "ERROR": {
                                    "SOURCE": "Request",
                                    "MESSAGE": f"Invalid spatial operator for key={hemlig}",
                                }
                            }
                        ]
                    }
                }
            ).encode("utf-8")
            raise urllib.error.HTTPError(
                TRAFIKVERKET_API_URL,
                400,
                "Bad Request",
                email.message.Message(),
                io.BytesIO(err_json),
            )
        if b'objecttype="Trafik"' in kropp:
            return _FakeResp(
                json.dumps(
                    {
                        "RESPONSE": {
                            "RESULT": [
                                {
                                    "Trafik": [
                                        {
                                            "Element_Id": "el-intersects-1",
                                            "ÅDT_fordon": 3100,
                                            "Geometry": {"WKT-SWEREF99TM-3D": wkt_3d},
                                        }
                                    ]
                                }
                            ]
                        }
                    }
                ).encode("utf-8")
            )
        return _FakeResp(json.dumps({"RESPONSE": {"RESULT": [{}]}}).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    lankar = hamta_trafikverket_vagnat(BBOX_3011, api_nyckel=hemlig, hamtare=None)
    assert len(lankar) == 1
    assert lankar[0].lank_id == "el-intersects-1"
    assert lankar[0].adt_fordon_dygn == 3100.0
    assert b"<WITHIN " in anrop_xml[0]
    assert b"<INTERSECTS " in anrop_xml[1]
    assert b"POLYGON((" in anrop_xml[1]

    # Kontrollera också att direkt 400 (när INTERSECTS också ger 400) ger sanerad ERROR.MESSAGE
    def alltid_400(_req: urllib.request.Request, timeout: float = 25.0) -> _FakeResp:  # noqa: ARG001
        err_json = json.dumps(
            {
                "RESPONSE": {
                    "RESULT": [
                        {"ERROR": {"SOURCE": "Request", "MESSAGE": f"Bad filter key={hemlig}"}}
                    ]
                }
            }
        ).encode("utf-8")
        raise urllib.error.HTTPError(
            TRAFIKVERKET_API_URL, 400, "Bad Request", email.message.Message(), io.BytesIO(err_json)
        )

    monkeypatch.setattr(urllib.request, "urlopen", alltid_400)
    with pytest.raises(DataInlasningFel) as exc_info:
        hamta_trafikverket_vagnat(BBOX_3011, api_nyckel=hemlig, hamtare=None)
    msg = str(exc_info.value)
    assert "HTTP 400" in msg
    assert "Request: Bad filter" in msg
    assert hemlig not in msg
    assert "***" in msg
