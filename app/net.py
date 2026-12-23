"""Polite, bounded web fetching for company sites."""
import ipaddress
import socket
import threading
import urllib.robotparser
from urllib.parse import urljoin, urlsplit

import httpx

UA = "job-finder-local/1.0"
AGENT = "job-finder-local"
MAX = 4_000_000
client = httpx.Client(timeout=httpx.Timeout(15, connect=8), headers={"User-Agent": UA},
                      limits=httpx.Limits(max_connections=20))
_robots, _rlock = {}, threading.Lock()


class FetchError(Exception):
    pass


def check_public(url):
    """Map data is public and editable, so never let it point us at the home network."""
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise FetchError("bad link")
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or 443, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        raise FetchError("site not found")
    if not infos or any(not ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos):
        raise FetchError("private address")


def fetch(url):
    """GET with checked redirects and a size cap. Returns (final_url, text)."""
    for _ in range(6):
        check_public(url)
        try:
            with client.stream("GET", url) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers.get("location", ""))
                    continue
                if r.status_code >= 400:
                    raise FetchError(f"HTTP {r.status_code}")
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > MAX:
                        break
                return url, body.decode(r.encoding or "utf-8", "replace")
        except (httpx.HTTPError, httpx.InvalidURL, LookupError) as e:
            raise FetchError(type(e).__name__)
    raise FetchError("too many redirects")


def allowed(url):
    """Follow each site's robots.txt."""
    u = urlsplit(url)
    root = f"{u.scheme}://{u.netloc}"
    with _rlock:
        rp = _robots.get(root)
    if rp is None:
        rp = urllib.robotparser.RobotFileParser()
        try:
            rp.parse(fetch(root + "/robots.txt")[1].splitlines())
        except FetchError:
            rp.parse([])
        with _rlock:
            _robots[root] = rp
    return rp.can_fetch(AGENT, url)


def page(url):
    if not allowed(url):
        raise FetchError("site asks apps to stay out")
    return fetch(url)


def get_json(url, **kw):
    r = client.get(url, follow_redirects=True, **kw)
    r.raise_for_status()
    return r.json()


def post_json(url, body, **kw):
    r = client.post(url, json=body, **kw)
    r.raise_for_status()
    return r.json()
