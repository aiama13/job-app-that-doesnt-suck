"""Runs one search at a time in the background and reports progress."""
import re
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from itertools import zip_longest

from . import ats, browser, claude, db, geo, joblist, match, nearby, sources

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
            claude.retry()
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
            print(f"claude: {claude.spent['calls']} calls, ${claude.spent['cost']:.2f}")
            claude.spent.update(cost=0.0, calls=0)
            state["running"] = False
    threading.Thread(target=work, daemon=True).start()
    return True


def note(text):
    if text not in state["notes"]:
        state["notes"].append(text)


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


def too_old(job):
    day = post_date(job.get("posted"))
    return bool(day) and day < (date.today() - timedelta(days=sources.MAX_AGE)).isoformat()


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
    aside, listed = 0, {}
    for j in db.list_jobs():
        listed.setdefault(match.twin_key(j), []).append(j)
    for j in seen.values():
        j["remote"] = j.get("remote") or 0
        old = db.known(j)
        twin = None if old else next((x for x in listed.get(match.twin_key(j), []) if match.twins(x, j)), None)
        if twin and (twin.get("status", "new") != "new" or twin.get("hidden_reason") != match.NO_TEXT):
            for f in ("posted", "salary"):
                twin[f] = twin.get(f) or j.get(f)
            continue
        old = old or twin
        if old and old["hidden_reason"] == match.NO_TEXT and old["status"] == "new" and (
                j.get("description") or old["source"] != "LinkedIn"):
            db.delete_job(old["id"])  # couldn't read it last time: try again
            old = None
        if old:
            db.save_job(j)
            continue
        listed.setdefault(match.twin_key(j), []).append(j)
        j["origin"] = j.get("origin") or origin
        why = match.rule_out(j)
        if why:
            aside += 1
            if aside <= 150 or "scam" in why:  # a big pull has hundreds; the table only needs some
                db.save_job({**j, "hidden_reason": why})
        else:
            fresh.append(j)
    return fresh


def clean_up(profile):
    """Applies newer rules to jobs already in the list: repeats go, and points are counted again."""
    groups = {}
    for j in db.list_jobs():
        groups.setdefault(match.twin_key(j), []).append(j)
    for g in groups.values():
        # keep the one she acted on, then the one Claude read, then the employer's own link
        g.sort(key=lambda j: (j["status"] == "new", bool(j["hidden_reason"]), not j["checks"], j["scored"] == "points", not j["direct"]))
        kept = []
        for j in g:
            if j["status"] == "new" and any(match.twins(k, j) for k in kept):
                db.delete_job(j["id"])
            else:
                kept.append(j)
    match.score(db.by_points(), profile, ai=False, again=True)


def take_turns(jobs):
    """Best of each feed in turn, so a feed with thousands of listings can't crowd out the others."""
    lines = {}
    for j in jobs:
        lines.setdefault("local" if j["origin"] == "nearby" or j["source"] not in ("Indeed", "LinkedIn", joblist.NAME) else j["source"], []).append(j)
    return [j for turn in zip_longest(*lines.values()) for j in turn if j]


def finish(found, origin, profile, areas, remote):
    """Gives every job that fits a points score. Claude looks at the best ones afterwards, in comb()."""
    ai = profile.get("ai", True)
    aside = 0

    def fits(j):
        """Drops what is outside the area. What doesn't say goes to Filtered out, so she can still look."""
        nonlocal aside
        why = sources.off_limits(j, areas, remote)
        if why == sources.UNCLEAR:
            aside += 1
            if aside <= 150:
                db.save_job({**j, "hidden_reason": why})
        return not why
    found = [j for j in found if match.related(j, profile) and sources.off_limits(j, areas, remote) in (None, sources.UNCLEAR)]
    fresh = match.shortlist([j for j in prepare(found, origin) if fits(j)], profile)
    bare = [j for j in fresh if j["source"] == "LinkedIn" and not j.get("description")]
    if bare and not _stop.is_set():
        stage("sort", text="Sorting LinkedIn titles")
        error = match.sort_titles(bare, profile, ai)
        if error:
            note("LinkedIn titles sorted without Claude: " + error)
        for j in bare:  # kept with a link in their own tab, never scored
            db.save_job({**j, "hidden_reason": "Title doesn't fit" if j.get("reason") == "No" else match.NO_TEXT})
    left = {id(j) for j in bare}
    fresh = take_turns([j for j in fresh if id(j) not in left])
    ats.fill_details(fresh)  # this can reveal the real place
    fresh = [j for j in fresh if not too_old(j) and fits(j)]
    stage("sort", text="Reading descriptions")
    nearby.fill_text(fresh)
    ready = []
    for j in fresh:  # never score a job without knowing what it asks for
        j["only_in"] = geo.only_in(j.get("description")) if j.get("remote") else ""
        if not fits(j):  # the description can limit where a remote person lives
            continue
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
    saved, _ = match.score(fresh, profile, scored, _stop.is_set, ai=False)
    if _stop.is_set():
        return
    stage("sort", "done", f"{saved} new {'match' if saved == 1 else 'matches'}")


def comb(profile, areas, remote):
    """Claude reads the best jobs that only have points, then checks the very best line by line."""
    best = []
    for j in db.by_points():
        if len(best) < match.CAP and not sources.off_limits(j, areas, remote):
            j["far"] = bool(j["remote"]) and sources.off_limits({**j, "remote": 0}, areas, remote) == "Outside your area"
            best.append(j)
    if not best:
        stage("comb", "done", "Nothing left to read")
        return stage("check", "done", "Nothing to check")
    seen = {"n": 0}

    def read(_):
        seen["n"] = min(len(best), seen["n"] + match.BATCH)
        stage("comb", text="Reading the best ones", done=seen["n"], total=len(best))
    stage("comb", text="Reading the best ones", total=len(best))
    good, error = match.score(best, profile, read, _stop.is_set, again=True)
    if error:
        note(f"Claude didn't read them all, so the rest keep their points. {error}")
    if _stop.is_set():
        return
    done = sum(j["scored"] == "ai" for j in best)
    stage("comb", "done" if done else "stopped", f"{done} read, {good} kept" if done else "Skipped")
    if claude.is_gone():
        return stage("check", "stopped", "Skipped")
    ids = {j["id"] for j in best}
    best = [j for j in db.to_check(5000) if j["id"] in ids][:match.DEEP]  # older ones can be compared one by one in See match
    if best:
        stage("check", text="Line by line", total=len(best))
        error = match.check(best, lambda n: (
            state.update(checked=state["checked"] + 1), stage("check", text="Line by line", done=n, total=len(best))), _stop.is_set,
            profile.get("skipped") or ())
        if error:
            state["notes"].append("Some requirements not checked: " + error)
    stage("check", "done", f"{len(best)} checked" if best else "Nothing to check")


AI_STAGES = [("comb", "Claude reads the best"), ("check", "Check requirements")]


def comb_more(profile, places, radius, remote):
    """The next best ones, without searching again."""
    state["stages"] = [{"key": k, "name": n, "status": "waiting", "text": "Waiting", "done": 0, "total": 0} for k, n in AI_STAGES]
    comb(profile, [geo.locate(p, radius) for p in places], remote)


def search(profile, places, radius, remote, enabled, new=False):
    """Searches the feeds at the same time, then sorts everything found.
    new=True asks Indeed and LinkedIn only for jobs posted since the last pull."""
    began = time.time()
    names = [s for s in sources.SOURCES if s in enabled and not (new and s == "employers")]
    state["stages"] = [{"key": k, "name": n, "status": "waiting", "text": "Waiting", "done": 0, "total": 0} for k, n in
                       [(s, sources.SOURCES[s]) for s in names] + [("sort", "Match to resume")] + (AI_STAGES if profile.get("ai", True) else [])]
    if db.list_jobs():  # on the very first search everything is new, so nothing is flagged
        db.put("new_since", began)
    areas = [geo.locate(p, radius) for p in places]
    slow = []

    def one(name):
        if _stop.is_set():
            return []
        got, problem = _one_feed(name, profile, places, areas, radius, remote, new)
        count = f"{len(got):,} {'new ' if new else ''}{'listing' if len(got) == 1 else 'listings'}"
        stage(name, "failed" if problem else "done", f"{count}. {problem}" if problem and got else problem or count)
        return got

    with ThreadPoolExecutor(4) as ex:  # one for each feed
        runs = {n: ex.submit(one, n) for n in names if n != "linkedin"}

        def last():  # needs to know what the quick feeds already described
            others = [j for n in ("sites", "indeed") if n in runs for j in runs[n].result()]
            if not _stop.is_set():
                _linkedin(others, slow, profile, places, areas, radius, remote, new)
        if "linkedin" in names:
            ex.submit(last)
    found = [j for r in runs.values() for j in r.result()] + slow
    if _stop.is_set():
        return
    found = [j for j in found if not too_old(j)]
    if found:
        stage("sort", text="Removing repeats")
        finish(found, "boards", profile, areas, remote)
    if _stop.is_set():
        return
    if any(s["key"] == "sort" and s["status"] in ("waiting", "now") for s in state["stages"]):
        stage("sort", "done", "Nothing new")
    if profile.get("ai", True):
        comb(profile, areas, remote)


def _linkedin(others, out, *args):
    """Takes what the collector has, then looks for descriptions in the US job list and on Indeed."""
    profile, areas, remote, new = args[0], args[2], args[4], args[5]
    try:
        jobs, problem = _one_feed("linkedin", {**profile, "li_pages": max(1, sources.LINKEDIN_PAGES // len(areas))}, *args[1:])
        if not jobs:
            return stage("linkedin", "failed" if problem else "done", problem or "Nothing new")
        out += jobs  # first, so nothing below can lose them
        have = {db.dedupe_key(j) for j in others if j.get("description")}
        todo = []
        for j in sources.local_only([j for j in jobs if match.related(j, profile) and not match.rule_out(j) and not too_old(j)], areas, remote):
            old = db.known(j)
            if db.dedupe_key(j) not in have and not (old and old["hidden_reason"] != match.NO_TEXT):
                todo.append(j)
        stage("linkedin", text="Looking for descriptions")
        read = _from_list(todo)
        read += sources.linkedin_twins(todo)
        stage("linkedin", "done", f"{len(jobs)} {'new ' if new else ''}{'listing' if len(jobs) == 1 else 'listings'}, {read} with descriptions"
              + (". " + problem if problem else ""))
    except Exception:
        traceback.print_exc()
        stage("linkedin", "failed", "Something broke")


def _from_list(jobs):
    try:
        return joblist.fill(jobs, lambda a, b: sources.same_job(a, b) and sources.same_place(a, b))
    except Exception as e:  # Indeed is still tried
        print(f"list descriptions: {e!r}"[:300])
        return 0


def _one_feed(name, profile, places, areas, radius, remote, new):
    """Returns (jobs, problem). One broken feed must not end the search."""
    out, problems = [], []

    def attempt(fn):
        try:
            return fn()
        except claude.ClaudeError as e:  # the rest of this feed still works
            note(f"Some employers may be missing. {e}")
        except (geo.GeoError, sources.Resting) as e:
            problems.append(str(e))
        except Exception as e:
            print(f"{name}: {e!r}")
            problems.append("Didn't answer")
        return []

    def tell(text, done=0, total=0):
        if name != "employers":
            stage(name, text=text, done=done, total=total)

    def boards():
        if name == "sites":  # one read covers every place
            return attempt(lambda: sources.sites(profile, areas, remote, new, tell))
        got = []
        for i, area in enumerate(areas):  # remote jobs are the same everywhere: ask once
            if not _stop.is_set():
                got += attempt(lambda: getattr(sources, name)(profile, area, remote and i == 0, new, tell))
        return got
    stage(name, text="Starting")
    if name != "employers":
        out = boards()
        if name == "linkedin" and not problems and sources.linkedin_blocked():
            problems.append("LinkedIn stopped us early")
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
    visits, taken, starred = [], set(), db.get("starred", [])
    for area in areas:
        everyone, problems = nearby.local_employers(profile, area)
        if problems:
            note("Some employers may be missing. " + problems[0])
        if _stop.is_set():
            return []
        stage("employers", text="Picking the best employers")
        flags = nearby.flag(everyone, profile)
        db.put("employers:" + area["key"], [{k: c.get(k) for k in ("domain", "name", "website", "type", "town", "distance", "ads")}
                                            | {"why": flags.get(c["domain"])} for c in everyone])
        visited = {c["domain"]: c for c in db.list_companies(area["key"])}
        for c in nearby.plan([c for c in everyone if c["domain"] not in taken], flags, starred, visited, each):
            taken.add(c["domain"])
            visits.append((area, len(visits), c))
    if not visits:
        raise geo.GeoError("No employers found there. Try a bigger distance.")
    stage("employers", text="Visiting employers", total=len(visits))
    seen = 0
    found, again = [], []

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
        if status == "unreachable":
            again.append(item)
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
    if again and not _stop.is_set():  # the connection can stall for a minute and take ten sites with it
        stage("employers", text="Trying slow sites again", done=0, total=0)
        with ThreadPoolExecutor(3) as ex:
            try:
                for js in ex.map(one, list(again)):
                    found += js or []
            except claude.ClaudeError as e:
                error = str(e)
    if error:
        if not found:
            raise claude.ClaudeError(error)
        state["notes"].append(error)
    return found
