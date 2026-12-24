import base64
import mimetypes
import threading
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import browser, claude, db, desktop, fill, geo, match, pipeline, resume, sources

STATIC = Path(__file__).parent.parent / "static"
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
db.tidy()
if not db.get("no_volunteers"):  # once, so jobs she chose to keep stay
    db.set_aside(lambda j: match.VOLUNTEER if match.volunteer(j["title"], j["description"] or "") else None)
    db.put("no_volunteers", True)
if not db.get("has_sites"):  # once: turn on the job list for settings saved before it existed
    if "sources" in (saved := db.get("settings", {})):
        db.put("settings", {**saved, "sources": ["sites", *(x for x in saved["sources"] if x != "sites")]})
    db.put("has_sites", True)
def relevel():
    """She ticked other levels: jobs hidden for their level get another chance."""
    wanted = match.levels()
    db.forget_hidden(lambda j: match.LEVEL_REASON.match(j["hidden_reason"]) and not match.level_off(
        j["title"], j["min_years"] if j["min_years"] is not None else match.asked_years(j["description"]), wanted))


if not db.get("has_levels"):  # once: the old rule hid everything asking for 3 years or more
    relevel()
    db.put("has_levels", True)
_upload, _usage = threading.Lock(), threading.Lock()


@app.middleware("http")
async def local_only(request: Request, call_next):
    """Other websites open in the browser must not be able to use this app."""
    origin = request.headers.get("origin")
    addon = origin == fill.ADDON and request.url.path.startswith("/api/fill/")  # our own add-on, and only for filling forms
    if request.url.hostname not in ("127.0.0.1", "localhost") or (
            origin and not addon and urlsplit(origin).netloc != request.headers.get("host")):
        return JSONResponse({"detail": "Not allowed"}, 403)
    r = await call_next(request)
    r.headers["Cache-Control"] = "no-store"
    r.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
    return r


FEEDS = list(sources.SOURCES)


class Settings(BaseModel):
    titles: list[str] = Field([], max_length=8)
    places: list[str] = Field([], max_length=5)
    keywords: list[str] = Field([], max_length=12)
    skipped: list[str] = Field([], max_length=40)  # resume keywords she took out
    radius: int = Field(10, ge=1, le=50)
    remote: bool = True
    levels: list[str] = ["entry"]  # entry 0-5 years, mid 5-10, senior 10+
    ai: bool = True  # Claude scores the jobs; off means simple points
    sources: list[str] = [s for s in sources.SOURCES if s != "linkedin"]  # it blocks after a few pages, so she turns it on herself

    @field_validator("levels")
    @classmethod
    def known_levels(cls, v):
        return [x for x in match.LEVEL_YEARS if x in v] or ["entry"]

    @field_validator("sources")
    @classmethod
    def known_feeds(cls, v):
        return [x for x in v if x in FEEDS]  # older settings can name feeds that are gone


def settings():
    s = db.get("settings", {})
    if "titles" not in s:  # titles used to be kept with the resume
        s["titles"] = (db.get("profile") or {}).get("titles", [])
    return Settings(**s)


def tidy(items):
    return list(dict.fromkeys(x.strip()[:80] for x in items if x.strip()))


class Status(BaseModel):
    status: Literal["new", "applied", "dismissed"]
    applied_on: str | None = Field(None, pattern=r"^\d{4}-\d\d-\d\d$")
    notes: str | None = Field(None, max_length=5000)


@app.get("/api/addon")
def addon():
    return {"here": (STATIC.parent / "extension" / "manifest.json").exists(), "on": bool(db.get("addon_seen")), "folder": str(STATIC.parent / "extension"), "file": bool(db.get("resume_file"))}


def placed(jobs, s):
    """Marks jobs that don't fit the places, distance, remote and experience settings as they are now. Nothing is lost: change them back and the jobs return."""
    areas = [db.get(f"area3:{p.strip().lower()}:{s.radius}") for p in s.places]
    known = areas and None not in areas  # a new place may not be looked up yet

    def off(j):
        if j["status"] == "new":
            return (known and sources.off_limits(j, areas, s.remote)) or match.level_off(j["title"], j["min_years"], s.levels)
    return [{**j, "off": off(j) or None} for j in jobs]


@app.get("/api/state")
def get_state():
    s = settings()
    res = db.get("resume")
    return {"resume": res and {"name": res["name"], "at": res.get("at")}, "profile": db.get("profile"), "settings": s,
            "source_names": sources.SOURCES, "new_since": db.get("new_since"), "addon": addon(), "collected": db.pool_size(), "batch": match.CAP, "resting": sources.linkedin_blocked(), "run": pipeline.state, "jobs": [{**j, "description": None, "has_text": bool(j["description"])} for j in placed(db.list_jobs(), s)]}


@app.get("/api/employers")
def employers():
    """Everyone we know of in her areas, with what happened if we visited."""
    s, out, starred = settings(), {}, set(db.get("starred", []))
    for p in s.places:
        area = db.get(f"area3:{p.lower()}:{s.radius}")
        if not area:
            continue
        for c in db.get("employers:" + area["key"], []) + db.list_companies(area["key"]):
            old = out.setdefault(c["domain"], {"star": c["domain"] in starred})
            old.update({k: v for k, v in c.items() if v is not None})
    return list(out.values())


class Star(BaseModel):
    domain: str = Field(max_length=200)
    on: bool


@app.put("/api/star")
def star(s: Star):
    db.put("starred", [d for d in db.get("starred", []) if d != s.domain] + ([s.domain] if s.on else []))
    return {"ok": True}


@app.get("/api/run")
def get_run():
    return pipeline.state


@app.post("/api/resume")
def upload(file: UploadFile):
    if pipeline.state["running"] or not _upload.acquire(blocking=False):
        raise HTTPException(409, "Wait for the current search to finish.")
    try:
        name = Path(file.filename or "resume").name[:100]
        raw = file.file.read(resume.MAX_BYTES + 1)
        md = resume.to_markdown(name, raw)
        claude.retry()
        profile = resume.build_profile(md)
        s, old = settings(), db.get("profile") or {}
        if profile["titles"] and (not s.titles or s.titles == old.get("titles")):  # never replace a list she edited
            s.titles = tidy(profile["titles"])
        if not s.places and profile["location"]:
            s.places = [profile["location"]]
        db.put("settings", s.model_dump())
        db.put("resume", {"name": name, "markdown": md, "at": time.time()})
        db.put("resume_file", {"filename": name, "type": mimetypes.guess_type(name)[0] or "application/octet-stream", "base64": base64.b64encode(raw).decode()})
        db.put("profile", profile)
        db.clear_new_jobs()
    except resume.ResumeError as e:
        raise HTTPException(400, str(e))
    finally:
        _upload.release()
    return {"ok": True}


@app.get("/api/resume.md")
def resume_md():
    r = db.get("resume")
    if not r:
        raise HTTPException(404, "No resume yet.")
    return PlainTextResponse(r["markdown"], media_type="text/plain; charset=utf-8")


@app.put("/api/settings")
def put_settings(s: Settings):
    s.titles, s.places, s.keywords, s.skipped = tidy(s.titles), tidy(s.places), tidy(s.keywords), tidy(s.skipped)
    before = settings().levels
    db.put("settings", s.model_dump())
    if s.levels != before:
        relevel()
    for p in s.places:  # so jobs already in the list can be checked against it
        try:
            geo.locate(p, s.radius)
        except geo.GeoError:
            pass  # a search will say so
    return {"ok": True}


@app.post("/api/quit")
def quit_app():
    """The stop command: ends any search first, then the app."""
    pipeline.stop()
    browser.close()
    done = getattr(app.state, "quit", None)
    if done:
        done()
    return {"ok": bool(done)}


def searcher(s):
    """Her profile, with her own titles and keywords, minus the ones she took out."""
    profile = db.get("profile")
    if not profile:
        raise HTTPException(400, "Add a resume first.")
    if not s.titles:
        raise HTTPException(400, "Add a job title first.")
    if not s.places:
        raise HTTPException(400, "Add a location first.")
    drop = {x.lower() for x in s.skipped}
    return {**profile, "skills": [x for x in profile["skills"] if x.lower() not in drop], "skipped": s.skipped, "titles": s.titles, "keywords": s.keywords, "ai": s.ai}


@app.post("/api/comb")
def comb():
    s = settings()
    profile = searcher(s)
    if not s.ai:
        raise HTTPException(400, "Turn on AI scoring first.")
    if not pipeline.start("comb", pipeline.comb_more, profile, s.places, s.radius, s.remote):
        raise HTTPException(409, "A search is already running.")
    return {"ok": True}


@app.post("/api/search")
def search(new: bool = False):
    s = settings()
    profile = searcher(s)
    if not set(s.sources) & set(sources.SOURCES):
        raise HTTPException(400, "Turn on at least one job site.")
    if new and not {"sites", "indeed", "linkedin"} & set(s.sources):
        raise HTTPException(400, "Turn on US job list, Indeed or LinkedIn first.")
    ok = pipeline.start("all", pipeline.search, profile, s.places, s.radius, s.remote, s.sources, new)
    if not ok:
        raise HTTPException(409, "A search is already running.")
    return {"ok": True}


@app.post("/api/jobs/{jid}/check")
def check_one(jid: str):
    if not settings().ai:
        raise HTTPException(400, "Turn on AI scoring first.")
    job = next((j for j in db.list_jobs() if j["id"] == jid), None)
    if not job or not job["description"]:
        raise HTTPException(404, "No description to compare.")
    claude.retry()
    error = match.check([job], skipped=settings().skipped)
    if error:
        raise HTTPException(400, error)
    return {"ok": True}


@app.get("/api/usage")
def usage(fresh: bool = False):
    with _usage:
        got = db.get("usage", max_age=20 if fresh else 120)
        if got is None:
            got = claude.usage()
            if got:
                db.put("usage", got)
    return got


@app.post("/api/stop")
def stop():
    pipeline.stop()
    return {"ok": True}


@app.get("/api/jobs/{jid}/text")
def job_text(jid: str):
    return PlainTextResponse(db.job_text(jid) or "No description available")


@app.put("/api/jobs/{jid}")
def job_status(jid: str, s: Status):
    if s.status == "new":
        db.unhide(jid)
    n = db.set_status(jid, s.status, s.applied_on, s.notes)
    if not n:
        raise HTTPException(404, "Job not found.")
    return {"ok": True}


@app.get("/api/details")
def get_details():
    return fill.details()


@app.put("/api/details")
def put_details(d: dict[str, str]):
    db.put("details", {k: v.strip()[:300] for k, v in d.items() if k in fill.DETAILS})
    return {"ok": True}


class Option(BaseModel):
    value: str = ""
    text: str = ""


class Box(BaseModel):
    id: str = Field(max_length=40)
    kind: str = Field(max_length=20)
    label: str | None = None
    name: str | None = None
    value: str | None = None
    options: list[Option] | None = None


class Form(BaseModel):
    fields: list[Box] = Field(max_length=300)
    file_names: list[str] = Field([], max_length=20)


class Question(BaseModel):
    question: str | None = None
    job: dict | None = None
    previous: str | None = None
    guidance: str | None = None


@app.post("/api/fill/hello")
def fill_hello():
    """The add-on says it is on, and gets the resume file to attach."""
    if not db.get("addon_seen"):
        db.put("addon_seen", True)
    return {"resume": db.get("resume_file")}


@app.post("/api/desktop")
def desktop_icon():
    try:
        desktop.add()
    except OSError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/api/fill/answers")
def fill_answers(f: Form):
    if not db.get("resume"):
        raise HTTPException(400, "Add your resume in the job app first.")
    if not f.fields:
        raise HTTPException(400, "No boxes to fill on this page.")
    return fill.answers([x.model_dump() for x in f.fields], f.file_names)


@app.post("/api/fill/suggest")
def fill_suggest(q: Question):
    try:
        draft = fill.suggest(q.question or "", q.job, q.previous, q.guidance)
    except claude.ClaudeError as e:
        raise HTTPException(400, str(e))
    if not draft:
        raise HTTPException(400, "Only you can answer this one.")
    return {"suggestion": draft}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


if not db.get("clean_1"):  # once: repeats and weak title matches from before the rules got better
    if db.get("profile") and settings().titles and settings().places:
        pipeline.clean_up(searcher(settings()))
    db.put("clean_1", True)
app.mount("/", StaticFiles(directory=STATIC))
