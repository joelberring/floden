# SPDX-License-Identifier: GPL-3.0-or-later
"""Tester för arbetare vid behov (S5k): start/radering hos en falsk molnleverantör, budget,
dataklass-spärren och att Hetzner-token aldrig syns. Inga anrop mot någon riktig molntjänst.
"""

from __future__ import annotations

import io
import json
import logging
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from drift import arbetarserver_cli
from drift.arbetare_cli import ArbetareFel, JobbKorUtfall, kor_arbetare, las_molnarbetare_flagga
from drift.arbetarserver import (
    ETIKETT_PRIS,
    ArbetarRegister,
    ArbetarserverKonfig,
    HetznerKlient,
    MolnFel,
    MolnServer,
    Pris,
    PrisOkantFel,
    SkapaBegaran,
    StartUpptagenFel,
    avstam_mot_hetzner,
    bygg_tidsbegransad_arbetartoken,
    bygg_user_data,
    dataklass_sparr_orsak,
    far_skickas_till_molnarbetare,
    godkann_korning,
    kor_ett_varv,
    las_arbetarserver_konfig,
    planera,
    samla_lage,
    status,
    tolka_hetzner_pris,
    tolka_pris_etikett,
)
from drift.jobbko import JobbKo, JobbPost
from floden.cli import main

T0 = 1_796_100_000.0  # 2026-12-01 04:40 UTC; testerna styr klockan själva
HEMLIG = "hz-TEST-TOKEN-0123456789abcdefSECRET"
PRIS = Pris(
    mikroeur_per_enhet=100_000, enhet_s=3600, server_mikroeur=99_000, ipv4_mikroeur=1_000,
    kalla="test",
)


class Klocka:
    def __init__(self, t: float = T0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class FalskKlient:
    """Falsk molnleverantör: håller servrar i minnet och loggar varje anrop."""

    def __init__(
        self, klocka: Klocka, pris: Pris | None = PRIS, *, ignorera_etiketter: bool = False
    ) -> None:
        self.klocka = klocka
        self.pris = pris
        self.ignorera_etiketter = ignorera_etiketter
        self.radera_fel: set[int] = set()
        self.fordrojd_radering = False
        self._raderas: dict[int, MolnServer] = {}
        self.servrar: dict[int, MolnServer] = {}
        self.anrop: list[tuple[str, Any]] = []
        self.user_data: list[str] = []
        self._nasta = 100

    def las_pris(self, servertyp: str, plats: str, *, ipv4: bool) -> Pris:
        self.anrop.append(("pris", servertyp))
        if self.pris is None:
            raise PrisOkantFel("Inget pris för servertypen i testet.")
        return self.pris

    def lista_servrar(self, etiketter: Mapping[str, str]) -> list[MolnServer]:
        self.anrop.append(("lista", dict(etiketter)))
        if self._raderas:
            # Hetzner raderar asynkront: servern syns ett listanrop till efter DELETE.
            synliga = list(self._raderas.values())
            self._raderas.clear()
            return synliga + [
                s for s in self.servrar.values()
                if all(s.etiketter.get(k) == v for k, v in etiketter.items())
            ]
        if self.ignorera_etiketter:
            return list(self.servrar.values())
        return [
            s for s in self.servrar.values()
            if all(s.etiketter.get(k) == v for k, v in etiketter.items())
        ]

    def skapa_server(self, begaran: SkapaBegaran) -> MolnServer:
        self.anrop.append(("skapa", begaran.namn))
        self.user_data.append(begaran.user_data)
        self._nasta += 1
        s = MolnServer(self._nasta, begaran.namn, self.klocka(), dict(begaran.etiketter))
        self.servrar[s.server_id] = s
        return s

    def radera_server(self, server_id: int) -> None:
        self.anrop.append(("radera", server_id))
        if server_id in self.radera_fel:
            raise MolnFel("Hetzner svarade 503 på DELETE: unavailable")
        if server_id not in self.servrar:
            raise MolnFel("Hetzner svarade 404 på DELETE: not_found", status_kod=404)
        server = self.servrar.pop(server_id)
        if self.fordrojd_radering:
            self._raderas[server_id] = server

    def typer(self, typ: str) -> list[Any]:
        return [a for t, a in self.anrop if t == typ]


KONFIG = ArbetarserverKonfig(aktiv=True, krav_godkannande=False)


def _ko(tmp_path: Path, klocka: Klocka) -> JobbKo:
    ko = JobbKo(tmp_path / "drift" / "jobbko.sqlite", klocka=klocka)
    ko.satt_kvot("org-1", max_aktiva_jobb=50, manadsbudget_sek=0.0)
    return ko


def _jobb(ko: JobbKo, **nyttolast: Any) -> JobbPost:
    last = {"klass": "liten", "dataklass": "oppet", **nyttolast}
    return ko.lagg_till("org-1", "konto-1", "proj-1", "2d", last, 0.0)


def _varv(konfig: ArbetarserverKonfig, ko: JobbKo, klient: FalskKlient, klocka: Klocka) -> Any:
    return kor_ett_varv(konfig, ko, klient, torrkor=False, nu=klocka())


# --- start, ingen dubbelstart, tomgång ---------------------------------------------------------


def test_startar_arbetare_nar_oppet_jobb_vantar(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)

    res = _varv(KONFIG, ko, klient, klocka)

    assert res.fel == []
    assert len(klient.typer("skapa")) == 1
    namn = klient.typer("skapa")[0]
    rad = ArbetarRegister(ko).hamta(namn)
    assert rad is not None and rad.status == "aktiv" and rad.pris_mikroeur_per_enhet == 100_000
    server = next(iter(klient.servrar.values()))
    assert server.etiketter["floden-roll"] == "arbetare"
    assert server.etiketter[ETIKETT_PRIS] == "100000"
    assert res.plan.uppskattning is not None
    assert res.plan.uppskattning.till_dict()["uppskattning"] is True


def test_ingen_start_utan_vantande_jobb(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    # Utan klass stannar jobbet lokalt; typen rapport är inget arbetarjobb.
    ko.lagg_till("org-1", "k", "p", "2d", {"dataklass": "oppet"}, 0.0)
    ko.lagg_till("org-1", "k", "p", "rapport", {"klass": "liten", "dataklass": "oppet"}, 0.0)

    res = _varv(KONFIG, ko, klient, klocka)

    assert klient.typer("skapa") == []
    assert res.plan.vantande_jobb == ()
    assert klient.typer("pris") == []  # priset läses bara när en start är aktuell


def test_ingen_dubbelstart(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)
    _jobb(ko)

    _varv(KONFIG, ko, klient, klocka)
    klocka.t += 60
    res = _varv(KONFIG, ko, klient, klocka)

    assert len(klient.typer("skapa")) == 1
    assert res.plan.start_nekad == "en arbetare finns redan eller raderas (högst en åt gången)"
    # Databasen stoppar också en andra levande server av samma klass.
    with pytest.raises(StartUpptagenFel):
        ArbetarRegister(ko).reservera_start("floden-arbetare-x", "liten", PRIS, klocka(),
                                            godkannande_id=None)


def test_raderas_efter_tomgang_men_inte_fore(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    jobb = _jobb(ko)
    _varv(KONFIG, ko, klient, klocka)
    namn = klient.typer("skapa")[0]

    klocka.t += 120
    leasat = ko.hamta_nasta(namn, 99_999, urval=far_skickas_till_molnarbetare)
    assert leasat is not None and leasat.jobb_id == jobb.jobb_id
    klocka.t += 600  # jobbet pågår längre än tomgångstiden: ingen radering
    _varv(KONFIG, ko, klient, klocka)
    assert klient.typer("radera") == []
    ko.slutfor(jobb.jobb_id, namn, 0.0)

    klocka.t += 9 * 60
    _varv(KONFIG, ko, klient, klocka)
    assert klient.typer("radera") == []

    klocka.t += 2 * 60
    res = _varv(KONFIG, ko, klient, klocka)
    assert len(klient.typer("radera")) == 1
    assert any("tomgång" in a["orsak"] for a in res.utforda if a["typ"] == "radera")
    rad = ArbetarRegister(ko).hamta(namn)
    assert rad is not None and rad.status == "raderad"
    # Bokfört: servern levde 2 + 10 + 9 + 2 = 23 min -> en påbörjad timme.
    manad = res.plan.budget["ar_manad"]
    assert ko.serverkostnad_manad_mikroeur(manad, "liten") == 100_000


def test_hogsta_livslangd_raderar_aven_med_pagaende_jobb(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)
    _varv(KONFIG, ko, klient, klocka)
    namn = klient.typer("skapa")[0]
    assert ko.hamta_nasta(namn, lease_sekunder=99_999) is not None

    klocka.t += 3 * 3600 + 60
    res = _varv(KONFIG, ko, klient, klocka)

    assert len(klient.typer("radera")) == 1
    assert any(a["orsak"] == "högsta livslängd nådd" for a in res.utforda)
    # Tre påbörjade timmar plus den fjärde som just påbörjats vid raderingen.
    assert ko.bokforda_serverenheter(namn) == 4


# --- omstart och föräldralösa -----------------------------------------------------------------


def test_foraldralos_server_raderas(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    etiketter = {**KONFIG.etiketter(), ETIKETT_PRIS: "100000"}
    klient.servrar[7] = MolnServer(7, "floden-arbetare-liten-gammal", klocka.t - 1800, etiketter)
    # En server i en annan instans (t.ex. test) rörs inte.
    annan = {**etiketter, "floden-instans": "test"}
    klient.servrar[8] = MolnServer(8, "floden-arbetare-liten-test", klocka.t - 1800, annan)

    res = _varv(KONFIG, ko, klient, klocka)

    assert klient.typer("radera") == [7]
    assert 8 in klient.servrar
    assert any("föräldralös" in a["orsak"] for a in res.utforda)
    # Även den föräldralösa serverns påbörjade timme bokförs (pris ur etiketten).
    assert ko.bokforda_serverenheter("floden-arbetare-liten-gammal") == 1


def test_omstart_harleder_laget_ur_listan_och_kon(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)
    _varv(KONFIG, ko, klient, klocka)
    namn = klient.typer("skapa")[0]
    assert ko.hamta_nasta(namn, lease_sekunder=99_999) is not None

    # "Basservern startar om": nya objekt mot samma databasfil, samma leverantörslista.
    klocka.t += 1800
    ko2 = JobbKo(ko.db_sokvag, klocka=klocka)
    res = _varv(KONFIG, ko2, klient, klocka)

    assert klient.typer("radera") == []
    assert len(klient.typer("skapa")) == 1
    assert res.fel == []


def test_registerrad_utan_server_markeras(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)
    _varv(KONFIG, ko, klient, klocka)
    namn = klient.typer("skapa")[0]
    klient.servrar.clear()  # raderad utanför Floden (t.ex. i konsolen)

    klocka.t += 60
    _varv(KONFIG, ko, klient, klocka)

    rad = ArbetarRegister(ko).hamta(namn)
    assert rad is not None and rad.status == "raderad"


# --- budget ------------------------------------------------------------------------------------


def test_budget_nekar_nar_varsta_fallet_overskrider_taket(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)
    konfig = replace(KONFIG, budget_eur_per_manad=0.35)  # värsta fall 4 h x 0,10 = 0,40 euro

    res = _varv(konfig, ko, klient, klocka)

    assert klient.typer("skapa") == []
    assert res.plan.start_nekad is not None and "överskrider taket" in res.plan.start_nekad
    assert res.plan.uppskattning is not None
    assert res.plan.uppskattning.varsta_fall_mikroeur == 400_000

    ok = _varv(replace(KONFIG, budget_eur_per_manad=0.40), ko, klient, klocka)
    assert ok.plan.start_nekad is None and len(klient.typer("skapa")) == 1


def test_budget_nekar_nar_priset_ar_okant(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka, pris=None)
    _jobb(ko)

    res = _varv(KONFIG, ko, klient, klocka)

    assert klient.typer("skapa") == []
    assert res.plan.start_nekad is not None and "pris okänt" in res.plan.start_nekad


def test_hundra_procent_larm_ingen_start_och_radering_efter_pagaende_jobb(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    jobb = _jobb(ko)
    _varv(KONFIG, ko, klient, klocka)
    namn = klient.typer("skapa")[0]
    assert ko.hamta_nasta(namn, lease_sekunder=99_999) is not None
    _jobb(ko)  # ett till väntar
    # Månadens kostnad når taket genom andra (tidigare) servrar.
    for n in range(1, 100):
        ko.bokfor_serverenhet(
            "floden-arbetare-liten-tidigare", "liten", n, klocka.t - 7200, 100_000
        )

    caplog.set_level(logging.WARNING, logger="drift.arbetarserver")
    klocka.t += 60
    res = _varv(KONFIG, ko, klient, klocka)
    assert klient.typer("radera") == []  # pågående jobb får bli klart
    assert res.plan.budget["larmniva"] == "100%"
    assert sorted(ArbetarRegister(ko).utlosta_larm(res.plan.budget["ar_manad"], "alla")) == [
        "100%", "50%", "80%",
    ]
    assert sum("100%" in r.getMessage() for r in caplog.records) == 1

    ko.slutfor(jobb.jobb_id, namn, 0.0)
    klocka.t += 60
    res2 = _varv(KONFIG, ko, klient, klocka)
    assert len(klient.typer("radera")) == 1
    assert len(klient.typer("skapa")) == 1  # ingen ny start fast ett jobb väntar
    assert res2.plan.start_nekad is not None
    assert sum("100%" in r.getMessage() for r in caplog.records) == 1  # larmet loggas en gång


def test_larmnivaer_50_och_80(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    for n in range(1, 51):  # 50 x 0,10 = 5,00 euro = 50 %
        ko.bokfor_serverenhet("floden-arbetare-liten-a", "liten", n, klocka.t, 100_000)
    res = _varv(KONFIG, ko, klient, klocka)
    assert res.plan.budget["larmniva"] == "50%"
    for n in range(51, 81):
        ko.bokfor_serverenhet("floden-arbetare-liten-a", "liten", n, klocka.t, 100_000)
    res = _varv(KONFIG, ko, klient, klocka)
    assert res.plan.budget["larmniva"] == "80%"


def test_bokforing_ar_idempotent(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    assert ko.bokfor_serverenhet("s-1", "liten", 1, klocka.t, 5) is True
    assert ko.bokfor_serverenhet("s-1", "liten", 1, klocka.t, 5) is False
    assert ko.serverkostnad_manad_mikroeur("2026-11") + ko.serverkostnad_manad_mikroeur(
        "2026-12"
    ) == 5


def test_godkannande_kravs_och_forbrukas(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)
    konfig = replace(KONFIG, krav_godkannande=True)

    res = _varv(konfig, ko, klient, klocka)
    assert klient.typer("skapa") == []
    assert res.plan.start_nekad is not None and "godkännande" in res.plan.start_nekad
    assert res.plan.uppskattning is not None

    godkann_korning(ko, res.plan.uppskattning, nu=klocka.t, godkand_av="konto-1")
    _varv(konfig, ko, klient, klocka)
    assert len(klient.typer("skapa")) == 1
    assert ArbetarRegister(ko).giltigt_godkannande("liten", klocka.t) is None

    with pytest.raises(Exception, match="e-post"):
        godkann_korning(ko, res.plan.uppskattning, nu=klocka.t, godkand_av="a@b.se")


def test_avstangd_startar_inget_och_raderar_ledig_server(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)
    _varv(KONFIG, ko, klient, klocka)
    klocka.t += 60
    res = _varv(replace(KONFIG, aktiv=False), ko, klient, klocka)
    assert len(klient.typer("radera")) == 1
    assert len(klient.typer("skapa")) == 1
    assert res.plan.start_nekad is not None


def test_torrkorning_gor_inga_anrop(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)
    res = kor_ett_varv(KONFIG, ko, klient, torrkor=True, nu=klocka())
    assert klient.anrop == []
    assert res.torrkor is True
    assert ArbetarRegister(ko).lista() == []


# --- dataklass-spärren ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("nyttolast", "sparrad"),
    [
        ({"dataklass": "oppet"}, False),
        ({"dataklass": "oppen"}, False),
        ({}, True),
        ({"dataklass": "internt"}, True),
        ({"dataklass": "skyddat"}, True),
        ({"dataklass": None}, True),
        ({"dataklass": "oppet", "underlag": [{"dataklass": "oppet"}, {"dataklass": "internt"}]},
         True),
        ({"dataklass": "oppet", "geografi": {"stangd_baskarta": True}}, True),
    ],
)
def test_dataklass_sparr(nyttolast: dict[str, Any], sparrad: bool) -> None:
    assert (dataklass_sparr_orsak(nyttolast) is not None) is sparrad


def test_icke_oppna_jobb_startar_ingen_server_och_leasas_inte(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    stangt = _jobb(ko, dataklass="internt", geografi="stockholm-test")
    utan = ko.lagg_till("org-1", "k", "p", "2d", {"klass": "liten"}, 0.0)

    res = _varv(KONFIG, ko, klient, klocka)
    assert klient.typer("skapa") == []
    assert {j for j, _ in res.plan.sparrade_jobb} == {stangt.jobb_id, utan.jobb_id}

    oppet = _jobb(ko)
    leasat = ko.hamta_nasta("floden-arbetare-liten-x", urval=far_skickas_till_molnarbetare)
    assert leasat is not None and leasat.jobb_id == oppet.jobb_id
    assert ko.hamta_nasta("floden-arbetare-liten-x", urval=far_skickas_till_molnarbetare) is None
    post = ko.hamta_jobb(stangt.jobb_id)
    assert post is not None and post.status == "ko"


def test_molnarbetaren_kor_bara_oppna_jobb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    stangt = _jobb(ko, dataklass="internt")
    oppet = _jobb(ko)
    korda: list[str] = []

    def exekverare(jobb: JobbPost, _kontext: Any) -> JobbKorUtfall:
        korda.append(jobb.jobb_id)
        return JobbKorUtfall()

    monkeypatch.setenv("FLODEN_MOLNARBETARE", "1")
    res = kor_arbetare(
        ko, arbetare_id="floden-arbetare-liten-x", enhet="cpu", exekverare=exekverare,
        en_gang=True, installera_signaler=False, arbetsrot=tmp_path / "arb",
    )
    assert res.antal_klara == 1
    assert korda == [oppet.jobb_id]
    kor_arbetare(
        ko, arbetare_id="floden-arbetare-liten-x", enhet="cpu", exekverare=exekverare,
        en_gang=True, installera_signaler=False, arbetsrot=tmp_path / "arb",
    )
    assert korda == [oppet.jobb_id]
    post = ko.hamta_jobb(stangt.jobb_id)
    assert post is not None and post.status == "ko"


def test_user_data_har_inga_hemligheter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLODEN_HETZNER_TOKEN", HEMLIG)
    monkeypatch.setenv("FLODEN_S3_SECRET_KEY", "s3-HEMLIG-NYCKEL-xyz")
    konfig = las_arbetarserver_konfig()
    text = bygg_user_data(konfig, "floden-arbetare-liten-202612041200-ab12")
    assert HEMLIG not in text
    assert "s3-HEMLIG-NYCKEL-xyz" not in text
    assert "FLODEN_S3" not in text
    assert "FLODEN_MOLNARBETARE=1" in text
    assert "floden-arbetare-liten-202612041200-ab12" in text


# --- prislistan ----------------------------------------------------------------------------------


def _pricing(valuta: str = "EUR", plats: str = "nbg1") -> dict[str, Any]:
    return {
        "pricing": {
            "currency": valuta,
            "server_types": [
                {
                    "name": "cx43",
                    "prices": [
                        {
                            "location": plats,
                            "price_hourly": {"net": "0.0150000000", "gross": "0.0178500000"},
                            "price_monthly": {"net": "9.4900", "gross": "11.2931"},
                        }
                    ],
                }
            ],
            "primary_ips": [
                {
                    "type": "ipv4",
                    "prices": [
                        {
                            "location": plats,
                            "price_hourly": {"net": "0.0008", "gross": "0.00095200"},
                        }
                    ],
                }
            ],
        }
    }


def test_pris_las_ur_leverantorens_svar() -> None:
    pris = tolka_hetzner_pris(_pricing(), "cx43", "nbg1", ipv4=True)
    assert pris.server_mikroeur == 17_850
    assert pris.ipv4_mikroeur == 952
    assert pris.mikroeur_per_enhet == 18_802
    assert tolka_hetzner_pris(_pricing(), "cx43", "nbg1", ipv4=False).mikroeur_per_enhet == 17_850
    with pytest.raises(PrisOkantFel):
        tolka_hetzner_pris(_pricing(plats="fsn1"), "cx43", "nbg1", ipv4=True)
    with pytest.raises(PrisOkantFel):
        tolka_hetzner_pris(_pricing(valuta="USD"), "cx43", "nbg1", ipv4=True)
    with pytest.raises(PrisOkantFel):
        tolka_hetzner_pris(_pricing(), "ccx63", "nbg1", ipv4=True)
    with pytest.raises(PrisOkantFel):
        tolka_hetzner_pris({}, "cx43", "nbg1", ipv4=True)


# --- token: aldrig i loggar, fel eller utskrifter ---------------------------------------------


class _Svar:
    def __init__(self, data: dict[str, Any] | None) -> None:
        self._data = b"" if data is None else json.dumps(data).encode()

    def read(self, *_a: Any) -> bytes:
        return self._data

    def __enter__(self) -> _Svar:
        return self

    def __exit__(self, *_a: Any) -> None:
        return None


class FalskHetznerHttp:
    """Låtsas vara api.hetzner.cloud på HTTP-nivå (ingen nätverkstrafik)."""

    def __init__(self, klocka: Klocka, *, fel_pa_skapa: bool = False) -> None:
        self.klocka = klocka
        self.fel_pa_skapa = fel_pa_skapa
        self.begaranden: list[urllib.request.Request] = []
        self.servrar: list[dict[str, Any]] = []

    def __call__(self, beg: urllib.request.Request, timeout: float) -> _Svar:
        self.begaranden.append(beg)
        assert beg.full_url.startswith("https://api.hetzner.cloud/v1/")
        sokvag = beg.full_url.split("/v1", 1)[1]
        metod = beg.get_method()
        if metod == "GET" and sokvag.startswith("/pricing"):
            return _Svar(_pricing())
        if metod == "GET" and sokvag.startswith("/servers"):
            return _Svar({"servers": self.servrar, "meta": {"pagination": {"next_page": None}}})
        if metod == "POST" and sokvag == "/servers":
            if self.fel_pa_skapa:
                # Ett elakt fel som ekar tillbaka token: tvätten ska ta bort det.
                kropp = json.dumps({"error": {"code": "forbidden", "message": f"bad {HEMLIG}"}})
                raise urllib.error.HTTPError(
                    beg.full_url, 403, "Forbidden", None,  # type: ignore[arg-type]
                    io.BytesIO(kropp.encode()),
                )
            data = json.loads(beg.data or b"{}")  # type: ignore[arg-type]
            server = {
                "id": 4711, "name": data["name"], "status": "initializing",
                "created": "2026-12-04T12:00:00+00:00", "labels": data["labels"],
            }
            self.servrar.append(server)
            return _Svar({"server": server, "root_password": "rotlosen-ska-aldrig-synas"})
        if metod == "DELETE":
            self.servrar = [s for s in self.servrar if f"/servers/{s['id']}" != sokvag]
            return _Svar(None)
        raise AssertionError(f"oväntat anrop {metod} {sokvag}")


def test_hetznerklienten_formaterar_anrop_och_doljer_token() -> None:
    http = FalskHetznerHttp(Klocka())
    klient = HetznerKlient(HEMLIG, oppnare=http)
    assert HEMLIG not in repr(klient)
    assert HEMLIG not in str(klient)

    pris = klient.las_pris("cx43", "nbg1", ipv4=True)
    assert pris.mikroeur_per_enhet == 18_802
    servrar = klient.lista_servrar({"floden-roll": "arbetare", "floden-instans": "prod"})
    assert servrar == []
    lista = http.begaranden[-1]
    assert "label_selector=floden-instans%3D%3Dprod%2Cfloden-roll%3D%3Darbetare" in lista.full_url
    assert lista.get_header("Authorization") == f"Bearer {HEMLIG}"
    s = klient.skapa_server(
        SkapaBegaran("floden-arbetare-liten-1", "cx43", "nbg1", "docker-ce",
                     {"floden-roll": "arbetare"}, "#cloud-config\n", True)
    )
    assert s.server_id == 4711
    klient.radera_server(4711)
    assert http.begaranden[-1].get_method() == "DELETE"


def test_token_syns_aldrig_i_fel_loggar_eller_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    http = FalskHetznerHttp(Klocka(), fel_pa_skapa=True)

    klient = HetznerKlient(HEMLIG, oppnare=http)
    with pytest.raises(MolnFel) as info:
        klient.skapa_server(
            SkapaBegaran("floden-arbetare-liten-1", "cx43", "nbg1", "docker-ce", {}, "", True)
        )
    assert HEMLIG not in str(info.value)
    assert "403" in str(info.value) and "[redakterad]" in str(info.value)
    assert info.value.__cause__ is None  # `from None`: ursprungsfelet följer inte med

    def nat_fel(beg: urllib.request.Request, timeout: float) -> Any:
        raise urllib.error.URLError(f"anslutning nekad för {beg.get_header('Authorization')}")

    with pytest.raises(MolnFel) as info2:
        HetznerKlient(HEMLIG, oppnare=nat_fel).lista_servrar({})
    assert HEMLIG not in str(info2.value)

    # Hela CLI-vägen med token i miljön och den falska leverantören på HTTP-nivå.
    ko_rot = tmp_path / "drift"
    ko = JobbKo(ko_rot / "jobbko.sqlite")
    ko.satt_kvot("org-1", max_aktiva_jobb=5, manadsbudget_sek=0.0)
    _jobb(ko)
    monkeypatch.setenv("FLODEN_HETZNER_TOKEN", HEMLIG)
    monkeypatch.setenv("FLODEN_ARBETARE_AKTIV", "1")
    monkeypatch.setenv("FLODEN_ARBETARE_KRAV_GODKANNANDE", "0")
    monkeypatch.setattr(
        arbetarserver_cli, "HetznerKlient", lambda token: HetznerKlient(token, oppnare=http)
    )
    for argv in (
        ["drift", "arbetarserver", "status", "--ko-rot", str(ko_rot)],
        ["drift", "arbetarserver", "planera", "--ko-rot", str(ko_rot), "--json"],
        ["drift", "arbetarserver", "kor-en-gang", "--ko-rot", str(ko_rot), "--json"],
    ):
        main(argv)
    ut = capsys.readouterr()
    assert "forbidden" in ut.out  # felet från skapandet redovisas …
    allt = ut.out + ut.err + caplog.text + "".join(str(r.args) for r in caplog.records)
    assert HEMLIG not in allt  # … men token syns aldrig
    assert "rotlosen" not in allt
    db = (ko_rot / "jobbko.sqlite").read_bytes()
    assert HEMLIG.encode() not in db


def test_cli_kraver_token_utom_vid_torrkorning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("FLODEN_HETZNER_TOKEN", raising=False)
    ko_rot = tmp_path / "drift"
    assert main(["drift", "arbetarserver", "kor-en-gang", "--ko-rot", str(ko_rot)]) == 2
    assert "FLODEN_HETZNER_TOKEN saknas" in capsys.readouterr().err
    assert main(["drift", "arbetarserver", "kor-en-gang", "--torrkor", "--ko-rot",
                 str(ko_rot)]) == 0
    assert "TORRKÖRNING" in capsys.readouterr().out


def test_konfig_las_ur_miljo_och_nekar_ogiltigt() -> None:
    konfig = las_arbetarserver_konfig({})
    assert konfig.budget_eur_per_manad == 10.0
    assert konfig.aktiv is False and konfig.krav_godkannande is True
    assert konfig.tomgang_s == 600.0
    konfig = las_arbetarserver_konfig(
        {"FLODEN_ARBETARE_BUDGET_EUR_PER_MANAD": "2,5", "FLODEN_ARBETARE_TOMGANG_MIN": "5"}
    )
    assert konfig.budget_mikroeur == 2_500_000 and konfig.tomgang_s == 300.0
    with pytest.raises(Exception, match="BUDGET"):
        las_arbetarserver_konfig({"FLODEN_ARBETARE_BUDGET_EUR_PER_MANAD": "-1"})
    with pytest.raises(Exception, match="SERVERTYP"):
        las_arbetarserver_konfig({"FLODEN_ARBETARE_SERVERTYP": "cx43; rm -rf /"})
    with pytest.raises(Exception, match="AKTIV"):
        las_arbetarserver_konfig({"FLODEN_ARBETARE_AKTIV": "kanske"})


def test_planera_ar_ren(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)
    lage = samla_lage(KONFIG, ko, klient, nu=klocka())
    plan = planera(lage, KONFIG)
    assert [a.typ for a in plan.atgarder] == ["skapa"]
    assert klient.typer("skapa") == []
    assert ArbetarRegister(ko).lista() == []


# --- granskningen 2026-12-04: punkt 1–6 -------------------------------------------------------


def _foraldralos(klient: FalskKlient, klocka: Klocka, sid: int = 7) -> None:
    etiketter = {**KONFIG.etiketter(), ETIKETT_PRIS: "100000"}
    klient.servrar[sid] = MolnServer(sid, f"floden-arbetare-liten-gammal{sid}", klocka.t - 600,
                                     etiketter)


def test_p1_misslyckad_radering_av_foraldralos_ger_ingen_ny_server(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _foraldralos(klient, klocka)
    klient.radera_fel.add(7)
    _jobb(ko)

    for _ in range(3):
        res = _varv(KONFIG, ko, klient, klocka)
        assert klient.typer("skapa") == []
        assert len(klient.servrar) == 1
        assert res.plan.start_nekad is not None
        klocka.t += 120
    assert klient.typer("radera") == [7, 7, 7]  # försöks igen varje varv
    handelser = status(KONFIG, ko, nu=klocka.t)["senaste_handelser"]
    assert any(h["typ"] == "radering_misslyckad" for h in handelser)

    klient.radera_fel.clear()
    _varv(KONFIG, ko, klient, klocka)  # raderingen lyckas, men start först nästa varv
    assert klient.typer("skapa") == []
    klocka.t += 120
    _varv(KONFIG, ko, klient, klocka)
    assert len(klient.typer("skapa")) == 1
    assert len(klient.servrar) == 1


def test_p2_taket_galler_alla_klasser_tillsammans(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    for n in range(1, 101):  # 100 x 0,10 = 10 euro på klassen gpu
        ko.bokfor_serverenhet("floden-arbetare-gpu-a", "gpu", n, klocka.t, 100_000)
    _jobb(ko)

    res = _varv(KONFIG, ko, klient, klocka)

    assert klient.typer("skapa") == []
    assert res.plan.budget["larmniva"] == "100%"
    assert status(KONFIG, ko, nu=klocka.t)["budget"]["bokfort_eur"] == 10.0


def test_p3_cloud_init_stanger_av_efter_livslangd_utan_token() -> None:
    text = bygg_user_data(KONFIG, "floden-arbetare-liten-202612041200-ab12")
    # 3 h högsta livslängd + 15 min marginal = 195 min.
    assert "  - shutdown -h +195" in text
    assert text.index("shutdown -h") < text.index("docker run")


def test_p4_klient_som_ignorerar_etikettvaljaren_raderar_inget_frammande(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka, ignorera_etiketter=True)
    klient.servrar[1] = MolnServer(1, "basservern", klocka.t - 10 * 3600, {})
    klient.servrar[2] = MolnServer(
        2, "floden-arbetare-gpu-x", klocka.t - 3600,
        {**KONFIG.etiketter(), "floden-klass": "gpu"},
    )
    klient.servrar[3] = MolnServer(
        3, "otid-geo", klocka.t - 3600, {"floden-roll": "arbetare", "floden-instans": "prod"}
    )

    res = _varv(KONFIG, ko, klient, klocka)

    assert klient.typer("radera") == []
    assert res.fel == []
    assert all(a["typ"] != "bokfor" for a in res.utforda)


def test_p4_priset_i_etiketten_tolkas_robust(tmp_path: Path) -> None:
    assert tolka_pris_etikett("100000") == 100_000
    for dalig in ("²", "1²", "١٢", "-5", "1e5", "", None, "9" * 13):
        assert tolka_pris_etikett(dalig) is None
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    klient.servrar[7] = MolnServer(
        7, "floden-arbetare-liten-konstig", klocka.t - 600,
        {**KONFIG.etiketter(), ETIKETT_PRIS: "²"},
    )
    res = _varv(KONFIG, ko, klient, klocka)  # får inte krascha i int()
    assert res.plan.okand_kostnad == ("floden-arbetare-liten-konstig",)
    assert klient.typer("radera") == [7]


def test_p5_arbetare_som_inte_hamtar_jobb_raderas_och_sparrar(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)

    # Simulera tre timmar med varv varannan minut; arbetaren hämtar aldrig något.
    for _ in range(90):
        _varv(KONFIG, ko, klient, klocka)
        klocka.t += 120
    assert len(klient.typer("skapa")) == 1
    assert len(klient.typer("radera")) == 1
    manad = _varv(KONFIG, ko, klient, klocka).plan.budget["ar_manad"]
    assert ko.serverkostnad_manad_mikroeur(manad) == 100_000  # en påbörjad timme
    st = status(KONFIG, ko, nu=klocka.t)
    assert st["sparr"] is not None and "inget jobb hämtat" in st["sparr"]["orsak"]
    assert any(h["typ"] == "sparr" for h in st["senaste_handelser"])

    assert ArbetarRegister(ko).aterstall_sparr("liten", klocka.t) is True
    _varv(KONFIG, ko, klient, klocka)
    assert len(klient.typer("skapa")) == 2


def test_p5_sparren_raknar_inte_en_arbetare_som_hamtat_jobb(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)
    _jobb(ko)
    _varv(KONFIG, ko, klient, klocka)
    namn = klient.typer("skapa")[0]
    klocka.t += 300
    assert ko.hamta_nasta(namn, 99_999) is not None
    klocka.t += 30 * 60
    _varv(KONFIG, ko, klient, klocka)
    assert klient.typer("radera") == []
    assert ArbetarRegister(ko).sparr("liten", klocka.t) is None


def test_p5_cli_aterstaller_sparren(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ko_rot = tmp_path / "drift"
    ko = JobbKo(ko_rot / "jobbko.sqlite")
    ArbetarRegister(ko).satt_sparr("liten", "test", T0, T0 + 3600)
    assert main(["drift", "arbetarserver", "aterstall-sparr", "--ko-rot", str(ko_rot)]) == 0
    assert "hävd" in capsys.readouterr().out
    assert ArbetarRegister(ko).sparr("liten", T0) is None


@pytest.mark.parametrize(
    ("varde", "vantat"),
    [("1", True), ("true", True), ("JA", True), (" on ", True), ("0", False), ("", False),
     ("false", False)],
)
def test_p6_molnarbetare_flaggan_tolkas_robust(varde: str, vantat: bool) -> None:
    assert las_molnarbetare_flagga({"FLODEN_MOLNARBETARE": varde}) is vantat


def test_p6_okant_varde_ger_fel_och_true_spaerrar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ArbetareFel):
        las_molnarbetare_flagga({"FLODEN_MOLNARBETARE": "kanske"})
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    stangt = _jobb(ko, dataklass="internt")
    korda: list[str] = []

    def exekverare(jobb: JobbPost, _kontext: Any) -> JobbKorUtfall:
        korda.append(jobb.jobb_id)
        return JobbKorUtfall()

    monkeypatch.setenv("FLODEN_MOLNARBETARE", "true")
    kor_arbetare(ko, arbetare_id="a-1", enhet="cpu", exekverare=exekverare, en_gang=True,
                 installera_signaler=False, arbetsrot=tmp_path / "arb")
    assert korda == []
    post = ko.hamta_jobb(stangt.jobb_id)
    assert post is not None and post.status == "ko"
    monkeypatch.setenv("FLODEN_MOLNARBETARE", "kanske")
    with pytest.raises(ArbetareFel):
        kor_arbetare(ko, arbetare_id="a-1", enhet="cpu", exekverare=exekverare, en_gang=True,
                     installera_signaler=False, arbetsrot=tmp_path / "arb")


# --- omgranskningen 2026-12-04: spärren får inte sättas i onödan -------------------------------


def test_p7a_lokal_arbetare_tog_jobbet_ger_tomgang_inte_sparr(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)
    _varv(KONFIG, ko, klient, klocka)
    klocka.t += 5 * 60
    assert ko.hamta_nasta("lokal-1", 99_999) is not None  # en lokal arbetare tar jobbet
    klocka.t += 15 * 60  # timern låg nere

    res = _varv(KONFIG, ko, klient, klocka)

    assert [a.typ for a in res.plan.atgarder if a.typ != "bokfor"] == ["radera"]
    assert "tomgång" in next(a.orsak for a in res.plan.atgarder if a.typ == "radera")
    assert ArbetarRegister(ko).sparr("liten", klocka.t) is None


def test_p7b_sparren_loper_ut_av_sig_sjalv(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)
    _varv(KONFIG, ko, klient, klocka)
    klocka.t += 16 * 60
    _varv(KONFIG, ko, klient, klocka)  # inget hämtat trots väntande jobb: spärr
    satt = klocka.t
    st = status(KONFIG, ko, nu=klocka.t)
    assert st["sparr"] is not None
    assert st["sparr"]["slapper_utc"] == _iso_test(satt + 24 * 3600)

    klocka.t = satt + 24 * 3600 - 60
    _varv(KONFIG, ko, klient, klocka)
    assert len(klient.typer("skapa")) == 1
    klocka.t = satt + 24 * 3600 + 60
    _varv(KONFIG, ko, klient, klocka)
    assert len(klient.typer("skapa")) == 2
    assert status(KONFIG, ko, nu=klocka.t)["sparr"] is None


def _iso_test(t: float) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(t, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_p7c_lokal_arbetare_med_langt_jobb_och_fler_vantande_ger_sparr(tmp_path: Path) -> None:
    """Beslutat beteende: väntar jobb men molnservern hämtar inget på 15 min är något fel
    (t.ex. för långsam start eller trasig kö) och spärren sätts, även om en lokal arbetare har
    ett eget långt jobb."""
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    _jobb(ko)
    _jobb(ko)
    _varv(KONFIG, ko, klient, klocka)
    assert ko.hamta_nasta("lokal-1", 99_999) is not None  # lokalt, långt jobb
    klocka.t += 16 * 60

    res = _varv(KONFIG, ko, klient, klocka)

    assert [a.typ for a in res.plan.atgarder if a.typ != "bokfor"] == ["sparr", "radera"]
    assert ArbetarRegister(ko).sparr("liten", klocka.t) is not None


def test_p7d_just_raderad_server_i_listan_ger_inget_falskt_larm(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    klient.fordrojd_radering = True
    jobb = _jobb(ko)
    _varv(KONFIG, ko, klient, klocka)
    namn = klient.typer("skapa")[0]
    assert ko.hamta_nasta(namn, 99_999) is not None
    ko.slutfor(jobb.jobb_id, namn, 0.0)
    klocka.t += 11 * 60
    _varv(KONFIG, ko, klient, klocka)  # tomgång: raderas
    assert len(klient.typer("radera")) == 1
    _jobb(ko)

    klocka.t += 120
    res = _varv(KONFIG, ko, klient, klocka)  # servern syns i listan ett varv till

    assert res.fel == []
    assert len(klient.typer("radera")) == 1
    assert klient.typer("skapa") == [namn]  # ingen ny start medan den gamla syns
    handelser = status(KONFIG, ko, nu=klocka.t)["senaste_handelser"]
    assert not any(h["typ"] == "radering_misslyckad" for h in handelser)

    klocka.t += 120
    _varv(KONFIG, ko, klient, klocka)
    assert len(klient.typer("skapa")) == 2


def test_p7d_hetzner_404_pa_delete_ar_redan_raderad() -> None:
    class Http404(FalskHetznerHttp):
        def __call__(self, beg: urllib.request.Request, timeout: float) -> _Svar:
            if beg.get_method() == "DELETE":
                kropp = json.dumps({"error": {"code": "not_found", "message": "not found"}})
                raise urllib.error.HTTPError(
                    beg.full_url, 404, "Not Found", None,  # type: ignore[arg-type]
                    io.BytesIO(kropp.encode()),
                )
            return super().__call__(beg, timeout)

    HetznerKlient(HEMLIG, oppnare=Http404(Klocka())).radera_server(4711)  # inget fel


def test_user_data_https_token_och_inga_s3_eller_hetzner_nycklar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    konfig = replace(KONFIG, server_url="https://floden.example.com")
    monkeypatch.setenv("FLODEN_ARBETARE_API_TOKEN", "master-hemlig-nyckel")
    token = bygg_tidsbegransad_arbetartoken("master-hemlig-nyckel", "arb-node-1", 3600, nu=T0)
    ud = bygg_user_data(konfig, "arb-node-1", api_token=token)
    assert "FLODEN_ARBETARE_SERVER_URL=https://floden.example.com" in ud
    assert f"FLODEN_ARBETARE_API_TOKEN={token}" in ud
    assert "--lagring https" in ud
    assert "master-hemlig-nyckel" not in ud
    assert "FLODEN_S3_" not in ud
    assert "FLODEN_HETZNER_TOKEN" not in ud


def test_avstam_mot_hetzner_live_och_historisk(tmp_path: Path) -> None:
    klocka = Klocka()
    ko = _ko(tmp_path, klocka)
    klient = FalskKlient(klocka)
    reg = ArbetarRegister(ko)

    # 1. Historisk raderad rad som var aktiv i 2 timmar men bara har 1 enhet bokförd.
    reg.reservera_start("arb-hist-1", "liten", PRIS, T0 - 7200, godkannande_id=None)
    reg.satt_aktiv(
        "arb-hist-1",
        MolnServer(
            server_id=201,
            namn="arb-hist-1",
            skapad_utc=T0 - 7200,
            etiketter=KONFIG.etiketter(),
        ),
    )
    ko.bokfor_serverenhet("arb-hist-1", "liten", 1, T0 - 7200, PRIS.mikroeur_per_enhet)
    reg.avsluta("arb-hist-1", "raderad", "tomgång", T0 - 3000)

    # 2. Okänd levande server hos Hetzner som saknas i arbetarserver + har saknad kostnadsenhet.
    etiketter = {**KONFIG.etiketter(), ETIKETT_PRIS: str(PRIS.mikroeur_per_enhet)}
    klient.servrar[999] = MolnServer(
        server_id=999,
        namn="arb-okand-999",
        skapad_utc=T0 - 1800,
        etiketter=etiketter,
    )

    # Torrkörning bokför ingenting och gör inga Hetzner-anrop.
    torr = avstam_mot_hetzner(KONFIG, ko, klient, torrkor=True, nu=T0)
    assert torr.torrkor is True
    assert torr.nybokfort_mikroeur == 0
    assert any(a.typ == "saknad_kostnadsenhet" and not a.bokford for a in torr.avvikelser)
    assert klient.anrop == []

    # Skarp avstämning upptäcker både okänd live-server och saknade enheter och efterbokför dem.
    skarp = avstam_mot_hetzner(KONFIG, ko, klient, torrkor=False, nu=T0)
    assert not skarp.ok
    typer = {a.typ for a in skarp.avvikelser}
    assert "okand_server" in typer
    assert "saknad_kostnadsenhet" in typer
    assert skarp.nybokfort_mikroeur == 2 * PRIS.mikroeur_per_enhet


def test_cli_avstam_torrkor_och_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ko = _ko(tmp_path, Klocka())
    reg = ArbetarRegister(ko)
    reg.reservera_start("arb-cli-1", "liten", PRIS, T0 - 600, godkannande_id=None)
    reg.satt_aktiv(
        "arb-cli-1",
        MolnServer(
            server_id=301,
            namn="arb-cli-1",
            skapad_utc=T0 - 600,
            etiketter=KONFIG.etiketter(),
        ),
    )
    reg.avsluta("arb-cli-1", "raderad", "tomgång", T0 - 100)

    rc = main(
        [
            "drift",
            "arbetarserver",
            "avstam",
            "--ko-rot",
            str(tmp_path / "drift"),
            "--torrkor",
            "--json",
        ]
    )
    assert rc == 0
    ut = json.loads(capsys.readouterr().out)
    assert ut["torrkor"] is True
    assert ut["historiska_rader"] == 1
    assert any(a["typ"] == "saknad_kostnadsenhet" for a in ut["avvikelser"])

