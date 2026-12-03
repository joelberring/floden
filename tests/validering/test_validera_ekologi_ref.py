"""Tester för `tools/validera_ekologi_ref.py` (Circuitscape & Conefor export och paritet)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tools.validera_ekologi_ref import (
    formatera_ekologi_ref_rapport_md,
    kor_ekologi_ref_validering,
    las_esri_ascii_grid,
    las_extern_circuitscape_motstand,
    las_extern_conefor_resultat,
    main,
)

from benchmark.format import FORMAT, kontrollera


def test_analytiska_referensgrafer_och_export_utan_extern_korning(tmp_path: Path) -> None:
    ut_kat = tmp_path / "export"
    dok = kor_ekologi_ref_validering(ut_katalog=ut_kat, omrade="test_r1_r5")
    kontrollera(dok)
    assert dok["format"] == FORMAT
    assert dok["installning"]["metodstatus"] == "skiss"
    assert dok["installning"]["jamford_mot_externt"] is False
    assert dok["installning"]["jamford_mot_circuitscape"] is False
    assert dok["installning"]["jamford_mot_conefor"] is False

    fall = dok["delar"]["ekologi"]["fall"]
    assert len(fall) == 2
    assert fall[0]["avvikelse"]["godkand"] is True
    assert fall[0]["avvikelse"]["varde"] < 1e-11
    assert fall[1]["status"] == "hoppas_over"
    assert fall[1]["detaljer"]["jamford_mot_externt"] is False

    # Verifiera att exporterade Circuitscape- och Conefor-filer finns och är giltiga
    r5 = fall[0]["detaljer"]["analytiskt"]["r5_export"]
    assert r5["ascii_roundtrip_ok"] is True
    mot_asc = ut_kat / r5["circuitscape_export"]["motstand_asc"]
    flack_asc = ut_kat / r5["circuitscape_export"]["flackar_asc"]
    ini_fil = ut_kat / r5["circuitscape_export"]["ini_fil"]
    noder_txt = ut_kat / r5["conefor_export"]["noder_txt"]
    avst_txt = ut_kat / r5["conefor_export"]["avstand_txt"]
    for fil in (mot_asc, flack_asc, ini_fil, noder_txt, avst_txt):
        assert fil.is_file()

    ini_text = ini_fil.read_text(encoding="utf-8")
    assert "connect_using_avg_resistances = True" in ini_text
    assert "connect_four_neighbors_only = True" in ini_text
    assert "scenario = pairwise" in ini_text

    # ASCII Grid header-kontroll
    arr, hdr = las_esri_ascii_grid(mot_asc)
    assert arr.shape == (12, 18)
    assert hdr["cellsize"] == pytest.approx(10.0)
    assert hdr["xllcorner"] == pytest.approx(100_000.0)
    assert hdr["yllcorner"] == pytest.approx(6_500_000.0)

    # Conefor-format (tab-separerat utan rubrik)
    nod_rader = noder_txt.read_text(encoding="utf-8").strip().splitlines()
    assert len(nod_rader) == 3
    assert len(nod_rader[0].split("\t")) == 2
    avst_rader = avst_txt.read_text(encoding="utf-8").strip().splitlines()
    assert len(avst_rader) == 3
    assert len(avst_rader[0].split("\t")) == 3

    md = formatera_ekologi_ref_rapport_md(dok)
    assert "Författare:" in md
    assert "Granskare:" in md
    assert "Stickprov (människa):" in md
    assert "jamford_mot_externt = false" in md
    assert "100 %" not in md


def test_extern_circuitscape_och_conefor_inlasning_och_jamforelse(tmp_path: Path) -> None:
    ut_kat = tmp_path / "export"
    bas = kor_ekologi_ref_validering(ut_katalog=ut_kat)
    r5 = bas["delar"]["ekologi"]["fall"][0]["detaljer"]["analytiskt"]["r5_export"]
    par_r: dict[str, float] = r5["floden_par_motstand"]
    cf = r5["floden_conefor"]

    # 1. Skriv standard Circuitscape 3-kolumnsfil med känd liten störning (+1e-3)
    cs_3col = tmp_path / "r5_cs_out_resistances_3columns.out"
    cs_rader = []
    for nyckel, val in sorted(par_r.items()):
        a, b = nyckel.split("-")
        cs_rader.append(f"{a} {b} {val + 1e-3:.10f}")
    cs_3col.write_text("\n".join(cs_rader) + "\n", encoding="utf-8")

    # 2. Skriv även standard Circuitscape matrisfil och verifiera parning
    cs_mat = tmp_path / "r5_cs_out_resistances.out"
    r12, r13, r23 = par_r["1-2"], par_r["1-3"], par_r["2-3"]
    cs_mat.write_text(
        "\n".join(
            [
                "0 1 2 3",
                f"1 0 {r12:.10f} {r13:.10f}",
                f"2 {r12:.10f} 0 {r23:.10f}",
                f"3 {r13:.10f} {r23:.10f} 0",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    mat_parsad = las_extern_circuitscape_motstand(cs_mat)
    assert mat_parsad[(1, 2)] == pytest.approx(r12, rel=1e-9)
    assert mat_parsad[(1, 3)] == pytest.approx(r13, rel=1e-9)
    assert mat_parsad[(2, 3)] == pytest.approx(r23, rel=1e-9)

    # 3. Skriv standard Conefor 2.6-katalog (`overall_indices.txt` + `results_all_PC.txt`)
    cf_mapp = tmp_path / "conefor_ut"
    cf_mapp.mkdir()
    (cf_mapp / "overall_indices.txt").write_text(
        "\n".join(
            [
                f"PCnum\t{cf['pc_num']:.10f}",
                f"ECA(PC)\t{cf['eca_m2'] + 0.05:.10f}",
                f"PC\t{cf['pc']:.10f}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    dpc_rader = ["Node\tdPC\tdPCintra\tdPCflux\tdPCconnector"]
    for fid, vals in sorted(cf["per_flack"].items()):
        dpc_rader.append(
            f"{fid}\t{vals['dPC']:.8f}\t{vals['dPCintra']:.8f}\t"
            f"{vals['dPCflux']:.8f}\t{vals['dPCconnector']:.8f}"
        )
    (cf_mapp / "results_all_PC.txt").write_text("\n".join(dpc_rader) + "\n", encoding="utf-8")

    parsad_cf = las_extern_conefor_resultat(cf_mapp)
    assert parsad_cf["eca_m2"] == pytest.approx(cf["eca_m2"] + 0.05, abs=1e-9)
    assert len(parsad_cf["per_flack"]) == 3

    # 4. Kör CLI end-to-end med båda externa utdata
    ut_json = tmp_path / "ut.json"
    ut_md = tmp_path / "ut.md"
    kod = main(
        [
            "--omrade",
            "r5_externt",
            "--ut-katalog",
            str(ut_kat),
            "--extern-circuitscape",
            str(cs_3col),
            "--extern-conefor",
            str(cf_mapp),
            "--ut-json",
            str(ut_json),
            "--ut-md",
            str(ut_md),
        ]
    )
    assert kod == 0
    dok = json.loads(ut_json.read_text(encoding="utf-8"))
    kontrollera(dok)
    assert dok["installning"]["jamford_mot_externt"] is True
    assert dok["installning"]["jamford_mot_circuitscape"] is True
    assert dok["installning"]["jamford_mot_conefor"] is True

    ext = dok["delar"]["ekologi"]["fall"][1]["detaljer"]["externt"]
    assert ext["circuitscape"]["antal_jamforda_par"] == 3
    assert ext["circuitscape"]["max_abs_fel"] == pytest.approx(1e-3, abs=1e-8)
    assert ext["conefor"]["antal_jamforda_flackar"] == 3
    assert ext["conefor"]["skalarer"]["eca_m2"]["abs_avvikelse"] == pytest.approx(0.05, abs=1e-7)
    assert ext["conefor"]["max_abs_fel_dpc_procentenheter"] < 1e-7


def test_extern_ekologi_felhantering_inga_tysta_fel(tmp_path: Path) -> None:
    assert main(["--extern-circuitscape", str(tmp_path / "saknas.out")]) == 2
    assert main(["--extern-conefor", str(tmp_path / "saknas_conefor")]) == 2
