"""Runs one search at a time in the background and reports progress."""
import re
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta

from . import ats, browser, claude, db, geo, match, nearby, sources

_lock = threading.Lock()
_stop = geo.stop
state = {"running": False, "kind": None, "step": "", "done": 0, "total": 0, "found": 0, "checked": 0, "error": None, "notes": [], "stages": []}
PER_RUN = 30


def start(kind, fn, *args):
    with _lock:
        if state["running"]:
            return False
        _stop.clear()
        state.update(running=True, kind=kind, step="Starting", done=0, total=0, found=0, checked=0, error=None, notes=[], stages=[])

    def work():
        try:
            db.tidy()
            fn(*args)
            state["step"] = "Stopped" if _stop.is_set() else "Done"
        except (claude.ClaudeError, geo.GeoError) as e:
            state.update(error=str(e), step="")
        except Exception:
            traceback.print_exc()
            state.update(error="Something broke. Try again.", step="")
        finally:
            for s in state["stages"]:
                if s["status"] in ("now", "waiting"):
                    s.update(status="stopped", text="Stopped" if s["status"] == "now" else "Skipped")
            browser.close()
            state["running"] = False
    threading.Thread(target=work, daemon=True).start()
    return True


def stage(key, status="now", text="", done=0, total=0):
    """Updates one line of the progress list. Starting a line finishes the one before it."""
    for s in state["stages"]:
        if s["key"] == key:
            s.update(status=status, text=text, done=done, total=total)


def stop():
    _stop.set()
    if state["running"]:
        state["step"] = "Stopping"


def post_date(text, today=None):
    """Turns '2026-12-01T..' or 'Posted 3 Days Ago' into a plain date."""
    text, today = str(text or ""), today or date.today()
    m = re.match(r"\d{4}-\d\d-\d\d", text)
    if m:
        return min(m.group(0), today.isoformat())  # job sites run on London time
    low = text.lower()
    m = re.search(r"(\d+)\+? days? ago", low)
    days = int(m.group(1)) if m else 0 if "today" in low else 1 if "yesterday" in low else None
    return None if days is None else (today - timedelta(days=days)).isoformat()


def prepare(found, origin):
    """Drop repeats and bad links, set aside junk, return what needs scoring."""
    fresh, seen = [], {}
    for j in sorted(found, key=lambda j: -(j.get("direct") or 0)):  # employer's own link wins
        if not j.get("title") or not (j.get("url") or "").startswith(("http://", "https://")):
            continue
        j["company"] = j.get("company") or "Employer not named"
        key = db.dedupe_key(j)
        j["posted"] = post_date(j.get("posted"))
        if key in seen:  # same job on two sites: keep one, fill its gaps
            for f in ("description", "posted", "salary"):
                seen[key][f] = seen[key].get(f) or j.get(f)
            continue
        seen[key] = j
    aside = 0
    for j in seen.values():
        old = db.known(j)
        if old and old["hidden_reason"] == match.NO_TEXT and old["status"] == "new":
            db.delete_job(old["id"])  # couldn't read it last time: try again
            old = None
        if old:
            db.save_job(j)
            continue
        j["origin"] = j.get("origin") or origin
        why = match.rule_out(j)
        if why:
            aside += 1
            if aside <= 150 or "scam" in why:  # a big pull has hundreds; the table only needs some
                db.save_job({**j, "hidden_reason": why})
        else:
            fresh.append(j)
    return fresh


def finish(found, origin, profile, areas, remote, since=0):
    found = [j for j in found if match.related(j, profile)]
    fresh = match.shortlist(prepare(found, origin), profile)
    fresh.sort(key=lambda j: j["origin"] != "nearby")  # local employers are few: never crowd them out
    if len(fresh) > match.CAP:
        state["notes"].append(f"Scored the closest {match.CAP} of {len(fresh)} new jobs. Search again to score more.")
        fresh = fresh[:match.CAP]
    vague = [j for j in fresh if j.get("detail")]
    ats.fill_details(fresh)  # this can reveal the real place
    gone = {id(j) for j in vague} - {id(j) for j in sources.local_only(vague, areas, remote)}
    fresh = [j for j in fresh if id(j) not in gone]
    stage("sort", text="Reading descriptions")
    nearby.fill_text(fresh)
    ready = []
    for j in fresh:  # never score a job without knowing what it asks for
        why = match.rule_out(j) or (match.NO_TEXT if len(j.get("description") or "") < match.MIN_TEXT else None)
        if why:
            db.save_job({**j, "hidden_reason": why})
        else:
            ready.append(j)
    fresh = ready
    size, at = len(fresh), {"n": 0}

    def scored(n):
        at["n"] = min(size, at["n"] + match.BATCH)
        state["found"] = n
        stage("sort", text=f"{n} good so far", done=at["n"], total=size)
    stage("sort", text="Comparing with your resume", total=size)
    saved, error = match.score(fresh, profile, scored, _stop.is_set)
    if error:
        state["notes"].append("Some jobs not sorted: " + error)
        stage("sort", "failed", error)
        return
    if _stop.is_set():
        return
    stage("sort", "done", f"{saved} new {'match' if saved == 1 else 'matches'}")
    best = db.to_check(match.DEEP, since)
    if best:
        stage("check", text="Line by line", total=len(best))
        error = match.check(best, lambda n: (
            state.update(checked=state["checked"] + 1), stage("check", text="Line by line", done=n, total=len(best))), _stop.is_set,
            profile.get("skipped") or ())
        if error:
            state["notes"].append("Some requirements not checked: " + error)
    stage("check", "done", f"{len(best)} checked" if best else "Nothing to check")


def search(profile, places, radius, remote, enabled, new=False):
    """Goes through the feeds one at a time, then sorts everything found.
    new=True asks Indeed and LinkedIn only for jobs posted since the last pull."""
    began = time.time()
    names = [s for s in sources.SOURCES if s in enabled and not (new and s == "employers")]
    state["stages"] = [{"key": k, "name": n, "status": "waiting", "text": "Waiting", "done": 0, "total": 0} for k, n in
                       [(s, sources.SOURCES[s]) for s in names] + [("sort", "Match to resume"), ("check", "Check requirements")]]
    if db.list_jobs():  # on the very first search everything is new, so nothing is flagged
        db.put("new_since", began)
    areas = [geo.locate(p, radius) for p in places]
    found = []
    for name in names:
        if _stop.is_set():
            return
        got, problem = _one_feed(name, profile, places, areas, radius, remote, new)
        found += got
        count = f"{len(got):,} {'new ' if new else ''}{'listing' if len(got) == 1 else 'listings'}"
        stage(name, "failed" if problem else "done", f"{count}. {problem}" if problem and got else problem or count)
    if _stop.is_set():
        return
    if not remote:
        found = [j for j in found if not j.get("remote")]
    if found:
        stage("sort", text="Removing repeats")
        finish(found, "boards", profile, areas, remote, began if new else 0)
    for key in ("sort", "check"):
        if any(s["key"] == key and s["status"] in ("waiting", "now") for s in state["stages"]) and not _stop.is_set():
            stage(key, "done", "Nothing new")


def _one_feed(name, profile, places, areas, radius, remote, new):
    """Returns (jobs, problem). One broken feed must not end the search."""
    out, problems = [], []

    def attempt(fn):
        try:
            return fn()
        except (claude.ClaudeError, geo.GeoError, sources.Resting) as e:
            problems.append(str(e))
        except Exception as e:
            print(f"{name}: {e!r}")
            problems.append("Didn't answer")
        return []

    def tell(text, done=0, total=0):
        if name != "employers":
            stage(name, text=text, done=done, total=total)

    def boards():
        got = []
        for i, area in enumerate(areas):  # remote jobs are the same everywhere: ask once
            if not _stop.is_set():
                got += attempt(lambda: getattr(sources, name)(profile, area, remote and i == 0, new, tell))
        return got
    stage(name, text="Starting")
    if name != "employers":
        out = boards()
        if name == "linkedin" and not problems and sources.linkedin_blocked():
            problems.append("LinkedIn cut us off. The rest are read next time.")
        return out, problems[0] if problems else ""
    with ThreadPoolExecutor(2) as ex:
        web = ex.submit(boards)
        near = ex.submit(attempt, lambda: _nearby(profile, places, radius, remote))
        out = web.result() + [{**j, "origin": "nearby"} for j in near.result()]
    return out, problems[0] if problems else ""


def _nearby(profile, places, radius, remote):
    stage("employers", text="Finding employers")
    areas = [geo.locate(p, radius) for p in places]
    each = max(10, PER_RUN // len(areas))
    visits, taken = [], set()
    for area in areas:
        everyone, problems = nearby.local_employers(profile, area)
        if problems:
            state["notes"].append("Some employers may be missing. " + problems[0])
        old = {c["domain"] for c in db.list_companies(area["key"])}
        todo = [c for c in everyone if c["domain"] not in old | taken]
        if not todo:  # everything visited: go round again
            todo, old = [c for c in everyone if c["domain"] not in taken], set()
        if _stop.is_set():
            return []
        if todo:
            stage("employers", text="Picking the best employers")
            for i, c in enumerate(nearby.choose(todo, profile, each)):
                taken.add(c["domain"])
                visits.append((area, len(old) + i, c))
    if not visits:
        raise geo.GeoError("No employers found there. Try a bigger distance.")
    stage("employers", text="Visiting employers", total=len(visits))
    seen = 0
    found = []

    def one(item):
        area, rank, c = item
        if _stop.is_set():
            return None
        try:
            status, careers, js = nearby.visit(c, profile, areas, remote)
        except claude.ClaudeError:
            raise
        except Exception:  # odd websites break in odd ways
            traceback.print_exc()
            status, careers, js = "unreachable", None, []
        db.save_company({**c, "area": area["key"], "rank": rank, "status": status, "careers_url": careers,
                         "jobs_found": len(js), "checked_at": time.time()})
        return js

    error = None
    with ThreadPoolExecutor(5) as ex:
        for f in as_completed([ex.submit(one, x) for x in visits]):
            try:
                found += f.result() or []
            except claude.ClaudeError as e:
                error = str(e)
                _stop.set()
            seen += 1
            stage("employers", text="Visiting employers", done=seen, total=len(visits))
    if error:
        if not found:
            raise claude.ClaudeError(error)
        state["notes"].append(error)
    return found
