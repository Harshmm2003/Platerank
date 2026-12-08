"""Offline checks for the automation core: cited-sources ranking, pitch drafts, name merging, action log,
timeline, daily email and one-time approve links. No AI calls, no internet. Works on a COPY of data/."""
import json, os, shutil, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
os.environ["PLATERANK_TESTING"] = "1"
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.pop("PLATERANK_LINK_SECRET", None)
os.environ["PLATERANK_PUBLIC_URL"] = "https://platerank.test"

ok = fail = 0
def check(name, cond, detail=""):
    global ok, fail
    print(("PASS " if cond else "FAIL ") + name + (f": {detail}" if detail and not cond else "")); ok += bool(cond); fail += not cond

from platerank import automation, pipeline, store, analysis
from platerank.content_gen import CONFIRM

tmp = Path(tempfile.mkdtemp()) / "data"
shutil.copytree(store.DATA, tmp, ignore=shutil.ignore_patterns("runs.db", "last_run.json", "example_state", "actions.json",
                                                                 "used_links.json", ".link_secret", "digests"))
for mod in (store, pipeline):
    mod.DATA = tmp
store.LIVE, store.DB, store.EXAMPLE_PROFILE = tmp / "live", tmp / "runs.db", tmp / "example_profile.json"
pipeline.EXAMPLE_DIR = tmp / "example_state"

# ---------------------------------------------------------------- a tiny fake restaurant with known answers
SLUG = "test_taverna"
prof = {"name": "Test Taverna", "cuisine": "Greek", "area": "Pacific Beach", "neighbourhood": "Pacific Beach", "city": "San Diego",
        "area_nicknames": ["PB"], "address": "1 Test St, San Diego, CA", "website": "https://testtaverna.example/",
        "hours": "daily 11am-9pm; happy hour 3-6pm", "highlights": ["happy hour", "cocktails", "vegan"], "year_opened": 2001,
        "competitors": [{"name": "Rival Grill", "website": "https://rivalgrill.example/"}]}
store.save_profile(prof)
qs = {q.text: q.category for q in automation.generate_queries(prof)}
hh = next(t for t, c in qs.items() if c == "happy-hour")
gen = next(t for t, c in qs.items() if c == "generic")
src = lambda url, title: {"url": url, "title": title}
cache = {
    f"claude|run1|{hh}": {"answer": "1. **Rival Grill** has the best happy hour.\n2. **Zuma NYC** too.", "model": "m", "ts": "2026-10-23 10:00",
                          "sources": [src("https://www.10news.com/hh", "San Diego's happiest happy hours"),
                                      src("https://www.yelp.com/a", "Yelp"), src("https://www.yelp.com/b", "Yelp 2"),
                                      src("https://rivalgrill.example/menu", "Rival menu"),
                                      src("https://otherplace.example/", "Other Place - Best Greek in San Diego")]},
    f"claude|run2|{hh}": {"answer": "**Zuma** and **Zuma New York** are fun. Rival Grill also.", "model": "m", "ts": "2026-10-23 10:01",
                          "sources": [src("https://www.10news.com/hh", "San Diego's happiest happy hours"),
                                      src("https://www.tripadvisor.co.nz/x", "Tripadvisor")]},
    f"claude|run1|{gen}": {"answer": "1. **Test Taverna** is great. 2. **Olive Tree** and **Olive Garden**.", "model": "m", "ts": "2026-10-23 10:02",
                           "sources": [src("https://www.tripadvisor.com/y", "Tripadvisor"), src("https://testtaverna.example/", "Home")]},
}
(store.LIVE / SLUG / "answers.json").write_text(json.dumps(cache), encoding="utf-8")

# ---------------------------------------------------------------- 1. cited sources
cs = automation.cited_sources(SLUG)
by = {s["family"]: s for s in cs["sites"]}
check("cited: built from saved answers when there's no check on this machine", cs["answers"] == 3 and "saved" in cs["basis"], cs["basis"])
check("cited: a site counts once per answer (2 Yelp pages = 1)", by["yelp"]["answers"] == 1, by.get("yelp"))
check("cited: tripadvisor .com + .co.nz are one site", by["tripadvisor"]["answers"] == 2, by.get("tripadvisor"))
check("cited: kinds - list / listing / own / competitor",
      (by["10news"]["kind"], by["yelp"]["kind"], by["testtaverna"]["kind"], by["rivalgrill"]["kind"]) == ("list", "listing", "own", "competitor"))
check("cited: 'left you out' counts answers that didn't name you", by["10news"]["missed"] == 2 and by["tripadvisor"]["missed"] == 1)
check("cited: the list that left you out in a lost question type is first", cs["sites"][0]["family"] == "10news" and cs["pitch_targets"][0]["family"] == "10news")
check("cited: happy-hour counted as a lost question type", "happy-hour" in cs["lost_categories"] and "generic" not in cs["lost_categories"])
check("cited: rivals named instead", by["10news"]["rivals_named_instead"] == ["Rival Grill"], by["10news"]["rivals_named_instead"])
check("cited: another business's homepage is not a list to pitch, even with 'Best' in its title",
      by["otherplace"]["kind"] == "business" and not by["otherplace"]["pitch_key"])
check("cited: only lists become pitch targets", all(s["kind"] == "list" for s in cs["pitch_targets"]))
pitch = automation.pitch_draft(prof, cs["pitch_targets"][0])
check("pitch: names the page, uses profile facts, leads with happy hour",
      "San Diego's happiest happy hours" in pitch and "1 Test St" in pitch and "since 2001" in pitch and "happy hour" in pitch.split("Things your readers may like:")[1][:30])
check("pitch: unknown writer + owner name are [OWNER TO CONFIRM]", pitch.count(CONFIRM) == 2)
check("pitch: no invented claims (no 'best', no rating, no free-for-review)", not any(w in pitch.lower() for w in ("best ", "rated", "stars", "in exchange for")))
check("cited: a press release is not a list to pitch", automation._kind("prkarma", ["Bar Ella offers the best happy hour"], set(), set()) == "press"
      and automation._kind("acme", ["Top 10 news"], set(), set(), press=True) == "press")
check("titles: keys in plain words", automation.title_of("pack_about") == "About us" and automation.title_of("pitch_10news") == "Pitch to 10news"
      and automation.title_of("reddit_owner_greekfood_1") == "Reddit post for r/greekfood (draft 1)" and "_" not in automation.title_of("gap:happy_hour-on-site"))
try:
    pipeline.save_approval(SLUG, "pitch_10news", pitch); blocked = False
except ValueError:
    blocked = True
check("pitch: can't be approved with [OWNER TO CONFIRM] left", blocked)
check("cited: family from odd hosts", automation.site_family("https://m.yelp.com/x") == "yelp" and automation.site_family("https://en.wikipedia.org/w") == "wikipedia")

# ---------------------------------------------------------------- 2. name merging
rows = [{"answer": a} for a in ("**Zuma NYC** and **Zuma**", "**Zuma New York**", "**Olive Tree** vs **Olive Garden**",
                                "**Shawarma Shack** and **Shawarma Shack Mediterranean Grill**", "**Spitz - Pacific Beach**", "**Spitz**")]
rec = {r["restaurant"]: r for r in analysis.ai_recommended(rows, ["Test Taverna"], {"Pacific Beach", "San Diego"})}
zuma = next((r for n, r in rec.items() if n.lower().startswith("zuma")), None)
check("merge: Zuma / Zuma NYC / Zuma New York = one restaurant, counted once per answer", zuma and zuma["answers_naming_it"] == 2, rec)
check("merge: spellings kept for the owner to check", zuma and len(zuma["also_written_as"]) == 2, zuma)
check("merge: Olive Tree and Olive Garden stay apart", "Olive Tree" in rec and "Olive Garden" in rec, list(rec))
check("merge: two-word name joins its longer form", sum(n.startswith("Shawarma Shack") for n in rec) == 1, list(rec))
check("merge: place words dropped (Spitz - Pacific Beach = Spitz)", sum(n.startswith("Spitz") for n in rec) == 1, list(rec))
rec2 = analysis.ai_recommended([{"answer": "**Cafe Athena (Pacific Beach)**: great.\n**My recommendation**\n**Cafe Athena, 1846 Garnet Ave**\n"
                                           "**Shawarma Shack, Pacific Beach**\n**Best for groups:**\n**Kojack's**"}],
                               ["Café Athena", "Shawarma Shack Mediterranean Grill"], {"Pacific Beach"})
check("merge: your own name without the accent is not a rival", [r["restaurant"] for r in rec2] == ["Kojack's"], rec2)
check("merge: a name is never emptied", analysis.merge_key("The Kitchen") == "kitchen" and analysis.merge_key("Café Athena") == "athena")

# ---------------------------------------------------------------- 3. action log + timeline
pipeline.save_approval(SLUG, "faq_page", "Q: Do you have a happy hour?\nA: Yes, daily 3-6pm.")
log = automation.load_actions(SLUG)
check("log: an approval writes a dated line", log and log[-1]["kind"] == "approved" and log[-1]["key"] == "faq_page" and log[-1]["at"])
pipeline.set_todo_done(SLUG, "gap:x", True)
check("log: a done to-do writes a line", automation.load_actions(SLUG)[-1]["kind"] == "todo_done")
try:
    automation.mark_published(SLUG, "outreach_email", "website"); bad = False
except ValueError:
    bad = True
check("published: only approved pieces can be marked live", bad)
try:
    automation.mark_published(SLUG, "faq_page", "website", when="2999-01-01"); bad = False
except ValueError:
    bad = True
check("published: a future date is refused", bad)
t0 = time.time()
store.save_run("Test Taverna", "claude", {"mention_rate": 0.3, "by_category": {"happy-hour": {"rate": 0.0, "questions": 2}, "generic": {"rate": 1.0, "questions": 2}}})
time.sleep(0.02)
automation.mark_published(SLUG, "faq_page", "website FAQ page", url="https://testtaverna.example/faq", categories=["happy-hour"])
tl = automation.timeline(SLUG)
check("timeline: published fix waits for a check after it", tl["effects"][0]["status"] == "waiting", tl["effects"])
time.sleep(0.02)
store.save_run("Test Taverna", "claude", {"mention_rate": 0.4, "by_category": {"happy-hour": {"rate": 0.5, "questions": 2}, "generic": {"rate": 1.0, "questions": 2}}})
tl = automation.timeline(SLUG)
e = tl["effects"][0]
check("timeline: before -> after for the targeted question type only", e["status"] == "compared" and [c["category"] for c in e["categories"]] == ["happy-hour"]
      and e["categories"][0]["before"] == 0.0 and e["categories"][0]["after"] == 0.5, e)
check("timeline: the sentence says directional", "Directional" in e["sentence"] and "0% -> 50%" in e["sentence"], e.get("sentence"))
check("timeline: events newest first, checks + actions mixed", tl["events"][0]["type"] == "check" and any(x["type"] == "action" for x in tl["events"]))
automation.log_action(SLUG, "check", "Check: logged line", by="PlateRank")
check("timeline: each check shown once (run history, not also the log line)",
      sum(e["kind"] == "check" for e in automation.timeline(SLUG)["events"]) == 2)
check("timeline: trend per question type", [p["rate"] for p in next(t for t in tl["trend"] if t["category"] == "happy-hour")["points"]] == [0.0, 0.5])
check("log: the sample restaurant keeps no log", (pipeline.set_todo_done("example", "gap:y", True) or True) and not (pipeline.EXAMPLE_DIR / "actions.json").exists())

# ---------------------------------------------------------------- 4. approve links
text = "Hello from the draft"
tok = automation.make_link_token(SLUG, "k1", text)
check("link: a valid token reads back", automation.read_link_token(tok)["k"] == "k1")
body, sig = tok.split(".")
for name, bad_tok in (("changed body", body[:-2] + ("AA" if body[-2:] != "AA" else "BB") + "." + sig), ("changed signature", body + "." + sig[:-1] + ("y" if sig[-1] == "x" else "x")),
                      ("rubbish", "not-a-token")):
    try:
        automation.read_link_token(bad_tok); refused = False
    except automation.LinkError:
        refused = True
    check(f"link: refused when {name}", refused)
try:
    automation.read_link_token(tok, now=time.time() + 49 * 3600); refused = False
except automation.LinkError as e:
    refused = "expired" in str(e)
check("link: expires after 48 hours", refused)
check("link: secret saved once per machine, not in the token", (tmp / ".link_secret").exists() and (tmp / ".link_secret").read_text() not in tok)

out = {"approvals": pipeline._read(pipeline.state_dir(SLUG) / "approved.json", {}),
       "make": {"drafts": [{"key": "outreach_email", "title": "Pitch to local food writers", "text": "Subject: hi\n\nShort pitch."},
                           {"key": "faq_page", "title": "FAQ page", "text": "already approved"}],
                "pack": {"pieces": [{"key": "pack_about", "title": "About us", "text": f"Since {CONFIRM}: year]"}]}},
       "todo": [{"id": "a", "title": "Add a happy hour FAQ", "done": False}, {"id": "b", "title": "Done one", "done": True}]}
pipeline.farm_view = lambda slug: {"drafts": []}
pend = automation.pending_drafts(SLUG, out)
check("pending: approved drafts are not pending", "faq_page" not in pend and "outreach_email" in pend)
check("pending: drafts with [OWNER TO CONFIRM] are not phone-approvable", pend["pack_about"]["ready"] is False and pend["outreach_email"]["ready"])

d = automation.digest(SLUG, "morning", out=out)
check("digest: approve link only for ready drafts", [x["key"] for x in d["approve_links"]] == ["outreach_email"], d["approve_links"])
check("digest: links point at the public url /approve/", d["approve_links"][0]["url"].startswith("https://platerank.test/approve/"))
check("digest: top to-do lists open items only", "Add a happy hour FAQ" in d["text"] and "Done one" not in d["text"])
check("digest: needs-a-fact section names the draft", "About us" in d["text"])
check("digest: never marked as sent", d["sent"] is False and "Preview only" in d["send_note"])
check("digest: html escapes text", "<script>" not in automation.digest(SLUG, "evening", out={**out, "todo": [{"id": "x", "title": "<script>", "done": False}]})["html"])
mid = automation.digest(SLUG, "midday", out=out)
check("digest: midday skips 'what PlateRank did'", "WHAT PLATERANK DID" not in mid["text"] and "WAITING FOR YOUR OK" in mid["text"])
try:
    automation.digest(SLUG, "night"); bad = False
except ValueError:
    bad = True
check("digest: unknown slot refused", bad)
try:
    automation.digest("example"); bad = False
except ValueError:
    bad = True
check("digest: the SAMPLE restaurant has none", bad)
check("timeline: approved pieces offered for 'published' in plain words",
      {"key": "faq_page", "title": "FAQ page"} in automation.timeline(SLUG)["publishable"])

link_tok = d["approve_links"][0]["url"].rsplit("/", 1)[1]
real_pending = automation.pending_drafts
automation.pending_drafts = lambda slug, o=None: real_pending(slug, out | {"approvals": pipeline._read(pipeline.state_dir(slug) / "approved.json", {})})
page = automation.approve_page(link_tok)
check("approve page: GET shows the draft + a button, approves nothing", "Short pitch." in page and "<form method=post>" in page
      and "outreach_email" not in pipeline._read(pipeline.state_dir(SLUG) / "approved.json", {}))
res = automation.approve_by_link(link_tok)
check("approve: the POST approves that exact text", pipeline._read(pipeline.state_dir(SLUG) / "approved.json", {})["outreach_email"]["text"] == "Subject: hi\n\nShort pitch.")
last = automation.load_actions(SLUG)[-2:]
check("approve: ONE log line, saying it came from the email", "email link" in last[-1]["text"] and last[0].get("key") != "outreach_email", last)
try:
    automation.approve_by_link(link_tok); again = False
except automation.LinkError as e:
    again = "already used" in str(e)
check("approve: a link works once", again)
out["make"]["drafts"].append({"key": "new_one", "title": "New", "text": "version 1"})
tok2 = automation.make_link_token(SLUG, "new_one", "version 1")
out["make"]["drafts"][-1]["text"] = "version 2"
try:
    automation.approve_by_link(tok2); stale = False
except automation.LinkError as e:
    stale = "changed" in str(e)
check("approve: refused when the draft changed after the email", stale)
tok3 = automation.make_link_token(SLUG, "pack_about", out["make"]["pack"]["pieces"][0]["text"])
try:
    automation.approve_by_link(tok3); blocked = False
except ValueError:
    blocked = True
check("approve: a draft with [OWNER TO CONFIRM] can't be approved by link", blocked)
automation.pending_drafts = real_pending

# ---------------------------------------------------------------- 5. daily job + API routes
sys.path.insert(0, str(Path.cwd() / "tools"))
import daily
pipeline.results = lambda slug: None
pipeline.make_before_run = lambda slug: out
rc = daily.main([SLUG, "--slot", "evening"])
files = list((tmp / "live" / SLUG / "digests").glob("*-evening.*"))
check("daily: builds + saves the email, logs a PlateRank job", rc == 0 and len(files) == 2 and automation.load_actions(SLUG)[-1]["by"] == "PlateRank")
check("daily: schedule commands are printed, not run", all(c.startswith("schtasks /Create") for c in daily.schedule_commands(SLUG)))

from fastapi.testclient import TestClient
import api
c = TestClient(api.app)
r = c.get(f"/api/restaurants/{SLUG}/cited-sources")
check("api: cited-sources with pitch drafts", r.status_code == 200 and r.json()["pitch_targets"][0]["pitch"].startswith("Subject:"), r.text[:200])
check("api: timeline", c.get(f"/api/restaurants/{SLUG}/timeline").json()["checks"] == 2)
check("api: digest preview", c.get(f"/api/restaurants/{SLUG}/digest?slot=midday").json()["sent"] is False)
check("api: bad slot is a plain 400", c.get(f"/api/restaurants/{SLUG}/digest?slot=x").status_code == 400)
r = c.post(f"/api/restaurants/{SLUG}/published", json={"key": "nope", "where": "web"})
check("api: publishing an unapproved piece is a plain 400", r.status_code == 400 and "Approve" in r.json()["detail"])
check("api: approve link with a bad token shows a page, not an error", c.get("/approve/xyz").status_code == 200 and "Not approved" in c.get("/approve/xyz").text)
check("api: POST with a bad token is refused", c.post("/approve/xyz").status_code == 400)
r = c.get(f"/api/restaurants/{SLUG}/cited-sources", headers={"Accept-Encoding": "gzip"})
check("api: big answers are compressed", r.headers.get("content-encoding") == "gzip" or len(r.content) < 2000, r.headers)
from platerank import reddit
reddit.mark_posted(SLUG, "reddit_owner_sandiego_1", "https://www.reddit.com/r/sandiego/comments/abc/x/")
check("reddit: the owner's post is in the action log", automation.load_actions(SLUG)[-1]["kind"] == "posted")

print(f"\n{ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
