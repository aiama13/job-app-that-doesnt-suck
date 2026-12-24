"""Collects LinkedIn jobs in short bursts while the app is open, apart from any search. It stops whenever LinkedIn says so."""
import threading
import time
import traceback

import httpx

from . import db, geo, match, sources

PAGES, AGAIN = 10, 12 * 3600  # pages per search, then how long before looking for newer ones


def asks(profile, s):
    """One search per job title and place: (key, title, area or None for US remote)."""
    areas = []
    for p in s.places:
        try:
            areas.append(geo.locate(p, s.radius))
        except geo.GeoError:
            continue
    return [(sources.li_key(t, a), t, a) for t in s.titles for a in areas + ([None] if s.remote else [])]


def next_page(todo, marks, now):
    """The search with the fewest pages read goes first, so every title gets a turn. Returns (key, title, area, page, hours)."""
    open_ = []
    for key, title, area in todo:
        m = marks.get(key) or {"page": 0, "began": now, "since": None}
        if m.get("done"):
            if now - m["done"] < AGAIN:
                continue
            m = {"page": 0, "began": now, "since": m["began"]}  # only what was posted since the last round began
        marks[key] = m
        hours = min(sources.MAX_AGE * 24, int((now - m["since"]) / 3600) + 2) if m["since"] else None
        open_.append((m["page"], key, title, area, hours))
    if not open_:
        return None
    page, key, title, area, hours = min(open_, key=lambda x: x[0])
    return key, title, area, page, hours


def next_text(todo, profile):
    """The newest collected job that fits and whose description a search couldn't find anywhere else."""
    for j in sorted(db.pool([k for k, *_ in todo]), key=lambda j: j["posted"] or "", reverse=True):
        if j["read"] or not match.related(j, profile) or match.rule_out(j):
            continue
        old = db.known(j)
        if old and old["status"] == "new" and old["hidden_reason"] == match.NO_TEXT:
            return j
    return None


def step(profile, s, turn):
    """One request: a page of jobs, or every fourth time a description. False if there is nothing to do."""
    todo = asks(profile, s)
    marks = db.get("li_marks", {})
    page, job = next_page(todo, marks, time.time()), next_text(todo, profile)
    if job and (turn % 4 == 3 or not page):
        text, kind = sources.linkedin_text(job["url"])
        db.pool_text(job["url"], text, kind)
        return True
    if not page:
        return False
    key, title, area, n, hours = page
    cards = sources.linkedin_page(f'"{title}"', area, area is None, hours, n)
    new = db.pool_add(key, cards)
    m = marks[key]
    m["page"] = n + 1
    if not cards or n + 1 >= PAGES or (n and not new):
        m["done"] = time.time()
    db.put("li_marks", {k: v for k, v in marks.items() if k in {t[0] for t in todo}})
    return True


def run(get_settings, quit_=threading.Event()):
    turn = 0
    while not quit_.wait(5):
        try:
            profile, s = db.get("profile"), get_settings()
            if not profile or not s.titles or "linkedin" not in s.sources or sources.linkedin_blocked():
                continue
            if sources.linkedin_pause():
                continue
            if not sources.li_busy.acquire(blocking=False):  # a search is asking LinkedIn right now
                continue
            try:
                if step({**profile, "titles": s.titles, "keywords": s.keywords}, s, turn):
                    turn += 1
                else:
                    quit_.wait(300)
            finally:
                sources.li_busy.release()
        except sources.Resting:
            continue
        except httpx.HTTPError as e:
            print(f"linkedin collector: {type(e).__name__}")
        except Exception:
            traceback.print_exc()
            quit_.wait(300)


def start(get_settings):
    threading.Thread(target=run, args=(get_settings,), daemon=True).start()
