import threading
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import browser, claude, db, match, pipeline, resume, sources

STATIC = Path(__file__).parent.parent / "static"
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
db.tidy()
if not db.get("no_volunteers"):  # once, so jobs she chose to keep stay
    db.set_aside(lambda j: match.VOLUNTEER if match.volunteer(j["title"], j["description"] or "") else None)
    db.put("no_volunteers", True)
_upload, _usage = threading.Lock(), threading.Lock()


@app.middleware("http")
async def local_only(request: Request, call_next):
    """Other websites open in the browser must not be able to use this app."""
    origin = request.headers.get("origin")
    if request.url.hostname not in ("127.0.0.1", "localhost") or (
            origin and urlsplit(origin).netloc != request.headers.get("host")):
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
    sources: list[str] = list(sources.SOURCES)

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


@app.get("/api/state")
def get_state():
    s = settings()
    res = db.get("resume")
    return {"resume": res and {"name": res["name"], "at": res.get("at")}, "profile": db.get("profile"), "settings": s,
            "source_names": sources.SOURCES, "new_since": db.get("new_since"), "run": pipeline.state, "jobs": [{**j, "description": None, "has_text": bool(j["description"])} for j in db.list_jobs()]}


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
        md = resume.to_markdown(name, file.file.read(resume.MAX_BYTES + 1))
        profile = resume.build_profile(md)
        s, old = settings(), db.get("profile") or {}
        if not s.titles or s.titles == old.get("titles"):  # never replace a list she edited
            s.titles = tidy(profile["titles"])
        if not s.places and profile["location"]:
            s.places = [profile["location"]]
        db.put("settings", s.model_dump())
        db.put("resume", {"name": name, "markdown": md, "at": time.time()})
        db.put("profile", profile)
        db.clear_new_jobs()
    except (resume.ResumeError, claude.ClaudeError) as e:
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
    db.put("settings", s.model_dump())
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


@app.post("/api/search")
def search(new: bool = False):
    profile, s = db.get("profile"), settings()
    if not profile:
        raise HTTPException(400, "Add a resume first.")
    if not s.titles:
        raise HTTPException(400, "Add a job title first.")
    if not s.places:
        raise HTTPException(400, "Add a location first.")
    if not set(s.sources) & set(sources.SOURCES):
        raise HTTPException(400, "Turn on at least one job site.")
    if new and not {"indeed", "linkedin"} & set(s.sources):
        raise HTTPException(400, "Turn on Indeed or LinkedIn first.")
    drop = {x.lower() for x in s.skipped}
    profile = {**profile, "skills": [x for x in profile["skills"] if x.lower() not in drop], "skipped": s.skipped}
    ok = pipeline.start("all", pipeline.search, {**profile, "titles": s.titles, "keywords": s.keywords}, s.places, s.radius, s.remote, s.sources, new)
    if not ok:
        raise HTTPException(409, "A search is already running.")
    return {"ok": True}


@app.post("/api/jobs/{jid}/check")
def check_one(jid: str):
    job = next((j for j in db.list_jobs() if j["id"] == jid), None)
    if not job or not job["description"]:
        raise HTTPException(404, "No description to compare.")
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


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/", StaticFiles(directory=STATIC))
