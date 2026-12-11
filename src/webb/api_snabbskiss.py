"""HTTP-handtag för K51 snabbskiss-underlag.

Exponerar `GET /api/kartverktyg/<projekt>/snabbskiss/dagsljus`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from webb.snabbskiss import bygg_dagsljus_snabbskiss

if TYPE_CHECKING:
    from webb.api import FlodenApiApp


def _query_param(query: Mapping[str, list[str]], namn: str) -> str | None:
    varden = query.get(namn)
    return varden[0] if varden else None


def snabbskiss_dagsljus(
    app: FlodenApiApp,
    projekt: str,
    query: Mapping[str, list[str]],
) -> dict[str, Any]:
    """Returnerar K51-underlag för webbläsarens WebGPU-snabbskiss av dagsljus."""
    return bygg_dagsljus_snabbskiss(
        app,
        projekt,
        scenario=_query_param(query, "scenario"),
        analys=_query_param(query, "analys"),
    )
