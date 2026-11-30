# ruff: noqa: E501
"""AI-skrivet resonemang (`rapport.resonemang`, `rapport.aiklient`): reglerna som håller en
språkmodell från att lägga till något eget, lagringen i K33 och anropet till leverantören.

Inget test går ut på nätet: språkmodellen är en låtsasmodell som läser underlaget ur prompten."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from typing import Any

import pytest

from rapport import resonemang as rs
from rapport.aiklient import ANTHROPIC_URL, AnthropicKlient, installning, klient_for
from rapport.referensflode_luft import kontekst_fran_rapport
from rapport.referensflode_luft import pastaenden as luftpastaenden
from rapport.resonemang import ModellFel, Modellsvar, ResonemangFel, Resonemangsstycke
from rapport.skissmall import bygg_bilagedokument, bygg_dokument, dokumentets_text
from rapport.skissrapport import Rapport
from tests.demovarld.test_demo import Demo
from tests.rapport.test_rapportstil import _full
from tests.rapport.test_skissrapport import Miljo, _text_docx, _text_pdf

SKRIBENT, GRANSKARE = "skribent-test", "granskare-test"
INLEDNING = "Beräkningen ger följande bild av området."


@pytest.fixture(scope="module")
def m(demo: Demo, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Miljo]:
    yield Miljo(demo, tmp_path_factory.mktemp("resonemang"))


def _underlag(anvandare: str) -> dict[str, Any]:
    start = anvandare.index("{", anvandare.index("Underlag (JSON):"))
    d, _ = json.JSONDecoder().raw_decode(anvandare[start:])
    assert isinstance(d, dict)
    return d


class Latsasmodell:
    """Skriver ett stycke per påstående med påståendets egen text (platshållarna kvar), och
    godkänner allt som granskare. `skribent` och `granskare` byter ut beteendet i enskilda test."""

    leverantor = "test"

    def __init__(self, skribent: Any = None, granskare: Any = None, tokens: int = 100) -> None:
        self.anrop: list[dict[str, str]] = []
        self._skribent = skribent
        self._granskare = granskare
        self._tokens = tokens

    @staticmethod
    def eko(underlag: Mapping[str, Any]) -> list[dict[str, Any]]:
        ps = list(underlag["pastaenden"])
        if not underlag["krav_och_utgangspunkter"] or len(ps) <= rs.MAX_STYCKEN:
            grupper = [ps[i::rs.MAX_STYCKEN] for i in range(min(rs.MAX_STYCKEN, len(ps)))]
        else:  # sammanfattning och diskussion behöver inte bära varje påstående
            grupper = [[p] for p in ps if p["belagg"]][:2]
        ut = [
            {"text": " ".join(p["text"] for p in g), "stoder": [p["id"] for p in g]}
            for g in grupper
        ]
        ut[0]["text"] = f"{INLEDNING} {ut[0]['text']}"
        return ut

    def fraga(self, *, modell: str, system: str, anvandare: str, max_tokens: int) -> Modellsvar:
        self.anrop.append({"modell": modell, "system": system, "anvandare": anvandare})
        n = sum(1 for a in self.anrop if a["modell"] == modell)
        if modell == SKRIBENT:
            u = _underlag(anvandare)
            stycken = self.eko(u) if self._skribent is None else self._skribent(u, n, anvandare)
            text = stycken if isinstance(stycken, str) else json.dumps({"stycken": stycken})
        else:
            antal = len(json.JSONDecoder().raw_decode(anvandare[anvandare.index("{") :])[0]["stycken"])
            svar = (
                [{"nr": i, "godkand": True, "anmarkning": ""} for i in range(1, antal + 1)]
                if self._granskare is None
                else self._granskare(antal, n)
            )
            text = "```json\n" + json.dumps({"stycken": svar}) + "\n```"
        return Modellsvar(text=text, tokens_in=self._tokens, tokens_ut=self._tokens, modell=modell)


def _skriv(m: Miljo, r: Rapport, modell: Any, **kw: Any) -> dict[str, Any]:
    return m.rt.skriv_resonemang(
        r.rapport_id, modell, skribent=SKRIBENT, granskare=GRANSKARE, av="test", **kw
    )


# ------------------------------------------------------------------ hela flödet


def test_skrivet_resonemang_lagras_kontrolleras_och_exporteras(m: Miljo) -> None:
    r = _full(m, installningar={"handlaggare": "Anges av beställaren", "diarienummer": "2026-00000"})
    modell = Latsasmodell()
    svar = _skriv(m, r, modell)
    assert svar["status"] == "skrivet" and not svar["avvisade"]
    assert set(svar["kapitel"]) <= set(rs.KAPITEL) and "resultat" in svar["kapitel"]
    assert "text" not in json.dumps(svar)  # svaret bär ingen text ur modellen

    r = m.rt.hamta(r.rapport_id)
    res = rs.gallande(r)
    assert res is not None and res.skribent == SKRIBENT and res.granskare == GRANSKARE
    assert res.pastaenden_sha256 == rs.pastaendehash(r) and res.prompt_sha256 == rs.prompthash()
    assert res.tokens_in == res.tokens_ut == 100 * len(modell.anrop)
    # lagrad text har platshållare, aldrig ifyllda tal
    for stycken in res.kapitel.values():
        for s in stycken:
            assert not rs.siffror_utanfor_platshallare(s.text)
    assert r.handelser[-1]["handelse"] == "resonemang_skrivet"
    assert SKRIBENT in r.handelser[-1]["detalj"]

    k = m.rt.kontrollera(r.rapport_id)
    assert k["godkand"], k
    huvud = dokumentets_text(bygg_dokument(m.rt.hamta(r.rapport_id), m.rt))
    bilaga = dokumentets_text(bygg_bilagedokument(m.rt.hamta(r.rapport_id), m.rt))
    assert INLEDNING in huvud
    assert f"skriven av en språkmodell ({SKRIBENT})" in huvud and "inte av en människa" in huvud
    assert "Texten följer fasta formuleringar utan AI-stöd" not in huvud
    # påståendena står ordagrant i bilagan, med vad varje stycke bygger på
    assert "Påståendenas lydelse" in bilaga and f"Granskarmodell: {GRANSKARE}" in bilaga
    for p in r.pastaenden:
        if p.status != "ej_tillampligt":
            assert " ".join(p.fylld_text().split()) in " ".join(bilaga.split())

    pdf = m.rt.exportera(r.rapport_id, "pdf")
    word = m.rt.exportera(r.rapport_id, "word")
    assert INLEDNING in " ".join(" ".join(_text_pdf(pdf, med_bilaga=False)[1]).split())
    assert INLEDNING in _text_docx(word, med_bilaga=False)
    # samma lagrade text ger samma fil: exporten anropar aldrig modellen
    antal = len(modell.anrop)
    assert m.rt.exportera(r.rapport_id, "pdf").read_bytes() == pdf.read_bytes()
    assert len(modell.anrop) == antal


def test_bara_oppna_uppgifter_skickas(m: Miljo) -> None:
    r = _full(m, installningar={"handlaggare": "Hemlig Handläggare", "diarienummer": "2026-12345"})
    modell = Latsasmodell()
    _skriv(m, r, modell)
    skickat = " ".join(a["system"] + a["anvandare"] for a in modell.anrop)
    for hemligt in ("Hemlig Handläggare", "2026-12345", r.rapport_id, r.titel, "demokvarteret"):
        assert hemligt not in skickat
    if r.bestallning is not None:
        assert r.bestallning.syfte not in skickat
    # granskaren får ifyllda stycken och påståenden, skribenten påståendenas text med platshållare
    assert any(a["modell"] == GRANSKARE for a in modell.anrop)
    u = _underlag(modell.anrop[0]["anvandare"])
    assert all("{{matt:" in p["text"] or not p["belagg"] for p in u["pastaenden"])


def test_annan_dataklass_eller_disposition_vagras_utan_anrop(m: Miljo) -> None:
    modell = Latsasmodell()
    r = _full(m)
    m.andra(r, lambda d: d.update(dataklass="internt"))
    with pytest.raises(ResonemangFel, match="oppet"):
        _skriv(m, r, modell)
    r2 = _full(m, installningar={"disposition": "protokoll"})
    with pytest.raises(ResonemangFel, match="utredning"):
        _skriv(m, r2, modell)
    r3 = m.ny_rapport()  # inga påståenden
    with pytest.raises(ResonemangFel, match="inga påståenden"):
        _skriv(m, r3, modell)
    assert modell.anrop == []


# ------------------------------------------------------------------ reglerna


def _stycke(r: Rapport, kapitel: str = "resultat") -> tuple[Any, Resonemangsstycke]:
    p = next(p for p in rs.kapitelpastaenden(r)[kapitel] if p.belagg)
    return p, Resonemangsstycke(p.text, (p.pastaende_id,))


def test_styckefel_stoppar_tal_okanda_belagg_och_bedomningar(m: Miljo) -> None:
    r = _full(m)
    alla = [Resonemangsstycke(p.text, (p.pastaende_id,)) for p in rs.kapitelpastaenden(r)["resultat"]]
    assert rs.styckefel(r, "resultat", alla) == []
    p, s = _stycke(r)
    ovriga = alla[1:] if alla[0].stoder == s.stoder else alla

    def fel(text: str, stoder: tuple[str, ...] = (p.pastaende_id,)) -> str:
        return " ".join(rs.styckefel(r, "resultat", [Resonemangsstycke(text, stoder), *ovriga]))

    assert "står som siffror" in fel(s.text + " Djupet är 0,3 m.")
    assert "står som siffror" in fel(s.text + " Det gäller ett 100-årsregn.")
    assert "hör inte till något belägg" in fel(s.text + " Se {{matt:finns.inte}}.")
    assert "anger inget påstående" in fel(s.text, ())
    assert "inte hör till kapitlet" in fel(s.text, ("p-999",))
    assert "nivå 1" in fel(s.text + " Förslaget klarar kravet.")
    assert "skiss" in fel(s.text + " Resultatet är verifierat.")
    assert "löpande text" in fel("- " + s.text)
    assert "e-postadress" in fel(s.text + " Fråga namn@example.se.")
    # ett påståendes platshållare får inte lånas av ett stycke som bygger på ett annat
    annan = next(q for q in rs.kapitelpastaenden(r)["sammanfattning"] if q.belagg and q is not p)
    lanat = Resonemangsstycke(annan.text, (p.pastaende_id,))
    if {b.adress for b in annan.belagg} - {b.adress for b in p.belagg}:
        assert "hör inte till något belägg" in " ".join(rs.styckefel(r, "sammanfattning", [lanat]))
    # i Resultat och Analys ska varje påstående bäras av något stycke
    if len(alla) > 1:
        assert "bärs inte av något stycke" in " ".join(rs.styckefel(r, "resultat", alla[:1]))
    assert rs.styckefel(r, "sammanfattning", alla[:1]) == []


def test_felaktigt_svar_ger_ett_forsok_till_och_sedan_mallen(m: Miljo) -> None:
    r = _full(m)

    def forst_siffra(u: Mapping[str, Any], n: int, anvandare: str) -> Any:
        stycken = Latsasmodell.eko(u)
        if "förra svar" not in anvandare:
            stycken[0]["text"] += " Vattnet står 0,4 m djupt."
        return stycken

    modell = Latsasmodell(skribent=forst_siffra)
    svar = _skriv(m, r, modell)
    assert svar["status"] == "skrivet" and not svar["avvisade"]
    andra = [a for a in modell.anrop if "förra svar" in a["anvandare"]]
    assert andra and "står som siffror" in andra[0]["anvandare"]

    r2 = _full(m)
    alltid = Latsasmodell(skribent=lambda u, n, a: [{"text": "Djupet är 2 m.", "stoder": []}])
    svar2 = _skriv(m, r2, alltid)
    assert svar2["status"] == "avvisat" and svar2["kapitel"] == []
    assert all("klarade inte reglerna" in v for v in svar2["avvisade"].values())
    r2 = m.rt.hamta(r2.rapport_id)
    assert r2.resonemang is None and r2.handelser[-1]["handelse"] == "resonemang_avvisat"
    assert m.rt.kontrollera(r2.rapport_id)["godkand"]  # mallen gäller, rapporten går att exportera
    # inget svar som inte är JSON används
    r3 = _full(m)
    assert _skriv(m, r3, Latsasmodell(skribent=lambda u, n, a: "Här är texten."))["status"] == "avvisat"


def test_granskaren_kan_underkanna(m: Miljo) -> None:
    r = _full(m)

    def nej_forsta(antal: int, n: int) -> list[dict[str, Any]]:
        return [
            {"nr": i, "godkand": n > 1 or i > 1, "anmarkning": "Säger mer än påståendet."}
            for i in range(1, antal + 1)
        ]

    modell = Latsasmodell(granskare=nej_forsta)
    svar = _skriv(m, r, modell)
    assert svar["status"] == "skrivet"
    res = rs.gallande(m.rt.hamta(r.rapport_id))
    assert res is not None
    forsta = res.granskning[0]
    assert not forsta["godkand"] and "Säger mer än påståendet" in forsta["anmarkningar"][0]
    assert any("Säger mer än påståendet" in a["anvandare"] for a in modell.anrop if a["modell"] == SKRIBENT)

    r2 = _full(m)
    aldrig = Latsasmodell(granskare=lambda antal, n: [{"nr": 1, "godkand": False, "anmarkning": "Nej."}])
    svar2 = _skriv(m, r2, aldrig)
    assert svar2["status"] == "avvisat" and m.rt.hamta(r2.rapport_id).resonemang is None
    # ett granskarsvar som inte täcker varje stycke räknas som underkänt
    assert rs.tolka_granskning('{"stycken": [{"nr": 1, "godkand": true}]}', 2) == [
        "Stycke 2: granskaren lämnade inget besked."
    ]
    assert rs.tolka_granskning("inget", 1)


def test_kostnadstak_och_modellfel(m: Miljo) -> None:
    r = _full(m)
    modell = Latsasmodell(tokens=6000)
    svar = _skriv(m, r, modell, max_token=20_000)
    assert svar["tokens"]["in"] + svar["tokens"]["ut"] <= 20_000 + 2 * 6000
    assert any("kostnadstaket" in v for v in svar["avvisade"].values())
    assert svar["status"] == "skrivet" and svar["kapitel"]  # det som hann skrivas används

    class Trasig:
        leverantor = "test"

        def fraga(self, **kw: Any) -> Modellsvar:
            raise ModellFel("nyckeln godtogs inte (HTTP 401)")

    r2 = _full(m)
    with pytest.raises(ModellFel, match="401"):
        _skriv(m, r2, Trasig())
    assert m.rt.hamta(r2.rapport_id).resonemang is None


def test_andrade_pastaenden_och_manipulerad_text_stoppas(m: Miljo) -> None:
    r = _full(m)
    _skriv(m, r, Latsasmodell())
    assert m.rt.hamta(r.rapport_id).resonemang is not None

    # en siffra inskriven i den lagrade texten stoppar exporten
    def siffra(d: dict[str, Any]) -> None:
        d["resonemang"]["kapitel"]["resultat"][0]["text"] += " Djupet är 0,9 m."

    m.andra(r, siffra)
    assert any("står som siffror" in f for f in m.fel(r, "matt"))

    # ett ändrat påstående gör att texten inte längre gäller
    r2 = _full(m)
    _skriv(m, r2, Latsasmodell())

    def byt(d: dict[str, Any]) -> None:
        d["pastaenden"][0]["motivering"] = "Ändrad i efterhand"

    m.andra(r2, byt)
    assert any("andra påståenden" in f for f in m.fel(r2, "sparbarhet"))
    assert rs.gallande(m.rt.hamta(r2.rapport_id)) is None
    assert INLEDNING not in dokumentets_text(bygg_dokument(m.rt.hamta(r2.rapport_id), m.rt))

    # att ta bort ett påstående via tjänsten tar också bort resonemanget
    r3 = _full(m)
    _skriv(m, r3, Latsasmodell())
    m.rt.ta_bort_pastaende(r3.rapport_id, m.rt.hamta(r3.rapport_id).pastaenden[-1].pastaende_id)
    assert m.rt.hamta(r3.rapport_id).resonemang is None
    # och det går att ta bort uttryckligen
    r4 = _full(m)
    _skriv(m, r4, Latsasmodell())
    assert m.rt.ta_bort_resonemang(r4.rapport_id) and not m.rt.ta_bort_resonemang(r4.rapport_id)
    assert m.rt.kontrollera(r4.rapport_id)["godkand"]


def test_luft_fasta_besked_far_inte_forsvinna(m: Miljo, monkeypatch: pytest.MonkeyPatch) -> None:
    """Luftrapporten ska säga att serien är räknad utanför Floden med mera. En modell som skriver
    bort det får inte igenom sin text, fast varje stycke för sig klarar reglerna."""
    best = m.rt.bestallning_skapa(
        syfte="Skissa hur PM10 förhåller sig till dygnsnormen", amnen=["luft"], projekt="demokvarteret"
    )
    r = m.rt.skapa(projekt="demokvarteret", korningar=["demo-luft"], ai_stod=False, bestallning=best)
    for kw in luftpastaenden(kontekst_fran_rapport(m.rt, r), r.fragor):
        m.rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", **kw)
    r = m.rt.hamta(r.rapport_id)
    assert m.rt.kontrollera(r.rapport_id)["godkand"]

    def tunn(u: Mapping[str, Any], n: int, anvandare: str) -> list[dict[str, Any]]:
        med = [p["id"] for p in u["pastaenden"] if p["belagg"]]
        return [{"text": "Underlaget redovisar hur partikelhalten förhåller sig till normen.", "stoder": med}]

    svar = _skriv(m, r, Latsasmodell(skribent=tunn))
    # att räkna upp påståendena utan att återge dem räcker inte i Analys
    assert "inget av dess tal" in svar["avvisade"]["analys"]
    assert m.rt.kontrollera(r.rapport_id)["godkand"]

    def kort(u: Mapping[str, Any], n: int, anvandare: str) -> list[dict[str, Any]]:
        ut: list[dict[str, Any]] = [{"text": "", "stoder": []} for _ in range(rs.MAX_STYCKEN)]
        for i, p in enumerate(u["pastaenden"]):
            mening = "Frågan behöver utredas vidare."
            if p["belagg"]:
                plats = p["text"][p["text"].index("{{") : p["text"].index("}}") + 2]
                mening = f"Beräkningen ger {plats}."
            s = ut[i % rs.MAX_STYCKEN]
            s["text"] = f"{s['text']} {mening}".strip()
            s["stoder"].append(p["id"])
        return [s for s in ut if s["stoder"]]

    # Reglerna ser inte om ett förbehåll har strukits ur ett påstående; det är granskarens sak.
    # Ämnets fasta besked får däremot inte försvinna ur rapporten: då faller texten i kontrollen.
    import rapport.skisskontroll as sk

    riktig = sk._lufttext
    monkeypatch.setattr(
        sk,
        "_lufttext",
        lambda rap, text: [*riktig(rap, text), *(["låtsasbesked"] if "Beräkningen ger" in text else [])],
    )
    svar = _skriv(m, r, Latsasmodell(skribent=kort))
    assert svar["status"] == "avvisat" and svar["kapitel"] == []
    assert any("tappat ett fast besked: låtsasbesked" in f for f in svar["fel"])
    assert m.rt.hamta(r.rapport_id).resonemang is None
    monkeypatch.undo()
    assert _skriv(m, r, Latsasmodell(skribent=kort))["status"] == "skrivet"
    assert m.rt.kontrollera(r.rapport_id)["godkand"]


# ------------------------------------------------------------------ anropet till leverantören


def test_anthropic_klienten_skickar_ratt_och_lacker_inte_nyckeln() -> None:
    nyckel = "sk-ant-test-0123456789abcdef"
    sett: dict[str, Any] = {}

    def skicka(url: str, huvuden: Mapping[str, str], kropp: bytes, tidsgrans_s: float) -> tuple[int, bytes]:
        sett.update(url=url, huvuden=dict(huvuden), kropp=json.loads(kropp))
        return 200, json.dumps(
            {
                "model": "claude-opus-5-5",
                "stop_reason": "end_turn",
                "content": [{"type": "thinking", "thinking": "…"}, {"type": "text", "text": '{"stycken": []}'}],
                "usage": {"input_tokens": 1200, "output_tokens": 340, "cache_read_input_tokens": 10},
            }
        ).encode()

    k = klient_for("anthropic", nyckel, skicka=skicka)
    svar = k.fraga(modell="claude-opus-5-5", system="S", anvandare="A", max_tokens=8000)
    assert svar.text == '{"stycken": []}' and (svar.tokens_in, svar.tokens_ut) == (1210, 340)
    assert sett["url"] == ANTHROPIC_URL == "https://api.anthropic.com/v1/messages"
    assert sett["huvuden"]["x-api-key"] == nyckel and "anthropic-version" in sett["huvuden"]
    assert sett["kropp"] == {
        "model": "claude-opus-5-5",
        "max_tokens": 8000,
        "system": "S",
        "messages": [{"role": "user", "content": "A"}],
        "output_config": {"effort": "medium"},
    }
    assert nyckel not in repr(k) and nyckel not in str(vars(svar))

    for status, kropp, del_ in (
        (401, b'{"error": {"type": "authentication_error", "message": "sk-ant-test"}}', "nyckeln godtogs inte"),
        (429, b"inte json", "gräns"),
        (500, b"{}", "HTTP 500"),
        (200, b'{"content": [], "stop_reason": "end_turn"}', "saknar text"),
        (200, b'{"content": [{"type": "text", "text": "x"}], "stop_reason": "max_tokens"}', "längdgränsen"),
    ):
        trasig = AnthropicKlient(nyckel, skicka=lambda *a, s=status, b=kropp: (s, b))
        with pytest.raises(ModellFel, match=del_) as exc:
            trasig.fraga(modell="m", system="S", anvandare="A", max_tokens=10)
        assert nyckel not in str(exc.value) and "sk-ant" not in str(exc.value)
    with pytest.raises(ModellFel, match="bara för Anthropic"):
        klient_for("openai", nyckel)
    with pytest.raises(ModellFel):
        AnthropicKlient("  ")


def test_installning_ur_miljon() -> None:
    assert installning({}) == {
        "paslagen": True,
        "skribent": "claude-opus-5-5",
        "granskare": "claude-sonnet-5-5",
        "max_token": rs.STANDARD_MAX_TOKEN,
        "max_token_dag": 1_500_000,
    }
    i = installning(
        {
            "FLODEN_AI_RESONEMANG": "0",
            "FLODEN_AI_SKRIBENT": "claude-sonnet-5-5",
            "FLODEN_AI_MAX_TOKEN_PER_RAPPORT": "inte ett tal",
        }
    )
    assert not i["paslagen"] and i["skribent"] == "claude-sonnet-5-5"
    assert i["max_token"] == rs.STANDARD_MAX_TOKEN
    assert installning({"FLODEN_AI_MAX_TOKEN_PER_RAPPORT": "5"})["max_token"] == 10_000


def test_tolka_json_tal_omkringliggande_text_med_klammrar_och_hojd_tokengrans(m: Miljo) -> None:
    assert rs.MAX_TOKEN_PER_ANROP >= 16_000
    svar_text = (
        "Notis: håll kvar {{matt:vatten.demo.fore.max_djup_m}} och {ej_json}.\n"
        "```json\n"
        '{"stycken": [{"text": "Djupet är {{matt:vatten.demo.fore.max_djup_m}}.", "stoder": ["p-001"]}]}\n'
        "```\n"
        "Avslutning med {ytterligare_klammrar}."
    )
    tolkat = rs.tolka_json(svar_text)
    assert isinstance(tolkat["stycken"], list) and tolkat["stycken"][0]["stoder"] == ["p-001"]

    r = _full(m)
    sedda_max: list[int] = []

    class BudgetKoll(Latsasmodell):
        def fraga(self, *, modell: str, system: str, anvandare: str, max_tokens: int) -> Modellsvar:
            sedda_max.append(max_tokens)
            return super().fraga(modell=modell, system=system, anvandare=anvandare, max_tokens=max_tokens)

    _skriv(m, r, BudgetKoll())
    assert sedda_max and all(t == rs.MAX_TOKEN_PER_ANROP and t >= 16_000 for t in sedda_max)


def test_granskarprompt_och_lage_idag_uppdrag_speglar_underlag(m: Miljo) -> None:
    """Granskaren får krav_och_utgangspunkter, forutsattning och saknat_underlag, och lage_idag
    anpassar uppdragen så författaren inte uppmanas beskriva ett icke-existerande ritförslag."""
    r = _full(m)
    p_analys = next(p for p in rs.kapitelpastaenden(r)["analys"] if p.belagg)
    stycke = Resonemangsstycke(p_analys.text, (p_analys.pastaende_id,))
    sys_g, usr_g = rs.granskarprompt(r, "analys", [stycke])
    assert "krav_och_utgangspunkter" in sys_g
    assert "kan_inte_avgoras" in sys_g
    assert "godtagbart" in sys_g
    assert "potentiell livsmiljö, okänd kvalitet" in rs._SYSTEM_SKRIBENT  # noqa: SLF001

    g_json = json.loads(usr_g[usr_g.index("{") :])
    assert g_json["stycken"][0]["nr"] == 1
    assert g_json["stycken"][0]["bygger_pa"][0]["belagg"]
    assert "enhet" in g_json["stycken"][0]["bygger_pa"][0]["belagg"][0]
    assert "lage" in g_json["stycken"][0]["bygger_pa"][0]["belagg"][0]
    assert g_json["stycken"][0]["bygger_pa"][0]["fraga"]
    assert g_json["stycken"][0]["bygger_pa"][0]["status"] == p_analys.status
    assert "krav_och_utgangspunkter" in g_json and g_json["krav_och_utgangspunkter"]
    assert g_json["enbart_lage_idag"] is False

    # Långa granskaranmärkningar klipps inte vid 400 tecken innan de skickas åter till skribenten
    lang_anm = "A" * 550
    tolkad = rs.tolka_granskning(
        json.dumps({"stycken": [{"nr": 1, "godkand": False, "anmarkning": lang_anm}]}), 1
    )
    assert len(tolkad) == 1 and len(tolkad[0]) > 500

    # Ekologiskt skrivbordsunderlag skiljer mellan planområde, buffert och bortfiltrerade poster
    from rapport.ekologibelagg import _skrivbord_mottagare

    assert _skrivbord_mottagare("overlapp_skydd_m2") == "planområdet"
    assert _skrivbord_mottagare("antal_publika_fynd") == "bufferten"
    assert "utan koordinater" in _skrivbord_mottagare("antal_skyddsklassade_filtrerade")

    # Även behover_fordjupas == "kan_inte_avgoras" skickas till granskaren
    p_kan = next(
        (p for p in rs.kapitelpastaenden(r)["analys"] if p.fordjupning == "kan_inte_avgoras"),
        None,
    )
    if p_kan is not None:
        _, usr_kan = rs.granskarprompt(
            r, "analys", [Resonemangsstycke(p_kan.text, (p_kan.pastaende_id,))]
        )
        kan_json = json.loads(usr_kan[usr_kan.index("{") :])
        assert kan_json["stycken"][0]["bygger_pa"][0]["behover_fordjupas"] == "kan_inte_avgoras"

    # Simulera ren nulägesrapport (inga jämförelser) -> uppdraget får inte be om förslagets förändring
    r_idag = r.med(
        korningar=tuple({**k, "jamforelser": [], "scenarier": ["fore"]} for k in r.korningar)
    )
    _sys_s, usr_sam = rs.skribentprompt(r_idag, "sammanfattning")
    assert "vad förslaget förändrar" not in usr_sam
    assert "utan ritförslag" in usr_sam
    _sys_a, usr_ana = rs.skribentprompt(r_idag, "analys")
    assert "utan ritförslag" in usr_ana
    _sys_g2, usr_g2 = rs.granskarprompt(r_idag, "sammanfattning", [stycke])
    g2_json = json.loads(usr_g2[usr_g2.index("{") :])
    assert g2_json["enbart_lage_idag"] is True
