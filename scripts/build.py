"""Build today's edition of The Margins.

Reads every newsletter in sources.json, keeps posts from the last few days
that haven't run before, ranks them, and lays them out as a newspaper page.
Each story is the writer's own headline and subtitle with a short excerpt and
a link to read the full piece on their site: the paper points at writing, it
doesn't rewrite it.

    python scripts/build.py            # build today's edition into output/
    SKIP_IF_EXISTS=true python ...     # do nothing if today's edition exists
"""
import html
import json
import os
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import feedparser
import requests
from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "output"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36 TheMargins/1.0"
HEADERS = {"User-Agent": UA, "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8"}

prefs = json.loads((ROOT / "preferences.json").read_text())
sources = json.loads((ROOT / "sources.json").read_text())["sources"]
tz = ZoneInfo(prefs["timezone"])
now = datetime.now(tz)
today = now.date().isoformat()


def gh_output(key, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as f:
            f.write(f"{key}={value}\n")


def clean(text):
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text or "", flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def cut(text, words):
    parts = text.split()
    return text if len(parts) <= words else " ".join(parts[:words]).rstrip(",;:—-") + "…"


def when(entry):
    for key in ("published_parsed", "updated_parsed"):
        if entry.get(key):
            return datetime.fromtimestamp(time.mktime(entry[key]), timezone.utc)
    for key in ("published", "updated"):
        if entry.get(key):
            try:
                return parsedate_to_datetime(entry[key])
            except (TypeError, ValueError):
                try:
                    return datetime.fromisoformat(str(entry[key]).replace("Z", "+00:00"))
                except ValueError:
                    pass
    return None


def image_of(entry):
    for enc in entry.get("enclosures", []):
        if str(enc.get("type", "")).startswith("image") and enc.get("href"):
            return enc["href"]
    for m in entry.get("media_content", []) + entry.get("media_thumbnail", []):
        if m.get("url"):
            return m["url"]
    body = entry.get("content", [{}])[0].get("value", "") if entry.get("content") else entry.get("summary", "")
    m = re.search(r'<img[^>]+src="([^"]+)"', body or "")
    return m.group(1) if m else None


def get_feed(url):
    """Substack rate-limits busy IP ranges (like CI runners) with 403/429.
    Back off and retry, then fall back to the publication's JSON archive."""
    last = None
    for wait in (0, 8, 20):
        time.sleep(wait)
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.status_code in (403, 429, 503):
                last = f"HTTP {r.status_code}"
                continue
            r.raise_for_status()
            return feedparser.parse(r.content), None
        except requests.RequestException as e:
            last = type(e).__name__
    return None, last


def from_archive(src):
    """Substack's public archive API, used when the RSS feed refuses us."""
    base = src["feed"].rsplit("/feed", 1)[0]
    r = requests.get(f"{base}/api/v1/archive?sort=new&limit=12", headers={**HEADERS, "Accept": "application/json"}, timeout=20)
    r.raise_for_status()
    entries = []
    for p in r.json():
        entries.append(feedparser.FeedParserDict({
            "title": p.get("title"),
            "link": p.get("canonical_url"),
            "summary": p.get("subtitle") or p.get("description") or "",
            "published": p.get("post_date"),
            "author": ", ".join(b.get("name", "") for b in p.get("publishedBylines") or []),
            "media_content": [{"url": p["cover_image"]}] if p.get("cover_image") else [],
            "_words": p.get("wordcount") or 0,
            "_paid": p.get("audience") == "only_paid",
        }))
    return feedparser.FeedParserDict({"entries": entries})


def fetch(src):
    feed, err = get_feed(src["feed"])
    if feed is None or not feed.entries:
        try:
            feed, err = from_archive(src), None
        except Exception as e:  # noqa: BLE001 - one broken feed must not stop the paper
            return src, [], err or type(e).__name__
    posts = []
    for e in feed.entries[:15]:
        link = e.get("link")
        title = clean(e.get("title"))
        if not link or not title:
            continue
        body_html = e.get("content", [{}])[0].get("value", "") if e.get("content") else ""
        words = e.get("_words") or (len(clean(body_html).split()) if body_html else 0)
        subtitle = clean(e.get("summary") or e.get("description") or "")
        if subtitle.startswith(title):
            subtitle = subtitle[len(title):].strip(" -—:")
        excerpt_src = subtitle if len(subtitle.split()) >= 8 else clean(body_html)
        posts.append({
            "title": title,
            "url": link.split("?")[0],
            "author": clean(e.get("author")) or src["author"],
            "publication": src["name"],
            "section": src["section"],
            "published": when(e),
            "subtitle": cut(subtitle, 30) if subtitle else "",
            "excerpt": cut(excerpt_src, prefs["excerpt_words"]),
            "image": image_of(e),
            "minutes": max(1, round(words / 230)) if words else None,
            "paywalled": bool(e.get("_paid")) or (bool(re.search(
                r"(paid subscribers|subscribe to read|this post is for paid)", body_html, re.I)) and words < 400),
        })
    return src, posts, None


def score(post):
    text = f"{post['title']} {post['subtitle']} {post['excerpt']}".lower()
    s = sum(w for k, w in prefs["interests"].items() if re.search(rf"\b{re.escape(k)}\b", text))
    age_h = (now - post["published"]).total_seconds() / 3600 if post["published"] else 72
    s += max(0, 48 - age_h) / 12            # fresher is better
    if post["image"]:
        s += 1
    if post["minutes"] and post["minutes"] >= 5:
        s += 1.5                              # we're here for essays
    if post["paywalled"]:
        s -= 4                                # don't lead with something you can't read
    return round(s, 2)


def main():
    edition_dir = OUT / "editions" / today
    if os.environ.get("SKIP_IF_EXISTS", "").lower() == "true" and (edition_dir / "index.html").exists():
        print(f"{today} already published, skipping")
        gh_output("skipped", "true")
        return

    with ThreadPoolExecutor(max_workers=3) as pool:  # gentle: Substack throttles bursts
        results = list(pool.map(fetch, sources))
    ok = [s["name"] for s, posts, err in results if not err and posts]
    failed = {s["name"]: err or "empty" for s, posts, err in results if err or not posts}

    seen_path = OUT / "seen.json"
    seen = json.loads(seen_path.read_text()) if seen_path.exists() else {}
    cutoff_seen = (now.date() - timedelta(days=prefs["dont_repeat_for_days"])).isoformat()
    seen = {u: d for u, d in seen.items() if d >= cutoff_seen}

    fresh_after = now - timedelta(days=prefs["new_within_days"])
    pool_all = [p for _, posts, _ in results for p in posts]
    fresh = [p for p in pool_all if p["published"] and p["published"] >= fresh_after and p["url"] not in seen]
    for p in fresh:
        p["score"] = score(p)
    fresh.sort(key=lambda p: p["score"], reverse=True)

    picks, per_source = [], {}
    for p in fresh:
        if per_source.get(p["publication"], 0) >= prefs["max_per_source"]:
            continue
        picks.append(p)
        per_source[p["publication"]] = per_source.get(p["publication"], 0) + 1
        if len(picks) >= prefs["max_stories"]:
            break

    # From the stacks: one older piece, chosen by the date so reruns agree.
    older = [p for p in pool_all if p["published"] and p["published"] < fresh_after
             and p["url"] not in seen and not p["paywalled"] and p not in picks]
    rabbit = random.Random(today).choice(older) if older else None

    sections = {}
    for p in picks[1:]:
        sections.setdefault(p["section"], []).append(p)

    for p in picks + ([rabbit] if rabbit else []):
        seen[p["url"]] = today
        p["date_label"] = p["published"].astimezone(tz).strftime("%-d %b") if p["published"] else ""

    editions = sorted((d.name for d in (OUT / "editions").glob("*") if d.is_dir()), reverse=True) \
        if (OUT / "editions").exists() else []
    number = len([d for d in editions if d != today]) + 1
    minutes = sum(p["minutes"] or 6 for p in picks)

    edition = {
        "masthead": prefs["masthead"],
        "tagline": prefs["tagline"],
        "date": now.strftime("%A, %-d %B %Y"),
        "iso": today,
        "number": number,
        "lead": picks[0] if picks else None,
        "sections": sections,
        "rabbit": rabbit,
        "count": len(picks),
        "minutes": minutes,
        "read_ok": len(ok),
        "read_total": len(sources),
        "failed": failed,
        "built": now.strftime("%H:%M %Z"),
    }

    env = Environment(loader=FileSystemLoader(ROOT / "app"), autoescape=select_autoescape(["html"]))
    page = env.get_template("edition.html")
    edition_dir.mkdir(parents=True, exist_ok=True)
    (edition_dir / "index.html").write_text(page.render(e=edition, root="../../"))
    (OUT / "index.html").write_text(page.render(e=edition, root=""))
    (edition_dir / "edition.json").write_text(json.dumps(
        {k: v for k, v in edition.items() if k not in ("lead", "sections", "rabbit")}
        | {"stories": [{k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in p.items()} for p in picks]},
        indent=2, ensure_ascii=False))

    # archive page
    all_eds = []
    for d in sorted((OUT / "editions").glob("*/edition.json"), reverse=True):
        info = json.loads(d.read_text())
        all_eds.append({"iso": info["iso"], "date": info["date"], "number": info["number"],
                        "count": info["count"], "lead": (info["stories"][0]["title"] if info["stories"] else "A quiet day")})
    (OUT / "archive").mkdir(exist_ok=True)
    (OUT / "archive" / "index.html").write_text(env.get_template("archive.html").render(
        masthead=prefs["masthead"], editions=all_eds))
    seen_path.write_text(json.dumps(seen, indent=0, sort_keys=True))
    (OUT / ".nojekyll").write_text("")

    print(f"Edition {number} for {today}: {len(picks)} stories, {len(ok)}/{len(sources)} feeds read")
    if failed:
        print("Feeds that failed:", ", ".join(f"{k} ({v})" for k, v in failed.items()))
    gh_output("skipped", "false")


if __name__ == "__main__":
    sys.exit(main())
