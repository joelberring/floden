# SPDX-License-Identifier: GPL-3.0-or-later
"""`floden drift arbetarserver status|planera|kor-en-gang` (S5k, arbetare vid behov).

- `status`: registret och månadens kostnadsbok, inga anrop mot Hetzner.
- `planera`: läser Hetzners serverlista och prislista (bara GET) och visar planen; med `--torrkor`
  görs inga anrop alls (servrarna tas ur registret).
- `kor-en-gang`: ett styrvarv som bokför, raderar och startar; med `--torrkor` som `planera
  --torrkor`. `--godkann` godkänner körningens värsta fall för just den här starten.

Token läses bara ur `FLODEN_HETZNER_TOKEN` och skrivs aldrig ut.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from drift.arbetarserver import (
    ArbetarRegister,
    ArbetarserverFel,
    HetznerKlient,
    VarvResultat,
    godkann_korning,
    kor_ett_varv,
    las_arbetarserver_konfig,
    las_token,
    planera,
    samla_lage,
    status,
    tvatta,
)
from drift.jobbko import JobbKo, JobbKoFel


def registrera(drift_sub: Any) -> None:
    """Registrerar `arbetarserver` under `floden drift`."""
    p = drift_sub.add_parser(
        "arbetarserver",
        help="Arbetare vid behov hos Hetzner (S5k): status, planera, kör ett varv.",
        description=(
            "Startar och raderar en beräkningsserver hos Hetzner Cloud när arbetarjobb väntar, "
            "inom månadstaket (FLODEN_ARBETARE_BUDGET_EUR_PER_MANAD). Se docs/DRIFT.md."
        ),
    )
    under = p.add_subparsers(dest="arbetarserver_kommando")
    for namn, hjalp, torr in (
        ("status", "Visa registret och månadens kostnad (inga anrop mot Hetzner).", False),
        ("planera", "Visa vad nästa varv skulle göra (läser bara).", True),
        ("kor-en-gang", "Kör ett styrvarv: bokför, radera och starta.", True),
        (
            "aterstall-sparr",
            "Häv spärren mot nya starter (efter en arbetare som inte hämtade något jobb).",
            False,
        ),
    ):
        sp = under.add_parser(namn, help=hjalp)
        sp.add_argument(
            "--ko-rot",
            type=Path,
            default=None,
            help="Jobbköns katalog eller .sqlite-fil (standard: $FLODEN_JOBBKO_ROT).",
        )
        sp.add_argument("--json", action="store_true", help="Skriv ut som JSON.")
        if torr:
            sp.add_argument(
                "--torrkor",
                action="store_true",
                help="Gör inga anrop mot Hetzner; visa vad som skulle göras ur registret och kön.",
            )
        if namn == "kor-en-gang":
            sp.add_argument(
                "--godkann",
                action="store_true",
                help="Godkänn körningens värsta fall för den här starten (om taket räcker).",
            )


def _skriv(data: dict[str, Any], som_json: bool, token: str | None) -> None:
    text = json.dumps(data, indent=2, ensure_ascii=False)
    if som_json:
        print(tvatta_stor(text, token))
        return
    print(tvatta_stor(_mansklig(data), token))


def tvatta_stor(text: str, token: str | None) -> str:
    """Tar bort token ur en längre utskrift men behåller radbrytningar och indrag."""
    return text.replace(token, "[redakterad]") if token else text


def _mansklig(d: dict[str, Any]) -> str:
    rader: list[str] = []
    if d.get("torrkor"):
        rader.append("[TORRKÖRNING] Inga anrop mot Hetzner; inget har ändrats.")
    budget = d.get("budget") or {}
    if budget:
        rader.append(
            f"Budget {budget.get('ar_manad')}: {budget.get('bokfort_eur')} av "
            f"{budget.get('tak_eur')} euro ({budget.get('utnyttjande_pct')} %, "
            f"larmnivå {budget.get('larmniva')})."
        )
    for r in d.get("levande", []) or []:
        rader.append(f"Levande: {r['namn']} ({r['status']}), skapad {r['skapad_utc']}.")
    if "vantande_jobb" in d:
        rader.append(f"Väntande arbetarjobb: {len(d['vantande_jobb'])}.")
    for s in d.get("sparrade_jobb", []) or []:
        rader.append(f"Spärrat (dataklass): {s['jobb_id']}: {s['orsak']}.")
    for a in d.get("atgarder", []) or []:
        rader.append(f"Åtgärd: {a['typ']} {a['namn']}: {a['orsak']}.")
    u = d.get("uppskattning")
    if u:
        rader.append(
            "Uppskattning (inte mätt): "
            f"{u['forvantad_kostnad_eur']} euro förväntat, {u['varsta_fall_eur']} euro i värsta "
            f"fall ({u['pris_eur_per_enhet']} euro per påbörjad timme)."
        )
    sparr = d.get("sparr")
    if sparr:
        rader.append(
            f"SPÄRR sedan {sparr['satt_utc']} (släpper {sparr['slapper_utc']}): {sparr['orsak']}."
        )
    for h in (d.get("senaste_handelser") or [])[:5]:
        rader.append(f"Händelse {h['utc']}: {h['typ']} {h['namn']}: {h['text']}")
    if d.get("start_nekad"):
        rader.append(f"Start nekas: {d['start_nekad']}.")
    for f in d.get("fel", []) or []:
        rader.append(f"Fel: {f}")
    if "konfig" in d:
        rader.append(
            f"Aktiv: {'ja' if d['konfig']['aktiv'] else 'nej'}; token satt: "
            f"{'ja' if d.get('token_satt') else 'nej'}."
        )
    return "\n".join(rader) if rader else "Inget att visa."


def kor(args: argparse.Namespace) -> int:
    kommando = getattr(args, "arbetarserver_kommando", None)
    if kommando not in ("status", "planera", "kor-en-gang", "aterstall-sparr"):
        print(
            "Ange underkommando: status, planera, kor-en-gang eller aterstall-sparr.",
            file=sys.stderr,
        )
        return 2
    token = las_token()
    try:
        from drift.arbetare_cli import los_ko_databas

        konfig = las_arbetarserver_konfig()
        ko = JobbKo(los_ko_databas(args.ko_rot))
        if kommando == "status":
            _skriv(status(konfig, ko), args.json, token)
            return 0
        if kommando == "aterstall-sparr":
            fanns = ArbetarRegister(ko).aterstall_sparr(konfig.klass, time.time())
            print("Spärren är hävd." if fanns else "Ingen spärr var satt.")
            return 0
        torr = bool(getattr(args, "torrkor", False))
        if not torr and token is None:
            print(
                "Fel: FLODEN_HETZNER_TOKEN saknas. Använd --torrkor för att se planen utan anrop.",
                file=sys.stderr,
            )
            return 2
        klient = None if torr or token is None else HetznerKlient(token)
        nu = time.time()
        if kommando == "planera":
            lage = samla_lage(konfig, ko, klient, nu=nu, token_finns=token is not None)
            res = VarvResultat(plan=planera(lage, konfig), torrkor=torr)
            _skriv(res.till_dict(), args.json, token)
            return 0
        if getattr(args, "godkann", False) and not torr:
            lage = samla_lage(konfig, ko, klient, nu=nu, token_finns=True)
            plan = planera(lage, konfig)
            if plan.uppskattning is not None and plan.uppskattning.tillats:
                godkann_korning(ko, plan.uppskattning, nu=nu)
        res = kor_ett_varv(
            konfig, ko, klient, torrkor=torr, nu=nu, token_finns=token is not None, token=token
        )
        _skriv(res.till_dict(), args.json, token)
        return 1 if res.fel else 0
    except (ArbetarserverFel, JobbKoFel) as exc:
        print(f"Fel i arbetare vid behov: {tvatta(str(exc), token)}", file=sys.stderr)
        return 2


__all__ = ["kor", "registrera"]
