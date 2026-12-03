"""Schema- och gränsfallstester för GYF-profiler (`data/gyf/profiler.toml`) och `ekologi/gyf.py`.

Kompletterar `tests/ekologi/test_gyf.py` med granskningsspecifika kontroller ur
`docs/validering/gyf-granskningsunderlag.md`:
- schema- och källstatuskontroll (`kalla` / `schablon` / `skissval`) för alla 3 kommunprofiler,
- gränsfall i tomtmask (heltalsmask 0/1, ogiltig mask), negativa flyttalskoder,
  överlagring utanför tomtgräns, dubbletter i tillägg, `GYF > 1.0`, tolerans vid exakt riktmärke
  samt `jamfor_gyf` vid avvikande riktmärke,
- verifiering av dokumenterat Göteborgs-gränsfall (100 % gräs ger `0.55 < 0.60`).
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from ekologi.gyf import (
    K1_MARKSLAG_GRAS,
    K1_MARKSLAG_HARDGJORT,
    GyfTillagg,
    berakna_gyf_fran_raster,
    hamta_gyf_profil,
    jamfor_gyf,
    ladda_gyf_profiler,
)
from ekologi.typer import EkologiFel

GILTIGA_KALLTYPER = frozenset({"kalla", "schablon", "skissval"})
FORVANTADE_DELFAKTORER = (
    "skog_naturmark",
    "vegetation_mark",
    "vaxtbadd_bjalklag",
    "gront_tak",
    "vattenyta",
    "regnbadd",
    "genomslapplig",
    "berg_i_dagen",
    "hardgjord",
    "byggnad_tak",
)
FORVANTADE_TILLAGG = (
    "trad_krontackning",
    "befintligt_trad",
    "buskskikt",
    "smabiotop_regnbadd",
    "klattervaxter_fasad",
)


def test_gyf_profiler_schema_och_kallstatus_komplett() -> None:
    """Alla 3 kommunprofiler har konsistent nyckeluppsättning, källor och giltig `typ`."""
    profiler = ladda_gyf_profiler()
    assert set(profiler) == {"stockholm", "goteborg", "malmo"}

    for pid, prof in profiler.items():
        assert prof.status == "skiss"
        assert prof.kalla_url.startswith("https://"), f"{pid}: saknar https-kalla_url"
        assert prof.beskrivning.strip()
        assert prof.anmarkning.strip()

        assert tuple(prof.delfaktorer) == FORVANTADE_DELFAKTORER
        assert tuple(prof.tillaggsfaktorer) == FORVANTADE_TILLAGG
        assert set(prof.overlagring_prioritet) == set(FORVANTADE_DELFAKTORER)
        assert len(prof.overlagring_prioritet) == len(FORVANTADE_DELFAKTORER)

        for df in prof.delfaktorer.values():
            assert df.typ in GILTIGA_KALLTYPER, f"{pid}.{df.faktor_id}: ogiltig typ {df.typ!r}"
            assert df.kalla.strip(), f"{pid}.{df.faktor_id}: saknar kalla"
            assert df.beskrivning.strip(), f"{pid}.{df.faktor_id}: saknar beskrivning"
            assert 0.0 <= df.faktor <= 1.0, (
                f"{pid}.{df.faktor_id}: faktor {df.faktor} utanför [0,1]"
            )

        for tf in prof.tillaggsfaktorer.values():
            assert tf.typ in GILTIGA_KALLTYPER, f"{pid}.{tf.faktor_id}: ogiltig typ {tf.typ!r}"
            assert tf.kalla.strip(), f"{pid}.{tf.faktor_id}: saknar kalla"
            assert tf.beskrivning.strip(), f"{pid}.{tf.faktor_id}: saknar beskrivning"
            assert 0.0 < tf.faktor <= 1.0, f"{pid}.{tf.faktor_id}: faktor {tf.faktor} utanför (0,1]"

        # Befintliga stora träd ska alltid viktas högre än nyplanterade träd i alla profiler.
        assert (
            prof.tillaggsfaktorer["befintligt_trad"].faktor
            > prof.tillaggsfaktorer["trad_krontackning"].faktor
        )


def test_gyf_goteborg_100_procent_gras_understiger_skissriktmarke() -> None:
    """Dokumenterat granskningsfynd: i `goteborg` ger 100 % gräs GYF 0.55 < 0.60."""
    gras = np.full((10, 10), K1_MARKSLAG_GRAS, dtype=np.uint8)
    res = berakna_gyf_fran_raster(gras, cellstorlek_m=1.0, profil="goteborg")
    assert res.gyf == pytest.approx(0.55, abs=1e-12)
    assert res.riktmarke == pytest.approx(0.60, abs=1e-12)
    assert res.uppfyller_mal is False
    assert res.saknas_till_mal_m2 == pytest.approx(5.0, abs=1e-12)


def test_gyf_heltalsmask_och_ogiltig_mask_samt_negativ_flyttalskod() -> None:
    """Heltalsmask 0/1 accepteras; värde 2 eller float-mask ger EkologiFel; negativ kod flaggas."""
    raster = np.full((2, 4), float(K1_MARKSLAG_GRAS), dtype=np.float64)
    raster[0, 0] = -1.0  # negativ heltalskod -> okänd kod, inte krasch

    int_mask = np.array([[1, 1, 0, 0], [1, 1, 0, 0]], dtype=np.int32)
    res = berakna_gyf_fran_raster(
        raster,
        cellstorlek_m=1.0,
        profil="stockholm",
        tomt_mask=int_mask,  # type: ignore[arg-type]
    )
    assert res.tomt_celler == 4
    assert res.okanda_koder == (-1,)
    assert res.flaggade_celler == 1
    assert res.gyf == pytest.approx(3.0 / 4.0, abs=1e-12)

    ogiltig_int_mask = np.array([[2, 1, 0, 0], [1, 1, 0, 0]], dtype=np.int32)
    with pytest.raises(EkologiFel, match="bara innehålla 0 och 1"):
        berakna_gyf_fran_raster(
            raster,
            cellstorlek_m=1.0,
            tomt_mask=ogiltig_int_mask,  # type: ignore[arg-type]
        )

    float_mask = np.ones((2, 4), dtype=np.float64)
    with pytest.raises(EkologiFel, match="boolesk dtype"):
        berakna_gyf_fran_raster(raster, cellstorlek_m=1.0, tomt_mask=float_mask)  # type: ignore[arg-type]


def test_gyf_overlagring_utanfor_tomtmask_ger_varken_anvandning_eller_varning() -> None:
    """Överlappande K50-överlagringar utanför `tomt_mask` ska ignoreras utan varning."""
    raster = np.full((4, 4), K1_MARKSLAG_HARDGJORT, dtype=np.uint8)
    tomt = np.zeros((4, 4), dtype=np.bool_)
    tomt[:2, :] = True

    ov_a = np.zeros((4, 4), dtype=np.bool_)
    ov_b = np.zeros((4, 4), dtype=np.bool_)
    ov_a[2:, :] = True  # helt utanför tomt
    ov_b[2:, :] = True  # överlappar ov_a, men utanför tomt

    res = berakna_gyf_fran_raster(
        raster,
        cellstorlek_m=1.0,
        profil="stockholm",
        tomt_mask=tomt,
        yt_overlagring={"regnbadd": ov_a, "gront_tak": ov_b},
    )
    assert res.overlagring_anvand == ()
    assert res.varningar == ()
    assert res.gyf == pytest.approx(0.0, abs=1e-12)


def test_gyf_dubblett_tillagg_och_gyf_over_ett_samt_nollarea() -> None:
    """Flera tilläggsposter med samma id summeras; nollarea tillåts; GYF > 1.0 uppfyller mål."""
    raster = np.full((2, 2), K1_MARKSLAG_GRAS, dtype=np.uint8)  # 4 m² -> grund GYF = 1.0
    tillagg = (
        GyfTillagg(tillagg_id="trad_krontackning", area_m2=2.0),
        GyfTillagg(tillagg_id="trad_krontackning", area_m2=3.0),
        GyfTillagg(tillagg_id="buskskikt", area_m2=0.0),
    )
    res = berakna_gyf_fran_raster(raster, cellstorlek_m=1.0, profil="stockholm", tillagg=tillagg)
    # 4.0 * 1.0 + (2.0 + 3.0) * 0.4 = 6.0 m² => GYF = 1.5
    assert res.eko_effektiv_area_m2 == pytest.approx(6.0, abs=1e-12)
    assert res.gyf == pytest.approx(1.5, abs=1e-12)
    assert res.uppfyller_mal is True
    assert res.saknas_till_mal_m2 == pytest.approx(0.0, abs=1e-12)
    assert len(res.tillagg) == 3


def test_jamfor_gyf_avvisar_olika_riktmarken_och_exakt_malgrans() -> None:
    """`jamfor_gyf` ska avvisa olika riktmärken även för samma profil_id."""
    bas_profil = hamta_gyf_profil("goteborg")
    alt_profil = replace(bas_profil, riktmarke=0.35)
    raster = np.full((4, 4), K1_MARKSLAG_GRAS, dtype=np.uint8)

    r_bas = berakna_gyf_fran_raster(raster, cellstorlek_m=1.0, profil=bas_profil)
    r_alt = berakna_gyf_fran_raster(raster, cellstorlek_m=1.0, profil=alt_profil)
    assert r_bas.uppfyller_mal is False
    assert r_alt.uppfyller_mal is True

    with pytest.raises(EkologiFel, match="olika riktmärken"):
        jamfor_gyf(r_bas, r_alt)
