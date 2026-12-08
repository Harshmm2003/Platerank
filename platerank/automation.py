"""Automation core - the free, offline parts of "automate everything" (steps 2, 3, 4, 7 and 9 of the plan).

1. Lists AI reads  - which websites the AI answers cited, ranked; list/guide pages become pitch drafts
                     (the owner approves and sends them from his own email - nothing is sent from here).
2. Action log      - one dated line for everything the owner or PlateRank did (approved, published, posted,
                     check, job). Kept in data/live/<slug>/actions.json.
3. Timeline        - action log next to the checks, plus "after X, question type Y went a -> b" (directional).
4. Daily digest    - the 7:30am / 1:30pm / 6:30pm email, built from the to-do list and the log.
                     Built and previewed only; SENDING needs a hosted app + an email account (not done here).
5. Approve links   - signed, one-time, expiring links. Opening one shows the draft; approving needs a
                     button press (email scanners open links on their own, so a plain open never approves).

All of it is deterministic code over saved data: no AI calls, no web calls, nothing published.
"""
import base64, hashlib, hmac, json, os, re, secrets, time
from collections import Counter, defaultdict
from html import escape
from urllib.parse import urlparse

from . import pipeline
from .discovery import _rank_of, FAILED
from .queries import generate_queries

# ------------------------------------------------------------------ small helpers
def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def _when(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def _pct(x) -> str:
    return "-" if x is None else f"{round(x * 100)}%"


# ================================================================== 1. action + job log
ACTION_KINDS = {"approved", "unapproved", "published", "posted", "check", "job", "todo_done", "digest", "pitch_sent"}


def _log_path(slug: str):
    return pipeline.state_dir(slug) / "actions.json"


def load_actions(slug: str) -> list[dict]:
    return pipeline._read(_log_path(slug), [])


def log_action(slug: str, kind: str, text: str, key: str | None = None, by: str = "owner",
               categories: list[str] | None = None, url: str | None = None, ts: float | None = None) -> dict:
    """Append one dated line. by = "owner" (he did it) or "PlateRank" (the tool did it on its own)."""
    if kind not in ACTION_KINDS:
        raise ValueError(f"Unknown action kind: {kind}")
    ts = time.time() if ts is None else ts
    rec = {"ts": ts, "at": _when(ts), "kind": kind, "text": text.strip(), "by": by}
    if key:
        rec["key"] = key
    if categories:
        rec["categories"] = sorted(set(categories))
    if url:
        rec["url"] = url
    data = load_actions(slug)
    data.append(rec)
    pipeline._write(_log_path(slug), data)
    return rec


def mark_published(slug: str, key: str, where: str, url: str | None = None, categories: list[str] | None = None,
                   when: str | None = None) -> dict:
    """The owner says an approved piece is LIVE now (e.g. FAQ on the website). This - not the approval -
    is what cause and effect is measured from. Only approved pieces can be marked published."""
    approvals = pipeline._read(pipeline.state_dir(slug) / "approved.json", {})
    if key not in approvals:
        raise ValueError("Approve this piece first - only approved pieces can be marked as published.")
    where = (where or "").strip()
    if not where:
        raise ValueError("Say where it was published (for example: website FAQ page, Google Business Profile).")
    if url and not re.match(r"^https?://", url.strip()):
        raise ValueError("The link should start with http:// or https://")
    ts = time.time()
    if when:
        try:
            ts = time.mktime(time.strptime(when.strip(), "%Y-%m-%d"))
        except ValueError:
            raise ValueError("Use the date format YYYY-MM-DD, e.g. 2026-11-21.")
        if ts > time.time() + 86400:
            raise ValueError("That date is in the future.")
    return log_action(slug, "published", f"{title_of(key)} published - {where}", key=key,
                      categories=categories, url=(url or "").strip() or None, ts=ts)


def title_of(key: str) -> str:
    """A draft key in plain words, for the log and the screens ('pack_about' -> 'About us')."""
    named = {"faq_page": "FAQ page", "outreach_email": "Pitch to local food writers", **pipeline.PACK_TITLES}
    if key in named:
        return named[key]
    if key.startswith("pitch_"):
        return f"Pitch to {key[6:]}"
    m = re.match(r"reddit_owner_([a-z0-9_]+?)_(\d+)$", key, re.I)
    if m:
        return f"Reddit post for r/{m.group(1)} (draft {m.group(2)})"
    if key.startswith("reddit_"):
        return "Reddit draft"
    if key.startswith("outreach"):
        return "Message to a creator"
    if key.startswith(("gap:", "site:", "bv:", "hk:", "cr:", "rd:")):   # to-do ids
        return key.split(":", 1)[1].replace("_", " ").replace("-", " ").strip().capitalize()
    return key.replace("_", " ").strip().capitalize()


# ================================================================== 2. lists AI reads (cited sources)
# Site families: the same company on several domains counts once (tripadvisor.com / .co.nz / .ca).
LISTING_SITES = {"yelp", "tripadvisor", "opentable", "yellowpages", "mapquest", "google", "apple", "foursquare",
                 "zomato", "resy", "tock", "sandiegorestaurants", "restaurantji", "menupix", "allmenus", "themenupage"}
DELIVERY_SITES = {"ubereats", "postmates", "doordash", "grubhub", "seamless", "ezcater", "toasttab", "slicelife"}
SOCIAL_SITES = {"reddit", "youtube", "tiktok", "instagram", "facebook", "x", "twitter", "pinterest"}
REFERENCE_SITES = {"wikipedia"}
PRESS_SITES = {"prnewswire", "businesswire", "prweb", "globenewswire", "einpresswire", "prkarma", "accesswire", "newswire"}
_LIST_WORDS = re.compile(r"\b(best|top|\d{1,3}|guide|where to|spots|favou?rites|happiest|roundup|must[- ]try|"
                         r"places to|options|restaurants in|bars in|ideas)\b", re.I)
KIND_LABEL = {"list": "List or guide (pitch the writer)", "listing": "Review / listing site (complete your page)",
              "delivery": "Delivery app (keep your menu current)", "social": "Social / community (Data farming tab)",
              "reference": "Reference (Wikipedia)", "own": "Your own website", "competitor": "A competitor's website", "business": "Another business's own website",
              "press": "Press release (not a list)",
              "other": "Other website"}


def site_family(url: str) -> str:
    host = urlparse(url or "").netloc.lower().split(":")[0]
    host = re.sub(r"^(www\d?|m|en|old|new)\.", "", host)
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net") and len(parts[-1]) == 2:
        return parts[-3]          # tripadvisor.co.nz -> tripadvisor
    return parts[-2] if len(parts) >= 2 else host


def _kind(family: str, titles: list[str], own: set[str], rivals: set[str], home: bool = False, press: bool = False) -> str:
    if family in own:
        return "own"
    if family in rivals:
        return "competitor"
    for kind, fams in (("listing", LISTING_SITES), ("delivery", DELIVERY_SITES), ("social", SOCIAL_SITES),
                       ("reference", REFERENCE_SITES)):
        if family in fams:
            return kind
    if press or family in PRESS_SITES:
        return "press"       # a business's announcement on a newswire - nobody to pitch
    if home:
        return "business"    # the AI cited a homepage: another restaurant's (or business's) own site, not a list
    return "list" if any(_LIST_WORDS.search(t or "") for t in titles) else "other"


def answer_rows(slug: str) -> tuple[list[dict], str]:
    """The answers to look at: the latest full check if this machine has one, otherwise every saved real answer
    (answers.json) re-matched by code. Returns (rows, label). FAILED rows are dropped."""
    profile = pipeline.get_profile(slug)
    last = pipeline._read(pipeline.state_dir(slug) / "last_run.json", None)
    if last and last.get("rows"):
        rows = [r for r in last["rows"] if r.get("status") != FAILED]
        return rows, f"latest check ({last['meta'].get('when', '')}, {len(rows)} answers)"
    if slug == pipeline.EXAMPLE_SLUG or profile is None:
        return [], "no saved answers"
    cache = pipeline._read(pipeline.restaurant_dir(profile["name"]) / "answers.json", {})
    cats = {q.text: q.category for q in generate_queries(profile)}
    names, aliases = pipeline.names_of(profile), pipeline.aliases_of(profile)
    rows = []
    for key, v in cache.items():
        platform, run, query = key.split("|", 2)
        if not v.get("answer"):
            continue
        rows.append({"query": query, "category": cats.get(query, "other"), "platform": platform, "run": run,
                     "answer": v["answer"], "sources": v.get("sources") or [], "when": v.get("ts", ""),
                     **_rank_of(profile["name"], v["answer"], names, aliases)})
    return rows, f"all saved real answers ({len(rows)})"


def cited_sources(slug: str, top: int = 25) -> dict:
    """Websites the AI relied on, ranked. Counted once per answer (an answer citing 4 Yelp pages = 1).
    'missed' = answers that cited the site but did NOT name the restaurant - the lists to get onto."""
    profile = pipeline.get_profile(slug)
    if profile is None:
        raise ValueError("Unknown restaurant")
    rows, label = answer_rows(slug)
    own = {site_family(profile.get("website") or "")} - {""}
    rivals = {site_family(c.get("website") or "") for c in profile.get("competitors", [])} - {""}
    cat_total, cat_hit = Counter(r["category"] for r in rows), Counter(r["category"] for r in rows if r["mentioned"])
    lost = sorted(c for c in cat_total if cat_hit[c] / cat_total[c] < 0.34)
    fam = defaultdict(lambda: {"answers": 0, "missed": 0, "missed_lost": 0, "categories": Counter(), "pages": {},
                               "domains": Counter(), "rivals_named": Counter()})
    for r in rows:
        seen_pages, seen_sites = set(), set()     # count each page and each site once per answer
        for s in r.get("sources") or []:
            url = s.get("url") or ""
            f = site_family(url)
            if not f:
                continue
            d = fam[f]
            page = d["pages"].setdefault(url, {"url": url, "title": (s.get("title") or "").replace("%27", "'"), "answers": 0})
            if url not in seen_pages:
                seen_pages.add(url)
                page["answers"] += 1
            if f in seen_sites:
                continue
            seen_sites.add(f)
            d["answers"] += 1
            d["domains"][pipeline._domain(url)] += 1
            d["categories"][r["category"]] += 1
            if not r["mentioned"]:
                d["missed"] += 1
                d["missed_lost"] += r["category"] in lost
                d["rivals_named"].update(n for n in r.get("ordered_mentions", []) if n != profile["name"])
    out = []
    for f, d in fam.items():
        pages = sorted(d["pages"].values(), key=lambda p: -p["answers"])
        kind = _kind(f, [p["title"] for p in pages], own, rivals, any(urlparse(p["url"]).path in ("", "/") for p in pages),
                     any(dom.startswith(("newsroom.", "press.")) for dom in d["domains"]))
        out.append({"site": d["domains"].most_common(1)[0][0], "family": f, "kind": kind, "kind_label": KIND_LABEL[kind],
                    "answers": d["answers"], "missed": d["missed"], "missed_in_lost": d["missed_lost"],
                    "categories": [c for c, _ in d["categories"].most_common()],
                    "rivals_named_instead": [n for n, _ in d["rivals_named"].most_common(3)],
                    "pages": pages[:4], "pitch_key": f"pitch_{f}" if kind == "list" else None})
    # most useful first: lists that left you out in question types you're losing, then reach
    out.sort(key=lambda x: (-(x["kind"] == "list") * x["missed_in_lost"], -x["missed"], -x["answers"], x["site"]))
    pitch = [x for x in out if x["kind"] == "list" and x["missed"]]
    return {"basis": label, "answers": len(rows), "lost_categories": lost, "sites": out[:top],
            "pitch_targets": pitch[:10], "counted": len(out),
            "note": "Counted once per answer. 'Left you out' = the AI used this site in an answer that didn't name you. "
                    "Pages are what the AI cited, not checked by PlateRank - open each one before pitching."}


def pitch_draft(profile: dict, site: dict) -> str:
    """A short pitch to the writer of a list the AI reads. Only profile facts; the writer's name and anything we
    don't hold are [OWNER TO CONFIRM] - the owner fills them in, approves, and sends it from his own email."""
    from .content_gen import CONFIRM
    name, cuisine, area = profile["name"], profile["cuisine"], profile["area"]
    page = (site.get("pages") or [{}])[0]
    title = page.get("title") or site["site"]
    hl = [h for h in profile.get("highlights") or [] if h.strip()]
    cats = set(site.get("categories") or [])
    # lead with the highlights that match the question types this list was cited for
    lead_words = {"happy-hour": ("happy hour",), "drinks": ("cocktail", "bar", "wine", "beer"),
                  "dietary": ("gluten", "vegan", "vegetarian"), "events": ("private", "cater", "group", "event"),
                  "group": ("group", "private"), "date-night": ("cocktail", "wine")}
    lead = [h for h in hl if any(w in h.lower() for c in cats for w in lead_words.get(c, ()))] or hl
    facts = []
    if profile.get("address"):
        facts.append(f"We're at {profile['address']}.")
    if profile.get("year_opened"):
        facts.append(f"We've been open since {profile['year_opened']}.")
    if profile.get("hours"):
        facts.append(f"Hours: {profile['hours']}.")
    if lead:
        facts.append("Things your readers may like: " + ", ".join(lead[:4]) + ".")
    return (f"Subject: {cuisine} in {area} for \"{title[:70]}\"\n\n"
            f"Hi {CONFIRM}: writer's name]{chr(10)}\n"
            f"I run {name}, a {cuisine} restaurant in {area}. I read \"{title}\" ({page.get('url', site['site'])}) "
            f"and wondered if we could be considered next time you update it.\n\n"
            + " ".join(facts) + "\n\n"
            f"You'd be welcome to come in as our guest to try it first - no strings attached, and of course "
            f"you decide what to write.\n\n"
            f"Thanks,\n{CONFIRM}: your name], {name}\n{profile.get('website') or ''}").strip()


# ================================================================== 3. timeline: actions next to checks
def _checks(slug: str) -> list[dict]:
    profile = pipeline.get_profile(slug)
    if slug == pipeline.EXAMPLE_SLUG or profile is None:
        return []
    out = []
    for r in pipeline.load_runs(profile["name"]):
        cats = r.get("by_category") or {}
        out.append({"ts": r["ts"], "at": _when(r["ts"]), "partial": bool(r.get("partial")), "note": r.get("note"),
                    "mention_rate": r.get("mention_rate"), "by_category": cats,
                    "platforms": sorted(r.get("platforms") or r["platform"].split("+"))})
    return out


def timeline(slug: str) -> dict:
    """Every action and every check, newest first, plus a directional before/after per published action:
    the rate of each question type in the last check BEFORE it vs the latest check AFTER it."""
    actions, checks = load_actions(slug), _checks(slug)
    # checks come from the run history (it has the numbers); their log lines only feed the daily email
    events = ([{**a, "type": "action"} for a in actions if a["kind"] != "check"] +
              [{"ts": c["ts"], "at": c["at"], "type": "check", "kind": "check",
                "text": (f"{'Partial re-check' if c['partial'] else 'Check'}: AI named you in {_pct(c['mention_rate'])} of answers"
                         if not c["partial"] else "Partial re-check: " + ", ".join(
                             f"{k} {_pct(v.get('rate'))}" for k, v in sorted(c["by_category"].items()))),
                "by": "PlateRank"} for c in checks])
    events.sort(key=lambda e: -e["ts"])
    effects = []
    for a in [a for a in actions if a["kind"] == "published"]:
        before = [c for c in checks if c["ts"] < a["ts"]]
        after = [c for c in checks if c["ts"] > a["ts"]]
        if not before or not after:
            effects.append({"action": a["text"], "at": a["at"], "status": "waiting",
                            "note": "Needs a check before and a check after this date to compare." if not before
                            else "Run a re-check to see what changed after this."})
            continue
        b, l = before[-1], after[-1]
        cats = a.get("categories") or sorted(set(b["by_category"]) & set(l["by_category"]))
        rows = [{"category": c, "before": b["by_category"].get(c, {}).get("rate"), "after": l["by_category"].get(c, {}).get("rate"),
                 "questions": l["by_category"].get(c, {}).get("questions")}
                for c in cats if c in b["by_category"] and c in l["by_category"]]
        changed = [x for x in rows if x["before"] != x["after"]]
        effects.append({"action": a["text"], "at": a["at"], "status": "compared", "before_check": b["at"], "after_check": l["at"],
                        "categories": rows,
                        "sentence": (f"After \"{a['text']}\" ({a['at'][:10]}): " +
                                     ("; ".join(f"{x['category']} {_pct(x['before'])} -> {_pct(x['after'])}" for x in (changed or rows)[:4])
                                      if rows else "no shared question types to compare") +
                                     ". Directional - AI answers vary, and other things changed too.")})
    approved = pipeline._read(pipeline.state_dir(slug) / "approved.json", {})
    return {"events": events[:200], "effects": effects, "checks": len(checks),
            "actions": sum(a["kind"] != "check" for a in actions),
            "publishable": [{"key": k, "title": title_of(k)} for k in approved],
            "trend": trend(checks)}


def trend(checks: list[dict]) -> list[dict]:
    """Per question type: its rate at each check (full and partial), oldest first - for the trend chart."""
    series = defaultdict(list)
    for c in checks:
        for cat, v in c["by_category"].items():
            series[cat].append({"at": c["at"], "rate": v.get("rate"), "questions": v.get("questions"), "partial": c["partial"]})
    return [{"category": k, "points": v} for k, v in sorted(series.items())]


# ================================================================== 4. one-time approve links
LINK_HOURS = 48


def _secret() -> bytes:
    """PLATERANK_LINK_SECRET from .env, else a random one saved once per machine (git-ignored). Never printed."""
    env = (os.getenv("PLATERANK_LINK_SECRET") or "").strip()
    if env:
        return env.encode()
    path = pipeline.DATA / ".link_secret"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip().encode()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def text_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]


def make_link_token(slug: str, key: str, text: str, hours: float = LINK_HOURS, now: float | None = None) -> str:
    """Signed token for ONE draft as it reads now. If the draft changes, the old link stops working."""
    now = time.time() if now is None else now
    body = _b64(json.dumps({"s": slug, "k": key, "h": text_hash(text), "e": int(now + hours * 3600),
                            "n": secrets.token_hex(6)}, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest()[:18])
    return f"{body}.{sig}"


class LinkError(ValueError):
    pass


def read_link_token(token: str, now: float | None = None) -> dict:
    try:
        body, sig = token.split(".", 1)
        good = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest()[:18])
        if not hmac.compare_digest(sig, good):
            raise LinkError("This approve link isn't valid. Open PlateRank to approve instead.")
        data = json.loads(_unb64(body))
    except LinkError:
        raise
    except Exception:
        raise LinkError("This approve link isn't valid. Open PlateRank to approve instead.")
    if (time.time() if now is None else now) > data["e"]:
        raise LinkError("This approve link has expired (they last 48 hours). Today's email has a fresh one.")
    if data["n"] in pipeline._read(pipeline.state_dir(data["s"]) / "used_links.json", {}):
        raise LinkError("This approve link was already used - each link works once.")
    return data


def pending_drafts(slug: str, out: dict | None = None) -> dict:
    """Drafts waiting for the owner's OK, by key -> {title, text, where, ready}. ready = no [OWNER TO CONFIRM]
    left, so it can be approved from a phone; the others need his facts first, in the app."""
    from .content_gen import CONFIRM
    out = out or pipeline.results(slug) or pipeline.make_before_run(slug) or {}
    approvals = out.get("approvals") or pipeline._read(pipeline.state_dir(slug) / "approved.json", {})
    found = {}
    make = out.get("make") or {}
    for p in (make.get("pack") or {}).get("pieces", []):
        if p.get("text"):
            found[p["key"]] = {"title": p.get("title") or title_of(p["key"]), "text": p["text"], "where": "Website"}
    for d in make.get("drafts", []):
        found[d["key"]] = {"title": d["title"], "text": d["text"], "where": "Website" if d["key"] == "faq_page" else "Email"}
    if slug != pipeline.EXAMPLE_SLUG:
        for d in (pipeline.farm_view(slug).get("drafts") or []):
            if d.get("text"):
                found[d["key"]] = {"title": f"Reddit {d.get('type', 'post')} for r/{d.get('subreddit')}", "text": d["text"],
                                   "where": "Reddit (you post it)"}
    return {k: {**v, "key": k, "ready": CONFIRM not in v["text"]} for k, v in found.items() if k not in approvals}


def _linked_draft(token: str, now: float | None = None) -> tuple[dict, dict]:
    """(token data, draft) - only while the draft is still pending and reads exactly as it did in the email."""
    data = read_link_token(token, now)
    draft = pending_drafts(data["s"]).get(data["k"])
    if draft is None:
        raise LinkError("Nothing to approve - this draft was already approved or no longer exists.")
    if text_hash(draft["text"]) != data["h"]:
        raise LinkError("This draft changed after the email was sent. Open PlateRank to read the new version first.")
    return data, draft


def approve_by_link(token: str, now: float | None = None) -> dict:
    """The owner pressed Approve on the page an email link opened."""
    data, draft = _linked_draft(token, now)
    slug, key = data["s"], data["k"]
    pipeline.save_approval(slug, key, draft["text"], via="the email link")   # refuses [OWNER TO CONFIRM] drafts
    used_path = pipeline.state_dir(slug) / "used_links.json"
    used = pipeline._read(used_path, {})
    used[data["n"]] = _now()
    pipeline._write(used_path, used)
    return {"slug": slug, "key": key, "title": draft["title"]}


# ================================================================== 5. daily digest (built, not sent)
SLOTS = {"morning": ("7:30am", "Good morning"), "midday": ("1:30pm", "Midday check-in"), "evening": ("6:30pm", "End of day")}


def public_url() -> str:
    return (os.getenv("PLATERANK_PUBLIC_URL") or "http://127.0.0.1:8000").rstrip("/")


def digest(slug: str, slot: str = "morning", now: float | None = None, out: dict | None = None) -> dict:
    """One of the three daily emails as {subject, text, html, approve_links}. Morning = full list; midday = only
    what waits for an OK; evening = what happened today. Nothing is sent - see the module note."""
    if slot not in SLOTS:
        raise ValueError("slot must be morning, midday or evening")
    profile = pipeline.get_profile(slug)
    if profile is None:
        raise ValueError("Unknown restaurant")
    if slug == pipeline.EXAMPLE_SLUG:
        raise ValueError("The sample restaurant has no daily email - open one of your own restaurants.")
    now = time.time() if now is None else now
    out = out or pipeline.results(slug) or pipeline.make_before_run(slug) or {}
    name, (clock, hello) = profile["name"], SLOTS[slot]
    todo = [t for t in out.get("todo") or [] if not t.get("done")]
    drafts = pending_drafts(slug, out)
    ready = [d for d in drafts.values() if d["ready"]][:5]
    needs_facts = [d for d in drafts.values() if not d["ready"]]
    since = now - (86400 if slot == "morning" else 6 * 3600)
    recent = [a for a in load_actions(slug) if a["ts"] >= since and a["kind"] != "digest"]
    did = [a for a in recent if a["by"] == "PlateRank"]
    you = [a for a in recent if a["by"] == "owner"]
    cmp = pipeline.improvement(slug) if slug != pipeline.EXAMPLE_SLUG else {}
    base = public_url()
    links = []
    for d in ready:
        tok = make_link_token(slug, d["key"], d["text"], now=now)
        links.append({"key": d["key"], "title": d["title"], "where": d["where"], "url": f"{base}/approve/{tok}"})

    sections = []   # (heading, [lines], [links])
    if slot in ("morning", "evening") and cmp.get("comparable"):
        sections.append(("Where you stand", [f"AI named {name} in {_pct(cmp['latest']['mention_rate'])} of answers at the "
                                             f"latest check ({cmp['latest']['when'][:10]}), {_pct(cmp['first']['mention_rate'])} at the first. "
                                             "Directional - answers vary."], []))
    if slot == "morning" and todo:
        sections.append(("Today's top 3", [f"{i + 1}. {t['title']}" for i, t in enumerate(todo[:3])], []))
    if links:
        sections.append(("Waiting for your OK", [], links))
    if needs_facts and slot != "evening":
        sections.append(("Needs a fact from you first (open PlateRank)",
                         [f"- {d['title']}" for d in needs_facts[:4]] + ([f"...and {len(needs_facts) - 4} more"] if len(needs_facts) > 4 else []), []))
    if slot != "midday":
        sections.append(("What PlateRank did" + (" today" if slot == "evening" else " since yesterday"),
                         [f"- {a['at'][11:]} {a['text']}" for a in did[-6:]] or ["- Nothing ran on its own yet (no scheduled checks set up)."], []))
    if slot == "evening" and you:
        sections.append(("What you did today", [f"- {a['text']}" for a in you[-6:]], []))
    if not any(s[1] or s[2] for s in sections):
        sections.append(("All clear", ["Nothing is waiting for you right now."], []))

    n = len(links)
    subject = f"PlateRank {clock} - {name}: " + (f"{n} thing{'s' if n != 1 else ''} to approve" if n else
                                                 f"{len(todo)} to-do" if todo else "all clear")
    footer = ("Approve links work once and expire after 48 hours. Each one opens the draft first - nothing is approved "
              "until you press the button, and nothing is ever posted for you.")
    text = [f"{hello} - {name}", ""]
    for h, lines, lk in sections:
        text += [h.upper()] + lines + [f"- {x['title']} ({x['where']}): {x['url']}" for x in lk] + [""]
    text += [footer, f"Open PlateRank: {base}/"]
    html = (f"<div style=\"font-family:system-ui,sans-serif;max-width:560px;margin:auto;color:#1f2937\">"
            f"<h2 style=\"margin:0 0 4px\">{escape(hello)} - {escape(name)}</h2>"
            f"<p style=\"color:#6b7280;margin:0 0 16px\">PlateRank daily email, {clock}</p>")
    for h, lines, lk in sections:
        html += f"<h3 style=\"margin:18px 0 6px;font-size:15px\">{escape(h)}</h3>"
        html += "".join(f"<p style=\"margin:2px 0\">{escape(l)}</p>" for l in lines)
        html += "".join(f"<p style=\"margin:8px 0\"><b>{escape(x['title'])}</b> <span style=\"color:#6b7280\">({escape(x['where'])})</span><br>"
                        f"<a href=\"{escape(x['url'])}\" style=\"display:inline-block;margin-top:4px;padding:8px 14px;background:#047857;"
                        f"color:#fff;border-radius:6px;text-decoration:none\">Read and approve</a></p>" for x in lk)
    html += (f"<p style=\"color:#6b7280;font-size:12px;margin-top:24px\">{escape(footer)}</p>"
             f"<p><a href=\"{escape(base)}/\">Open PlateRank</a></p></div>")
    return {"slot": slot, "clock": clock, "subject": subject, "text": "\n".join(text), "html": html,
            "approve_links": links, "base_url": base,
            "sent": False, "send_note": "Preview only - sending needs the app online (step 1) and an email account (step 4)."}


def approve_page(token: str, done: dict | None = None, error: str | None = None) -> str:
    """Small phone-friendly page for an approve link. GET shows the draft + a button; the POST approves."""
    style = ("<meta name=viewport content='width=device-width,initial-scale=1'><style>body{font-family:system-ui,sans-serif;"
             "max-width:620px;margin:24px auto;padding:0 16px;color:#1f2937}pre{white-space:pre-wrap;background:#f3f4f6;"
             "padding:12px;border-radius:8px}button{padding:12px 20px;background:#047857;color:#fff;border:0;border-radius:8px;"
             "font-size:16px}</style>")
    if error:
        return f"<!doctype html><title>PlateRank</title>{style}<h2>Not approved</h2><p>{escape(error)}</p><p><a href='/'>Open PlateRank</a></p>"
    if done:
        return (f"<!doctype html><title>PlateRank</title>{style}<h2>Approved</h2><p>{escape(done['title'])} is approved. "
                "PlateRank never posts it for you - it's ready in the app when you are.</p><p><a href='/'>Open PlateRank</a></p>")
    try:
        _, draft = _linked_draft(token)
    except LinkError as e:
        return approve_page(token, error=str(e))
    return (f"<!doctype html><title>Approve - PlateRank</title>{style}<h2>{escape(draft['title'])}</h2>"
            f"<p style='color:#6b7280'>Where it goes: {escape(draft['where'])}</p><pre>{escape(draft['text'])}</pre>"
            f"<form method=post><button type=submit>Approve this text</button></form>"
            f"<p style='color:#6b7280;font-size:13px'>Approving doesn't post anything. Want changes? Open PlateRank instead.</p>")
