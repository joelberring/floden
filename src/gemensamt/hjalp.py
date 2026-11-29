"""Hjälpen i Floden: `data/hjalp/*.toml` och det som genereras ur den.

En källa, tre mottagare:

1. sidan `#/hjalp` i webbklienten (`webb/src/hjalp/data.generated.ts`),
2. `docs/HJALP.md` i repot,
3. MCP-verktyget `hjalp`, som läser samma filer vid anrop (`las_hjalp`, `filtrera`).

Formatet och reglerna står i `data/hjalp/README.md`. `kontrollera` säkerställer att delarna
finns i rätt ordning, att id:n är unika, att steg och ämnen är kända, att varje avsnitt har en
källa som finns i repot och att inga personuppgifter står i texten. Metodstatus (hur många metoder
som är skiss) räknas ur metodregistret och `data/mcp/metodstatus.toml` och skrivs aldrig för hand.
Se `tools/generera_hjalp.py`.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any

from gemensamt import metodregister as mr

REPO_ROT = Path(__file__).resolve().parents[2]
HJALP_MAPP = REPO_ROT / "data" / "hjalp"
HJALP_MD = REPO_ROT / "docs" / "HJALP.md"
TS_UT = REPO_ROT / "webb" / "src" / "hjalp" / "data.generated.ts"
GITHUB = mr.GITHUB

DELAR = ("anvanda", "teknik", "begransningar")
"""Delarna i den ordning de visas; en fil per del (`data/hjalp/<id>.toml`)."""

STEG = {
    "projekt": "Projekt",
    "karta": "Karta & analys",
    "rapport": "Rapport",
    "installningar": "Inställningar",
    "mcp": "AI och MCP",
}
"""Var i appen ett avsnitt hör hemma. De tre första är flödets steg (`webb/src/flode/adress.ts`)."""

AMNEN = {
    "skyfall": "Skyfall",
    "dagsljus": "Dagsljus och sol",
    "ekologi": "Ekologi",
    "luft": "Luft",
    "buller": "Buller",
    "mikroklimat": "Mikroklimat",
}

ID_MONSTER = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
PERSONUPPGIFTER = re.compile(r"Samuel|Joel|Berring|[\w.+-]+@[\w-]+\.[\w.-]+")
NYCKLAR = re.compile(r"(sk-ant-|ghp_|Bearer [A-Za-z0-9]{12,})")
TILLATNA_FALT_DEL = {"id", "rubrik", "uppdaterad", "ingress"}
TILLATNA_FALT_AVSNITT = {
    "id",
    "rubrik",
    "steg",
    "amne",
    "text",
    "punkter",
    "tips",
    "fragor",
    "kallor",
}


class HjalpFel(ValueError):
    pass


# ------------------------------------------------------------------ läsa


def las_del(sokvag: Path) -> dict[str, Any]:
    with sokvag.open("rb") as f:
        return tomllib.load(f)


def las_hjalp(mapp: Path = HJALP_MAPP) -> dict[str, Any]:
    """Läser alla delar som finns, i ordningen `DELAR`.

    En del som saknas hoppas över (kontrollen säger till)."""
    delar = []
    for did in DELAR:
        p = mapp / f"{did}.toml"
        if not p.is_file():
            continue
        r = las_del(p)
        d = dict(r.get("del", {}))
        d["avsnitt"] = [dict(a) for a in r.get("avsnitt", [])]
        delar.append(d)
    uppdaterad = max((d.get("uppdaterad", "") for d in delar), default="")
    return {"uppdaterad": uppdaterad, "delar": delar}


def metodantal(
    reg: dict[str, Any] | None = None, metodstatus: dict[str, Any] | None = None
) -> dict[str, int]:
    reg = reg if reg is not None else mr.las_register()
    metodstatus = metodstatus if metodstatus is not None else mr.las_metodstatus()
    status = [mr.status_for(m, metodstatus) for m in reg.get("metod", [])]
    return {
        "alla": len(status),
        "skiss": sum(1 for s in status if s == "skiss"),
        "rapport": sum(1 for s in status if s == "rapport"),
    }


# ------------------------------------------------------------------ kontroll


def _alla_texter(a: dict[str, Any]) -> list[str]:
    ut = [a.get("rubrik", ""), *a.get("text", []), *a.get("punkter", []), *a.get("tips", [])]
    for q in a.get("fragor", []):
        ut += [q.get("f", ""), q.get("s", "")]
    return ut


def kontrollera(data: dict[str, Any], rot: Path = REPO_ROT) -> list[str]:
    """Lista med fel; tom lista betyder att innehållet håller."""
    fel: list[str] = []
    ids = [d.get("id") for d in data.get("delar", [])]
    if tuple(ids) != DELAR:
        fel.append(f"delarna ska vara {list(DELAR)}, är {ids}")
    sedda: set[str] = set()
    for d in data.get("delar", []):
        did = d.get("id", "?")
        for falt in ("rubrik", "uppdaterad", "ingress"):
            if not d.get(falt):
                fel.append(f"{did}: [del].{falt} saknas")
        if d.get("uppdaterad") and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d["uppdaterad"]):
            fel.append(f"{did}: uppdaterad ska vara ÅÅÅÅ-MM-DD")
        okanda = set(d) - TILLATNA_FALT_DEL - {"avsnitt"}
        if okanda:
            fel.append(f"{did}: okända fält i [del]: {sorted(okanda)}")
        if not d.get("avsnitt"):
            fel.append(f"{did}: inga avsnitt")
        for a in d.get("avsnitt", []):
            aid = a.get("id", "?")
            post = f"{did}/{aid}"
            if not isinstance(aid, str) or not ID_MONSTER.match(aid):
                fel.append(f"{post}: id ska vara gemener, siffror och bindestreck")
            if aid in sedda:
                fel.append(f"{post}: id finns redan")
            sedda.add(aid)
            okanda = set(a) - TILLATNA_FALT_AVSNITT
            if okanda:
                fel.append(f"{post}: okända fält: {sorted(okanda)}")
            if not a.get("rubrik"):
                fel.append(f"{post}: rubrik saknas")
            if not (a.get("text") or a.get("punkter") or a.get("fragor")):
                fel.append(f"{post}: text, punkter eller fragor behövs")
            for s in a.get("steg", []):
                if s not in STEG:
                    fel.append(f"{post}: okänt steg {s!r} (känner {sorted(STEG)})")
            for x in a.get("amne", []):
                if x not in AMNEN:
                    fel.append(f"{post}: okänt ämne {x!r} (känner {sorted(AMNEN)})")
            for q in a.get("fragor", []):
                if not q.get("f") or not q.get("s") or set(q) - {"f", "s"}:
                    fel.append(f"{post}: varje fråga ska ha exakt f och s")
            kallor = a.get("kallor", [])
            if not kallor:
                fel.append(f"{post}: kallor saknas (minst en sökväg i repot)")
            for k in kallor:
                if not (rot / k).exists():
                    fel.append(f"{post}: källan {k} finns inte i repot")
            for t in _alla_texter(a):
                if not isinstance(t, str):
                    fel.append(f"{post}: text ska vara strängar")
                    continue
                if PERSONUPPGIFTER.search(t):
                    fel.append(f"{post}: personuppgift i texten: {t[:60]!r}")
                if NYCKLAR.search(t):
                    fel.append(f"{post}: något som liknar en nyckel i texten")
                if t.count("`") % 2:
                    fel.append(f"{post}: udda antal bakåtcitattecken: {t[:60]!r}")
    return fel


# ------------------------------------------------------------------ urval (MCP)


def filtrera(
    data: dict[str, Any],
    *,
    del_id: str | None = None,
    avsnitt: str | None = None,
    steg: str | None = None,
    amne: str | None = None,
    sok: str | None = None,
) -> dict[str, Any]:
    """Samma form som `las_hjalp`, med bara de avsnitt som matchar alla angivna villkor.

    `sok` matchar skiftlägesokänsligt mot rubrik och text. Delar utan träffar tas bort."""
    s = sok.casefold() if sok else None
    delar = []
    for d in data.get("delar", []):
        if del_id and d.get("id") != del_id:
            continue
        valda = []
        for a in d.get("avsnitt", []):
            if avsnitt and a.get("id") != avsnitt:
                continue
            if steg and steg not in a.get("steg", []):
                continue
            if amne and amne not in a.get("amne", []):
                continue
            if s and not any(s in t.casefold() for t in _alla_texter(a)):
                continue
            valda.append(a)
        if valda:
            delar.append({**d, "avsnitt": valda})
    return {"uppdaterad": data.get("uppdaterad", ""), "delar": delar}


def innehall(data: dict[str, Any]) -> list[dict[str, str]]:
    """Innehållsförteckning: del, avsnitts-id och rubrik."""
    return [
        {"del": d["id"], "avsnitt": a["id"], "rubrik": a["rubrik"]}
        for d in data.get("delar", [])
        for a in d.get("avsnitt", [])
    ]


# ------------------------------------------------------------------ webben


def lank_till(kalla: str, rot: Path = REPO_ROT) -> dict[str, Any]:
    typ = "tree" if (rot / kalla).is_dir() else "blob"
    return {
        "text": kalla,
        "href": f"{GITHUB}/{typ}/main/{kalla}" if (rot / kalla).exists() else None,
    }


def data_for_webben(
    data: dict[str, Any], antal: dict[str, int], rot: Path = REPO_ROT
) -> dict[str, Any]:
    delar = []
    for d in data["delar"]:
        delar.append(
            {
                "id": d["id"],
                "rubrik": d["rubrik"],
                "uppdaterad": d["uppdaterad"],
                "ingress": d["ingress"],
                "avsnitt": [
                    {
                        "id": a["id"],
                        "rubrik": a["rubrik"],
                        "steg": list(a.get("steg", [])),
                        "amne": list(a.get("amne", [])),
                        "text": list(a.get("text", [])),
                        "punkter": list(a.get("punkter", [])),
                        "tips": list(a.get("tips", [])),
                        "fragor": [{"f": q["f"], "s": q["s"]} for q in a.get("fragor", [])],
                        "kallor": [lank_till(k, rot) for k in a.get("kallor", [])],
                    }
                    for a in d["avsnitt"]
                ],
            }
        )
    return {
        "uppdaterad": data["uppdaterad"],
        "kodbas": f"{GITHUB}/blob/main/docs/HJALP.md",
        "metodAntal": antal,
        "steg": dict(STEG),
        "amnen": dict(AMNEN),
        "delar": delar,
    }


def kompakt(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False)


def _js(d: dict[str, Any]) -> str:
    """JSON med ett avsnitt per rad, så att filen hålls kort.

    Se `tests/webb/test_e6_modulgranser.py`."""
    rader = ["{"]
    topp = [k for k in d if k != "delar"]
    for k in topp:
        rader.append(f"  {kompakt(k)}: {kompakt(d[k])},")
    rader.append('  "delar": [')
    for i, dl in enumerate(d["delar"]):
        rader.append("    {")
        for k in ("id", "rubrik", "uppdaterad", "ingress"):
            rader.append(f"      {kompakt(k)}: {kompakt(dl[k])},")
        rader.append('      "avsnitt": [')
        n = len(dl["avsnitt"])
        rader += [
            f"        {kompakt(a)}{',' if j < n - 1 else ''}" for j, a in enumerate(dl["avsnitt"])
        ]
        rader.append("      ]")
        rader.append("    }" + ("," if i < len(d["delar"]) - 1 else ""))
    rader += ["  ]", "}"]
    return "\n".join(rader)


def ts_innehall(data: dict[str, Any], antal: dict[str, int], rot: Path = REPO_ROT) -> str:
    js = _js(data_for_webben(data, antal, rot))
    return (
        "// GENERERAD av tools/generera_hjalp.py ur data/hjalp/*.toml och\n"
        "// data/mcp/metodstatus.toml.\n"
        "// Redigera inte för hand; kör `python tools/generera_hjalp.py`.\n"
        'import type { HjalpData } from "./typer.ts";\n\n'
        f"export const HJALP: HjalpData = {js};\n"
    )


# ------------------------------------------------------------------ Markdown


def metodrad(antal: dict[str, int]) -> str:
    return (
        f"Metodstatus: {antal['skiss']} av {antal['alla']} metoder i registret är skisser och "
        f"{antal['rapport']} är klassade som rapportmetod. Klassningen sätts bara av en människa i "
        "`data/mcp/metodstatus.toml`."
    )


def markdown(data: dict[str, Any], antal: dict[str, int]) -> str:
    ut = [
        "<!-- GENERERAD av tools/generera_hjalp.py ur data/hjalp/*.toml. "
        "Redigera inte för hand. -->",
        "",
        "# Hjälp – Floden",
        "",
        "Hur du använder Floden, hur det fungerar tekniskt och vad som inte går än. "
        "Samma innehåll finns i "
        "appen under *Hjälp* (`#/hjalp`) och via MCP-verktyget `hjalp`. Källan är `data/hjalp/`; "
        f"senast avstämd {data['uppdaterad']}.",
        "",
        metodrad(antal),
        "",
        "## Innehåll",
        "",
    ]
    for d in data["delar"]:
        ut.append(f"- **{d['rubrik']}**")
        for a in d["avsnitt"]:
            ut.append(f"  - [{a['rubrik']}](#{a['id']})")
    for d in data["delar"]:
        ut += ["", f"## {d['rubrik']}", "", f"*Avstämd {d['uppdaterad']}.* {d['ingress']}"]
        for a in d["avsnitt"]:
            ut += ["", f'<a id="{a["id"]}"></a>', "", f"### {a['rubrik']}", ""]
            var = [STEG[s] for s in a.get("steg", [])] + [AMNEN[x] for x in a.get("amne", [])]
            if var:
                ut += [f"*Gäller: {', '.join(var)}.*", ""]
            for stycke in a.get("text", []):
                ut += [stycke, ""]
            if a.get("punkter"):
                ut += [f"- {p}" for p in a["punkter"]] + [""]
            if a.get("tips"):
                ut += ["**Tips**", ""] + [f"- {t}" for t in a["tips"]] + [""]
            for q in a.get("fragor", []):
                ut += [f"**{q['f']}** {q['s']}", ""]
            ut.append("Källor: " + ", ".join(f"`{k}`" for k in a.get("kallor", [])))
    return "\n".join(ut).rstrip() + "\n"


__all__ = [
    "AMNEN",
    "DELAR",
    "HJALP_MD",
    "STEG",
    "TS_UT",
    "HjalpFel",
    "data_for_webben",
    "filtrera",
    "innehall",
    "kontrollera",
    "las_hjalp",
    "markdown",
    "metodantal",
    "metodrad",
    "ts_innehall",
]
