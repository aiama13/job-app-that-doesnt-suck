"""Location lookup (OpenStreetMap) and local businesses (Overture Maps). Both free, no key."""
import csv
import gzip
import math
import re
import threading
import time
from functools import lru_cache
from itertools import zip_longest
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import db, net

STATES = dict(p.split(":") for p in (
    "AL:Alabama,AK:Alaska,AZ:Arizona,AR:Arkansas,CA:California,CO:Colorado,CT:Connecticut,DE:Delaware,"
    "DC:District of Columbia,FL:Florida,GA:Georgia,HI:Hawaii,ID:Idaho,IL:Illinois,IN:Indiana,IA:Iowa,KS:Kansas,"
    "KY:Kentucky,LA:Louisiana,ME:Maine,MD:Maryland,MA:Massachusetts,MI:Michigan,MN:Minnesota,MS:Mississippi,"
    "MO:Missouri,MT:Montana,NE:Nebraska,NV:Nevada,NH:New Hampshire,NJ:New Jersey,NM:New Mexico,NY:New York,"
    "NC:North Carolina,ND:North Dakota,OH:Ohio,OK:Oklahoma,OR:Oregon,PA:Pennsylvania,RI:Rhode Island,"
    "SC:South Carolina,SD:South Dakota,TN:Tennessee,TX:Texas,UT:Utah,VT:Vermont,VA:Virginia,WA:Washington,"
    "WV:West Virginia,WI:Wisconsin,WY:Wyoming").split(","))
MONTH = 30 * 86400
_nlock = threading.Lock()
stop = threading.Event()  # set when she presses Stop


class GeoError(Exception):
    pass


def _nominatim(path, **params):
    with _nlock:  # their rule: one request a second
        time.sleep(1.1)
        try:
            return net.get_json(f"https://nominatim.openstreetmap.org/{path}", params={
                **params, "format": "jsonv2", "addressdetails": 1, "accept-language": "en"})
        except (httpx.HTTPError, ValueError):
            raise GeoError("Map lookup failed. Try again in a minute.")


def miles(a, b, c, d):
    a, b, c, d = map(math.radians, (a, b, c, d))
    h = math.sin((c - a) / 2) ** 2 + math.cos(a) * math.cos(c) * math.sin((d - b) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def _state(address):
    code = (address.get("ISO3166-2-lvl4") or "")[3:]
    return code if code in STATES else None


@lru_cache
def _towns():
    """US Census list of places: state, name, lat, lon, rough radius in miles."""
    raw = gzip.decompress((Path(__file__).parent / "towns.csv.gz").read_bytes()).decode()
    return [(s, n, float(a), float(b), float(r)) for s, n, a, b, r in csv.reader(raw.splitlines())]


def locate(text, radius):
    """Resolve a place, plus the towns and states inside the circle."""
    key = f"area3:{text.strip().lower()}:{radius}"
    cached = db.get(key, max_age=MONTH)
    if cached:
        return cached
    hits = _nominatim("search", q=text, countrycodes="us", limit=1)
    if not hits:
        raise GeoError("Couldn't find that place. Try City, State.")
    lat, lon, addr = float(hits[0]["lat"]), float(hits[0]["lon"]), hits[0].get("address", {})
    towns, states = {}, {_state(addr)}
    for st, name, a, b, r in _towns():
        if abs(a - lat) < 2 and miles(lat, lon, a, b) <= radius + min(r, 8):
            towns[name] = round(miles(lat, lon, a, b), 1)
            states.add(st)
    own = next((addr[k] for k in ("city", "town", "village", "hamlet", "municipality") if addr.get(k)), None)
    own = re.sub(r"^City of ", "", own or text.split(",")[0].strip())
    towns[own] = 0
    label = f"{own}, {_state(addr) or ''}".strip(", ")
    area = {"key": f"{lat:.3f},{lon:.3f},{radius}", "label": label, "lat": lat, "lon": lon,
            "radius": radius, "towns": towns, "states": sorted(s for s in states if s)}
    db.put(key, area)
    return area


def states_in(text):
    found = {c for c in re.findall(r"(?:,|-|\(|^|\s)\s*([A-Z]{2})\b", text) if c in STATES}
    low = text.lower()
    for code, name in STATES.items():
        if re.search(rf"\b{name.lower()}\b", low) and not (code == "VA" and "west virginia" in low):
            found.add(code)
    if "DC" in found:
        found.discard("WA")
    if re.search(r"\bnew york\b", low) and re.search(r"\bNY\b", text):
        found.add("NY")
    return found


LIVE_IN = re.compile(r"\b(?:must|need to|required to|have to|only (?:considering|accepting|hiring) candidates(?: who)?)\b[^.\n]{0,40}?\b(?:resid\w+|live|living|located|based)\b"
                     r"[^.\n]{0,25}?\b(?:in|within)\b([^.\n]{0,160})", re.I)


def only_in(text):
    """States a remote job limits people to, such as 'TX,OK'. Empty if it doesn't say."""
    for m in LIVE_IN.finditer(text or ""):
        if not re.search(r"united states|\bU\.?S\.?A?\b|commut|miles", m[1]):
            if found := states_in(m[1]):
                return ",".join(sorted(found))
    return ""


@lru_cache
def _names():
    out = {}
    for st, name, *_ in _towns():
        out.setdefault(name.lower(), set()).add(st)
    return out


@lru_cache(maxsize=5000)
def _longer(town, states):
    """Other towns in these states whose name contains this one: Oakland Park for Oakland."""
    word = re.compile(rf"(?<!\w){re.escape(town)}(?!\w)")
    return [n for n, st in _names().items() if n != town and st & set(states) and word.search(n)]


def elsewhere(place, area):
    """The text clearly names a town outside the area, whatever the map position says."""
    if in_area(place, area):
        return False
    st = states_in(place)
    if st:
        return not st & set(area["states"])
    town = re.split(r"[,|;(]", place or "")[0].strip().lower()
    found = _names().get(town)
    return bool(found) and not found & set(area["states"]) and town not in {s.lower() for s in STATES.values()}


def in_area(location, area):
    """True, False, or None when the posting gives no usable place."""
    location = (location or "").strip()
    if not location or re.fullmatch(r"\d+ locations?|multiple locations|various", location, re.I):
        return None
    for part in re.split(r"[;|/•\n]| or | and ", location):
        st = states_in(part)
        if st and not st & set(area["states"]):
            continue
        for town in area["towns"]:
            low = part.lower()
            if re.search(rf"(?<!\w){re.escape(town.lower())}(?!\w)", low):
                for other in _longer(town.lower(), tuple(area["states"])):
                    if other not in {t.lower() for t in area["towns"]}:
                        low = low.replace(other, " ")
                if re.search(rf"(?<!\w){re.escape(town.lower())}(?!\w)", low):
                    return True
        if re.search(r"metropolitan|metro area|greater ", part, re.I) and \
                area["label"].split(",")[0].lower() in part.lower():
            return True
    return False


SKIP = {"facebook.com", "instagram.com", "yelp.com", "google.com", "linktr.ee", "twitter.com", "x.com",
        "linkedin.com", "wikipedia.org", "business.site", "wixsite.com", "squarespace.com", "youtube.com"}


def domain_of(url):
    host = (urlsplit(url).hostname or "").lower()
    parts = host.split(".")
    n = 3 if len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "k12", "gov", "state", "ac") else 2
    return ".".join(parts[-n:])


def _overture(area, select, extra="", params=()):
    """Reads only the slice of the public Overture file that covers the circle."""
    import duckdb
    try:
        release = db.get("overture", max_age=86400)
        if not release:
            release = net.get_json("https://stac.overturemaps.org/catalog.json")["latest"]
            db.put("overture", release)
        if not re.fullmatch(r"[\d.-]+", release):
            raise ValueError(release)
        dy = area["radius"] / 69
        dx = dy / math.cos(math.radians(area["lat"]))
        with duckdb.connect() as c:
            c.execute("INSTALL httpfs; LOAD httpfs; SET s3_region='us-west-2'")
            return c.execute(
                f"SELECT {select} FROM read_parquet('s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*') "
                "WHERE bbox.xmin BETWEEN ? AND ? AND bbox.ymin BETWEEN ? AND ? AND websites IS NOT NULL "
                "AND confidence > 0.7 AND coalesce(operating_status, 'open') = 'open' AND basic_category IS NOT NULL " + extra,
                [area["lon"] - dx, area["lon"] + dx, area["lat"] - dy, area["lat"] + dy, *params]).fetchall()
    except (duckdb.Error, httpx.HTTPError, ValueError, KeyError) as e:
        print(f"overture: {e!r}"[:300])
        raise GeoError("Business map didn't answer.")


def business_types(area):
    """How many businesses of each type are inside the circle."""
    key = "types:" + area["key"]
    got = db.get(key, max_age=MONTH)
    if not got:
        got = _overture(area, "basic_category, count(*)", "GROUP BY 1 HAVING count(*) > 2 ORDER BY 2 DESC")
        db.put(key, got)
    return [tuple(x) for x in got]


def employers(area, types):
    """Businesses of these types, one per website, mixed so every type gets a turn."""
    rows = _overture(area, "names.primary, websites[1], basic_category, bbox.ymin, bbox.xmin, addresses[1].locality",
                     f"AND basic_category IN ({','.join('?' * len(types))}) ORDER BY confidence DESC LIMIT 20000", types)
    lines, seen = {t: [] for t in types}, set()
    for name, url, kind, lat, lon, town in rows:
        url = url if "://" in url else "https://" + url
        try:
            dom = domain_of(url)
        except ValueError:
            continue
        dist = round(miles(area["lat"], area["lon"], lat, lon), 1)
        if not name or "." not in dom or dom in SKIP or dom in seen or dist > area["radius"]:
            continue
        seen.add(dom)
        lines[kind].append({"domain": dom, "name": name[:80], "website": url, "type": kind.replace("_", " "),
                            "distance": dist, "town": town})
    return [c for turn in zip_longest(*lines.values()) for c in turn if c]
