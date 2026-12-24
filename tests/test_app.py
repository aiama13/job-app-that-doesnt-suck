import io
import json
import os
import re
import tempfile

import time

import pytest

os.environ["JOBFINDER_DATA"] = tempfile.mkdtemp()  # never touch her real data

from app import ats, browser, claude, db, desktop, drip, fill, geo, joblist, match, nearby, net, pipeline, resume, sources


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(db, "_conn", None)
    monkeypatch.setattr(net.client, "get", lambda *a, **k: pytest.fail("a test used the real internet"))
    monkeypatch.setattr(net.client, "head", lambda *a, **k: pytest.fail("a test used the real internet"))
    claude.retry()

    def no_map(*a, **k):
        raise geo.GeoError("no map in tests")
    monkeypatch.setattr(geo, "_nominatim", no_map)
    monkeypatch.setattr(joblist, "LIST", "no-list")
    monkeypatch.setattr(sources, "_ask", lambda *a, **k: pytest.fail("reached the real Indeed"))
    yield
    if db._conn:
        db._conn.close()


AREA = {"key": "k", "label": "Newark, NJ", "states": ["NJ", "NY"], "towns": {"Newark": 0, "Jersey City": 6, "Manhattan": 9},
        "radius": 10, "lat": 40.7, "lon": -74.1}
MORE = {"place": "hybrid", "scam": False}
PROFILE = {"titles": ["Marketing Assistant"], "skills": ["Canva"], "summary": "s", "location": ""}


def job(**k):
    return {"title": "Marketing Assistant", "company": "Acme Inc", "location": "Newark, NJ",
            "url": "https://x.com/1", "source": "Indeed", "direct": 0, **k}


@pytest.mark.parametrize("loc,want", [
    ("Newark, NJ", True), ("Newark, DE", False), ("Austin, TX; Jersey City, New Jersey", True),
    ("", None), ("2 Locations", None), ("London, UK", False), ("Newark", True), ("Greater Newark Area", True)])
def test_in_area(loc, want):
    assert geo.in_area(loc, AREA) is want


def test_states():
    assert geo.states_in("Charleston, West Virginia") == {"WV"}
    assert geo.states_in("Washington, DC") == {"DC"}
    assert geo.states_in("New York, NY") == {"NY"}


@pytest.mark.parametrize("html,want", [
    ('src="https://boards.greenhouse.io/embed/job_board/js?for=acme"', ("greenhouse", "acme")),
    ("https://job-boards.greenhouse.io/acme/jobs/12", ("greenhouse", "acme")),
    ("https://jobs.lever.co/acme/abc", ("lever", "acme")),
    ("https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/x", ("workday", "acme.wd5.myworkdayjobs.com/en-US/Careers")),
    ("https://apply.workable.com/acme/j/1", ("workable", "acme")),
    ("https://example.com/careers", None)])
def test_detect(html, want):
    assert ats.detect(html) == want


def test_rules():
    assert match.rule_out(job(title="Senior Marketing Manager")) == "Too senior"
    assert match.rule_out(job(title="Assistant to the Director")) is None
    assert match.rule_out(job(title="Lead Generation Rep")) is None
    assert "scam" in match.rule_out(job(description="Contact our HR on Telegram for an interview"))
    assert "scam" in match.rule_out(job(description="We will mail a check to buy equipment"))
    assert match.rule_out(job(description="Manage our WhatsApp and Instagram channels. Health benefits.")) is None


def test_dedupe_prefers_employer_link():
    assert db.save_job(job())
    assert not db.save_job(job(url="https://acme.com/j", company="Acme", direct=1, source="Employer site"))
    rows = db.list_jobs()
    assert len(rows) == 1 and rows[0]["url"] == "https://acme.com/j"


def test_new_resume_keeps_saved():
    db.save_job(job())
    db.save_job(job(title="Other", url="https://x.com/2"))
    db.set_status(db.job_id("https://x.com/1"), "applied")
    db.clear_new_jobs()
    assert [j["status"] for j in db.list_jobs()] == ["applied"]


def test_score(monkeypatch):
    def fake(prompt, *a, **k):
        return {"jobs": [
            {"n": 0, "fit": 90, "reason": "r", "min_years": 0, "kind": "full_time", **MORE},
            {"n": 1, "fit": 80, "reason": "r", "min_years": 6, "kind": "full_time", **MORE}]}
    monkeypatch.setattr(claude, "ask", fake)
    n, err = match.score([job(), job(title="B", url="https://x.com/2")], PROFILE)
    assert (n, err) == (1, None)
    assert {j["hidden_reason"] for j in db.list_jobs()} == {None, "Wants 6+ years"}


def test_score_reports_failure(monkeypatch):
    def boom(*a, **k):
        raise claude.ClaudeError("limit")
    monkeypatch.setattr(claude, "ask", boom)
    assert match.score([job()], PROFILE) == (1, "limit")  # scored with points instead
    assert db.list_jobs()[0]["fit"] > 0


def test_prepare_drops_bad_links():
    assert pipeline.prepare([job(url="javascript:alert(1)"), job(title=None)], "boards") == []


def test_made_up_links_ignored():
    log = json.dumps("see https://jobs.lever.co/real/1")
    assert sources.find_boards(log, ["https://jobs.lever.co/real/1", "https://jobs.lever.co/fake/1"]) == {("lever", "real")}


def test_private_addresses_refused():
    for u in ("http://127.0.0.1/", "http://192.168.1.1/", "file:///etc/passwd", "http://localhost:8321/"):
        with pytest.raises(net.FetchError):
            net.check_public(u)


def test_careers_links():
    html = '<a href="/about">About</a><a href="/careers">Careers</a><a href="/blog/job-tips">Job tips</a>'
    assert nearby.careers_links(nearby.links(html, "https://a.com/"), "https://a.com/")[0] == "https://a.com/careers"


def test_docx():
    import docx
    d = docx.Document()
    d.add_heading("Jamie Example", 1)
    d.add_paragraph("Marketing student with experience in social media and event planning. " * 3)
    d.add_paragraph("Ran a campus club", style="List Bullet")
    b = io.BytesIO()
    d.save(b)
    md = resume.to_markdown("r.docx", b.getvalue())
    assert "# Jamie Example" in md and "* Ran a campus club" in md


def test_bad_files():
    for name, data in (("r.txt", b"hi"), ("r.pdf", b"not a pdf"), ("r.docx", b"nope")):
        with pytest.raises(resume.ResumeError):
            resume.to_markdown(name, data)


def test_contact_removed():
    assert resume.strip_contact("a@b.com (303) 555-0199 2023-2027").strip() == "2023-2027"


def test_other_sites_blocked():
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app, base_url="http://127.0.0.1:8321")
    assert c.get("/api/state").status_code == 200
    assert c.post("/api/stop", headers={"Origin": "https://evil.com"}).status_code == 403
    assert c.get("/api/state", headers={"Host": "evil.com"}).status_code == 403
    assert c.post("/api/search").status_code == 400


def test_pdf_keeps_every_line():
    import pymupdf
    lines = ["Education", "Barista, Campus Coffee", "\u2022 Trained five new staff", "Skills", "Canva and Excel"] + [
        f"\u2022 Wrote newsletter number {i} for the local arts group" for i in range(5)]
    d = pymupdf.open()
    p = d.new_page()
    for i, t in enumerate(lines):
        p.insert_text((50, 60 + 22 * i), t)
    md = resume.to_markdown("r.pdf", d.tobytes())
    assert "Trained five new staff" in md and "number 4" in md
    assert resume.missing_words("alpha beta", "alpha") == 0.5


def test_locate_uses_town_list(monkeypatch):
    monkeypatch.setattr(geo, "_nominatim", lambda *a, **k: [{"lat": "40.7357", "lon": "-74.1724", "address": {
        "city": "Newark", "ISO3166-2-lvl4": "US-NJ"}}])
    a = geo.locate("Newark, NJ", 10)
    assert a["label"] == "Newark, NJ" and a["states"] == ["NJ", "NY"]
    assert {"Jersey City", "Elizabeth", "Manhattan"} <= set(a["towns"]) and "Princeton" not in a["towns"]


def test_far_job_must_be_remote(monkeypatch):
    monkeypatch.setattr(claude, "ask", lambda *a, **k: {"jobs": [{
        "n": 0, "fit": 90, "reason": "", "min_years": 0, "kind": "full_time", **MORE}]})
    match.score([job(far=True)], PROFILE)
    assert db.list_jobs()[0]["hidden_reason"] == "Not really remote"


def test_related():
    assert match.related(job(title="Marketing Interns"), PROFILE)
    assert not match.related(job(title="Diesel Mechanic"), PROFILE)


def test_one_employer_source_is_enough(monkeypatch):
    def busy(*a):
        raise geo.GeoError("busy")
    monkeypatch.setattr(nearby, "map_employers", busy)
    monkeypatch.setattr(nearby, "hiring_employers", lambda p, a: [])
    monkeypatch.setattr(nearby, "web_employers", lambda p, a: [{"domain": "a.com", "distance": 1}])
    assert nearby.local_employers(PROFILE, AREA) == ([{"domain": "a.com", "distance": 1}], ["busy"])


def test_one_employer_cannot_flood():
    many = [job(title=f"Marketing Assistant {i}") for i in range(30)] + [job(company="Other")]
    assert len(match.shortlist(many, PROFILE)) == match.PER_EMPLOYER + 1


def test_map_employers(monkeypatch):
    monkeypatch.setattr(geo, "_overture", lambda *a: [
        ("Studio", "www.studio.com/about", "design_service", 40.71, -74.1, "Newark"),
        ("Studio Two", "https://jobs.studio.com", "design_service", 40.71, -74.1, "Newark"),
        ("Second", "https://second.com", "design_service", 40.71, -74.1, "Newark"),
        ("Page Only", "https://www.facebook.com/x", "museum", 40.71, -74.1, "Newark"),
        ("Far", "https://far.com", "museum", 41.5, -74.1, "Far"),
        ("Museum", "https://museum.org", "museum", 40.72, -74.1, "Newark")])
    got = geo.employers(AREA, ["design_service", "museum"])
    assert [(c["domain"], c["distance"]) for c in got] == [("studio.com", 0.7), ("museum.org", 1.4), ("second.com", 0.7)]


def test_only_real_business_types_used(monkeypatch):
    used = []
    monkeypatch.setattr(geo, "business_types", lambda a: [("museum", 5), ("bank", 9)])
    monkeypatch.setattr(claude, "ask", lambda *a, **k: {"types": ["museum", "made_up"]})
    monkeypatch.setattr(geo, "employers", lambda a, types: used.extend(types) or [])
    nearby.map_employers(PROFILE, AREA)
    assert used == ["museum"]


@pytest.mark.parametrize("text,want", [
    ("2026-12-01T10:00:00Z", "2026-12-01"), ("Posted Today", "2026-12-22"), ("Posted Yesterday", "2026-12-21"),
    ("Posted 3 Days Ago", "2026-12-19"), ("Posted 30+ Days Ago", "2026-11-22"), ("", None), (None, None)])
def test_post_date(text, want):
    from datetime import date
    assert pipeline.post_date(text, date(2026, 12, 22)) == want


class Reply:
    def __init__(self, code=200, text="", wait="1"):
        self.status_code, self.text, self.headers = code, text, {"retry-after": wait}


def test_repeat_fills_gaps():
    out = pipeline.prepare([job(url="https://acme.com/j", direct=1), job(salary="$44", posted="2026-12-20")], "boards")
    assert len(out) == 1
    assert (out[0]["url"], out[0]["salary"], out[0]["posted"]) == ("https://acme.com/j", "$44", "2026-12-20")


def test_years_saved(monkeypatch):
    def fake(*a, **k):
        base = {"fit": 80, "reason": "", "kind": "full_time", **MORE}
        return {"jobs": [{"n": 0, "min_years": 1, **base}, {"n": 1, "min_years": -1, **base}]}
    monkeypatch.setattr(claude, "ask", fake)
    match.score([job(description="1 year"), job(title="B", url="https://x.com/2", description="x")], PROFILE)
    assert {j["title"]: j["min_years"] for j in db.list_jobs()} == {"Marketing Assistant": 1, "B": None}


def test_excerpt_keeps_duties_and_late_requirements():
    text = ("About us. " * 400 + "Responsibilities: design social graphics. " + "Benefits. " * 500
            + "Requirements: 4+ years of design experience. " + "Perks. " * 100)
    got = match.excerpt(text)
    assert "design social graphics" in got and "4+ years of design experience" in got and len(got) < 5500
    assert match.excerpt(None) == "none"


def test_browser_follows_to_hiring_system(monkeypatch):
    pages = {
        "https://a.org/careers": {"links": [("News", "https://a.org/news"), ("Apply", "https://recruiting.paylocity.com/x")], "text": "Join us"},
        "https://recruiting.paylocity.com/x": {"links": [("Designer", "https://recruiting.paylocity.com/x/1")], "text": "Designer"}}
    opened = []

    def render(u):
        opened.append(u)
        return {"url": u, "requests": [], **pages[u]}
    monkeypatch.setattr(browser, "render", render)
    monkeypatch.setattr(nearby, "read_page", lambda c, u, t, ls, *a: [job()] if "paylocity" in u else [])
    js, page = nearby.open_in_browser({"name": "A"}, PROFILE, "https://a.org/careers")
    assert len(js) == 1 and opened == list(pages) and page == opened[-1]


def test_browser_refuses_home_network(monkeypatch):
    monkeypatch.setattr(net, "allowed", lambda u: True)
    with pytest.raises(net.FetchError):
        browser.render("http://127.0.0.1:8321/")


def test_hosts():
    assert nearby.hosted("https://www.paycomonline.net/v4/x") and nearby.hosted("https://workforcenow.adp.com/x")
    assert not nearby.hosted("https://notadp.com/x")


def test_table_details_saved(monkeypatch):
    monkeypatch.setattr(claude, "ask", lambda *a, **k: {"jobs": [{
        "n": 0, "fit": 80, "reason": "", "min_years": 0, "kind": "full_time", **MORE}]})
    match.score([job(description="Send a portfolio. Uses Figma and Canva. Pays $20 - $25 an hour.")], PROFILE)
    j = db.list_jobs()[0]
    assert (j["work_style"], j["portfolio"], j["software"], j["salary"]) == ("hybrid", 1, "Figma, Canva", "$20 - $25 / hour")


def test_matches_must_be_in_both():
    pairs = [{"resume": "email newsletter", "job": "email campaigns"}, {"resume": "Blender", "job": "3D"},
             {"resume": "Canva", "job": "made up phrase"}]
    got = match.real_matches(pairs, ["Canva", "Excel"], "Wrote weekly email newsletter in Canva and Excel",
                             "You will run email campaigns, use canva, and excellent writing. 3D a plus")
    assert got == [{"resume": "email newsletter", "job": "email campaigns"}, {"resume": "Canva", "job": "Canva"}]


def need(**k):
    return {"need": "Canva", "quote": "comfort with Canva", "must": True, "evidence": "Canva", "level": "strong", **k}


def test_claims_are_verified():
    got = match.verified([need(), need(evidence="Blender"), need(quote="never said"), need(evidence="", level="missing")],
                         "Made posts in Canva", "You need comfort with Canva.")
    assert [(n["level"], n["evidence"]) for n in got] == [("strong", "Canva"), ("missing", ""), ("missing", "")]


def test_check_score():
    assert match.check_score([need(), need(level="missing")]) == 50
    assert match.check_score([need(), need(level="missing", must=False)]) == 67
    assert match.check_score([need(level="partial")]) == 50


def test_check_sets_score(monkeypatch):
    db.put("resume", {"name": "r", "markdown": "Made posts in Canva"})
    db.save_job(job(fit=90, description="You need comfort with Canva. " * 20))
    monkeypatch.setattr(claude, "ask", lambda *a, **k: {"jobs": [{"n": 0, "needs": [
        need(), need(level="missing", evidence=""), need(level="partial"), need(quote="made up")]}]})
    assert match.check(db.to_check(5)) is None
    assert db.list_jobs()[0]["fit"] == 50 and db.to_check(5) == []


def test_indeed_pulls_every_title_and_drops_old(monkeypatch):
    calls = []

    def fake(site, title, area, far, wanted, new=False, **k):
        calls.append((title, far, wanted))
        return [job(posted="2020-01-01", far=far, description=""), job(posted="", far=far, description="on site")]
    monkeypatch.setattr(sources, "_scrape", fake)
    got = sources.indeed({"titles": ["A", "B"]}, AREA, True)
    assert calls == [("A", False, 1000), ("A", True, 1000), ("B", False, 1000), ("B", True, 1000)]
    assert len(got) == 2


def test_usage_text():
    got = claude.parse_usage("Current session: 59% used · 2h 18m of 5h · resets Dec 22, 10:10pm (America/New_York)\n"
                             "Current week (all models): 13% used · resets Dec 25, 8am (America/New_York)")
    assert got == [{"name": "Right now", "left": 41, "resets": "Dec 22, 10:10pm"},
                   {"name": "This week", "left": 87, "resets": "Dec 25, 8am"}]
    assert claude.parse_usage("") == []


def test_no_description_is_never_a_match(monkeypatch):
    monkeypatch.setattr(nearby, "fill_text", lambda jobs: None)
    monkeypatch.setattr(claude, "ask", lambda *a, **k: pytest.fail("should not be scored"))
    pipeline.finish([job(description="Short.")], "boards", PROFILE, [AREA], True)
    assert db.list_jobs()[0]["hidden_reason"] == match.NO_TEXT
    # readable next time: gets another chance
    assert len(pipeline.prepare([job(description="long " * 100)], "boards")) == 1


def test_several_places():
    denver = {**AREA, "label": "Denver, CO", "states": ["CO"], "towns": {"Denver": 0}}
    got = sources.local_only([job(location="Denver, CO"), job(), job(location="Austin, TX"), job(location="", origin="nearby")], [AREA, denver], False)
    assert [j["location"] for j in got] == ["Denver, CO", "Newark, NJ", ""]


def test_keywords_count_as_related():
    assert match.related(job(title="Typography Specialist"), {**PROFILE, "keywords": ["typography"]})
    assert not match.related(job(title="Typography Specialist"), PROFILE)


def test_pulls_are_reused():
    calls = []

    def fetch():
        calls.append(1)
        return [{"title": "A"}] if len(calls) > 1 else []
    assert db.saved_pull("k", 60, fetch) == []  # empty answers are asked again
    assert db.saved_pull("k", 60, fetch) == db.saved_pull("k", 60, fetch) == [{"title": "A"}]
    assert len(calls) == 2
    db.saved_pull("k", -1, fetch)
    assert len(calls) == 3


def test_applied_notes_and_restart():
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app, base_url="http://127.0.0.1:8321")
    db.save_job(job())
    db.saved_pull("k", 60, lambda: [{"title": "A"}])
    jid = db.job_id("https://x.com/1")
    body = {"status": "applied", "applied_on": "2026-12-22", "notes": "Spoke to Sam"}
    assert c.put(f"/api/jobs/{jid}", json=body).status_code == 200
    assert c.put(f"/api/jobs/{jid}", json={"status": "nonsense"}).status_code == 422
    db._conn.close()  # the app stops and starts
    db._conn = None
    j = db.list_jobs()[0]
    assert (j["status"], j["applied_on"], j["notes"]) == ("applied", "2026-12-22", "Spoke to Sam")
    assert db.saved_pull("k", 60, lambda: pytest.fail("asked again")) == [{"title": "A"}]
    db.clear_new_jobs()
    assert not db.save_job(job()) and len(db.list_jobs()) == 1  # never comes back as new


def test_cleanup():
    for i, status in enumerate(["new", "applied", "dismissed", "new"]):
        db.save_job(job(title=f"T{i}", url=f"https://x.com/{i}", description="text"))
        db.set_status(db.job_id(f"https://x.com/{i}"), status, notes="n")
    with db.conn() as c:
        c.execute("UPDATE jobs SET first_seen=0 WHERE title!='T3'")
    db.saved_pull("k", 60, lambda: [1])
    db.tidy()
    assert {j["title"]: j["description"] for j in db.list_jobs()} == {"T1": "text", "T2": None, "T3": "text"}
    assert not db.save_job(job(title="T2", url="https://x.com/2"))
    assert db.saved_pull("k", 60, lambda: [2]) == [1]


@pytest.mark.parametrize("on, asked", [(["indeed"], ["indeed"]), (["employers"], ["employers", "nearby"]),
                                       (["sites"], ["sites"]), (["indeed", "linkedin", "employers"], ["employers", "indeed", "linkedin", "nearby"])])
def test_only_feeds_turned_on_are_searched(monkeypatch, on, asked):
    ran, got = [], []
    for s in sources.SOURCES:
        monkeypatch.setattr(sources, s, lambda *a, s=s: ran.append(s) or [job()])
    monkeypatch.setattr(geo, "locate", lambda *a: AREA)
    monkeypatch.setattr(pipeline, "_nearby", lambda *a: ran.append("nearby") or [job()])
    monkeypatch.setattr(sources, "linkedin_twins", lambda jobs: 0)
    monkeypatch.setattr(joblist, "fill", lambda *a: 0)
    monkeypatch.setattr(pipeline, "finish", lambda found, *a: got.extend(found))
    pipeline._stop.clear()
    pipeline.search(PROFILE, ["Denver, CO"], 10, True, on)
    assert sorted(ran) == asked and len(got) == len(asked)
    assert [j.get("origin") for j in got].count("nearby") == asked.count("nearby")


def test_busy_map_keeps_other_feeds(monkeypatch):
    def busy(*a):
        raise geo.GeoError("busy")
    got = []
    monkeypatch.setattr(sources, "indeed", lambda *a: [job()])
    monkeypatch.setattr(sources, "employers", lambda *a: [])
    monkeypatch.setattr(geo, "locate", lambda *a: AREA)
    monkeypatch.setattr(pipeline, "_nearby", busy)
    monkeypatch.setattr(pipeline, "finish", lambda found, *a: got.extend(found))
    pipeline._stop.clear()
    pipeline.search(PROFILE, ["Denver, CO"], 10, True, ["indeed", "employers"])
    assert len(got) == 1


def test_removed_feeds_are_dropped():
    from app.main import Settings
    assert Settings(sources=["dice", "indeed"]).sources == ["indeed"]
    assert Settings().sources == ["sites", "indeed", "employers"]
    assert "linkedin" in Settings(sources=["indeed", "linkedin"]).sources  # a saved choice stays


@pytest.mark.parametrize("title, desc, out", [
    ("Volunteer Social Media & Website Coordinator", "", True), ("Graphic Design Volunteer", "", True),
    ("Volunteer: Photographer", "", True), ("Designer", "This is a volunteer position.", True),
    ("Designer", "This role is unpaid.", True), ("Designer", "You will work on a volunteer basis.", True),
    ("Volunteer Coordinator", "", False), ("Volunteer and Events Manager", "", False),
    ("Designer", "Benefits: paid volunteer days and unpaid time off.", False),
    ("Marketing Assistant", "Help recruit volunteers for our volunteer program.", False)])
def test_volunteer_jobs_filtered(title, desc, out):
    assert (match.rule_out(job(title=title, description=desc)) == match.VOLUNTEER) is out


def test_saved_volunteer_jobs_set_aside():
    db.save_job(job(title="Design Volunteer"))
    db.save_job(job(title="Designer", url="https://x.com/2"))
    assert db.set_aside(lambda j: match.VOLUNTEER if match.volunteer(j["title"], "") else None) == 1
    assert {j["title"]: j["hidden_reason"] for j in db.list_jobs()} == {"Design Volunteer": match.VOLUNTEER, "Designer": None}


def test_resume_suggests_titles_but_keeps_edits(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app, base_url="http://127.0.0.1:8321")
    found = {"titles": ["Designer"], "skills": ["Canva"], "summary": "s", "location": "Denver, CO"}
    monkeypatch.setattr(resume, "to_markdown", lambda *a: "# Resume")
    monkeypatch.setattr(resume, "build_profile", lambda md: dict(found))

    def put():
        assert c.post("/api/resume", files={"file": ("r.pdf", b"x")}).status_code == 200
        s = c.get("/api/state").json()["settings"]
        return s["titles"], s["places"]
    assert put() == (["Designer"], ["Denver, CO"])
    found.update(titles=["Animator"], location="Reno, NV")
    assert put() == (["Animator"], ["Denver, CO"])  # not edited, so the new resume's titles are used
    s = c.get("/api/state").json()["settings"]
    c.put("/api/settings", json={**s, "titles": ["Illustrator"]})
    assert put() == (["Illustrator"], ["Denver, CO"])
    sent = []
    monkeypatch.setattr(pipeline, "start", lambda kind, fn, profile, *a: sent.append(profile) or True)
    assert c.post("/api/search").status_code == 200
    assert sent[0]["titles"] == ["Illustrator"] and sent[0]["skills"] == ["Canva"]


def test_new_pull_asks_only_for_recent_and_keeps_the_rest():
    asked = []

    def fetch(hours):
        asked.append(hours)
        return [{"url": "b" if hours else "a"}]
    assert db.new_pull("k", fetch) == [{"url": "a"}]  # nothing saved yet: full pull
    with db.conn() as c:
        c.execute("UPDATE pulls SET at=at-3*3600-60")
    assert db.new_pull("k", fetch) == [{"url": "b"}]
    assert asked == [None, 5]
    assert db.saved_pull("k", 60, lambda: pytest.fail("asked again")) == [{"url": "b"}, {"url": "a"}]


CARD = ('<div class="base-search-card" data-entity-urn="urn:li:jobPosting:{0}"><h3 class="base-search-card__title">Designer {0}</h3>'
        '<h4 class="base-search-card__subtitle">Acme</h4><span class="job-search-card__location">Newark, NJ</span>'
        '<time datetime="2026-12-20"></time></div>')


def test_linkedin_search(monkeypatch):
    asked = []

    def get(url, params):
        asked.append(params)
        return Reply(text="".join(CARD.format(len(asked) * 100 + i) for i in range(10 if len(asked) == 1 else 4)))
    monkeypatch.setattr(net.client, "get", get)
    monkeypatch.setattr(geo.stop, "wait", lambda s: None)
    got = sources.linkedin({**PROFILE, "titles": ["A", "B"]}, AREA, True)
    assert [(p["keywords"], p["start"], p.get("f_WT")) for p in asked] == [('"A" OR "B"', 0, None), ('"A" OR "B"', 10, None), ('"A" OR "B"', 0, 2)]
    assert asked[0]["f_TPR"] == f"r{14 * 24 * 3600}" and len(got) == 18
    assert (got[0]["title"], got[0]["company"], got[0]["posted"]) == ("Designer 100", "Acme", "2026-12-20")
    sources.linkedin({**PROFILE, "titles": ["A", "B"]}, AREA, True)
    assert len(asked) == 3  # saved for later


def test_cut_off_linkedin_search_is_not_saved(monkeypatch):
    replies = [Reply(text="".join(CARD.format(i) for i in range(10))), Reply(429)]
    monkeypatch.setattr(net.client, "get", lambda *a, **k: replies.pop(0))
    monkeypatch.setattr(geo.stop, "wait", lambda s: None)
    assert len(sources.linkedin(PROFILE, AREA, True)) == 10
    with db.conn() as c:
        assert c.execute("SELECT count(*) FROM pulls").fetchone()[0] == 0


def test_new_search_skips_local_and_flags_only_new(monkeypatch):
    ran = []
    db.save_job(job(title="Old", url="https://x.com/old"))
    monkeypatch.setattr(geo, "locate", lambda *a: AREA)
    monkeypatch.setattr(sources, "indeed", lambda p, a, r, new, tell: ran.append(("indeed", new)) or [job()])

    def rest(*a):
        raise sources.Resting("Blocked by LinkedIn. Try again in 9 min.")
    monkeypatch.setattr(sources, "linkedin", rest)
    monkeypatch.setattr(pipeline, "_nearby", lambda *a: pytest.fail("local search ran"))
    monkeypatch.setattr(pipeline, "finish", lambda found, o, p, a, r: [db.save_job({**j, "origin": o}) for j in found])
    pipeline._stop.clear()
    pipeline.search(PROFILE, ["Denver, CO"], 10, True, ["indeed", "linkedin", "employers"], True)
    assert ran == [("indeed", True)]
    lines = {s["key"]: (s["status"], s["text"]) for s in pipeline.state["stages"]}
    assert lines["indeed"] == ("done", "1 new listing")
    assert lines["linkedin"] == ("failed", "Blocked by LinkedIn. Try again in 9 min.")
    assert "employers" not in lines
    since = db.get("new_since")
    assert [j["title"] for j in db.list_jobs() if j["first_seen"] >= since] == ["Marketing Assistant"]


def test_removed_keywords_are_not_used(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app, base_url="http://127.0.0.1:8321")
    db.put("profile", {**PROFILE, "skills": ["Canva", "Excel"]})
    c.put("/api/settings", json={"titles": ["A"], "places": ["B"], "skipped": ["excel"]})
    sent = []
    monkeypatch.setattr(pipeline, "start", lambda kind, fn, profile, *a: sent.append((profile, a[-1])) or True)
    assert c.post("/api/search?new=true").status_code == 200
    assert sent[0][0]["skills"] == ["Canva"] and sent[0][1] is True
    assert "excel" in match._leave_out(sent[0][0]["skipped"])


def test_date_is_never_in_the_future():
    from datetime import date
    assert pipeline.post_date("2026-12-23", date(2026, 12, 22)) == "2026-12-22"


def test_older_than_two_weeks_dropped():
    from datetime import date, timedelta
    day = lambda n: (date.today() - timedelta(days=n)).isoformat()
    assert [pipeline.too_old(job(posted=p)) for p in (day(15), day(14), day(0), "", "Posted 20 Days Ago")] == [True, False, False, False, True]
    for i, (posted, status) in enumerate([(day(20), "new"), (day(3), "new"), (day(20), "applied"), ("", "new")]):
        db.save_job(job(title=f"T{i}", url=f"https://x.com/{i}", posted=posted))
        db.set_status(db.job_id(f"https://x.com/{i}"), status)
    db.tidy()
    assert {j["title"] for j in db.list_jobs()} == {"T1", "T2", "T3"}


def test_free_checks_before_claude(monkeypatch):
    assert match.rule_out(job(description="Requires 6+ years of design experience.")) == "Wants 6+ years"
    assert match.rule_out(job(description="Requires 1-3 years of design experience.")) is None
    assert match.pay_in("Pay is $50k - $60k") == "$50,000 - $60,000 / year" and match.pay_in("$5 - $10 gift card") == ""
    monkeypatch.setattr(claude, "ask", lambda *a, **k: pytest.fail("asked Claude for nothing"))
    page = "We are hiring nurses and drivers across the region. " * 5
    assert nearby.read_page({"name": "A"}, "https://a.org", page, [("Registered nurse", "https://a.org/1")], PROFILE) == []


@pytest.mark.parametrize("a, b, same", [
    (("Software Engineer I", "Esri"), ("Software Engineer I", "Esri"), True), (("Software Engineer I", "Esri"), ("Software Engineer II", "Esri"), False),
    (("Designer", "BAE Systems, Inc."), ("Designer", "BAE Systems USA"), True), (("Designer", "Acme"), ("Designer", "Other"), False),
    (("Software Engineer", "SAIC"), ("Embedded Radar Software Engineer", "SAIC"), False), (("Design Intern", "A Co"), ("Design", "A Co"), False)])
def test_same_job(a, b, same):
    assert sources.same_job(*({"title": t, "company": c} for t, c in (a, b))) is same


def test_text_comes_from_the_same_job_on_indeed(monkeypatch):
    monkeypatch.setattr(sources, "_ask", lambda *a, **k: [job(title="Other"), job(description="full text", kind="full_time", salary="", direct=1, url="https://acme.com/1")])
    jobs = [job(url="https://www.linkedin.com/jobs/view/1", source="LinkedIn", description="")]
    assert sources.linkedin_twins(jobs) == 1
    assert (jobs[0]["description"], jobs[0]["url"], jobs[0]["source"]) == ("full text", "https://acme.com/1", "LinkedIn")


def test_big_feed_cannot_crowd_out_the_rest():
    js = [{"n": i, "origin": "nearby", "source": "Employer site"} for i in range(50)] + [
        {"n": 90 + i, "origin": "boards", "source": s} for i, s in enumerate(["LinkedIn", "LinkedIn", "Indeed"])]
    assert [j["n"] for j in pipeline.take_turns(js)[:6]] == [0, 90, 92, 1, 91, 2]


def test_blocked_linkedin_is_left_alone():
    sources.linkedin_rest()
    with pytest.raises(sources.Resting):
        sources.linkedin(PROFILE, AREA, True)


def test_linkedin_stops_at_its_page_limit(monkeypatch):
    asked, waits = [], []
    monkeypatch.setattr(net.client, "get", lambda u, params: asked.append(params) or Reply(
        text="".join(CARD.format(len(asked) * 100 + i) for i in range(10))))
    monkeypatch.setattr(geo.stop, "wait", lambda s: waits.append(s))
    got = sources.linkedin(PROFILE, AREA, True)
    assert len(asked) == sources.LINKEDIN_PAGES and len(got) == 10 * sources.LINKEDIN_PAGES
    assert waits == [sources.LINKEDIN_GAP] * (sources.LINKEDIN_PAGES - 1)


@pytest.mark.parametrize("a, b, same", [
    ({"location": "Denver, CO"}, {"location": "Denver, CO"}, True), ({"location": "Denver, CO"}, {"location": "Austin, TX"}, False),
    ({"location": "New York City Metropolitan Area"}, {"location": "New York, NY"}, True), ({"location": "Denver, CO"}, {"location": ""}, False),
    ({"location": "United States", "far": True}, {"location": "Austin, TX", "remote": 1}, True)])
def test_same_place(a, b, same):
    assert sources.same_place(a, b) is same


def test_title_only_jobs_are_sorted_but_never_scored(monkeypatch):
    calls = []

    def ask(prompt, system, schema, **k):
        calls.append(schema)
        return {"jobs": [{"n": 0, "match": "Close"}, {"n": 1, "match": "No"}]}
    monkeypatch.setattr(claude, "ask", ask)
    jobs = [job(source="LinkedIn", description=""), job(source="LinkedIn", description="", title="Marketing Nurse", url="https://x.com/2", company="B")]
    pipeline._stop.clear()
    pipeline.finish([dict(j) for j in jobs], "boards", PROFILE, [AREA], True)
    got = {j["title"]: (j["hidden_reason"], j["reason"], j["fit"]) for j in db.list_jobs()}
    assert got == {"Marketing Assistant": (match.NO_TEXT, "Close", None), "Marketing Nurse": ("Title doesn't fit", "No", None)}
    assert calls == [match.TITLES]
    pipeline.finish([dict(j) for j in jobs], "boards", PROFILE, [AREA], True)
    assert len(calls) == 1  # not asked again next time
    assert len(pipeline.prepare([{**jobs[0], "description": "long " * 100}], "boards")) == 1  # found on Indeed later: scored then


def test_early_applicant_tag():
    tagged = CARD.format(1).replace("<time", '<span class="job-posting-benefits__text"> Be an early applicant </span><time')
    a, b = sources.linkedin_cards(tagged + CARD.format(2), False)
    assert (a["early"], b["early"]) == (1, 0)
    db.save_job(a)
    db.save_job({**b, "title": "Other"})
    assert {j["title"]: j["early"] for j in db.list_jobs()} == {"Designer 1": 1, "Other": 0}


def test_hiring_employers(monkeypatch):
    rows = [job(company="Acme", site="https://careers.acme.com/x", url="https://jobs.lever.co/acme/1"), job(company="Acme", site="", url="https://i.com/2"),
            job(company="Corner Shop", site="", url="https://indeed.com/3")]
    monkeypatch.setattr(sources, "_scrape", lambda *a, **k: rows)
    monkeypatch.setattr(geo, "in_area", lambda *a: True)
    a, b = nearby.hiring_employers(PROFILE, AREA)
    assert (a["domain"], a["ads"], a["link"]) == ("acme.com", 2, "https://jobs.lever.co/acme/1")
    assert b["domain"] == "name:corner shop" and b["website"] == "https://indeed.com/3"


def test_who_gets_visited():
    now = time.time()
    cs = [{"domain": d} for d in ("star.com", "new.com", "seen.com", "older.com", "blocked.com", "unflagged.com", "name:x")]
    flags = {c["domain"]: "why" for c in cs[1:5]} | {"name:x": "why"}
    visited = {"seen.com": {"status": "checked", "checked_at": now}, "older.com": {"status": "link_only", "checked_at": now - 99},
               "blocked.com": {"status": "blocked", "checked_at": now}}
    got = [c["domain"] for c in nearby.plan(cs, flags, ["star.com", "gone.com"], visited, 30)]
    assert got == ["star.com", "new.com", "older.com", "seen.com"]


def test_flags_are_asked_once(monkeypatch):
    calls = []
    monkeypatch.setattr(claude, "ask", lambda *a, **k: calls.append(1) or {"picks": [{"n": 0, "why": "in-house design team"}, {"n": 9, "why": "x"}]})
    cs = [{"domain": "a.com", "name": "A"}, {"domain": "b.com", "name": "B", "ads": 2, "sample": "Designer"}]
    assert nearby.flag(cs, PROFILE) == nearby.flag(cs, PROFILE) == {"b.com": "in-house design team"} and len(calls) == 1


def test_smartrecruiters_login_link_names_the_company():
    assert ats.detect("https://jobs.smartrecruiters.com/my-applications/WestgateResorts?x=1") == ("smartrecruiters", "WestgateResorts")


def test_well_known_names_are_not_crowded_out(monkeypatch):
    asked = []
    monkeypatch.setattr(claude, "ask", lambda text, *a, **k: asked.append(text) or {"picks": [{"n": 0, "why": "x"}]})
    cs = [{"domain": f"h{i}.com", "name": f"H{i}", "ads": 1, "sample": "Cook"} for i in range(600)] + [{"domain": "zoo.org", "name": "City Zoo", "known": 1}]
    nearby.flag(cs, PROFILE)
    assert "City Zoo" in asked[0] and asked[0].count("hiring now") == 300


def test_sites_that_did_not_load_are_tried_once_more(monkeypatch):
    asked = []

    def visit(c, *a):
        asked.append(c["domain"])
        if c["domain"] == "gone.com" or asked.count(c["domain"]) == 1 and c["domain"] == "slow.com":
            return "unreachable", None, []
        return "checked", None, [job()]
    cs = [{"domain": d, "name": d, "website": "https://" + d} for d in ("ok.com", "slow.com", "gone.com")]
    monkeypatch.setattr(nearby, "local_employers", lambda p, a: (cs, []))
    monkeypatch.setattr(nearby, "flag", lambda c, p: {x["domain"]: "why" for x in c})
    monkeypatch.setattr(nearby, "visit", visit)
    monkeypatch.setattr(geo, "locate", lambda p, r: AREA)
    pipeline._stop.clear()
    assert len(pipeline._nearby(PROFILE, ["Newark, NJ"], 10, True)) == 2
    assert sorted(asked) == ["gone.com", "gone.com", "ok.com", "slow.com", "slow.com"]
    assert {c["domain"]: c["status"] for c in db.list_companies("k")} == {"ok.com": "checked", "slow.com": "checked", "gone.com": "unreachable"}


def collector(monkeypatch, titles=("Designer", "Artist"), remote=False):
    from app.main import Settings
    monkeypatch.setattr(geo, "locate", lambda *a: AREA)
    return {**PROFILE, "titles": list(titles)}, Settings(titles=list(titles), places=["Newark, NJ"], remote=remote)


def test_collector_takes_turns_and_search_uses_it(monkeypatch):
    asked = []

    def get(url, params=None):
        asked.append((url.rsplit("/", 1)[-1], params and (params["keywords"], params["start"])))
        if "jobPosting/" in url:
            return Reply(text='<div class="show-more-less-html__markup">Make <b>posters</b></div><span class="description__job-criteria-text">Full-time</span>')
        n = len(asked) * 100
        return Reply(text="".join(CARD.format(n + i) for i in range(10)))
    monkeypatch.setattr(net.client, "get", get)
    p, s = collector(monkeypatch)
    for turn in range(3):
        assert drip.step(p, s, turn)
    first = db.pool(["designer|k"])[0]
    db.save_job({**first, "hidden_reason": match.NO_TEXT})  # a search found no description for it
    assert drip.step(p, s, 3)
    assert [a[1] for a in asked] == [('"Designer"', 0), ('"Artist"', 0), ('"Designer"', 10), None]
    got = sources.linkedin(p, AREA, False)
    assert len(got) == 30 and len(asked) == 4  # nothing more was asked
    assert [(j["description"], j["kind"]) for j in got if j["read"]] == [("Make posters", "full_time")]
    assert len(sources.linkedin(p, AREA, False, True)) < 30


def test_collector_keeps_its_place_when_blocked(monkeypatch):
    replies = [Reply(text="".join(CARD.format(i) for i in range(10))), Reply(429)]
    monkeypatch.setattr(net.client, "get", lambda *a, **k: replies.pop(0))
    p, s = collector(monkeypatch, ["Designer"])
    drip.step(p, s, 0)
    gap = sources.linkedin_rest_time()
    with pytest.raises(sources.Resting):
        drip.step(p, s, 0)
    assert db.get("li_marks")["designer|k"]["page"] == 1 and sources.linkedin_rest_time() > gap
    assert len(sources.linkedin(p, AREA, False)) == 10  # saved jobs still work
    with pytest.raises(sources.Resting):
        drip.step(p, s, 0)  # not even asked
    first = sources.linkedin_blocked()
    sources.linkedin_rest()
    assert first <= 30 < sources.linkedin_blocked()
    sources.linkedin_rest(9 * 3600)
    assert sources.linkedin_blocked() > 500


def test_collector_comes_back_only_for_newer_jobs():
    todo, marks = [("a", "A", None)], {}
    assert drip.next_page(todo, marks, 1000)[3:] == (0, None)
    marks["a"].update(page=4, done=5000)
    assert drip.next_page(todo, marks, 6000) is None
    now = 5000 + drip.AGAIN
    assert drip.next_page(todo, marks, now)[3:] == (0, int((now - 1000) / 3600) + 2)


def test_job_list_search(monkeypatch, tmp_path):
    import duckdb
    from datetime import date, timedelta
    day = lambda n: (date.today() - timedelta(days=n)).isoformat() + "T00:00:00+00:00"
    base = {"title": "Data Scientist", "company": "Acme", "location": "Newark, NJ", "lat": 40.7, "lon": -74.1, "country": "US", "remote": False, "posted": day(1), "text": "<p>Use Python</p>"}
    away = {"lat": 34.0, "lon": -118.0, "location": "Los Angeles, CA", "remote": True, "text": "This is a remote job"}
    rows = [base, {**base, "company": "Old", "posted": day(30)}, {**base, "company": "Abroad", "country": "CA"}, {**base, "company": "Far", "lat": 34.0, "lon": -118.0, "location": "Los Angeles, CA"},
            {**base, "company": "Wrong", "title": "Data Entry Clerk"}, {**base, "company": "Boss", "title": "Senior Data Scientist"},
            {**base, **away, "company": "Turing", "title": "Data Scientist ($200/hr)"}, {**base, **away, "company": "Turing", "location": "Austin, TX"},
            {**base, "company": "Other Newark", "lat": 37.5, "lon": -122.0, "location": "Newark"}, {**base, **away, "company": "Fake", "text": "Work in our Los Angeles office"}, {**base, "company": "No Map", "lat": None, "lon": None},
            {**base, "company": "No Date", "posted": None}, {**base, "company": "Gone", "posted": None, "seen": day(40)}, {**base, "posted": None}]
    path = (tmp_path / "all.parquet").as_posix()
    con = duckdb.connect()
    con.execute("CREATE TABLE t(url VARCHAR, title VARCHAR, company VARCHAR, location VARCHAR, lat DOUBLE, lon DOUBLE, country_iso VARCHAR, is_remote BOOLEAN, workplace_type VARCHAR, posted_at VARCHAR, fetched_at VARCHAR,"
                "description VARCHAR, ats_type VARCHAR, employment_type VARCHAR, salary_min DOUBLE, salary_max DOUBLE, salary_currency VARCHAR, salary_period VARCHAR, salary_summary VARCHAR, is_stale BOOLEAN)")
    for i, r in enumerate(rows):
        con.execute("INSERT INTO t VALUES (?,?,?,?,?,?,?,?,NULL,?,?,?,'greenhouse','Full-time',90000,120000,'USD','YEAR',NULL,false)",
                    [f"https://x.com/{i}", r["title"], r["company"], r["location"], r["lat"], r["lon"], r["country"], r["remote"], r["posted"], r.get("seen", day(0)), r["text"]])
    con.execute(f"COPY t TO '{path}' (FORMAT parquet)")
    con.close()
    monkeypatch.setattr(joblist, "LIST", path)
    monkeypatch.setattr(joblist, "version", lambda: None)
    geo.stop.clear()
    p = {**PROFILE, "titles": ["data scientist"]}
    got = {j["company"]: j for j in sources.sites(p, [AREA], True)}
    assert sorted(got) == ["Acme", "No Date", "No Map", "Turing", "Wrong"] and list(got)[-1] == "Wrong"  # closest titles first
    assert (got["No Date"]["posted"], got["No Date"]["seen"]) == ("", day(0)[:10]) and got["Acme"]["posted"] == day(1)[:10] and not got["Acme"]["seen"]
    assert (got["Acme"]["description"], got["Acme"]["salary"], got["Acme"]["kind"], got["Acme"]["far"]) == ("Use Python", "$90,000 - $120,000 / year", "full_time", False)
    long = "Use Python every day. " * 20
    con = duckdb.connect()
    con.execute(f"CREATE TABLE t AS SELECT * REPLACE ('{long}' AS description) FROM read_parquet('{path}')")
    con.execute(f"COPY t TO '{path}2' (FORMAT parquet)")
    con.close()
    monkeypatch.setattr(joblist, "LIST", path + "2")
    monkeypatch.setattr(joblist, "version", lambda: "v1")
    li = [job(title="Data Scientist", company=c, location=w, url=f"https://www.linkedin.com/jobs/view/{c}", description="") for c, w in (("Acme, Inc.", "Newark, NJ"), ("Far", "Newark, NJ"), ("Nobody", "Newark, NJ"))]
    assert pipeline._from_list(li) == 1
    assert (li[0]["description"], li[0]["url"], li[0]["direct"]) == (long.strip(), "https://x.com/0", 1) and not li[1]["description"]
    monkeypatch.setattr(joblist, "LIST", "gone")
    assert pipeline._from_list(li) == 0 and len(db.get("li_looked")["urls"]) == 2  # same list: not asked again
    monkeypatch.setattr(joblist, "LIST", path)
    monkeypatch.setattr(joblist, "version", lambda: None)
    db.save_job(got["Acme"])
    assert sorted(j["company"] for j in sources.sites(p, [AREA], False)) == ["No Date", "No Map", "Wrong"]
    monkeypatch.setattr(joblist, "MOST", 2)
    assert sorted(j["company"] for j in sources.sites(p, [AREA], False)) == ["No Date", "No Map"]


@pytest.mark.parametrize("text, want", [
    ("Must possess an active Secret security clearance.", True), ("Ability to obtain a U.S. DoD Security Clearance", True), ("Secret clearance required", True),
    ("Clearance Level Must Currently Possess: None. Must Be Able to Obtain: None", False), ("You will maintain trade secret records.", False), ("Public Trust", False)])
def test_clearance(text, want):
    assert match.clearance(text) is want


def test_job_list_is_read_again_only_when_it_changes(monkeypatch):
    reads, tag = [], ["v1"]
    monkeypatch.setattr(joblist, "version", lambda: tag[0])
    monkeypatch.setattr(joblist, "_read", lambda titles, *a: reads.append(titles) or [job(url=f"https://x.com/{i}", title=f"T{i}") for i in range(2)])
    geo.stop.clear()
    look = lambda titles=("A",): [j["title"] for j in joblist.search(list(titles), [AREA], True, 14, None)]
    assert look() == ["T0", "T1"]
    db.save_job(job(url="https://x.com/0", title="T0"))
    with db.conn() as c:
        c.execute("UPDATE pulls SET at=0")
    db.tidy()
    assert look() == ["T1"] and len(reads) == 1  # same list: the job left over still comes through
    look(["B"])
    assert len(reads) == 2  # other titles
    tag[0] = "v2"
    look(["B"])
    look(["B"])
    assert len(reads) == 3
    db.clear_new_jobs()
    assert look(["B"]) == ["T0", "T1"] and len(reads) == 4  # new resume
    tag[0] = None
    look(["B"])
    look(["B"])
    assert len(reads) == 6  # can't tell: read it


def test_stopped_job_list_search_is_not_saved(monkeypatch):
    monkeypatch.setattr(joblist, "version", lambda: "v1")
    monkeypatch.setattr(joblist, "_read", lambda *a: geo.stop.set() or [])
    joblist.search(["A"], [AREA], True, 14, None)
    geo.stop.clear()
    with db.conn() as c:
        assert c.execute("SELECT count(*) FROM pulls").fetchone()[0] == 0


def test_linkedin_bursts_then_rests(monkeypatch):
    now = [1e9]
    monkeypatch.setattr(sources.time, "time", lambda: now[0])
    monkeypatch.setattr(net.client, "get", lambda *a, **k: Reply(text=""))
    for n in range(sources.LINKEDIN_PAGES):
        assert sources.linkedin_pause() == 0
        sources._linkedin_get("x")
        assert sources.linkedin_left() == sources.LINKEDIN_PAGES - n - 1
        now[0] += sources.LINKEDIN_GAP
    assert sources.linkedin_pause() == sources.LINKEDIN_REST - sources.LINKEDIN_GAP
    with pytest.raises(sources.Resting):
        sources.linkedin(PROFILE, AREA, True)
    now[0] += sources.LINKEDIN_REST
    assert sources.linkedin_pause() == 0 and sources.linkedin_left() == sources.LINKEDIN_PAGES


def test_feeds_run_at_the_same_time(monkeypatch):
    import threading
    together, seen = threading.Barrier(3, timeout=5), []

    def feed(*a):
        together.wait()
        return [job(url="https://x.com/9")]
    monkeypatch.setattr(sources, "sites", feed)
    monkeypatch.setattr(sources, "indeed", feed)
    monkeypatch.setattr(sources, "employers", feed)
    monkeypatch.setattr(pipeline, "_nearby", lambda *a: [])
    monkeypatch.setattr(pipeline, "_linkedin", lambda others, *a: seen.append(len(others)))
    monkeypatch.setattr(geo, "locate", lambda *a: AREA)
    monkeypatch.setattr(pipeline, "finish", lambda found, *a: seen.append(len(found)))
    pipeline._stop.clear()
    pipeline.search(PROFILE, ["Denver, CO"], 10, True, list(sources.SOURCES))
    assert seen == [2, 3]


def test_form_answers_keep_contact_details_home(monkeypatch):
    db.put("details", {"email": "me@example.com", "phone_number": "555-111-2222", "city": "Reno"})
    db.put("resume", {"name": "r", "markdown": "Designer. me@example.com", "at": 0})
    sent = []

    def ask(prompt, system, schema, **k):
        sent.append(prompt)
        rows = [("a", "detail", "email"), ("b", "ask", ""), ("c", "detail", "github_url"), ("d", "text", "Other.pdf"), ("e", "text", "Reno"), ("f", "text", "x"), ("zz", "text", "x")]
        return {"answers": [{"id": i, "use": u, "value": v} for i, u, v in rows]}
    monkeypatch.setattr(claude, "ask", ask)
    boxes = [{"id": i, "kind": "file" if i == "d" else "text", "label": i, "value": "secret typed text" if i == "f" else None} for i in "abcdef"]
    assert fill.answers(boxes, ["Resume"]) == {"a": "me@example.com", "b": None, "e": "Reno"}
    assert "me@example.com" not in sent[0] and "555-111" not in sent[0] and "secret typed" not in sent[0] and "Reno" in sent[0]


def test_only_our_addon_may_fill(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app, base_url="http://127.0.0.1:8321")
    monkeypatch.setattr(fill, "suggest", lambda *a: "Hi")
    go = lambda origin, path="/api/fill/suggest": c.post(path, json={"question": "Why?"}, headers={"origin": origin}).status_code
    assert go(fill.ADDON) == 200
    assert go("chrome-extension://someoneelse") == 403 and go("https://evil.com") == 403
    assert go(fill.ADDON, "/api/search") == 403
    assert c.get("/api/details", headers={"origin": fill.ADDON}).status_code == 403


@pytest.mark.skipif(not os.path.exists("extension"), reason="the add-on is not in this copy")
def test_addon_has_no_keys_and_matches_the_app():
    import base64
    import hashlib
    import re
    from pathlib import Path
    root = Path(__file__).parent.parent / "extension"
    key = json.loads((root / "manifest.json").read_text(encoding="utf8"))["key"]
    assert fill.ADDON.endswith("".join(chr(97 + int(c, 16)) for c in hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]))
    for f in root.rglob("*.*"):
        assert not re.search(r"sk-[A-Za-z0-9]|openai", f.read_text(encoding="utf8"), re.I), f


def test_addon_gets_the_resume_file(monkeypatch):
    import base64
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app, base_url="http://127.0.0.1:8321")
    monkeypatch.setattr(resume, "to_markdown", lambda *a: "# Resume")
    monkeypatch.setattr(resume, "build_profile", lambda md: {"titles": ["A"], "skills": [], "summary": "s", "location": ""})
    assert c.get("/api/state").json()["addon"]["on"] is False
    assert c.post("/api/resume", files={"file": ("My CV.pdf", b"abc")}).status_code == 200
    got = c.post("/api/fill/hello", json={}, headers={"origin": fill.ADDON}).json()["resume"]
    assert (got["filename"], got["type"], base64.b64decode(got["base64"])) == ("My CV.pdf", "application/pdf", b"abc")
    assert c.get("/api/state").json()["addon"]["on"] is True
    assert c.post("/api/fill/hello", json={}, headers={"origin": "https://evil.com"}).status_code == 403


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_desktop_icon(tmp_path):
    desktop.add(tmp_path)
    assert (tmp_path / "Job App.lnk").stat().st_size > 100


def test_closest_titles():
    want = ["Data Scientist", "Systems Engineer", "Software Developer"]
    near = [match.closeness(t, want) for t in ("Data Scientist II", "Senior Software Engineer, Payments", "Data Analyst", "Civil Engineer", "Nurse")]
    assert near == sorted(near, reverse=True) and near[0] == 1 and near[-1] == 0
    test = joblist.title_test(want)
    assert [bool(re.search(test, t)) for t in ("system engineer", "data analyst", "civil engineer", "database admin")] == [True, True, False, False]
    assert re.search(joblist.title_test(["Engineer"]), "software developer") and joblist.title_test(["!!"]) is None


def test_scoring_without_ai(monkeypatch):
    def never(*a, **k):
        raise AssertionError("asked Claude")
    monkeypatch.setattr(claude, "ask", never)
    monkeypatch.setattr(claude, "ask_web", never)
    monkeypatch.setattr(match, "CAP", 1)
    monkeypatch.setattr(nearby, "fill_text", lambda jobs: None)
    geo.stop.clear()
    p = {**PROFILE, "titles": ["Designer"], "skills": ["Canva", "Excel"], "keywords": [], "ai": False}
    pad = " We make good things for people every day." * 8
    pipeline.finish([job(title="Designer", url="https://x.com/a", description="Use Canva and Excel." + pad),
                     job(title="Designer", company="B", url="https://x.com/b", description="Draw." + pad),
                     job(title="Designer", company="C", url="https://x.com/c", description="6+ years of design experience." + pad),
                     job(title="Designer", company="D", url="https://x.com/d", description="A hybrid role." + pad, far=True, remote=1)], "boards", p, [AREA], True)
    got = {j["url"][-1]: j for j in db.list_jobs()}
    assert got["a"]["fit"] > got["b"]["fit"] and "2 of your skills" in got["a"]["reason"] and not got["b"]["hidden_reason"]  # no limit
    assert (got["c"]["hidden_reason"], got["d"]["hidden_reason"]) == ("Wants 6+ years", "Not really remote")
    li = [job(title=t) for t in ("Designer", "Nurse")]
    assert match.sort_titles(li, p, False) is None and [j["reason"] for j in li] == ["Close", "No"]


def test_ai_scoring_switch():
    from fastapi.testclient import TestClient
    from app.main import app, Settings
    assert Settings().ai is True
    db.save_job(job(description="d" * 400))
    db.put("settings", {**Settings().model_dump(), "ai": False})
    c = TestClient(app, base_url="http://127.0.0.1:8321")
    assert c.post(f"/api/jobs/{db.list_jobs()[0]['id']}/check").status_code == 400


@pytest.fixture
def no_claude(monkeypatch):
    calls = []

    def gone(*a, **k):
        calls.append(1)
        raise claude.ClaudeError("Claude plan limit reached. Try again later.", gone=True)
    monkeypatch.setattr(claude, "_run", gone)
    return calls


def test_out_of_claude_asks_once_then_uses_backups(no_claude):
    for _ in range(3):
        with pytest.raises(claude.ClaudeError):
            claude.ask("a", "b", {})
    assert len(no_claude) == 1 and claude.is_gone()
    claude.retry()
    assert not claude.is_gone()


def test_search_finishes_without_claude(monkeypatch, no_claude):
    monkeypatch.setattr(match, "CAP", 2)
    monkeypatch.setattr(nearby, "fill_text", lambda jobs: None)
    monkeypatch.setattr(geo, "locate", lambda *a: AREA)
    monkeypatch.setattr(nearby, "local_employers", lambda p, a: ([{"domain": "a.com", "name": "A", "website": "https://a.com", "ads": 2, "sample": "Marketing Assistant"}], []))
    visited = []
    monkeypatch.setattr(nearby, "visit", lambda c, *a: visited.append(c["domain"]) or ("checked", None, []))
    many = [job(company=f"C{i}", url=f"https://x.com/{i}", description="Use Canva. " + "We make good things. " * 20) for i in range(5)]
    monkeypatch.setattr(sources, "indeed", lambda *a: many)
    geo.stop.clear()
    pipeline.state.update(notes=[], stages=[], error=None)
    pipeline.search({**PROFILE, "ai": True}, ["x"], 10, False, ["indeed", "employers"])
    assert [j["fit"] > 0 and not j["hidden_reason"] for j in db.list_jobs()] == [True] * 5  # the ones past the limit too
    assert visited == ["a.com"] and not pipeline.state["error"] and not geo.stop.is_set()
    assert "failed" not in [s["status"] for s in pipeline.state["stages"]]
    assert len([n for n in pipeline.state["notes"] if "keep their points" in n]) == 1
    assert {j["scored"] for j in db.list_jobs()} == {"points"}


def test_local_employers_without_claude(monkeypatch, no_claude):
    monkeypatch.setattr(geo, "business_types", lambda a: [("bar", 9), ("hospital", 2)])
    monkeypatch.setattr(geo, "employers", lambda a, types: types)
    assert nearby.map_employers(PROFILE, AREA) == ["hospital"]
    ls = [("Marketing Assistant", "https://a.org/1"), ("Our marketing story and values", "https://a.org/2"), ("Registered Nurse", "https://a.org/3")]
    got = nearby.read_page({"name": "A"}, "https://a.org", "Open jobs: Marketing Assistant, Registered Nurse. " * 4, ls, PROFILE)
    assert [(j["title"], j["url"]) for j in got] == [("Marketing Assistant", "https://a.org/1")]


def test_resume_without_claude(no_claude):
    md = """# Sam Lee
Reno, NV | sam@example.com

## Experience
**Marketing Coordinator** | Acme, Reno, NV
- Ran a campaign with Excel
Senior Graphic Designer, Blue Co

## Technical Skills
Programs: Canva, Adobe Photoshop, Google Ads
- Email marketing

## Education
BA, State University"""
    p = resume.build_profile(md)
    assert p["titles"] == ["Marketing Coordinator", "Graphic Designer"] and p["location"] == "Reno, NV"
    assert p["skills"][:4] == ["Canva", "Adobe Photoshop", "Google Ads", "Email marketing"] and "Excel" in p["skills"]
    assert "sam@" not in str(p)


def test_forms_without_claude(no_claude):
    db.put("details", {"first_name": "Sam", "last_name": "Lee", "email": "me@example.com", "phone_number": "555", "state": "NV", "country": "USA", "authorized_to_work": "Yes", "requires_sponsorship": "No"})
    yes = [{"value": "1", "text": "Yes"}, {"value": "2", "text": "No"}]
    rows = [("First Name *", "text", None, "Sam"), ("Full name", "text", None, "Sam Lee"), ("email_address", "text", None, "me@example.com"),
            ("Emergency contact phone", "text", None, 0), ("State", "select", [{"value": "n", "text": "Nevada"}], "n"), ("Country", "select", [{"value": "us", "text": "United States"}], "us"),
            ("Are you legally authorized to work in the United States?", "select", yes, "1"), ("Will you require sponsorship?", "select", yes, "2"),
            ("Can you work without sponsorship?", "select", yes, 0), ("Why do you want this job?", "text", None, None), ("Resume/CV", "file", None, "Resume"),
            ("Cover letter", "file", None, 0), ("Desired salary", "text", None, 0), ("Company name", "text", None, 0), ("Gender", "select", yes, 0)]
    got = fill.answers([{"id": str(i), "kind": k, "label": n, "options": o} for i, (n, k, o, _) in enumerate(rows)], ["Resume"])
    assert got == {str(i): w for i, (*_, w) in enumerate(rows) if w != 0}


@pytest.mark.parametrize("j, remote, want", [
    (dict(location="Newark, NJ"), True, None), (dict(location="Austin, TX"), True, "Outside your area"), (dict(location=""), True, "Location not listed"), (dict(location="NJ"), True, "Location not listed"),
    (dict(location="", origin="nearby"), True, None), (dict(location="2 Locations", detail="u"), True, None), (dict(location="2 Locations"), True, "Location not listed"),
    (dict(location="TX"), True, "Outside your area"), (dict(location="Plano, TX", remote=1), True, None), (dict(location="Plano, TX", remote=1), False, "Remote is off"),
    (dict(location="Remote", remote=1), True, None), (dict(location="San Juan, PR", remote=1), True, "Remote, but not where you are"),
    (dict(location="", title="Data Engineer - Mexico", remote=1), True, "Remote, but not where you are"), (dict(location="NM", title="Engineer, New Mexico", remote=1), True, None),
    (dict(location="TX", remote=1, only_in="OK,TX"), True, "Remote, but only in OK, TX"), (dict(location="TX", remote=1, only_in="NJ,TX"), True, None),
    (dict(location="Newark", lat=37.5, lon=-122.0), True, "Outside your area"), (dict(location="Somewhere", lat=40.7, lon=-74.1), True, None)])
def test_location_rule(j, remote, want):
    assert sources.off_limits(job(**j), [AREA], remote) == want


@pytest.mark.parametrize("text, want", [
    ("Candidates must reside in Texas or Oklahoma.", "OK,TX"), ("You must be located in the United States.", ""), ("Must live within 50 miles of Austin, TX", ""),
    ("We are based in Austin, TX.", ""), ("Employees are required to live in one of these states: FL, GA", "FL,GA"), ("", "")])
def test_states_a_remote_job_allows(text, want):
    assert geo.only_in(text) == want


def test_every_source_is_checked_for_distance(monkeypatch):
    monkeypatch.setattr(nearby, "fill_text", lambda jobs: None)
    monkeypatch.setattr(geo, "locate", lambda *a: AREA)
    text = "Use Canva. " + "We make good things. " * 20
    monkeypatch.setattr(sources, "indeed", lambda *a: [job(url="https://x.com/near", description=text), job(url="https://x.com/tx", company="T", location="Austin, TX", description=text),
        job(url="https://x.com/ok", company="O", location="Tulsa, OK", remote=1, far=True, description="Remote. You must reside in Oklahoma. " + text)])
    geo.stop.clear()
    pipeline.state.update(notes=[], stages=[])
    pipeline.search({**PROFILE, "ai": False}, ["x"], 10, True, ["indeed"])
    assert [j["url"] for j in db.list_jobs()] == ["https://x.com/near"]


def test_changing_the_place_hides_and_returns_jobs():
    from fastapi.testclient import TestClient
    from app.main import app, Settings
    here = {**AREA, "states": ["TX"], "towns": {"Austin": 0}, "lat": 30.3, "lon": -97.7}
    db.put("area3:newark:10", AREA)
    db.put("area3:austin:10", here)
    db.save_job(job())
    db.save_job(job(company="R", url="https://x.com/2", location="Reno, NV", remote=1))
    db.save_job(job(company="Mine", url="https://x.com/3"))
    db.set_status(next(j["id"] for j in db.list_jobs() if j["company"] == "Mine"), "applied")
    c = TestClient(app, base_url="http://127.0.0.1:8321")

    def off(**s):
        assert c.put("/api/settings", json={**Settings().model_dump(), **s}).status_code == 200
        return {j["company"]: j["off"] for j in c.get("/api/state").json()["jobs"]}
    assert off(places=["Newark"]) == {"Acme Inc": None, "R": None, "Mine": None}
    assert off(places=["Austin"], remote=False) == {"Acme Inc": "Outside your area", "R": "Remote is off", "Mine": None}
    assert off(places=["Newark"]) == {"Acme Inc": None, "R": None, "Mine": None}


def test_jobs_with_no_clear_place(monkeypatch):
    monkeypatch.setattr(nearby, "fill_text", lambda jobs: None)

    def look_up(jobs):  # the posting itself names the towns
        for j in jobs:
            if j.pop("detail", None):
                j["location"] = {"A": "Newark, NJ; Austin, TX", "B": "Austin, TX", "C": "2 Locations"}[j["company"]]
    monkeypatch.setattr(ats, "fill_details", look_up)
    text = "Use Canva. " + "We make good things. " * 20
    js = [job(company=c, url=f"https://x.com/{c}", location="2 Locations", description=text, detail="u") for c in "ABC"]
    js += [job(company="D", url="https://x.com/D", location="", description=text), *nearby.local_jobs([job(company="E", url="https://x.com/E", location="", description=text)], [AREA], True)]
    geo.stop.clear()
    pipeline.finish(js, "boards", {**PROFILE, "ai": False}, [AREA], True)
    assert {j["company"]: j["hidden_reason"] for j in db.list_jobs()} == {"A": None, "C": "Location not listed", "D": "Location not listed", "E": None}


def test_points_for_all_then_claude_reads_the_best(monkeypatch):
    monkeypatch.setattr(match, "CAP", 2)
    monkeypatch.setattr(nearby, "fill_text", lambda jobs: None)
    monkeypatch.setattr(geo, "locate", lambda *a: AREA)
    text = "We make good things. " * 20
    js = [job(title="Marketing Assistant", company=c, url=f"https://x.com/{c}", description=d + text) for c, d in (("Best", "Use Canva. "), ("Also", "Use Canva. "), ("Third", ""))]
    js.append(job(title="Marketing Assistant", company="Away", url="https://x.com/away", location="Austin, TX", description="Use Canva. " + text))
    monkeypatch.setattr(sources, "indeed", lambda *a: [dict(j) for j in js])
    asked = []

    def ask(prompt, system, schema, **k):
        if schema is match.CHECK:
            return {"jobs": []}
        asked.append(re.findall(r"Assistant \| (\w+)", prompt))
        return {"jobs": [{"n": i, "fit": 90 if c != "Also" else 10, "reason": "r", "min_years": 0, "kind": "full_time", **MORE} for i, c in enumerate(asked[-1])]}
    monkeypatch.setattr(claude, "ask", ask)
    geo.stop.clear()
    pipeline.state.update(notes=[], stages=[])
    pipeline.search({**PROFILE, "ai": True}, ["x"], 10, True, ["indeed"])
    got = {j["company"]: (j["scored"], j["hidden_reason"]) for j in db.list_jobs()}
    assert sorted(asked[0]) == ["Also", "Best"] and len(asked) == 1
    assert got == {"Best": ("ai", None), "Also": ("ai", "Poor match"), "Third": ("points", None)}
    pipeline.comb_more({**PROFILE, "ai": True}, ["x"], 10, True)
    assert asked[1:] == [["Third"]] and not db.by_points()
    pipeline.comb_more({**PROFILE, "ai": True}, ["x"], 10, True)
    assert len(asked) == 2 and [s["status"] for s in pipeline.state["stages"]] == ["done", "done"]


@pytest.mark.parametrize("title, years, wanted, want", [
    ("Engineer", None, ["entry"], None), ("Engineer", 0, ["entry"], None), ("Engineer", 5, ["entry"], None), ("Engineer", 6, ["entry"], "Wants 6+ years"),
    ("Engineer", 5, ["mid"], None), ("Engineer", 3, ["mid"], "Too junior"), ("Engineer", 7, ["entry", "senior"], "Wants 7+ years"), ("Engineer", 12, ["senior"], None),
    ("Senior Engineer", None, ["entry"], "Too senior"), ("Senior Engineer", None, ["mid"], None), ("Senior Engineer", 3, ["mid"], None), ("Senior Engineer", None, ["senior"], None),
    ("Principal Engineer", None, ["mid"], "Too senior"), ("Principal Engineer", 7, ["senior"], None), ("Engineering Intern", None, ["mid"], "Too junior"),
    ("Junior Engineer", None, ["entry"], None), ("Associate Director", None, ["mid"], None), ("Engineer", -1, ["mid"], None)])
def test_experience_levels(title, years, wanted, want):
    assert match.level_off(title, years, wanted) == want


def test_years_read_from_a_posting():
    assert match.asked_years("Over 40+ years of experience as a company. 3+ years of design experience.") == 3 and match.asked_years("Fun team") is None


def test_ticking_a_level_changes_the_list(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app, Settings
    assert Settings(levels=[]).levels == ["entry"] and Settings(levels=["senior", "x", "mid"]).levels == ["mid", "senior"]
    prompts = []
    monkeypatch.setattr(claude, "ask", lambda prompt, *a, **k: prompts.append(prompt) or {"jobs": []})
    db.save_job(job(min_years=1))
    db.save_job(job(company="Seven", url="https://x.com/7", min_years=7, hidden_reason="Wants 7+ years"))
    db.save_job(job(company="Boss", url="https://x.com/8", title="Senior Designer", hidden_reason="Too senior"))
    db.save_job(job(company="Scam", url="https://x.com/9", hidden_reason="Possible scam: x"))
    c = TestClient(app, base_url="http://127.0.0.1:8321")

    def tick(*levels):
        assert c.put("/api/settings", json={**Settings().model_dump(), "levels": levels}).status_code == 200
        return {j["company"]: j["off"] for j in c.get("/api/state").json()["jobs"]}
    assert tick("entry") == {"Acme Inc": None, "Seven": "Wants 7+ years", "Boss": "Too senior", "Scam": None}
    assert tick("mid") == {"Acme Inc": "Too junior", "Scam": None}  # the hidden ones are looked at again in the next search
    match.score([job()], PROFILE)
    assert "mid level, 5 to 10 years" in prompts[0] and "entry level" not in prompts[0]
    assert tick("entry") == {"Acme Inc": None, "Scam": None}


def test_titles_that_only_share_a_weak_word():
    want = ["Software Developer", "Satellite Operations Engineer", "Systems Engineer"]
    near = {x: match.closeness(x, want) for x in ("Web Developer", "Frontend Engineer", "Satellite Engineer", "Pharmacy Operations Manager", "Civil Engineer", "Business Developer")}
    assert min(near["Web Developer"], near["Frontend Engineer"], near["Satellite Engineer"]) > .6 > .3 > max(near["Pharmacy Operations Manager"], near["Civil Engineer"], near["Business Developer"])
    test = joblist.title_test(want)
    assert [bool(re.search(test, x)) for x in ("web developer", "operations manager", "satellite analyst")] == [True, False, True]
    assert "operation" in match.telling("Operations Manager") and "manager" not in match.telling("Operations Manager")


@pytest.mark.parametrize("title, off", [("Staff Data Scientist", True), ("Staff Full Stack Software Engineer", True), ("Member of Technical Staff, Data", True), ("Systems Engineer Stf - E4", True),
                                        ("Staff Accountant", False), ("Staffing Coordinator", False)])
def test_staff_titles_are_senior(title, off):
    assert (match.level_off(title, None, ["entry"]) == "Too senior") is off


def test_town_inside_a_longer_town_name():
    area = {"key": "k", "label": "Winter Garden, FL", "states": ["FL"], "towns": {"Winter Garden": 0, "Oakland": 3, "Orlando": 12}, "radius": 25, "lat": 28.56, "lon": -81.59}
    got = {x: geo.in_area(x, area) for x in ("OAKLAND PARK, FL", "Oakland, FL", "Oakland Park, FL; Oakland, FL", "Orlando, FL")}
    assert got == {"OAKLAND PARK, FL": False, "Oakland, FL": True, "Oakland Park, FL; Oakland, FL": True, "Orlando, FL": True}
    spot = {"lat": 28.56, "lon": -81.59}
    assert [joblist._near({**spot, "location": x}, [area]) for x in ("Chicago, Accenture Tower", "Chicago, IL", "Main office", "Florida")] == [False, False, True, True]


def test_the_same_opening_is_listed_once(monkeypatch):
    text = "We want someone kind who can plan campaigns, write clear copy, measure results, talk with partners, organise events, manage budgets, edit photos, build pages, answer questions, learn quickly, travel sometimes and report weekly."
    a = job(title="Data Engineer (Remote)", company="Lumen Technologies", location="Remote, OR", remote=1, description=text)
    same = [{**a, "url": f"https://x.com/{i}", "company": c, "title": "Data Engineer", "location": w} for i, (c, w) in enumerate((("Lumen", "OR"), ("Lumen Technologies", "Miami, FL")))]
    other = [{**a, "url": "https://x.com/5", "company": "Lumen Foods", "description": "Bake bread, clean ovens, " + " ".join(f"task{chr(97 + i)}{chr(98 + i)}" for i in range(24)) + " " + "alpha beta gamma delta epsilon zeta theta iota kappa lambda sigma omega apple pear plum grape melon lemon lime peach mango cherry fig kiwi"},
             {**a, "url": "https://x.com/6", "title": "Data Analyst"}]
    assert [j["url"] for j in pipeline.prepare([dict(j) for j in [a, *same, *other]], "boards")] == [a["url"], "https://x.com/5", "https://x.com/6"]
    db.save_job({**a, "fit": 60, "scored": "ai"})
    assert pipeline.prepare([dict(same[0])], "boards") == []  # already in the list
    db.save_job({**same[1], "fit": 70, "scored": "points"})
    pipeline.clean_up(PROFILE)
    assert [j["company"] for j in db.list_jobs()] == ["Lumen Technologies"] and db.list_jobs()[0]["scored"] == "ai"
    on_site = [job(company="Lumen", location=w, description=text) for w in ("Newark, NJ", "Austin, TX")]
    assert not match.twins(*on_site) and match.twins(on_site[0], {**on_site[0], "location": "07102, Newark, NJ, US"})
