from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

# Nominatim usage policy: identify app, throttle requests (~1/sec).
_USER_AGENT = "ScoutsMembershipLocalApp/1.0 (local membership tool)"
_last_request_at: float = 0.0


def _throttle() -> None:
    global _last_request_at
    now = time.monotonic()
    wait = 1.0 - (now - _last_request_at)
    if wait > 0:
        time.sleep(wait)
    _last_request_at = time.monotonic()


def search_addresses(query: str, *, limit: int = 6) -> list[dict[str, Any]]:
    """Return address suggestions from OpenStreetMap Nominatim (requires internet)."""
    q = (query or "").strip()
    if len(q) < 3:
        return []
    _throttle()
    params = urllib.parse.urlencode(
        {
            "q": q,
            "format": "jsonv2",
            "addressdetails": "1",
            "limit": str(limit),
        }
    )
    url = f"https://nominatim.openstreetmap.org/search?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            raw = resp.read().decode("utf-8")
    except (urllib.error.URLError, TimeoutError, OSError):
        return []
    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        return []
    out: list[dict[str, Any]] = []
    for it in items:
        addr = it.get("address") or {}
        line1_parts: list[str] = []
        if addr.get("house_number"):
            line1_parts.append(str(addr["house_number"]))
        road = addr.get("road") or addr.get("pedestrian") or addr.get("path")
        if road:
            line1_parts.append(str(road))
        line1 = " ".join(line1_parts).strip()
        if not line1:
            line1 = (it.get("name") or "").strip() or (it.get("display_name") or "").split(",")[0].strip()

        suburb = (
            addr.get("city")
            or addr.get("town")
            or addr.get("village")
            or addr.get("suburb")
            or addr.get("hamlet")
            or addr.get("neighbourhood")
            or ""
        )
        if isinstance(suburb, str):
            suburb = suburb.strip()
        else:
            suburb = str(suburb)

        state = addr.get("state") or addr.get("region") or ""
        if isinstance(state, str):
            state = state.strip()
        else:
            state = str(state)

        postcode = addr.get("postcode") or ""
        if postcode is not None:
            postcode = str(postcode).strip()
        else:
            postcode = ""

        display = (it.get("display_name") or line1 or q).strip()
        out.append(
            {
                "label": display[:120],
                "address_line1": line1,
                "address_line2": "",
                "suburb": suburb,
                "state": state,
                "postcode": postcode,
            }
        )
    return out
