"""Tester för broöppningar (`BroSpan`), NMD-undantag under bro och recipientklassning."""

from __future__ import annotations

import zipfile
from pathlib import Path

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, Polygon

from kommuner.konfig import BroarKonfig
from kommuner.vattenytor import (
    VattenKomponentDiagnos,
    las_broar,
    las_broar_och_kaj,
    skapa_bro_oppningar,
    vattenytor_for_rutor_med_diagnos,
)
from markmodell.rutnat import Ruta

E0, N0 = 150000.0, 6400000.0


def _skriv_baskarta_zip_med_broar(tmp_path: Path) -> Path:
    mapp = tmp_path / "baskarta"
    mapp.mkdir(parents=True, exist_ok=True)

    # Kanal längs E = 150050 (nord-sydlig) + bäck + två broar (en över kanalen, en torr viadukt)
    hydro = gpd.GeoDataFrame(
        {"typ": ["Strandlinje", "Kaj"]},
        geometry=[
            LineString([(E0 + 45.0, N0, 0.2), (E0 + 45.0, N0 + 100.0, 0.2)]),
            LineString([(E0 + 55.0, N0, 0.2), (E0 + 55.0, N0 + 100.0, 0.2)]),
        ],
        crs="EPSG:3011",
    )
    bro_over_kanal = Polygon(
        [
            (E0 + 42.0, N0 + 44.0),
            (E0 + 58.0, N0 + 44.0),
            (E0 + 58.0, N0 + 56.0),
            (E0 + 42.0, N0 + 56.0),
            (E0 + 42.0, N0 + 44.0),
        ]
    )
    torr_viadukt = Polygon(
        [
            (E0 + 5.0, N0 + 45.0),
            (E0 + 15.0, N0 + 45.0),
            (E0 + 15.0, N0 + 55.0),
            (E0 + 5.0, N0 + 55.0),
            (E0 + 5.0, N0 + 45.0),
        ]
    )
    samf = gpd.GeoDataFrame(
        {"typ": ["Brofäste", "Brofäste"]},
        geometry=[bro_over_kanal, torr_viadukt],
        crs="EPSG:3011",
    )

    gpkg = mapp / "baskarta.gpkg"
    hydro.to_file(gpkg, driver="GPKG", layer="hydrografi_l")
    samf.to_file(gpkg, driver="GPKG", layer="samferdsel_s")

    zpath = tmp_path / "baskarta.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.write(gpkg, arcname="baskarta.gpkg")
    return zpath


def test_las_broar_exkluderar_torr_viadukt_och_nmd_bro_ger_obruten_kanal(tmp_path: Path) -> None:
    """`las_broar` filtrerar torr viadukt, NMD 51/52/53 undantas under bro, Oppning skapas."""
    zpath = _skriv_baskarta_zip_med_broar(tmp_path)
    konfig = BroarKonfig(
        lager_monster="(?i)^samferdsel",
        objekt_falt="typ",
        objekt_monster="(?i)^bro",
        vatten_lager_monster="(?i)^hydrografi_l$",
        vatten_objekt_monster="(?i)^(strandlinje|kaj|bäck|dike)",
        huvudvattendrag_monster="(?i)^(kaj|bäck)",
        vatten_avstand_m=5.0,
        min_bredd_m=6.0,
        max_spann_m=80.0,
        recipient_min_yta_m2=2_500.0,
    )
    spann, huvud, varn = las_broar(
        [zpath],
        konfig,
        bbox_publicering=(E0, N0, E0 + 100.0, N0 + 100.0),
        epsg_publicering=3011,
    )
    assert not varn
    assert len(spann) == 1  # bara bron över kanalen; den torra viadukten vid E+10 sorteras bort
    assert len(huvud) == 1  # Kaj

    ruta = Ruta(E0, N0, 100.0, 0.0, 1.0)
    z = np.full(ruta.form_rc, 2.5, dtype=np.float32)
    z[:, 45:55] = -2.0  # kanalfåra (rad 0 är norrut)

    nmd = np.full(ruta.form_rc, 51, dtype=np.uint8)
    nmd[:, 45:55] = 61  # vatten i kanalen
    # NMD hårdgjort (52) täcker bron över kanalen i rader 44..56: utan undantag klipps kanalen!
    nmd[44:56, 40:60] = 52

    strand = [
        np.array([[E0 + 45.0, N0, 0.2], [E0 + 45.0, N0 + 100.0, 0.2]], dtype=np.float64),
        np.array([[E0 + 55.0, N0, 0.2], [E0 + 55.0, N0 + 100.0, 0.2]], dtype=np.float64),
    ]
    rec_ut: list[np.ndarray] = []
    res, diag = vattenytor_for_rutor_med_diagnos(
        [(ruta, z)],
        strand,
        marginal_m=0.2,
        max_avstand_m=6.0,
        nmd_per_ruta=[nmd],
        bro_span=spann,
        recipient_min_yta_m2=2_500.0,
        huvudvattendrag_linjer=huvud,
        recipient_ut=rec_ut,
    )
    vmask, vniva = res[0]
    assert len(rec_ut) == 1
    assert np.all(vmask[:, 45:55])  # obrutet vatten genom hela brospannet!
    assert np.all(rec_ut[0][:, 45:55])
    assert len([d for d in diag if d.status == "godkand"]) == 1
    assert diag[0].ar_recipient is True

    opp = skapa_bro_oppningar(spann, [(ruta, vmask, vniva)])
    assert len(opp) == 1
    assert opp[0].typ == "passage"
    assert opp[0].kalla == "baskarta_bro"
    assert abs(opp[0].botten_rh2000 - 0.2) < 1e-4


def test_recipientklassning_smadamm_vs_stor_sjo_vs_rand_och_huvudvattendrag() -> None:
    """Inre < 2 500 m² damm blir sluten; >= 2 500 m², rand eller huvudvattendrag blir recipient."""
    ruta_v = Ruta(E0, N0, 120.0, 0.0, 2.0)  # 60x60 celler à 4 m² = 14 400 m²
    ruta_o = Ruta(E0 + 120.0, N0, 120.0, 0.0, 2.0)

    z_v = np.full(ruta_v.form_rc, 5.0, dtype=np.float32)
    z_o = np.full(ruta_o.form_rc, 5.0, dtype=np.float32)

    # 1) Isolerad smådamm i mitten av västra rutan (8x8 celler = 64 * 4 = 256 m² < 2 500 m²)
    z_v[20:28, 10:18] = 1.0
    # 2) Stor damm i västra rutan (30x25 celler = 3 000 m² >= 2 500 m²) utan randanslutning
    z_v[30:55, 25:55] = 1.5
    # 3) Liten damm som korsar inre rutskarv (x = E0+120) utan ytterrand -> ej recipient!
    z_v[5:10, 56:60] = 2.0
    z_o[5:10, 0:4] = 2.0
    # 4) Liten bäckdamm (< 2 500 m²) ansluten till huvudvattendrag i östra rutan
    z_o[40:44, 20:24] = 1.2
    # 5) Liten vik (< 2 500 m²) som når östra ytterrands-kanten
    z_o[20:24, 56:60] = 0.5

    strand = [
        np.array([[E0 + 20.0, N0 + 70.0, 2.0], [E0 + 36.0, N0 + 70.0, 2.0]]),  # smådamm 1
        np.array([[E0 + 50.0, N0 + 25.0, 2.2], [E0 + 108.0, N0 + 25.0, 2.2]]),  # stor sjö 2
        np.array([[E0 + 112.0, N0 + 105.0, 2.5], [E0 + 128.0, N0 + 105.0, 2.5]]),  # skarvdamm 3
        np.array([[E0 + 160.0, N0 + 36.0, 2.0], [E0 + 168.0, N0 + 36.0, 2.0]]),  # bäckdamm 4
        np.array([[E0 + 232.0, N0 + 76.0, 1.5], [E0 + 240.0, N0 + 76.0, 1.5]]),  # ytterrand 5
    ]
    huvud = [
        np.array([[E0 + 164.0, N0 + 36.0, 2.0], [E0 + 164.0, N0 + 32.0, 2.0]]),
    ]

    rec_ut: list[np.ndarray] = []
    res, diag = vattenytor_for_rutor_med_diagnos(
        [(ruta_v, z_v), (ruta_o, z_o)],
        strand,
        marginal_m=0.2,
        max_avstand_m=20.0,
        recipient_min_yta_m2=2_500.0,
        huvudvattendrag_linjer=huvud,
        ytter_bbox_3011=(E0, N0, E0 + 240.0, N0 + 120.0),
        recipient_ut=rec_ut,
    )
    vm_v, _ = res[0]
    vm_o, _ = res[1]
    rm_v, rm_o = rec_ut[0], rec_ut[1]

    # Smådamm 1: vatten finns men inte recipient
    assert np.all(vm_v[20:28, 10:18])
    assert not np.any(rm_v[20:28, 10:18])

    # Stor sjö 2 (>= 2 500 m²): recipient
    assert np.all(vm_v[30:55, 25:55])
    assert np.all(rm_v[30:55, 25:55])

    # Inre skarvdamm 3: ska IKKE bli recipient bara för att den korsar inre rutskarv!
    assert np.all(vm_v[5:10, 56:60])
    assert np.all(vm_o[5:10, 0:4])
    assert not np.any(rm_v[5:10, 56:60])
    assert not np.any(rm_o[5:10, 0:4])

    # Bäckdamm 4 (huvudvattendrag): recipient
    assert np.all(vm_o[40:44, 20:24])
    assert np.all(rm_o[40:44, 20:24])

    # Ytterrand 5: recipient
    assert np.all(vm_o[20:24, 56:60])
    assert np.all(rm_o[20:24, 56:60])

    godk = [d for d in diag if isinstance(d, VattenKomponentDiagnos) and d.status == "godkand"]
    assert sum(1 for d in godk if d.ar_recipient) == 3
    assert sum(1 for d in godk if not d.ar_recipient) == 2


def test_realschema_brofaste_idnr_kaj_barriar_och_torra_kajer(tmp_path: Path) -> None:
    """Realschema (Brofäste/idnr/Kaj/Strandlinje): exakt id, noll kajgrävning, barriär & kanal."""
    from markmodell.hinder_oppningar import brann_in_oppningar, oppning_mask_i_ruta
    from sankgraf.typer import MARKSLAG_VATTEN

    mapp = tmp_path / "baskarta_real"
    mapp.mkdir(parents=True, exist_ok=True)

    # kommunikation.shp med filtrerade rader före Brofäste (regression för kalla_id/iloc-bugg)
    kom = gpd.GeoDataFrame(
        {
            "typ": ["Parkering", "Gångbana", "Brofäste", "Brofäste", "Brofäste"],
            "idnr": ["11111111", "22222222", "56890399", "56890214", "99990001"],
        },
        geometry=[
            Polygon(
                [
                    (E0 + 5, N0 + 5),
                    (E0 + 10, N0 + 5),
                    (E0 + 10, N0 + 10),
                    (E0 + 5, N0 + 10),
                    (E0 + 5, N0 + 5),
                ]
            ),
            Polygon(
                [
                    (E0 + 12, N0 + 5),
                    (E0 + 16, N0 + 5),
                    (E0 + 16, N0 + 10),
                    (E0 + 12, N0 + 10),
                    (E0 + 12, N0 + 5),
                ]
            ),
            # Bred bro över kanalen inkl. 10 m landfästen på båda sidor (total bredd ~30 m)
            Polygon(
                [
                    (E0 + 35, N0 + 58),
                    (E0 + 65, N0 + 58),
                    (E0 + 65, N0 + 70),
                    (E0 + 35, N0 + 70),
                    (E0 + 35, N0 + 58),
                ]
            ),
            # Andra bron söderut över samma kanal
            Polygon(
                [
                    (E0 + 38, N0 + 28),
                    (E0 + 62, N0 + 28),
                    (E0 + 62, N0 + 36),
                    (E0 + 38, N0 + 36),
                    (E0 + 38, N0 + 28),
                ]
            ),
            # Torr viadukt långt från vatten
            Polygon(
                [
                    (E0 + 85, N0 + 15),
                    (E0 + 105, N0 + 15),
                    (E0 + 105, N0 + 25),
                    (E0 + 85, N0 + 25),
                    (E0 + 85, N0 + 15),
                ]
            ),
        ],
        crs="EPSG:3011",
    )
    kom.to_file(mapp / "kommunikation.shp")

    hydro = gpd.GeoDataFrame(
        {
            "typ": [
                "Kaj, brygga, fundament etc",
                "Strandlinje",
                "Strandlinje",
                "Strandlinje",
            ]
        },
        geometry=[
            # Kaj bara längs nedre halvan — övre kanalfickan (y=72..105) ligger >12 m bort
            LineString([(E0 + 44.5, N0 + 10.0, 0.2), (E0 + 44.5, N0 + 58.0, 0.2)]),
            # Västra och östra kanalstrandlinjen (sammanhängande)
            LineString([(E0 + 44.5, N0 + 10.0, 0.2), (E0 + 44.5, N0 + 105.0, 0.2)]),
            LineString([(E0 + 55.5, N0 + 10.0, 0.2), (E0 + 55.5, N0 + 105.0, 0.2)]),
            # Isolerad parkdamm (20x20 = 400 m²) bakom kajen utan koppling till Kaj/kanal
            LineString(
                [
                    (E0 + 10.0, N0 + 15.0, 1.0),
                    (E0 + 30.0, N0 + 15.0, 1.0),
                    (E0 + 30.0, N0 + 35.0, 1.0),
                    (E0 + 10.0, N0 + 35.0, 1.0),
                    (E0 + 10.0, N0 + 15.0, 1.0),
                ]
            ),
        ],
        crs="EPSG:3011",
    )
    hydro.to_file(mapp / "hydrografi_l.shp")

    zip_fil = tmp_path / "baskarta_real.zip"
    with zipfile.ZipFile(zip_fil, "w") as zf:
        for f in mapp.rglob("*"):
            if f.is_file():
                zf.write(f, f.name)

    konfig = BroarKonfig(
        lager_monster="kommunikation",
        objekt_falt="typ",
        objekt_monster="Brofäste",
        huvudvattendrag_monster="Kaj|Bäck",
        huvudvattendrag_avstand_m=35.0,
    )
    spann, huvud, _ = las_broar(
        [zip_fil],
        konfig,
        bbox_publicering=(E0, N0, E0 + 120, N0 + 120),
        epsg_publicering=3011,
    )
    assert {sp.kalla_id for sp in spann} == {"56890399", "56890214"}
    assert len(huvud) == 1

    # Bygg strand- & barriärlinjer ur hydrografi_l
    strand = [
        np.asarray(g.coords, dtype=np.float64)
        for g, t in zip(hydro.geometry, hydro["typ"], strict=True)
        if t == "Strandlinje"
    ]
    barriar = [
        np.asarray(g.coords, dtype=np.float64)
        for g, t in zip(hydro.geometry, hydro["typ"], strict=True)
        if "Kaj" in t
    ]

    ruta = Ruta(E0, N0, 120.0, 0.0, 1.0)
    z = np.full((120, 120), 3.0, dtype=np.float32)  # torra kajer +3.0 m
    # Södra och norra kanalfickan (< 2 500 m² var)
    z[120 - 58 : 120 - 12, 45:55] = -0.30
    z[120 - 104 : 120 - 70, 45:55] = -0.30
    # Grunt brodäck / LiDAR-ekon -0.08 m under 56890399 (bryter rå z < lokal_niva - 0.2)
    z[120 - 70 : 120 - 58, 45:55] = -0.08
    # Under-vatten-cell rakt på Kaj-barriären vid x = 44.5, y = 30.5 (rad = 120-31 = 89, kol = 44)
    z[89, 44] = -0.28
    # Isolerad parkdamm (400 m² på nivå +1.0 -> botten +0.5)
    z[120 - 35 : 120 - 15, 10:30] = 0.50

    rec_ut: list[np.ndarray] = []
    res, diag = vattenytor_for_rutor_med_diagnos(
        [(ruta, z)],
        strand,
        marginal_m=0.2,
        max_avstand_m=2.0,
        barriar_linjer=barriar,
        bro_span=spann,
        huvudvattendrag_linjer=huvud,
        huvudvattendrag_avstand_m=35.0,
        recipient_min_yta_m2=2_500.0,
        recipient_ut=rec_ut,
    )
    vm, vn = res[0]
    rm = rec_ut[0]

    # Defekt 1C: under-vatten-cell på barriärlinjen ska absorberas i vatten & recipient
    assert bool(vm[89, 44]) is True
    assert bool(rm[89, 44]) is True
    # Torra kajen bakom barriären stannar torr
    assert not bool(vm[89, 43])

    # Defekt 1B: både södra och norra kanalfickan + bropassagen är vatten och recipient
    assert np.all(vm[120 - 100 : 120 - 72, 46:54])
    assert np.all(rm[120 - 100 : 120 - 72, 46:54])
    assert np.all(vm[120 - 56 : 120 - 14, 46:54])
    assert np.all(rm[120 - 56 : 120 - 14, 46:54])
    assert np.all(vm[120 - 69 : 120 - 59, 46:54])
    assert np.all(vm[120 - 34 : 120 - 16, 11:29])
    assert not np.any(rm[120 - 34 : 120 - 16, 11:29])

    # Defekt 1A: Oppning ska hålla kanalbredd, ALDRIG gräva ner torra kajer, och sätta VATTEN
    oppningar = skapa_bro_oppningar(spann, [(ruta, vm, vn)])
    assert len(oppningar) >= 1
    assert any(o.bredd_m <= 14.0 for o in oppningar)
    slag = np.ones((120, 120), dtype=np.uint8)
    z_efter, slag_efter = brann_in_oppningar(z, slag, ruta, oppningar)
    grävda_kajer = (z > 1.0) & ((z - z_efter) > 0.5) & (~vm)
    assert int(np.sum(grävda_kajer)) == 0
    for opp in oppningar:
        traff = oppning_mask_i_ruta(opp, ruta)
        if traff is not None:
            omask, (r0, r1, c0, c1) = traff
            assert np.all(slag_efter[r0:r1, c0:c1][omask] == MARKSLAG_VATTEN)


def test_kaj_koppling_kraver_oppen_forankring_och_isolerad_parkdamm_forblir_sluten(
    tmp_path: Path,
) -> None:
    """`Kaj` överbryggar förankrad kanalficka men självpromoverar aldrig isolerad parkdamm."""
    mapp = tmp_path / "baskarta_kaj_forankring"
    mapp.mkdir(parents=True, exist_ok=True)

    hydro = gpd.GeoDataFrame(
        {
            "typ": [
                "Strandlinje",  # 0: södra huvudkanal (når y=0 ytterrand -> öppen recipient)
                "Strandlinje",  # 1: inre kanalficka (< 2 500 m², når ej rand, 12 m från huvudkanal)
                "Strandlinje",  # 2: isolerad parkdamm på +21.8 m (400 m²) med egen brygga
                "Kaj, brygga, fundament etc",  # 3: kaj som förankrar kanalfickan till huvudkanal
                "Kaj, brygga, fundament etc",  # 4: brygga vid den höga parkdammen (+22.0 m)
            ]
        },
        geometry=[
            LineString([(E0 + 90.0, N0, 0.1), (E0 + 90.0, N0 + 50.0, 0.1)]),
            LineString([(E0 + 90.0, N0 + 62.0, 0.1), (E0 + 90.0, N0 + 95.0, 0.1)]),
            LineString(
                [
                    (E0 + 15.0, N0 + 20.0, 21.8),
                    (E0 + 35.0, N0 + 20.0, 21.8),
                    (E0 + 35.0, N0 + 40.0, 21.8),
                    (E0 + 15.0, N0 + 40.0, 21.8),
                    (E0 + 15.0, N0 + 20.0, 21.8),
                ]
            ),
            LineString([(E0 + 88.0, N0 + 35.0, 0.1), (E0 + 88.0, N0 + 75.0, 0.1)]),
            LineString([(E0 + 13.0, N0 + 22.0, 22.0), (E0 + 13.0, N0 + 38.0, 22.0)]),
        ],
        crs="EPSG:3011",
    )
    hydro.to_file(mapp / "hydrografi_l.shp")

    kom = gpd.GeoDataFrame(
        {"typ": ["Brofäste"], "idnr": ["1"]},
        geometry=[
            Polygon(
                [
                    (E0 + 84.0, N0 + 20.0),
                    (E0 + 102.0, N0 + 20.0),
                    (E0 + 102.0, N0 + 28.0),
                    (E0 + 84.0, N0 + 28.0),
                    (E0 + 84.0, N0 + 20.0),
                ]
            )
        ],
        crs="EPSG:3011",
    )
    kom.to_file(mapp / "kommunikation.shp")

    zip_fil = tmp_path / "baskarta_kaj.zip"
    with zipfile.ZipFile(zip_fil, "w") as zf:
        for f in mapp.rglob("*"):
            if f.is_file():
                zf.write(f, f.name)

    konfig = BroarKonfig(
        lager_monster="(?i)^kommunikation$",
        objekt_falt="typ",
        objekt_monster="(?i)^brofäste$",
        huvudvattendrag_monster="(?i)^bäck",
        kaj_koppling_monster="(?i)^kaj",
        huvudvattendrag_avstand_m=35.0,
    )
    spann, huvud, kaj, _ = las_broar_och_kaj(
        [zip_fil],
        konfig,
        bbox_publicering=(E0, N0, E0 + 120.0, N0 + 120.0),
        epsg_publicering=3011,
    )
    assert huvud == []
    assert len(kaj) == 2

    ruta = Ruta(E0, N0, 120.0, 0.0, 1.0)
    z = np.full((120, 120), 25.0, dtype=np.float32)
    z[:, 85:] = 3.0  # låglänt kajplan längs kanalen
    z[120 - 50 : 120 - 0, 88:96] = -1.0  # södra huvudkanal (når södra kanten)
    z[120 - 95 : 120 - 62, 88:96] = -1.0  # avskild inre kanalficka (8*33 = 264 m² < 2 500 m²)
    z[120 - 40 : 120 - 20, 15:35] = 20.5  # isolerad parkdamm (400 m²) vid +21.8 m

    strand = [
        np.asarray(g.coords, dtype=np.float64)
        for g, t in zip(hydro.geometry, hydro["typ"], strict=True)
        if t == "Strandlinje"
    ]
    rec_ut: list[np.ndarray] = []
    res, diag = vattenytor_for_rutor_med_diagnos(
        [(ruta, z)],
        strand,
        marginal_m=0.2,
        max_avstand_m=2.0,
        bro_span=spann,
        huvudvattendrag_linjer=huvud,
        huvudvattendrag_avstand_m=35.0,
        recipient_min_yta_m2=2_500.0,
        recipient_ut=rec_ut,
        kaj_koppling_linjer=kaj,
    )
    vm, _ = res[0]
    rm = rec_ut[0]

    # Södra huvudkanal + förankrad inre kanalficka blir båda vatten och öppen recipient
    assert np.all(vm[120 - 48 : 120 - 2, 89:95])
    assert np.all(rm[120 - 48 : 120 - 2, 89:95])
    assert np.all(vm[120 - 93 : 120 - 64, 89:95])
    assert np.all(rm[120 - 93 : 120 - 64, 89:95])

    # Isolerad parkdamm med egen brygga blir vatten men förblir sluten sänka (ej recipient)
    assert np.all(vm[120 - 38 : 120 - 22, 17:33])
    assert not np.any(rm[120 - 38 : 120 - 22, 17:33])
    godk = [d for d in diag if d.status == "godkand"]
    assert sum(1 for d in godk if d.ar_recipient) == 2
    assert sum(1 for d in godk if not d.ar_recipient) == 1

