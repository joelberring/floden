# ruff: noqa: E501
"""Nätverksfria enhets- och strikta negativa OSL/PII-säkerhetstester för `data_inlasning.artdatabanken`."""

from __future__ import annotations

import json
from typing import Any

import pytest

from data_inlasning.artdatabanken import (
    OSL_VARNING,
    ArtdatabankenFel,
    ar_skyddsklassad_eller_diffuserad,
    hamta_publika_artfynd,
    tolka_och_filtrera_sos_svar,
)

KARNA_3011 = (-210_000.0, 6_413_500.0, -209_500.0, 6_414_000.0)


def _publik_post(**extra: Any) -> dict[str, Any]:
    bas: dict[str, Any] = {
        "taxon": {
            "id": 102001,
            "vernacularName": "Ekoxe",
            "scientificName": "Lucanus cervus",
            "redListCategory": "NT",
            "isProtectedSpecies": True,
        },
        "event": {"startDate": "2024-06-18"},
        "location": {
            "decimalLatitude": 57.698,
            "decimalLongitude": 11.958,
            "coordinateUncertaintyInMeters": 25,
            "accessLevel": "public",
        },
    }
    bas.update(extra)
    return bas


@pytest.mark.parametrize(
    "osl_mutation",
    [
        {"isProtected": True},
        {"protected": True},
        {"sensitive": True},
        {"isSensitive": True},
        {"diffused": True},
        {"isDiffused": True},
        {"isHidden": True},
        {"isConfidential": True},
        {"blurRadius": 2500},
        {"blurRadiusInMeters": 1000},
        {"diffusionRadius": 500},
        {"accessLevel": "restricted"},
        {"accessLevel": "private"},
        {"sensitivityLevel": 3},
        {"protectionLevel": "OSL"},
        {"informationWithheld": "Koordinater diffuserade pga skyddsklassning"},
        {"dataGeneralizations": "5 km ruta"},
        {"location": {"decimalLatitude": 57.698, "decimalLongitude": 11.958, "coordinateUncertaintyInMeters": 5000}},
        {"location": {"decimalLatitude": 57.698, "decimalLongitude": 11.958, "coordinateUncertaintyInMeters": 10000}},
        {"location": {"decimalLatitude": 57.698, "decimalLongitude": 11.958, "accuracy": 5000}},
        {"location": {"decimalLatitude": 57.698, "decimalLongitude": 11.958, "isProtected": True}},
        {"location": {"decimalLatitude": 57.698, "decimalLongitude": 11.958, "diffused": "true"}},
        {"taxon": {"id": 102002, "vernacularName": "Kungsörn", "scientificName": "Aquila chrysaetos", "redListCategory": "NT", "isSensitiveSpecies": True}},
    ],
)
def test_hard_osl_sparr_kastar_ovillkorligt_alla_skyddsklassade_och_diffuserade_koordinater(
    osl_mutation: dict[str, Any],
) -> None:
    """Negativt säkerhetstest (OSL 20 kap. 1 §): skyddsklassade/diffuserade poster får ALDRIG sparas med koordinater."""
    post = _publik_post(**osl_mutation)
    assert ar_skyddsklassad_eller_diffuserad(post) is True

    res = tolka_och_filtrera_sos_svar([post], karna_3011=KARNA_3011)
    assert res.fynd == ()
    assert res.artlista == ()
    assert res.antal_skyddsklassade_filtrerade == 1
    assert res.osl_varning == OSL_VARNING


def test_hard_pii_sparr_sparar_aldrig_observator_epost_eller_fritext() -> None:
    """Negativt PII-test: observatörsnamn, e-post, personnummer och kommentarer läses/sparas ALDRIG."""
    post = _publik_post(
        recordedBy="Anna Andersson",
        reportedBy="Kalle Karlsson",
        observers=["Bo Bengtsson"],
        user="anna.andersson",
        email="anna.andersson@example.se",
        occurrenceRemarks="Sett på grannens tomt Storgatan 14, kontakta 19850101-1234",
        eventRemarks="Privat kommentar",
        comment="070-1234567",
        locality="Storgatan 14, privat trädgård",
    )
    res = tolka_och_filtrera_sos_svar([post], karna_3011=KARNA_3011)
    assert len(res.fynd) == 1
    assert len(res.artlista) == 1
    assert res.osl_varning == OSL_VARNING

    f = res.fynd[0]
    feat = f.som_geojson_feature()
    # Strikt allowlist av fält i GeoJSON-properties
    assert set(feat["properties"]) == {
        "taxon_id",
        "svenskt_namn",
        "vetenskapligt_namn",
        "rodlistekategori",
        "fridlyst",
        "fyndar",
        "osakerhet_m",
    }
    serialiserat = json.dumps(
        {
            "fynd": [feat],
            "artlista": [a.som_dict() for a in res.artlista],
            "osl_varning": res.osl_varning,
            "varningar": list(res.varningar),
        },
        ensure_ascii=False,
    )
    for hemlig in (
        "Anna Andersson",
        "Kalle Karlsson",
        "Bo Bengtsson",
        "anna.andersson",
        "example.se",
        "Storgatan 14",
        "19850101-1234",
        "Privat kommentar",
        "070-1234567",
        "recordedBy",
        "reportedBy",
    ):
        assert hemlig not in serialiserat


def test_hamta_publika_artfynd_paginering_header_och_aldrig_nyckellacka() -> None:
    hemlig_nyckel = "SLU_SUPER_SECRET_KEY_9999"
    skickade_urls: list[str] = []
    skickade_headers: list[dict[str, str]] = []
    skickade_kroppar: list[dict[str, Any]] = []

    lc_post = {
        "occurrence": {"occurrenceId": "obs-lc-1"},
        "taxon": {
            "id": 999,
            "vernacularName": "Gråsparv",
            "scientificName": "Passer domesticus",
            "attributes": {"redlistCategory": "LC", "protectedByLaw": False},
        },
        "event": {"startDate": "2024-05-01"},
        "location": {"decimalLatitude": 57.699, "decimalLongitude": 11.960, "coordinateUncertaintyInMeters": 50},
    }
    pub_med_id = _publik_post(occurrence={"occurrenceId": "obs-pub-1"})
    skyddad_post = _publik_post(occurrence={"occurrenceId": "obs-sec-1"}, isProtected=True)

    def falsk_sos(url: str, headers: dict[str, str], kropp: bytes) -> bytes:
        skickade_urls.append(url)
        skickade_headers.append(dict(headers))
        skickade_kroppar.append(json.loads(kropp.decode("utf-8")))
        if "skip=0" in url:
            return json.dumps({"totalCount": 3, "records": [pub_med_id, skyddad_post]}).encode("utf-8")
        return json.dumps({"totalCount": 3, "records": [lc_post]}).encode("utf-8")

    res = hamta_publika_artfynd(
        KARNA_3011,
        api_nyckel=hemlig_nyckel,
        buffert_m=1000.0,
        ar_bakat=10,
        referensar=2026,
        sidstorlek=2,
        hamtare=falsk_sos,
    )
    assert len(skickade_headers) == 4
    assert skickade_headers[0]["Ocp-Apim-Subscription-Key"] == hemlig_nyckel
    assert "sensitiveObservations=false" in skickade_urls[0]
    assert skickade_kroppar[0]["output"]["fieldSet"] == "Extended"
    assert "sensitive" in skickade_kroppar[0]["output"]["fields"]
    assert "includeProtectedSpecies" not in skickade_kroppar[0]["taxon"]
    assert skickade_kroppar[0]["taxon"] == {"redListCategories": ["CR", "EN", "NT", "RE", "VU"]}
    assert skickade_kroppar[2]["taxon"] == {"taxonListIds": [1], "includeUnderlyingTaxa": True}
    assert skickade_kroppar[0]["date"]["startDate"] == "2016-01-01"
    assert skickade_kroppar[0]["date"]["endDate"] == "2026-12-31"
    assert len(res.fynd) == 1
    assert res.fynd[0].svenskt_namn == "Ekoxe"
    assert res.antal_skyddsklassade_filtrerade == 1
    assert res.antal_bortfiltrerade_ej_prioriterade == 1
    assert res.antal_hamtade_poster == 3
    assert res.osl_varning == OSL_VARNING
    assert hemlig_nyckel not in repr(res)

    # Felmeddelanden får ALDRIG läcka API-nyckeln
    def kraschande_sos(_url: str, _headers: dict[str, str], _kropp: bytes) -> bytes:
        raise RuntimeError(f"upstream failed with key {hemlig_nyckel}")

    with pytest.raises(ArtdatabankenFel) as exc_info:
        hamta_publika_artfynd(KARNA_3011, api_nyckel=hemlig_nyckel, hamtare=kraschande_sos)
    assert hemlig_nyckel not in str(exc_info.value)


def test_artdatabanken_ssrf_allowlist_och_saknad_nyckel() -> None:
    with pytest.raises(ArtdatabankenFel, match="API-nyckel"):
        hamta_publika_artfynd(KARNA_3011, api_nyckel="   ", hamtare=lambda _u: b"{}")

    for ond_url in (
        "http://api.artdatabanken.se/species-observation-system/v1",
        "https://evil.example.com/species-observation-system/v1",
        "https://user@api.artdatabanken.se/species-observation-system/v1",
    ):
        with pytest.raises(ArtdatabankenFel):
            hamta_publika_artfynd(
                KARNA_3011, api_nyckel="testnyckel", bas_url=ond_url, hamtare=lambda _u: b"{}"
            )


def test_artdatabanken_goteborg_subtiling_deduplicering_och_id_losa_rutor() -> None:
    """Delar upp 8x8 km Göteborgsyta i 2x2-kvadträd, deduplicerar ID och undviker dubbelräkning på skarvar."""
    import urllib.parse

    from shapely.geometry import Point as ShpPoint
    from shapely.geometry import Polygon

    from gemensamt.koordinater import EPSG_INTERN, transformera

    gbg_karna = (-212461.09, 6411565.29, -207461.09, 6416565.29)
    buffert_m = 1500.0
    # Yttre sökyta: [-213961.09, 6410065.29, -205961.09, 6418065.29] (8x8 km)
    mid_e = -209961.09

    def _post_3011(
        obs_id: str | None,
        e: float,
        n: float,
        taxon_id: int,
        namn: str,
        *,
        skyddad: bool = False,
    ) -> dict[str, Any]:
        p: dict[str, Any] = {
            "taxon": {
                "id": taxon_id,
                "vernacularName": namn,
                "scientificName": f"Spec {taxon_id}",
                "redListCategory": "VU",
                "isProtectedSpecies": True,
            },
            "event": {"startDate": "2024-06-01"},
            "location": {
                "e_m": e,
                "n_m": n,
                "coordinateUncertaintyInMeters": 25,
                "accessLevel": "public",
            },
        }
        if obs_id is not None:
            p["occurrence"] = {"occurrenceId": obs_id}
        if skyddad:
            p["isProtected"] = True
        return p

    # Poster i olika kvadranter + överlappande skarvposter (både med och utan ID)
    poster_med_koord: list[tuple[tuple[float, float], dict[str, Any]]] = [
        ((-213000.0, 6411000.0), _post_3011("obs-sv", -213000.0, 6411000.0, 101, "Ekoxe")),
        ((-208000.0, 6411000.0), _post_3011("obs-so", -208000.0, 6411000.0, 102, "Tallticka")),
        ((-213000.0, 6416000.0), _post_3011("obs-nv", -213000.0, 6416000.0, 103, "Bredbrämad bastardsvärmare")),
        ((-208000.0, 6416000.0), _post_3011("obs-no", -208000.0, 6416000.0, 104, "Mnemosynefjäril")),
        # Samma publika occurrenceId återkommer på gränsen mellan SV och SO -> ska bara räknas 1 gång
        ((mid_e, 6412000.0), _post_3011("obs-seam-pub", mid_e, 6412000.0, 105, "Citronfjäril")),
        # Samma skyddade occurrenceId återkommer på gränsen mellan SV och SO -> ska bara räknas 1 gång
        ((mid_e, 6412500.0), _post_3011("obs-seam-prot", mid_e, 6412500.0, 106, "Kungsörn", skyddad=True)),
        # ID-lös publik post exakt på inre gräns e == mid_e -> ägs enbart av östra rutan [mid_e, e1)
        ((mid_e, 6413000.0), _post_3011(None, mid_e, 6413000.0, 107, "Asphålsvamp")),
        # ID-lös publik post exakt på yttre högerkant e == -205961.09 -> stängd ytterkant inkluderar den!
        ((-205961.09, 6417000.0), _post_3011(None, -205961.09, 6417000.0, 108, "Klipplav")),
    ]
    # ID-lösa skyddade poster som återkommer i alla rutor (t.ex. överlapp) + 2 unika på samma ruta
    id_los_skydd_delad = _post_3011(None, -211000.0, 6413000.0, 109, "Pilgrimsfalk", skyddad=True)
    id_los_skydd_unik_a = _post_3011(None, -213100.0, 6411100.0, 110, "Berguv", skyddad=True)
    id_los_skydd_unik_b = _post_3011(None, -213100.0, 6411100.0, 110, "Berguv", skyddad=True)
    # Ändrad eventDate gör unik_b distinkt från unik_a på samma sida
    id_los_skydd_unik_b["event"] = {"startDate": "2025-06-01"}

    anropade_skip_take: list[tuple[int, int]] = []

    def fake_sos(url: str, _headers: dict[str, str], kropp: bytes) -> bytes:
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        skip = int(qs["skip"][0])
        take = int(qs["take"][0])
        anropade_skip_take.append((skip, take))
        body = json.loads(kropp.decode("utf-8"))
        ring = body["geographics"]["geometries"][0]["coordinates"][0]
        poly_3011 = Polygon([transformera(lon, lat, 4326, EPSG_INTERN) for lon, lat in ring]).buffer(5.0)
        e0_p, _, e1_p, _ = poly_3011.bounds
        ar_rot = (e1_p - e0_p) > 6000.0

        if ar_rot:
            # Yttre 8x8 km överskrider sidstorlek*max_sidor (2*2=4) -> utlöser omedelbart delning på sida 1!
            return json.dumps({"totalCount": 12, "records": [poster_med_koord[0][1]]}).encode("utf-8")

        traffar: list[dict[str, Any]] = []
        for (e, n), post in poster_med_koord:
            if poly_3011.contains(ShpPoint(e, n)):
                traffar.append(post)
        # Lägg till id_los_skydd_delad i alla delrutor (testar att den inte dubbelräknas mellan rutor)
        traffar.append(id_los_skydd_delad)
        # Lägg till två distinkta ID-lösa skyddade i SV-rutan enbart
        if e0_p < mid_e and poly_3011.contains(ShpPoint(-213100.0, 6411100.0)):
            traffar.extend([id_los_skydd_unik_a, id_los_skydd_unik_b])

        sida_poster = traffar[skip : skip + take]
        return json.dumps({"totalCount": len(traffar), "records": sida_poster}).encode("utf-8")

    res = hamta_publika_artfynd(
        gbg_karna,
        api_nyckel="slu-secret-gbg",
        buffert_m=buffert_m,
        sidstorlek=3,
        max_sidor=2,
        hamtare=fake_sos,
    )

    # Endast ett anrop på rotnivån innan snabb-delning + kvadranternas sidor
    assert anropade_skip_take[0] == (0, 3)
    # 7 publika fynd (101, 102, 103, 104, 105 en gång, 107 en gång, 108 på yttre kant)
    assert [f.taxon_id for f in sorted(res.fynd, key=lambda x: x.taxon_id)] == [101, 102, 103, 104, 105, 107, 108]
    # Skyddade: obs-seam-prot (1) + id_los_skydd_delad (1 trots 4 rutor) + unik_a (1) + unik_b (1) = 4
    assert res.antal_skyddsklassade_filtrerade == 4
    # Inga skyddade arter får nå fynd/artlista
    pub_namn = {f.svenskt_namn for f in res.fynd}
    assert not (pub_namn & {"Kungsörn", "Pilgrimsfalk", "Berguv"})


def test_artdatabanken_server_begransad_sidstorlek_tom_sida_och_400_fallback() -> None:
    """Hanterar serverbegränsad sidstorlek (< sidstorlek), tom sida vid skip < total samt HTTP 400 på skip > 0."""
    import urllib.parse

    poster = [
        _publik_post(occurrence={"occurrenceId": f"p_{i}"})
        for i in range(5)
    ]

    # 1. Servern returnerar max 2 poster per sida trots take=500 och totalCount=5
    anrop_skip: list[int] = []

    def begransad_sida(url: str, _headers: dict[str, str], _kropp: bytes) -> bytes:
        skip = int(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["skip"][0])
        anrop_skip.append(skip)
        return json.dumps({"totalCount": 5, "records": poster[skip : skip + 2]}).encode("utf-8")

    res = hamta_publika_artfynd(
        KARNA_3011,
        api_nyckel="key-1",
        sidstorlek=500,
        max_sidor=20,
        hamtare=begransad_sida,
    )
    assert anrop_skip == [0, 2, 4, 0, 2, 4]
    assert len(res.fynd) == 5

    # 2. Tom sida medan skip < totalCount -> får aldrig avbryta tyst (utlöser sub-tiling eller fel vid djup 0)
    def tom_sida_2(_url: str, _headers: dict[str, str], _kropp: bytes) -> bytes:
        return json.dumps({"totalCount": 5, "records": []}).encode("utf-8")

    with pytest.raises(ArtdatabankenFel, match="tom sida"):
        hamta_publika_artfynd(
            KARNA_3011,
            api_nyckel="key-1",
            sidstorlek=10,
            max_delningsdjup=0,
            hamtare=tom_sida_2,
        )

    # 3. HTTP 400 på skip > 0 utlöser sub-tiling så att alla delrutor hämtas!
    def http_400_pa_djup_skip(url: str, _headers: dict[str, str], kropp: bytes) -> bytes:
        skip = int(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["skip"][0])
        ring = json.loads(kropp.decode("utf-8"))["geographics"]["geometries"][0]["coordinates"][0]
        lon_span = max(p[0] for p in ring) - min(p[0] for p in ring)
        if lon_span > 0.03 and skip > 0:
            raise ArtdatabankenFel("SLU Artdatabanken svarade med HTTP 400.")
        if lon_span > 0.03:
            return json.dumps({"totalCount": 4, "records": poster[:2]}).encode("utf-8")
        # Delruta klarar sig på 1 sida
        return json.dumps({"totalCount": 1, "records": [poster[0]]}).encode("utf-8")

    res_400 = hamta_publika_artfynd(
        KARNA_3011,
        api_nyckel="key-1",
        sidstorlek=2,
        max_sidor=5,
        max_delningsdjup=1,
        hamtare=http_400_pa_djup_skip,
    )
    assert len(res_400.fynd) == 1


def test_artdatabanken_oaterkallig_grans_ger_tydligt_fel_utan_nyckellackage() -> None:
    """Om totalCount fortfarande överstiger kapaciteten vid max_delningsdjup kastas ArtdatabankenFel utan nyckel."""
    hemlig_raw = "  slu-secret-fail-777  "
    hemlig_strip = hemlig_raw.strip()

    def alltid_stor(_url: str, _headers: dict[str, str], _kropp: bytes) -> bytes:
        return json.dumps({"totalCount": 100, "records": [_publik_post()]}).encode("utf-8")

    with pytest.raises(ArtdatabankenFel) as exc_info:
        hamta_publika_artfynd(
            KARNA_3011,
            api_nyckel=hemlig_raw,
            sidstorlek=2,
            max_sidor=1,
            max_delningsdjup=1,
            hamtare=alltid_stor,
        )
    msg = str(exc_info.value)
    assert "trunkerades" in msg
    assert "djup=1/1" in msg
    assert hemlig_raw not in msg
    assert hemlig_strip not in msg


def test_artdatabanken_http_429_retry_utan_nyckellackage(monkeypatch: pytest.MonkeyPatch) -> None:
    """_standard_sos_post gör begränsat omförsök på HTTP 429 och läcker aldrig headers/API-nyckel."""
    import email.message
    import io
    import time
    import urllib.error
    import urllib.request

    hemlig = "slu-429-secret-key"
    anrop = 0

    class _FakeResp:
        def __init__(self, data: bytes) -> None:
            self._data = data

        def read(self) -> bytes:
            return self._data

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    def fake_urlopen(_req: object, timeout: float = 25.0) -> _FakeResp:  # noqa: ARG001
        nonlocal anrop
        anrop += 1
        if anrop == 1:
            hdrs = email.message.Message()
            hdrs["Retry-After"] = "0.01"
            raise urllib.error.HTTPError(
                "https://api.artdatabanken.se/species-observation-system/v1/Observations/Search",
                429,
                f"Too Many Requests {hemlig}",
                hdrs,
                io.BytesIO(b""),
            )
        return _FakeResp(json.dumps({"totalCount": 1, "records": [_publik_post()]}).encode("utf-8"))

    sleeps: list[float] = []
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))

    res = hamta_publika_artfynd(KARNA_3011, api_nyckel=hemlig, hamtare=None)
    assert anrop == 3
    assert len(sleeps) == 1
    assert sleeps[0] == pytest.approx(0.01)
    assert len(res.fynd) == 1

    # Vid upprepad 429 > max_omforsok kastas ArtdatabankenFel utan nyckel
    def alltid_429(_req: object, timeout: float = 25.0) -> _FakeResp:  # noqa: ARG001
        raise urllib.error.HTTPError(
            "https://api.artdatabanken.se/species-observation-system/v1/Observations/Search",
            429,
            f"Rate limited {hemlig}",
            email.message.Message(),
            io.BytesIO(b""),
        )

    monkeypatch.setattr(urllib.request, "urlopen", alltid_429)
    with pytest.raises(ArtdatabankenFel) as exc_info:
        hamta_publika_artfynd(KARNA_3011, api_nyckel=hemlig, hamtare=None)
    assert "HTTP 429" in str(exc_info.value)
    assert hemlig not in str(exc_info.value)


@pytest.mark.parametrize(
    "osl_mutation",
    [
        {"osakerhet_m": -1},
        {"osakerhet_m": 5000},
        {"osakerhet_m": float("nan")},
        {"location": {"decimalLatitude": 57.698, "decimalLongitude": 11.958, "coordinateUncertaintyInMeters": -5}},
        {"location": {"decimalLatitude": 57.698, "decimalLongitude": 11.958, "coordinateUncertaintyInMeters": "invalid"}},
        {"location": {"decimalLatitude": 57.698, "decimalLongitude": 11.958, "accessLevel": ""}},
        {"location": {"decimalLatitude": 57.698, "decimalLongitude": 11.958, "accessLevel": "   "}},
        {"isSensitiveObservation": True},
        {"sensitiveObservation": True},
        {"obscuredCoordinates": True},
        {"coordinatesObscured": True},
        {"hasProtectedCoordinates": True},
    ],
)
def test_artdatabanken_utokad_osl_fail_closed(osl_mutation: dict[str, Any]) -> None:
    """Utökade OSL 20 kap. 1 § fail-closed-kontroller kastar posten innan koordinattolkning."""
    post = _publik_post(**osl_mutation)
    assert ar_skyddsklassad_eller_diffuserad(post) is True
    res = tolka_och_filtrera_sos_svar([post], karna_3011=KARNA_3011)
    assert res.fynd == ()
    assert res.artlista == ()
    assert res.antal_skyddsklassade_filtrerade == 1


def test_artdatabanken_publik_fridlyst_och_null_osakerhet_tillats() -> None:
    """isProtectedSpecies=True (fridlyst) och osakerhet_m=None på publik post blockeras INTE av OSL-spärren."""
    post = _publik_post()
    post["location"]["coordinateUncertaintyInMeters"] = None
    assert ar_skyddsklassad_eller_diffuserad(post) is False
    res = tolka_och_filtrera_sos_svar([post], karna_3011=KARNA_3011)
    assert len(res.fynd) == 1
    assert res.fynd[0].fridlyst is True
    assert res.fynd[0].osakerhet_m is None
    assert res.antal_skyddsklassade_filtrerade == 0


@pytest.mark.parametrize(
    "osl_mutation",
    [
        {"blurRadius": True},
        {"blurRadius": False},
        {"blurRadius": float("nan")},
        {"blurRadius": float("inf")},
        {"blurRadius": float("-inf")},
        {"blurRadius": -100.0},
        {"blurRadius": {"meters": 500}},
        {"blurRadius": [500]},
        {"blurRadius": "abc"},
        {"blurRadius": "   "},
        {"blurRadius": "false"},
        {"informationWithheld": True},
        {"informationWithheld": ["Secret"]},
        {"informationWithheld": {"reason": "OSL"}},
        {"informationWithheld": 1},
        {"informationWithheld": 0},
        {"informationWithheld": float("nan")},
        {"dataGeneralizations": ["5 km"]},
        {"isProtected": float("nan")},
        {"isProtected": float("inf")},
        {"isProtected": ["x"]},
        {"isProtected": {"a": 1}},
        {"isProtected": {}},
        {"sensitivityLevel": ""},
        {"sensitivityLevel": "   "},
        {"sensitivityLevel": True},
        {"protectionLevel": {"lvl": 0}},
    ],
)
def test_artdatabanken_osl_fail_closed_avvisar_malformerade_och_typfelaktiga_varden(
    osl_mutation: dict[str, Any],
) -> None:
    """Fail-closed OSL 20 kap. 1 §: bool, nan/inf, negativa radier, blanksteg och behållare blockeras."""
    post = _publik_post(**osl_mutation)
    assert ar_skyddsklassad_eller_diffuserad(post) is True
    res = tolka_och_filtrera_sos_svar([post], karna_3011=KARNA_3011)
    assert res.fynd == ()
    assert res.artlista == ()
    assert res.antal_skyddsklassade_filtrerade == 1


@pytest.mark.parametrize(
    "publik_mutation",
    [
        {"blurRadius": None},
        {"blurRadius": 0},
        {"blurRadius": 0.0},
        {"blurRadius": ""},
        {"blurRadius": "0"},
        {"informationWithheld": None},
        {"informationWithheld": False},
        {"informationWithheld": ""},
        {"informationWithheld": "   "},
        {"informationWithheld": []},
        {"informationWithheld": {}},
        {"isProtected": False},
        {"isProtected": 0},
        {"isProtected": None},
        {"sensitivityLevel": "public"},
        {"sensitivityLevel": 0},
        {"sensitivityLevel": False},
        {"sensitivityLevel": None},
    ],
)
def test_artdatabanken_publika_noll_och_tomma_falt_tillats(
    publik_mutation: dict[str, Any],
) -> None:
    """Uttryckligen harmlösa publika värden (None/False/0/tom text/tom samling) ska inte falsklarmas."""
    post = _publik_post(**publik_mutation)
    assert ar_skyddsklassad_eller_diffuserad(post) is False
    res = tolka_och_filtrera_sos_svar([post], karna_3011=KARNA_3011)
    assert len(res.fynd) == 1
    assert res.antal_skyddsklassade_filtrerade == 0


@pytest.mark.parametrize(
    "ovantad_json",
    [
        {"error": "quota exceeded key=slu-200-secret", "statusCode": 429},
        {"errors": ["bad query"]},
        {"message": "Unauthorized"},
        {"statusCode": 503, "records": []},
        {"unexpected": []},
        {},
        {"records": "not-a-list"},
    ],
)
def test_artdatabanken_http_200_felobjekt_eller_saknade_poster_ger_fel_och_saneras(
    ovantad_json: dict[str, Any],
) -> None:
    """HTTP 200 med felobjekt eller saknad records/observations/items-lista får aldrig ge tyst 0-retur."""
    hemlig = "slu-200-secret"
    with pytest.raises(ArtdatabankenFel):
        hamta_publika_artfynd(
            KARNA_3011,
            api_nyckel=hemlig,
            hamtare=lambda _u, _h, _b: json.dumps(ovantad_json).encode("utf-8"),
        )

    # Kontrollera explicit att API-nyckel saneras när den ingår i felobjektet
    with pytest.raises(ArtdatabankenFel) as exc_info:
        hamta_publika_artfynd(
            KARNA_3011,
            api_nyckel=hemlig,
            hamtare=lambda _u, _h, _b: json.dumps({"error": f"denied {hemlig}"}).encode("utf-8"),
        )
    assert hemlig not in str(exc_info.value)


def test_artdatabanken_http_200_giltigt_tomt_svar_fungerar() -> None:
    """Ett giltigt tomt SOS-svar med tom records-lista ska ge 0 fynd utan fel."""
    res = hamta_publika_artfynd(
        KARNA_3011,
        api_nyckel="slu-key",
        hamtare=lambda _u, _h, _b: json.dumps({"records": [], "totalCount": 0}).encode("utf-8"),
    )
    assert res.fynd == ()
    assert res.artlista == ()
    assert res.antal_skyddsklassade_filtrerade == 0


def test_artdatabanken_id_los_punkt_nara_inre_skarv_avrundas_efter_rutagande() -> None:
    """ID-lös publik punkt vid mid_e - 0.004 behålls i västra rutan (avrundning sker först efter ruttilldelning)."""
    import urllib.parse

    from gemensamt.koordinater import EPSG_INTERN, transformera

    karna = (-212461.09, 6411565.29, -207461.09, 6416565.29)
    buffert_m = 1500.0
    mid_e = -209961.09
    punkt_e = mid_e - 0.004
    punkt_n = 6412000.0

    id_los_grans = {
        "taxon": {
            "id": 777,
            "vernacularName": "Skarvbagge",
            "scientificName": "Scarabeus margo",
            "redListCategory": "VU",
            "isProtectedSpecies": True,
        },
        "event": {"startDate": "2024-06-01"},
        "location": {
            "e_m": punkt_e,
            "n_m": punkt_n,
            "coordinateUncertaintyInMeters": 10,
            "accessLevel": "public",
        },
    }

    def fake_sos(_url: str, _headers: dict[str, str], kropp: bytes) -> bytes:
        ring = json.loads(kropp.decode("utf-8"))["geographics"]["geometries"][0]["coordinates"][0]
        lons = [transformera(lon, lat, 4326, EPSG_INTERN)[0] for lon, lat in ring]
        lats = [transformera(lon, lat, 4326, EPSG_INTERN)[1] for lon, lat in ring]
        e0_p, e1_p = min(lons), max(lons)
        n0_p, n1_p = min(lats), max(lats)
        if (e1_p - e0_p) > 6000.0:
            return json.dumps({"totalCount": 5, "records": [id_los_grans]}).encode("utf-8")
        # Returnera enbart från SV-delrutan (som ju täcker mid_e - 0.004)
        if e0_p < mid_e - 100.0 and n0_p < punkt_n < n1_p:
            return json.dumps({"totalCount": 1, "records": [id_los_grans]}).encode("utf-8")
        return json.dumps({"totalCount": 0, "records": []}).encode("utf-8")

    # Kontrollera att urllib.parse inte oanvänds; behåll enkel signatur
    _ = urllib.parse.urlsplit
    res = hamta_publika_artfynd(
        karna,
        api_nyckel="slu-key",
        buffert_m=buffert_m,
        sidstorlek=2,
        max_sidor=1,
        hamtare=fake_sos,
    )
    assert len(res.fynd) == 1
    assert res.fynd[0].taxon_id == 777


@pytest.mark.parametrize(
    "sos_osl_mutation",
    [
        {"occurrence": {"occurrenceId": "o1", "sensitivityCategory": 3}},
        {"occurrence": {"occurrenceId": "o1", "sensitivityCategory": 4}},
        {"occurrence": {"occurrenceId": "o1", "sensitivityCategory": 5}},
        {"occurrence": {"occurrenceId": "o1", "sensitivityCategory": 0}},
        {"occurrence": {"occurrenceId": "o1", "sensitivityCategory": None}},
        {"occurrence": {"occurrenceId": "o1", "sensitivityCategory": True}},
        {"occurrence": {"occurrenceId": "o1", "sensitivityReason": 2}},
        {"taxon": {"id": 102001, "vernacularName": "Ekoxe", "scientificName": "Lucanus cervus", "attributes": {"redlistCategory": "NT", "sensitivityCategory": {"id": 3, "value": "5x5 km"}}}},
        {"taxon": {"id": 102001, "vernacularName": "Ekoxe", "scientificName": "Lucanus cervus", "attributes": {"redlistCategory": "NT", "sensitivityCategory": {"id": None}}}},
        {"taxon": {"id": 102001, "vernacularName": "Ekoxe", "scientificName": "Lucanus cervus", "attributes": {"redlistCategory": "NT", "sensitivityCategory": {}}}},
        {"diffusionStatus": "DiffusedBySystem"},
        {"diffusionStatus": "DiffusedByProvider"},
        {"diffusionStatus": 1},
        {"diffusionStatus": 2},
        {"diffusionStatus": "unknown"},
        {"diffusionStatus": None},
        {"accessRights": {"id": 1, "value": "Not for public usage"}},
        {"accessRights": 1},
        {"accessRights": "Not for public usage"},
        {"accessRights": {"id": 99}},
        {"accessRights": None},
        {"isGeneralized": True},
        {"sensitive": True},
    ],
)
def test_artdatabanken_sos_extended_osl_fail_closed(sos_osl_mutation: dict[str, Any]) -> None:
    """OSL 20 kap. 1 § fail-closed för SOS Extended/fields: sensitivityCategory, diffusionStatus, accessRights, isGeneralized, sensitive."""
    post = _publik_post(**sos_osl_mutation)
    assert ar_skyddsklassad_eller_diffuserad(post) is True
    res = tolka_och_filtrera_sos_svar([post], karna_3011=KARNA_3011)
    assert res.fynd == ()
    assert res.artlista == ()
    assert res.antal_skyddsklassade_filtrerade == 1


def test_artdatabanken_sos_extended_tva_pass_redlist_och_fridlysta_utan_snitt() -> None:
    """SOS Extended (redlistCategory lowercase l, protectedByLaw, sweref99TmX/Y, LSID) + 2 pass (redlist + taxonListIds=[1]) utan snitt."""
    from gemensamt.koordinater import EPSG_INTERN, EPSG_LANTMATERIET, transformera

    x3006, y3006 = transformera(-209_750.0, 6_413_750.0, EPSG_INTERN, EPSG_LANTMATERIET)

    rodlistad_ej_fridlyst = {
        "occurrence": {"occurrenceId": "obs-rl-only", "sensitivityCategory": 1, "sensitivityReason": None},
        "taxon": {
            "id": 221501,
            "taxonId": "urn:lsid:dyntaxa.se:Taxon:221501",
            "vernacularName": "Större ekbock",
            "scientificName": "Cerambyx cerdo",
            "attributes": {
                "redlistCategory": "cr",
                "protectedByLaw": False,
                "sensitivityCategory": {"id": 1, "value": "1. Fullständig åtkomst och fri användning för alla"},
            },
        },
        "event": {"startDate": "2024-06-01"},
        "location": {"sweref99TmX": x3006, "sweref99TmY": y3006, "coordinateUncertaintyInMeters": 15},
        "sensitive": False,
        "isGeneralized": False,
        "diffusionStatus": "NotDiffused",
        "accessRights": {"id": 0, "value": "Free usage"},
    }
    fridlyst_ej_rodlistad = {
        "occurrence": {"occurrenceId": "obs-prot-only", "sensitivityCategory": 1},
        "taxon": {
            "taxonId": "urn:lsid:dyntaxa.se:Taxon:221999",
            "vernacularName": "Blåsippa",
            "scientificName": "Hepatica nobilis",
            "attributes": {
                "redlistCategory": "LC",
                "redlistCategoryDerived": "LC",
                "protectedByLaw": True,
                "sensitivityCategory": {"id": 1, "value": "1. Fullständig åtkomst och fri användning för alla"},
            },
        },
        "event": {"startDate": "2025-04-12"},
        "location": {"sweref99TmX": x3006 + 10.0, "sweref99TmY": y3006 + 10.0, "coordinateUncertaintyInMeters": 10},
        "sensitive": False,
        "isGeneralized": False,
        "diffusionStatus": "NotDiffused",
        "accessRights": {"id": 3, "value": "CC BY"},
    }
    bada_overlappande = {
        "occurrence": {"occurrenceId": "obs-both", "sensitivityCategory": 1},
        "taxon": {
            "id": 221502,
            "vernacularName": "Ekoxe",
            "scientificName": "Lucanus cervus",
            "attributes": {"redlistCategoryDerived": "NT", "protectedByLaw": True, "sensitivityCategory": {"id": 1}},
        },
        "event": {"startDate": "2024-07-10"},
        "location": {"sweref99TmX": x3006 + 20.0, "sweref99TmY": y3006 + 20.0, "coordinateUncertaintyInMeters": 20},
        "sensitive": False,
        "isGeneralized": False,
        "diffusionStatus": 0,
        "accessRights": {"id": 2, "value": "CC0"},
    }
    skyddad_extended = {
        "occurrence": {"occurrenceId": "obs-secret-ext", "sensitivityCategory": 3},
        "taxon": {
            "id": 999001,
            "vernacularName": "Hemlig orkidé",
            "scientificName": "Secretus orchis",
            "attributes": {"redlistCategory": "EN", "protectedByLaw": True, "sensitivityCategory": {"id": 3}},
        },
        "event": {"startDate": "2024-06-15"},
        "location": {"sweref99TmX": x3006, "sweref99TmY": y3006, "coordinateUncertaintyInMeters": 2500},
        "sensitive": True,
        "isGeneralized": True,
        "diffusionStatus": "DiffusedBySystem",
        "accessRights": {"id": 1, "value": "Not for public usage"},
    }

    def fake_sos(url: str, _headers: dict[str, str], kropp: bytes) -> bytes:
        assert "sensitiveObservations=false" in url
        body = json.loads(kropp.decode("utf-8"))
        assert body["output"]["fieldSet"] == "Extended"
        taxon = body["taxon"]
        if "redListCategories" in taxon:
            recs = [rodlistad_ej_fridlyst, bada_overlappande, skyddad_extended]
        elif taxon.get("taxonListIds") == [1]:
            assert taxon.get("includeUnderlyingTaxa") is True
            recs = [fridlyst_ej_rodlistad, bada_overlappande, skyddad_extended]
        else:
            raise AssertionError(f"Oväntat taxonfilter: {taxon}")
        return json.dumps({"totalCount": len(recs), "records": recs}).encode("utf-8")

    res = hamta_publika_artfynd(KARNA_3011, api_nyckel="slu-ext-key", hamtare=fake_sos)
    assert [f.taxon_id for f in res.fynd] == [221501, 221502, 221999]
    assert res.fynd[0].rodlistekategori == "CR"
    assert res.fynd[0].fridlyst is False
    assert res.fynd[1].rodlistekategori == "NT"
    assert res.fynd[1].fridlyst is True
    assert res.fynd[2].rodlistekategori == "LC"
    assert res.fynd[2].fridlyst is True
    assert res.antal_skyddsklassade_filtrerade == 1
    assert res.antal_hamtade_poster == 4
    assert "Hemlig orkidé" not in repr(res)


def test_artdatabanken_http_error_body_saneras_och_diagnostikraknare(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_standard_sos_post läser/sanerar HTTPError-body och _tolka_sos_rutor räknar saknade fält anonymt."""
    import email.message
    import io
    import urllib.error
    import urllib.request

    hemlig = "slu-400-secret"

    def fake_urlopen(_req: object, timeout: float = 25.0) -> object:  # noqa: ARG001
        raise urllib.error.HTTPError(
            "https://api.artdatabanken.se/species-observation-system/v1/Observations/Search",
            400,
            "Bad Request",
            email.message.Message(),
            io.BytesIO(f'{{"message":"Invalid field for key={hemlig}"}}'.encode()),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(ArtdatabankenFel) as exc_info:
        hamta_publika_artfynd(KARNA_3011, api_nyckel=hemlig, hamtare=None)
    msg = str(exc_info.value)
    assert "HTTP 400" in msg
    assert "Invalid field" in msg
    assert hemlig not in msg
    assert "***" in msg

    # Kontrollera anonyma bortfiltreringsräknare
    saknar_taxon = {"event": {"startDate": "2024-01-01"}, "location": {"decimalLatitude": 57.7, "decimalLongitude": 11.96}}
    saknar_koord = {"taxon": {"id": 1001, "vernacularName": "Ekoxe", "attributes": {"redlistCategory": "NT"}}, "event": {"startDate": "2024-01-01"}}
    saknar_ar = {"taxon": {"id": 1001, "vernacularName": "Ekoxe", "attributes": {"redlistCategory": "NT"}}, "location": {"decimalLatitude": 57.7, "decimalLongitude": 11.96}}
    res_diag = tolka_och_filtrera_sos_svar([saknar_taxon, saknar_koord, saknar_ar], karna_3011=KARNA_3011)
    assert res_diag.antal_hamtade_poster == 3
    assert res_diag.antal_bortfiltrerade_saknar_taxon == 1
    assert res_diag.antal_bortfiltrerade_saknar_koordinat == 1
    assert res_diag.antal_bortfiltrerade_saknar_ar == 1


def test_artdatabanken_djupt_kvadtrad_och_tidsdelning_vid_extremt_tat_punkt() -> None:
    """Delar rumsligt förbi djup 4 (djup=5/6) och faller tillbaka på datum-bisektion utan tappade dagar eller OSL-läckage."""
    import urllib.parse

    karna = (-212461.09, 6411565.29, -207461.09, 6416565.29)
    # Punkt i SV-rutan (-213000, 6411000) som alltid träffar varje delruta ner till djup 5
    poster_tid = [
        {
            "occurrence": {"occurrenceId": "tid-2018", "sensitivityCategory": 1},
            "taxon": {
                "id": 221501,
                "vernacularName": "Ekoxe",
                "scientificName": "Lucanus cervus",
                "attributes": {"redlistCategory": "NT", "protectedByLaw": True, "sensitivityCategory": {"id": 1}},
            },
            "event": {"startDate": "2018-06-15"},
            "location": {"e_m": -213000.0, "n_m": 6411000.0, "coordinateUncertaintyInMeters": 10},
        },
        {
            "occurrence": {"occurrenceId": "tid-2023", "sensitivityCategory": 1},
            "taxon": {
                "id": 221502,
                "vernacularName": "Bredbrämad bastardsvärmare",
                "scientificName": "Zygaena lonicerae",
                "attributes": {"redlistCategory": "NT", "protectedByLaw": False, "sensitivityCategory": {"id": 1}},
            },
            "event": {"startDate": "2023-07-01"},
            "location": {"e_m": -213000.0, "n_m": 6411000.0, "coordinateUncertaintyInMeters": 10},
        },
        {
            "occurrence": {"occurrenceId": "tid-osl", "sensitivityCategory": 3},
            "taxon": {
                "id": 999002,
                "vernacularName": "Skyddad art",
                "scientificName": "Secretus species",
                "attributes": {"redlistCategory": "EN", "protectedByLaw": True, "sensitivityCategory": {"id": 3}},
            },
            "event": {"startDate": "2020-05-01"},
            "location": {"e_m": -213000.0, "n_m": 6411000.0, "coordinateUncertaintyInMeters": 50},
            "sensitive": True,
        },
    ]

    sedda_perioder: list[tuple[str, str]] = []

    def fake_sos(_url: str, _headers: dict[str, str], kropp: bytes) -> bytes:
        from shapely.geometry import Point as ShpPoint
        from shapely.geometry import Polygon

        from gemensamt.koordinater import EPSG_INTERN, transformera

        body = json.loads(kropp.decode("utf-8"))
        ring = body["geographics"]["geometries"][0]["coordinates"][0]
        poly_3011 = Polygon([transformera(lon, lat, 4326, EPSG_INTERN) for lon, lat in ring]).buffer(1.0)
        e0_p, _, e1_p, _ = poly_3011.bounds
        if not poly_3011.contains(ShpPoint(-213000.0, 6411000.0)):
            return json.dumps({"totalCount": 0, "records": []}).encode("utf-8")

        d_start = body["date"]["startDate"]
        d_end = body["date"]["endDate"]
        sedda_perioder.append((d_start, d_end))
        # Kräv djup=5 (< 300 m ruta) OCH tidsdelning (<= 6 år) för att rymmas under limit=2
        if (e1_p - e0_p) > 300.0 or (int(d_end[:4]) - int(d_start[:4])) > 6:
            return json.dumps({"totalCount": 5, "records": poster_tid[:1]}).encode("utf-8")

        traffar = [p for p in poster_tid if d_start <= p["event"]["startDate"] <= d_end]
        return json.dumps({"totalCount": len(traffar), "records": traffar}).encode("utf-8")

    _ = urllib.parse.urlsplit
    res = hamta_publika_artfynd(
        karna,
        api_nyckel="slu-dense-key",
        buffert_m=1000.0,
        ar_bakat=10,
        referensar=2026,
        sidstorlek=2,
        max_sidor=1,
        max_delningsdjup=5,
        min_rut_m=50.0,
        max_tidsdelningar=3,
        hamtare=fake_sos,
    )
    assert [f.taxon_id for f in res.fynd] == [221501, 221502]
    assert res.antal_skyddsklassade_filtrerade == 1
    assert "Skyddad art" not in repr(res)
    # Verifiera att datumhalvorna täcker utan luckor (d_mid och d_mid+1 dag)
    assert any(p[0] == "2016-01-01" and p[1] < "2026-12-31" for p in sedda_perioder)
    assert any(p[0] > "2016-01-01" and p[1] == "2026-12-31" for p in sedda_perioder)
