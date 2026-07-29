#!/usr/bin/env python3
"""Parse a pasted location into coordinates (spec section 7.2).

Seven patterns, tried in order, first match wins. Hand-rolled regex on purpose -
the spec says not to pull in a library for this, and it is ~80 lines.

Also detects the short-link case (spec 7.4). In the browser that is a dead end
because CORS blocks reading the redirect; here on the server it is just an HTTP
request, so `expand_short_link` actually resolves it. That is the "three-line
backend handler" the spec defers to production.

Standard library only.
"""
from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request

NO_MATCH = ("Couldn't read a location from that. "
            "Try coordinates like 23.7935, 90.3803.")

SHORT_LINK_RE = re.compile(
    r"https?://(?:maps\.app\.goo\.gl|goo\.gl/maps|g\.co/kgs)/\S+", re.I)

_NUM = r"[-+]?\d{1,3}(?:\.\d+)?"


def _f(x):
    return float(x)


def _dms_to_deg(deg, minutes, seconds, hemi):
    v = abs(_f(deg)) + _f(minutes or 0) / 60 + _f(seconds or 0) / 3600
    if (hemi or "").upper() in ("S", "W") or _f(deg) < 0:
        v = -v
    return v


def parse_location(text):
    """Return {lat, lng, pattern} or {error: ...} / {shortLink: ...}."""
    if not text or not text.strip():
        return {"error": NO_MATCH}
    s = text.strip()

    # 7.4 - short links must be expanded server-side before anything else.
    m = SHORT_LINK_RE.search(s)
    if m:
        return {"shortLink": m.group(0)}

    # 4 - Maps URL with a q= / query= / ll= / center= parameter
    if "http" in s.lower():
        try:
            q = urllib.parse.urlparse(s)
            params = urllib.parse.parse_qs(q.query)
            for key in ("q", "query", "ll", "center", "daddr", "sll"):
                for val in params.get(key, []):
                    mm = re.search(rf"({_NUM})\s*,\s*({_NUM})", val)
                    if mm:
                        return {"lat": _f(mm.group(1)), "lng": _f(mm.group(2)),
                                "pattern": "maps_url_query"}
        except ValueError:
            pass

        # 6 - the !3d<lat>!4d<lng> segment Google puts in place URLs
        mm = re.search(rf"!3d({_NUM})!4d({_NUM})", s)
        if mm:
            return {"lat": _f(mm.group(1)), "lng": _f(mm.group(2)),
                    "pattern": "maps_url_3d4d"}

        # 5 - the /@<lat>,<lng>,<zoom>z segment
        mm = re.search(rf"/@({_NUM}),({_NUM})", s)
        if mm:
            return {"lat": _f(mm.group(1)), "lng": _f(mm.group(2)),
                    "pattern": "maps_url_at"}

    # 7 - geo: URI
    mm = re.match(rf"^geo:({_NUM}),({_NUM})", s, re.I)
    if mm:
        return {"lat": _f(mm.group(1)), "lng": _f(mm.group(2)), "pattern": "geo_uri"}

    # 3 - DMS, e.g. 23°47'36"N 90°22'49"E
    dms = (r"(\d{1,3})\s*[°d:\s]\s*(\d{1,2})?\s*['m:\s]?\s*([\d.]+)?\s*[\"s]?\s*([NSEW])")
    pair = re.findall(dms, s, re.I)
    if len(pair) >= 2:
        a, b = pair[0], pair[1]
        va = _dms_to_deg(a[0], a[1], a[2], a[3])
        vb = _dms_to_deg(b[0], b[1], b[2], b[3])
        lat, lng = (va, vb) if a[3].upper() in ("N", "S") else (vb, va)
        return {"lat": lat, "lng": lng, "pattern": "dms"}

    # 2 - decimal with a hemisphere suffix, e.g. 23.7935N, 90.3803E
    mm = re.search(rf"({_NUM})\s*°?\s*([NS])\s*[, ]\s*({_NUM})\s*°?\s*([EW])", s, re.I)
    if mm:
        lat = _f(mm.group(1)) * (-1 if mm.group(2).upper() == "S" else 1)
        lng = _f(mm.group(3)) * (-1 if mm.group(4).upper() == "W" else 1)
        return {"lat": lat, "lng": lng, "pattern": "decimal_hemisphere"}

    # 1 - plain decimal pair, comma or whitespace separated
    mm = re.search(rf"(?<![\d.])({_NUM})\s*[, ]\s*({_NUM})(?![\d.])", s)
    if mm:
        return {"lat": _f(mm.group(1)), "lng": _f(mm.group(2)), "pattern": "decimal_pair"}

    return {"error": NO_MATCH}


def expand_short_link(url, timeout=8):
    """Follow a shortened maps link and return the final URL.

    Spec 7.4 calls this impossible client-side and defers it to a backend.
    This is that backend.
    """
    if not SHORT_LINK_RE.match(url.strip()):
        return {"error": "Not a recognised short link."}
    req = urllib.request.Request(url.strip(), method="GET", headers={
        # Google serves a JS interstitial to unknown agents; a normal browser
        # UA gets the plain redirect.
        "User-Agent": "Mozilla/5.0 (compatible; 999-resource-tracker/1.0)",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            final = r.geturl()
    except urllib.error.HTTPError as e:
        final = e.geturl() if hasattr(e, "geturl") else None
        if not final:
            return {"error": f"Short link could not be expanded (HTTP {e.code})."}
    except Exception as e:                                   # noqa: BLE001
        return {"error": f"Short link could not be expanded: {e}"}

    parsed = parse_location(final)
    if "lat" in parsed:
        parsed["expandedFrom"] = url
        parsed["expandedUrl"] = final
        return parsed
    return {"error": "Expanded the link but found no coordinates in it.",
            "expandedUrl": final}
