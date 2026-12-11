# ruff: noqa: E501
"""P1c: mutationsprov. Stryker en del av metoden i taget i `src/sankgraf/uppstroms.py` och kör
testerna; varje mutation ska fälla minst ett test. Filen återställs alltid.

    PYTHONPATH=src python bench/tillrinning/uppstroms_mutation.py [namn ...]
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src" / "sankgraf" / "uppstroms.py"
KARNA = REPO / "src" / "karna" / "inbyggda.py"
MUTATIONER = {
    "overfall_utifran_bort": ("            extra[mal_id] = extra.get(mal_id, 0.0) + v_\n", "            pass\n"),
    "i_rutan_dubbelt": ("            & ~i_rutan_rot[kalla_rot]\n", ""),
    "mottagare_som_utlopp": ("        if m >= 0 and not vald_rot[m]:\n            nedstroms[m] = True\n", "        pass\n"),
    "dynamik_graf": ("        return replace(graf, noder=noder, takvatten=ny_tv)\n\n    def efter_fyllning", "        return graf\n\n    def efter_fyllning"),
    "ram": ("    gp = _granspar(ram_ct, ram_akt, ram_z, kb_ram, anvand_rust)", "    gp = _granspar(ct2.astype(ct_typ), aktiv, eff_z, kb, anvand_rust)"),
    "ut_celler": ("        ct[ut_celler] = np.where(ok, n_w + del_f[slut], HAV_NOD_ID)", "        ct[ut_celler] = HAV_NOD_ID"),
    "ringkontroll": (
        "    if not np.array_equal(aktiv[ring], aF[ring]) or not np.array_equal(  # ringkontroll",
        "    if False and (not np.array_equal(aktiv[ring], aF[ring])) and not np.array_equal(  # ringkontroll",
    ),
    "delning": ("    nyckel = np.where(in_rutan, slut_o, -1 - ct_o.ravel())", "    nyckel = -1 - ct_o.ravel()"),
    "utokning": ("        extra |= nya\n", "        break\n"),
    "utlopp_genom_rutan": ("    sel_f = kand_f & ((ct_of0 >= 0) | in_rutan)", "    sel_f = kand_f & (ct_of0 >= 0)"),
    "aterkommande_utlopp": ("        utlopp = nedstroms[r_] | ((ov_rot[r_] <= w) & ~aterv[r_])", "        utlopp = nedstroms[r_] | (ov_rot[r_] <= w)"),
    "k1_kontroll": ("            k1_info = kontrollera_k1_rutor(f, k1_rotter, projekt_rc)", "            k1_info = {}"),
}
TESTER = ["tests/sankgraf/test_uppstroms.py", "tests/karna/test_uppstroms_p1c.py"]


def main(argv: list[str]) -> int:
    valda = {k: v for k, v in MUTATIONER.items() if not argv or k in argv}
    overlevande = []
    for namn, (a, b) in valda.items():
        fil = SRC
        orig = fil.read_text(encoding="utf-8")
        if a not in orig:
            raise SystemExit(f"Mutationen {namn} hittar inte sin rad.")
        fil.write_text(orig.replace(a, b, 1), encoding="utf-8")
        try:
            r = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-x", *TESTER, "-p", "no:cacheprovider"],
                cwd=REPO, capture_output=True, text=True, timeout=900,
                env={"PYTHONPATH": str(REPO / "src"), "PATH": "/usr/local/bin:/usr/bin:/bin"},
            )  # fmt: skip
        finally:
            fil.write_text(orig, encoding="utf-8")
        rad = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-200:]
        print(f"{namn} -> {rad}", flush=True)
        if r.returncode == 0:
            overlevande.append(namn)
    print("överlevande:", overlevande or "inga")
    return 1 if overlevande else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
