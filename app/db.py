"""Small SQLite store. Everything stays in data/ on this computer."""
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import zlib
from pathlib import Path

DATA = Path(os.environ.get("JOBFINDER_DATA") or Path(__file__).parent.parent / "data")
_lock = threading.RLock()
_conn = None

JOB_FIELDS = ["early", "clearance", "seen", "lat", "lon", "only_in", "scored", "title", "company", "location", "url", "source", "origin", "kind", "salary", "posted",
              "description", "remote", "direct", "fit", "reason", "concern", "hidden_reason", "min_years",
              "work_style", "portfolio", "software", "matches", "checks"]
COMPANY_FIELDS = ["domain", "name", "website", "type", "distance", "town", "area", "rank", "status",
                  "careers_url", "jobs_found", "checked_at"]


def conn():
    global _conn
    with _lock:
        if _conn is None:
            DATA.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(DATA / "jobs.db", check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            _conn.executescript("""
            CREATE TABLE IF NOT EXISTS pulls(key TEXT PRIMARY KEY, rows BLOB, at REAL);
            CREATE TABLE IF NOT EXISTS pool(ask TEXT, url TEXT, row TEXT, at REAL, PRIMARY KEY(ask, url));
            CREATE TABLE IF NOT EXISTS pool_text(url TEXT PRIMARY KEY, text TEXT, kind TEXT, at REAL);
            CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT, at REAL);
            CREATE TABLE IF NOT EXISTS jobs(
              id TEXT PRIMARY KEY, dedupe TEXT, title TEXT, company TEXT, location TEXT, url TEXT,
              source TEXT, origin TEXT, kind TEXT, salary TEXT, posted TEXT, description TEXT,
              remote INTEGER, direct INTEGER, fit INTEGER, reason TEXT, concern TEXT,
              hidden_reason TEXT, status TEXT DEFAULT 'new', first_seen REAL);
            CREATE INDEX IF NOT EXISTS jobs_dedupe ON jobs(dedupe);
            CREATE TABLE IF NOT EXISTS companies(
              domain TEXT, name TEXT, website TEXT, type TEXT, distance REAL, town TEXT, area TEXT, rank INTEGER,
              status TEXT, careers_url TEXT, jobs_found INTEGER, checked_at REAL,
              PRIMARY KEY(domain, area));
            """)
            have = {r["name"] for r in _conn.execute("PRAGMA table_info(jobs)")}
            for col, kind in (("min_years", "INTEGER"), ("work_style", "TEXT"),
                              ("portfolio", "INTEGER"), ("software", "TEXT"), ("matches", "TEXT"), ("checks", "TEXT"),
                              ("applied_on", "TEXT"), ("notes", "TEXT"), ("early", "INTEGER"), ("clearance", "INTEGER"), ("seen", "TEXT"), ("lat", "REAL"), ("lon", "REAL"), ("only_in", "TEXT"), ("scored", "TEXT")):  # older saved data
                if col not in have:
                    _conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {kind}")
        return _conn


def get(key, default=None, max_age=None):
    with _lock:
        row = conn().execute("SELECT value, at FROM kv WHERE key=?", (key,)).fetchone()
    if not row or (max_age and time.time() - row["at"] > max_age):
        return default
    return json.loads(row["value"])


def put(key, value):
    with _lock, conn() as c:
        c.execute("INSERT OR REPLACE INTO kv VALUES(?,?,?)", (key, json.dumps(value), time.time()))


def saved_pull(key, max_age, fetch):
    """Listings already fetched lately are reused, so no site is asked twice. Empty answers are not kept."""
    with _lock:
        row = conn().execute("SELECT rows FROM pulls WHERE key=? AND at>?", (key, time.time() - max_age)).fetchone()
    if row:
        return json.loads(zlib.decompress(row["rows"]))
    got = fetch()
    if got:
        with _lock, conn() as c:
            c.execute("INSERT OR REPLACE INTO pulls VALUES(?,?,?)", (key, zlib.compress(json.dumps(got).encode()), time.time()))
    return got


def pull(key):
    with _lock:
        row = conn().execute("SELECT rows FROM pulls WHERE key=?", (key,)).fetchone()
    return json.loads(zlib.decompress(row["rows"])) if row else None


def keep_pull(key, rows, family):
    """Saves an answer, even an empty one, in place of older ones of the same family."""
    with _lock, conn() as c:
        c.execute("DELETE FROM pulls WHERE substr(key,1,?)=?", (len(family), family))
        c.execute("INSERT INTO pulls VALUES(?,?,?)", (key, zlib.compress(json.dumps(rows).encode()), time.time()))


def new_pull(key, fetch):
    """Asks only for what was posted since the last pull, and adds it to the saved listings.
    fetch(hours) gets None when there was no earlier pull."""
    with _lock:
        row = conn().execute("SELECT rows, at FROM pulls WHERE key=?", (key,)).fetchone()
    if not row:
        return saved_pull(key, 0, lambda: fetch(None))
    now = time.time()
    got = fetch(int((now - row["at"]) / 3600) + 2)  # an hour extra: sites list some jobs late
    urls = {j["url"] for j in got}
    rows = got + [j for j in json.loads(zlib.decompress(row["rows"])) if j["url"] not in urls]
    with _lock, conn() as c:
        c.execute("UPDATE pulls SET rows=?, at=? WHERE key=?", (zlib.compress(json.dumps(rows).encode()), now, key))
    return got


def pool_add(ask, jobs):
    """LinkedIn jobs collected in the background. Returns how many were new to this search."""
    with _lock, conn() as c:
        return sum(c.execute("INSERT OR IGNORE INTO pool VALUES(?,?,?,?)", (ask, j["url"], json.dumps(j), time.time())).rowcount for j in jobs)


def pool_text(url, text, kind):
    with _lock, conn() as c:
        c.execute("INSERT OR REPLACE INTO pool_text VALUES(?,?,?,?)", (url, text, kind, time.time()))


def pool_size():
    with _lock:
        return conn().execute("SELECT count(DISTINCT url) FROM pool").fetchone()[0]


def pool(asks):
    """Collected jobs for these searches, each once. read is True once its description was asked for."""
    with _lock:
        rows = conn().execute("SELECT p.url, p.row, t.text, t.kind, t.at FROM pool p LEFT JOIN pool_text t ON t.url=p.url "
                              f"WHERE p.ask IN ({','.join('?' * len(asks))}) ORDER BY p.at", list(asks)).fetchall()
    out = {}
    for r in rows:
        j = json.loads(r["row"])
        if r["url"] in out and j["far"]:
            continue  # found near home too: keep that one
        out[r["url"]] = {**j, "description": r["text"] or "", "kind": r["kind"], "read": r["at"] is not None}
    return list(out.values())


def set_aside(test):
    """Applies a new rule to jobs already in the list. test(job) gives the reason, or None."""
    with _lock, conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id,title,description FROM jobs WHERE status='new' AND hidden_reason IS NULL")]
        hits = [(why, r["id"]) for r in rows if (why := test(r))]
        c.executemany("UPDATE jobs SET hidden_reason=? WHERE id=?", hits)
    return len(hits)


def forget_hidden(test):
    """Forgets jobs hidden for a reason that no longer holds, so the next search looks at them again."""
    with _lock, conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id,title,min_years,description,hidden_reason FROM jobs WHERE status='new' AND hidden_reason IS NOT NULL")]
        c.executemany("DELETE FROM jobs WHERE id=?", [(r["id"],) for r in rows if test(r)])


def tidy():
    """Keeps the file small. Applied jobs and their notes are never touched."""
    def ago(days):
        return (time.time() - days * 86400,)
    with _lock:
        with conn() as c:
            n = c.execute("DELETE FROM pulls WHERE at<? AND key NOT LIKE 'sites:%'", ago(3)).rowcount
            n += c.execute("DELETE FROM pool WHERE at<?", ago(14)).rowcount
            n += c.execute("DELETE FROM pool_text WHERE url NOT IN (SELECT url FROM pool)").rowcount
            n += c.execute("DELETE FROM jobs WHERE status='new' AND first_seen<?", ago(45)).rowcount
            n += c.execute("DELETE FROM jobs WHERE status='new' AND posted<date('now','localtime','-14 days') AND posted!=''").rowcount
            c.execute("UPDATE jobs SET hidden_reason='Older than 2 weeks' WHERE status='new' AND hidden_reason IS NULL "
                      "AND COALESCE(posted,'')='' AND first_seen<?", ago(14))  # no date given: go by when it was found
            # hidden jobs keep a small record so they don't come back as new
            n += c.execute("UPDATE jobs SET description=NULL, checks=NULL, matches=NULL WHERE status='dismissed' "
                           "AND description IS NOT NULL AND first_seen<?", ago(45)).rowcount
            n += c.execute("DELETE FROM companies WHERE checked_at<?", ago(90)).rowcount
            n += c.execute("DELETE FROM kv WHERE at<? AND (key LIKE 'types:%' OR key LIKE 'picks:%' OR key LIKE 'webemp:%' "
                           "OR key LIKE 'area%' OR key LIKE 'page:%' OR key LIKE 'flags:%')", ago(30)).rowcount
        if n:
            conn().execute("VACUUM")
    return n


def _norm(s):
    s = re.sub(r"\b(inc|llc|ltd|corp|co|company|the)\b", " ", (s or "").lower())
    return re.sub(r"[^a-z0-9]+", "", s)


def dedupe_key(job):
    city = (job.get("location") or "").split(",")[0]
    return "|".join((_norm(job.get("company")), _norm(job.get("title")), _norm(city)))


def job_id(url):
    return hashlib.sha1(url.encode()).hexdigest()[:16]


def known(job):
    """Same link, or same job already saved from another site."""
    with _lock:
        return conn().execute("SELECT * FROM jobs WHERE id=? OR dedupe=?",
                              (job_id(job["url"]), dedupe_key(job))).fetchone()


def save_job(job):
    """Insert once. If the employer's own link turns up later, prefer it."""
    with _lock, conn() as c:
        old = known(job)
        if old:
            if job.get("direct") and not old["direct"]:
                c.execute("UPDATE jobs SET url=?, source=?, direct=1 WHERE id=?",
                          (job["url"], job["source"], old["id"]))
            return False
        cols = ["id", "dedupe", "first_seen"] + JOB_FIELDS
        vals = [job_id(job["url"]), dedupe_key(job), time.time()] + [job.get(f) for f in JOB_FIELDS]
        c.execute(f"INSERT INTO jobs({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals)
        return True


def list_jobs():
    with _lock:
        return [dict(r) for r in conn().execute(
            "SELECT * FROM jobs ORDER BY COALESCE(fit,-1) DESC, first_seen DESC")]


def job_text(jid):
    with _lock:
        row = conn().execute("SELECT description FROM jobs WHERE id=?", (jid,)).fetchone()
    return row and row["description"]


def to_check(limit, since=0):
    """Best jobs still in the list that have not been checked line by line."""
    with _lock:
        return [dict(r) for r in conn().execute(
            "SELECT * FROM jobs WHERE checks IS NULL AND hidden_reason IS NULL AND status='new' "
            "AND length(description) > 300 AND fit IS NOT NULL AND COALESCE(scored,'ai')!='points' AND first_seen>=? ORDER BY fit DESC, first_seen DESC LIMIT ?", (since, limit))]


def by_points():
    """Jobs in the list that only have a points score, best first."""
    with _lock:
        return [dict(r) for r in conn().execute(
            "SELECT * FROM jobs WHERE scored='points' AND hidden_reason IS NULL AND status='new' ORDER BY fit DESC, COALESCE(remote,0), first_seen DESC")]


def rescore(job):
    """Claude's score replaces the points. False if she moved the job meanwhile."""
    names = ["fit", "reason", "kind", "min_years", "work_style", "hidden_reason", "scored"]
    with _lock, conn() as c:
        return bool(c.execute(f"UPDATE jobs SET {','.join(n + '=?' for n in names)} WHERE id=? AND status='new'", [job.get(n) for n in names] + [job["id"]]).rowcount)


def save_check(jid, checks, fit):
    with _lock, conn() as c:
        c.execute("UPDATE jobs SET checks=?, fit=? WHERE id=?", (json.dumps(checks), fit, jid))


def delete_job(jid):
    with _lock, conn() as c:
        c.execute("DELETE FROM jobs WHERE id=?", (jid,))


def set_status(jid, status, applied_on=None, notes=None):
    """Notes stay with the job even if it is moved back, so nothing she typed is lost."""
    with _lock, conn() as c:
        return c.execute("UPDATE jobs SET status=?, applied_on=COALESCE(?,applied_on), notes=COALESCE(?,notes) WHERE id=?",
                         (status, applied_on, notes, jid)).rowcount


def unhide(jid):
    with _lock, conn() as c:
        return c.execute("UPDATE jobs SET hidden_reason=NULL WHERE id=?", (jid,)).rowcount


def clear_new_jobs():
    """New resume: drop old matches, keep anything she applied to or hid."""
    with _lock, conn() as c:
        c.execute("DELETE FROM jobs WHERE status='new'")
        c.execute("DELETE FROM companies")
        c.execute("DELETE FROM pulls WHERE key LIKE 'sites:%'")  # it left out jobs that were in the list
        c.execute("DELETE FROM kv WHERE key LIKE 'employers:%'")


def save_company(co):
    with _lock, conn() as c:
        c.execute(f"INSERT OR REPLACE INTO companies({','.join(COMPANY_FIELDS)}) "
                  f"VALUES({','.join('?' * len(COMPANY_FIELDS))})", [co.get(f) for f in COMPANY_FIELDS])


def list_companies(area):
    with _lock:
        return [dict(r) for r in conn().execute(
            "SELECT * FROM companies WHERE area=? ORDER BY rank", (area,))]
