"""Searches Stapply's free public list of jobs, taken from employers' hiring pages and job boards. Only the parts needed are read."""
import json
import re
import threading

import duckdb
import httpx

from . import ats, db, geo, match, net

LIST = "https://storage.stapply.ai/jobs/v1/all.parquet"
NAME, MOST, NEARBY = "US job list", 300, 8  # descriptions read in one search; towns reach a little past the circle
BOARDS = {"builtin"}  # pages on another job board, not the employer's own
SAME = [{"developer", "engineer", "programmer"}]


def _firm(company):
    words = match._plain(re.sub(r"\b(inc|llc|corp|co|the)\b", "", company or "", flags=re.I)).split()
    return words[0] if words else ""


def fill(jobs, same):
    """Finds descriptions here for jobs from a site that doesn't give them. same(a, b) decides. Returns how many were found."""
    tag, looked = version(), db.get("li_looked") or {}
    done = set(looked.get("urls", [])) if tag and looked.get("tag") == tag else set()  # no use asking the same list twice
    todo = [j for j in jobs if not j.get("description") and j["url"] not in done and _firm(j["company"])]
    if not todo or geo.stop.is_set():
        return 0
    firms = "|".join(sorted({re.escape(_firm(j["company"])) for j in todo}))
    with duckdb.connect() as con:
        con.execute("SET enable_progress_bar=false; SET threads=4; SET memory_limit='1500MB'")
        by = {}
        for r in _ask(con, f"""SELECT file_row_number AS n, url, title, company, location, ats_type, employment_type, salary_min, salary_max, salary_currency,
                salary_period, salary_summary, (coalesce(is_remote, false) OR coalesce(workplace_type, '') ILIKE '%remote%') AS remote
                FROM read_parquet('{LIST}', file_row_number=true) WHERE country_iso='US' AND NOT coalesce(is_stale, false)
                AND regexp_matches(lower(company), ?)""", [f"^(the )?({firms})([^a-z0-9]|$)"]):
            r.update(title=r["title"] or "", location=r["location"] or "")
            by.setdefault(_firm(r["company"]), []).append(r)
        pairs = [(j, x) for j in todo if (x := next((x for x in by.get(_firm(j["company"]), []) if same(j, x)), None))]
        text = {(r["n"], r["url"]): r["description"] for r in _ask(
            con, f"SELECT file_row_number AS n, url, description FROM read_parquet('{LIST}', file_row_number=true) "
                 f"WHERE file_row_number IN ({','.join(str(int(x['n'])) for _, x in pairs)})", [])} if pairs else {}
    found = 0
    for j, x in pairs:
        body = ats.text_of(text.get((x["n"], x["url"])) or "").replace("**", "")[:12000]
        if len(body) < match.MIN_TEXT:
            continue
        found += 1
        j.update(description=body, kind=ats._kind(x["employment_type"]), salary=_pay(x))
        if (x["url"] or "").startswith("http") and x["ats_type"] not in BOARDS:
            j.update(url=x["url"], direct=1)
    if tag and not geo.stop.is_set():
        db.put("li_looked", {"tag": tag, "urls": sorted(done | {j["url"] for j in todo if not j["description"]})})
    return found


def version():
    """The list's own tag, which changes when the list does. None if it can't be told."""
    try:
        r = net.client.head(LIST, follow_redirects=True)
    except httpx.HTTPError:
        return None
    return (r.headers.get("etag") or r.headers.get("last-modified")) if r.status_code == 200 else None


def search(titles, areas, remote, days, says_remote, tell=lambda *a: None):
    """Reads the list only if it changed, or if the search did. Otherwise the saved answer is used again."""
    tell("Checking for changes", 0, 2)
    tag = version()
    key = "sites:" + json.dumps([tag, sorted(t.lower() for t in titles), sorted(a["key"] for a in areas), remote, "undated"])
    jobs = db.pull(key) if tag else None
    if jobs is None:
        jobs = _read(titles, areas, remote, days, says_remote, tell)
        if tag and not geo.stop.is_set():
            db.keep_pull(key, jobs, "sites:")
    return [j for j in jobs if not _seen(j)]  # jobs not scored last time still come through


def _seen(j):
    old = db.known(j)
    return bool(old) and old["hidden_reason"] != match.NO_TEXT


def title_test(title):
    """Every word must be in the job title, in any order. Returns (sql, values)."""
    sql, values = [], []
    for w in re.findall(r"[a-z0-9+#]+", title.lower()):
        words = next((s for s in SAME if w in s), {w})
        sql.append("regexp_matches(lower(title), ?)")
        values.append(r"(^|[^a-z0-9])(" + "|".join(re.escape(x) for x in sorted(words)) + ")")
    return "(" + " AND ".join(sql) + ")", values


def _ask(con, sql, values):
    """Runs one query; Stop ends it early."""
    done = threading.Event()

    def watch():
        while not done.wait(.3):
            if geo.stop.is_set():
                con.interrupt()
                return
    threading.Thread(target=watch, daemon=True).start()
    try:
        cur = con.execute(sql, values)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]
    except duckdb.InterruptException:
        return []
    finally:
        done.set()


def _pay(r):
    lo, hi, per = r["salary_min"], r["salary_max"], str(r["salary_period"] or "").lower()
    unit = "hour" if "hour" in per else "year" if "year" in per or "annual" in per else ""
    if lo and unit and (r["salary_currency"] or "USD") == "USD":
        return f"${lo:,.0f}" + (f" - ${hi:,.0f}" if hi and hi > lo else "") + f" / {unit}"
    return r["salary_summary"] or ""


def _near(r, areas):
    """By map position. The town name only settles close calls, since many states have an Oakland or a Newark."""
    place = r["location"] or ""
    for a in areas:
        if r["lat"] is None or r["lon"] is None:
            if geo.states_in(place) and geo.in_area(place, a) is True:
                return True
            continue
        away = geo.miles(a["lat"], a["lon"], r["lat"], r["lon"])
        if away <= a["radius"] or (away <= a["radius"] + NEARBY and geo.in_area(place, a) is True):
            return True
    return False


def _copy_key(j):
    """One employer often posts the same remote job once per city or pay rate."""
    title = re.sub(r"\([^)]*\)", " ", j["title"])
    return db._norm(j["company"]), db._norm(title), "" if j["far"] else j["location"].split(",")[0].lower()


def _read(titles, areas, remote, days, says_remote, tell):
    tests = [title_test(t) for t in titles if re.search(r"[a-z0-9]", t.lower())]
    if not tests:
        return []
    places, values = [], [v for _, vs in tests for v in vs]
    for a in areas:
        far = a["radius"] + NEARBY
        up, side = far / 69, far / 50  # degrees; a little wide, checked properly below
        places.append("(lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?)")
        values += [a["lat"] - up, a["lat"] + up, a["lon"] - side, a["lon"] + side]
    far = "(coalesce(is_remote, false) OR coalesce(workplace_type, '') ILIKE '%remote%')"
    where = " OR ".join(places + ["lat IS NULL"] + ([far] if remote else []))
    tell("Looking through the list", 0, 2)
    with duckdb.connect() as con:
        con.execute("SET enable_progress_bar=false; SET threads=4; SET memory_limit='1500MB'")
        rows = _ask(con, f"""SELECT file_row_number AS n, url, title, company, location, lat, lon, {far} AS far, posted_at, fetched_at, ats_type,
            employment_type, salary_min, salary_max, salary_currency, salary_period, salary_summary
            FROM read_parquet('{LIST}', file_row_number=true)
            WHERE country_iso='US' AND NOT coalesce(is_stale, false)
            AND coalesce(nullif(posted_at, ''), fetched_at) >= strftime(now() - INTERVAL {int(days)} DAY, '%Y-%m-%d')
            AND ({" OR ".join(sql for sql, _ in tests)}) AND ({where})""", values)
        jobs = {}
        for r in sorted(rows, key=lambda r: not r["posted_at"]):  # of two copies, keep the one with a date
            near = _near(r, areas)
            if not (r["url"] or "").startswith("http") or not (near or (remote and r["far"])):
                continue
            j = {"n": r["n"], "title": (r["title"] or "").strip(), "company": (r["company"] or "").strip(), "location": (r["location"] or "").strip(),
                 "url": r["url"], "source": NAME, "direct": int(r["ats_type"] not in BOARDS), "remote": int(bool(r["far"])), "far": not near,
                 "kind": ats._kind(r["employment_type"]), "salary": _pay(r), "posted": (r["posted_at"] or "")[:10],
                 "seen": None if r["posted_at"] else r["fetched_at"][:10], "description": ""}
            if match.rule_out(j) or _seen(j):
                continue
            jobs.setdefault(_copy_key(j), j)
        best = match.shortlist(list(jobs.values()), {"titles": titles, "skills": []})
        undated = [j for j in best if j["seen"]]  # could be old, so they get a quarter of the room, or more if there is some left
        dated = [j for j in best if not j["seen"]][:MOST - min(len(undated), MOST // 4)]
        best = dated + undated[:MOST - len(dated)]
        if not best or geo.stop.is_set():
            return []
        tell("Reading descriptions", 1, 2)
        text = {(r["n"], r["url"]): r["description"] for r in _ask(
            con, f"SELECT file_row_number AS n, url, description FROM read_parquet('{LIST}', file_row_number=true) "
                 f"WHERE file_row_number IN ({','.join(str(int(j['n'])) for j in best)})", [])}
    for j in best:  # matched by link too, in case the list was replaced between the two reads
        j["description"] = ats.text_of(text.get((j.pop("n"), j["url"])) or "").replace("**", "")[:12000]
    return [j for j in best if j["description"] and (not j["far"] or says_remote(j))]
