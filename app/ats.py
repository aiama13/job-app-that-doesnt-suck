"""Reads jobs straight from the hiring systems employers use for their own sites."""
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlsplit

import httpx
from bs4 import BeautifulSoup

from . import net

PATTERNS = [
    ("greenhouse", r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/embed/job_(?:board|app)(?:/js)?\?(?:[^\"'\s]*&(?:amp;)?)?for=([\w-]+)"),
    ("greenhouse", r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?!embed)([\w-]+)"),
    ("greenhouse", r"boards-api\.greenhouse\.io/v1/boards/([\w-]+)"),
    ("lever", r"jobs\.lever\.co/([\w.-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([\w.%-]+)"),
    ("smartrecruiters", r"(?:careers|jobs)\.smartrecruiters\.com/(?:my-applications/)?(?!oneclick|my-applications)([\w-]+)"),
    ("workable", r"apply\.workable\.com/(?!api|j/)([\w-]+)"),
    ("workday", r"([\w-]+\.wd\d+\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?[\w-]+)"),
]
DOMAINS = ["greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com", "myworkdayjobs.com", "workable.com"]


def detect(text):
    """First hiring system mentioned in a link or page: (kind, board) or None."""
    for kind, pat in PATTERNS:
        m = re.search(pat, text or "")
        if m:
            return kind, m.group(1)
    return None


def text_of(html):
    s = BeautifulSoup(html or "", "html.parser")
    if "&lt;" in (html or ""):
        s = BeautifulSoup(s.get_text(), "html.parser")
    return re.sub(r"\s+", " ", s.get_text(" ")).strip()


def _job(title, company, location, url, desc="", **kw):
    return {"title": (title or "").strip(), "company": company, "location": location or "", "url": url,
            "description": desc[:12000], "source": "Employer site", "direct": 1,
            "remote": int(bool(kw.pop("remote", False)) or "remote" in (location or "").lower()), **kw}


def _kind(text):
    t = (text or "").lower().replace("-", " ").replace("_", " ")
    if "intern" in t:
        return "internship"
    if "part" in t:
        return "part_time"
    return "full_time" if "full" in t else None


def greenhouse(board, company, terms):
    d = net.get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true")
    if not company:
        company = net.get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}").get("name") or board
    return [_job(j["title"], company, (j.get("location") or {}).get("name"), j["absolute_url"],
                 text_of(j.get("content")), posted=(j.get("first_published") or j.get("updated_at") or "")[:10])
            for j in d.get("jobs", [])]


def lever(board, company, terms):
    d = net.get_json(f"https://api.lever.co/v0/postings/{board}?mode=json")
    return [_job(j["text"], company or board.replace("-", " ").title(),
                 "; ".join((j.get("categories") or {}).get("allLocations") or
                           [(j.get("categories") or {}).get("location") or ""]),
                 j["hostedUrl"], (j.get("descriptionPlain") or "") + " " +
                 " ".join(x["text"] + " " + text_of(x["content"]) for x in j.get("lists", [])),
                 kind=_kind((j.get("categories") or {}).get("commitment")), remote=j.get("workplaceType") == "remote")
            for j in d]


def ashby(board, company, terms):
    d = net.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true")
    return [_job(j["title"], company or board.replace("%20", " ").replace("-", " ").title(),
                 "; ".join([j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]),
                 j["jobUrl"], j.get("descriptionPlain") or "", kind=_kind(j.get("employmentType")),
                 remote=j.get("isRemote"), posted=(j.get("publishedAt") or "")[:10],
                 salary=(j.get("compensation") or {}).get("compensationTierSummary"))
            for j in d.get("jobs", []) if j.get("isListed", True)]


def smartrecruiters(board, company, terms):
    out, seen = [], set()
    for term in terms[:4] or [""]:
        d = net.get_json(f"https://api.smartrecruiters.com/v1/companies/{board}/postings",
                         params={"limit": 100, "q": term, "country": "us"})
        for j in d.get("content", []):
            if j["id"] in seen:
                continue
            seen.add(j["id"])
            loc = j.get("location") or {}
            out.append(_job(j["name"], company or (j.get("company") or {}).get("name") or board,
                            ", ".join(x for x in (loc.get("city"), (loc.get("region") or "").upper()) if x),
                            f"https://jobs.smartrecruiters.com/{board}/{j['id']}", remote=loc.get("remote"),
                            kind=_kind((j.get("typeOfEmployment") or {}).get("label")),
                            posted=(j.get("releasedDate") or "")[:10],
                            detail=f"https://api.smartrecruiters.com/v1/companies/{board}/postings/{j['id']}"))
    return out


def workable(board, company, terms):
    d = net.get_json(f"https://apply.workable.com/api/v1/widget/accounts/{board}?details=true")
    return [_job(j["title"], company or d.get("name") or board,
                 ", ".join(x for x in (j.get("city"), j.get("state")) if x),
                 j.get("url") or j.get("shortlink"), text_of(j.get("description")),
                 kind=_kind(j.get("employment_type")), remote=j.get("telecommuting"),
                 posted=(j.get("published_on") or "")[:10]) for j in d.get("jobs", [])]


def workday(board, company, terms):
    host, *rest = board.split("/")
    site, tenant = rest[-1], host.split(".")[0]
    api = f"https://{host}/wday/cxs/{tenant}/{site}"
    if not net.allowed(api + "/jobs"):
        raise net.FetchError("site asks apps to stay out")
    out, seen = [], set()
    for term in terms[:4] or [""]:
        d = net.post_json(api + "/jobs", {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": term})
        for j in d.get("jobPostings", []):
            path = j.get("externalPath")
            if not path or path in seen:
                continue
            seen.add(path)
            out.append(_job(j.get("title"), company or tenant.replace("-", " ").title(), j.get("locationsText"),
                            f"https://{host}/{site}{path}", posted=j.get("postedOn"), detail=api + path))
    return out


def jobs(kind, board, company=None, terms=()):
    try:
        found = globals()[kind](quote(board, safe="/.%-_"), company, list(terms))
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise net.FetchError(f"{kind}: {type(e).__name__}")
    return [j for j in found if j["title"] and urlsplit(j["url"] or "").scheme in ("http", "https")]


def fill_details(items):
    """Two systems list jobs without descriptions; get those one at a time, for kept jobs only."""
    def one(j):
        try:
            d = net.get_json(j.pop("detail"))
            info = d.get("jobPostingInfo")
            if info:
                j["description"] = text_of(info.get("jobDescription"))[:12000]
                j["kind"] = _kind(info.get("timeType")) or j.get("kind")
                places = [info.get("location") or ""] + (info.get("additionalLocations") or [])
                j["location"] = "; ".join(p for p in places if p) or j["location"]
            else:
                parts = (d.get("jobAd") or {}).get("sections") or {}
                j["description"] = text_of(" ".join((v or {}).get("text") or "" for v in parts.values()))[:12000]
        except (httpx.HTTPError, ValueError, AttributeError, TypeError):
            pass
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(one, [j for j in items if j.get("detail")]))
