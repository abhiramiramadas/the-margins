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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from inbox import read_inbox  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "output"
UA = "TheMargins/1.0 (+https://github.com/abhiramiramadas/the-margins; daily reader)"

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


def fetch(src):
    try:
        r = requests.get(src["feed"], headers={"User-Agent": UA}, timeout=20)
        r.raise_for_status()
        feed = feedparser.parse(r.content)
    except Exception as e:  # noqa: BLE001 - one broken feed must not stop the paper
        return src, [], f"{type(e).__name__}"
    posts = []
    for e in feed.entries[:15]:
        link = e.get("link")
        title = clean(e.get("title"))
        if not link or not title:
            continue
        body_html = e.get("content", [{}])[0].get("value", "") if e.get("content") else ""
        words = len(clean(body_html).split()) if body_html else 0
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
            "follow": bool(src.get("follow")),
            "published": when(e),
            "subtitle": cut(subtitle, 30) if subtitle else "",
            "excerpt": cut(excerpt_src, prefs["excerpt_words"]),
            "image": image_of(e),
            "minutes": max(1, round(words / 230)) if words else None,
            "paywalled": bool(re.search(r"(paid subscribers|subscribe to read|this post is for paid)", body_html, re.I))
            and words < 400,
        })
    return src, posts, None


def leaderboard(item):
    """Top newsletters in one Substack category, from substack.com's public
    category pages. Returns them as sources; an error just means none today."""
    name, cat_id = item
    try:
        r = requests.get(f"https://substack.com/api/v1/category/public/{cat_id}/all?page=0",
                         headers={"User-Agent": UA}, timeout=20)
        r.raise_for_status()
        pubs = r.json().get("publications", [])
    except Exception as e:  # noqa: BLE001
        return name, [], f"{type(e).__name__}"
    out = []
    for pub in pubs:
        base = (pub.get("base_url") or (f"https://{pub['custom_domain']}" if pub.get("custom_domain") else
                f"https://{pub['subdomain']}.substack.com" if pub.get("subdomain") else "")).rstrip("/")
        if not base:
            continue
        out.append({"name": (pub.get("name") or "").strip(), "author": (pub.get("author_name") or pub.get("name") or "").strip(),
                    "section": name, "feed": base + "/feed", "across": True})
    return name, out, None


def score(post):
    text = f"{post['title']} {post['subtitle']} {post['excerpt']}".lower()
    s = sum(w for k, w in prefs["interests"].items() if re.search(rf"\b{re.escape(k)}\b", text))
    age_h = (now - post["published"]).total_seconds() / 3600 if post["published"] else 72
    s += max(0, 48 - age_h) / 12            # fresher is better
    if post["image"]:
        s += 1
    if post["minutes"] and post["minutes"] >= 5:
        s += 1.5                              # we're here for essays
    if post.get("follow"):
        s += prefs.get("follow_boost", 4)      # people you follow come first
    if post["paywalled"]:
        s -= 4                                # don't lead with something you can't read
    return round(s, 2)


SITE = "https://abhiramiramadas.github.io/the-margins/"


def write_feed():
    """The paper's own RSS feed (output/feed.xml): every story from the last
    7 editions, newest first, so a reader app gets each morning's paper."""
    from email.utils import format_datetime
    from xml.sax.saxutils import escape as x
    items = []
    for f in sorted((OUT / "editions").glob("*/edition.json"), reverse=True)[:7]:
        info = json.loads(f.read_text())
        ed_time = datetime.fromisoformat(info["iso"]).replace(hour=6, tzinfo=tz)
        for i, st in enumerate(info.get("stories", [])):
            pub = st.get("published")
            when_ = datetime.fromisoformat(pub) if pub else ed_time - timedelta(minutes=i)
            desc = st.get("subtitle") or st.get("excerpt") or ""
            meta = " · ".join(b for b in [st.get("author"), st.get("publication"),
                                          f"{st['minutes']} min" if st.get("minutes") else ""] if b)
            items.append(f"""    <item>
      <title>{x(st['title'])}</title>
      <link>{x(st['url'])}</link>
      <guid isPermaLink="true">{x(st['url'])}</guid>
      <pubDate>{format_datetime(when_)}</pubDate>
      <category>{x(st.get('section') or '')}</category>
      <description>{x(desc + (' (' + meta + ')' if meta else ''))}</description>
    </item>""")
    feed = f"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>{x(prefs['masthead'])}</title>
    <link>{SITE}</link>
    <atom:link href="{SITE}feed.xml" rel="self" type="application/rss+xml"/>
    <description>{x(prefs['tagline'])}</description>
    <language>en</language>
    <lastBuildDate>{format_datetime(now)}</lastBuildDate>
{chr(10).join(items)}
  </channel>
</rss>
"""
    (OUT / "feed.xml").write_text(feed)


def write_opml():
    """All the newsletters as one file (output/newsletters.opml) that any RSS
    reader can import in one go: Feedly, Inoreader, NetNewsWire…"""
    from xml.sax.saxutils import quoteattr as q
    groups = {}
    for src in sources:
        groups.setdefault(src["section"], []).append(src)
    body = "\n".join(
        f'    <outline text={q(sec)} title={q(sec)}>\n' + "\n".join(
            f'      <outline type="rss" text={q(s["name"])} title={q(s["name"])} xmlUrl={q(s["feed"])} htmlUrl={q(s["feed"].rsplit("/feed", 1)[0])}/>'
            for s in srcs) + "\n    </outline>"
        for sec, srcs in groups.items())
    (OUT / "newsletters.opml").write_text(f"""<?xml version="1.0" encoding="utf-8"?>
<opml version="2.0">
  <head><title>{prefs['masthead']}: all newsletters</title></head>
  <body>
{body}
    <outline type="rss" text={q(prefs['masthead'])} title={q(prefs['masthead'])} xmlUrl="{SITE}feed.xml" htmlUrl="{SITE}"/>
  </body>
</opml>
""")


def main():
    edition_dir = OUT / "editions" / today
    if os.environ.get("SKIP_IF_EXISTS", "").lower() == "true" and (edition_dir / "index.html").exists():
        print(f"{today} already published, skipping")
        gh_output("skipped", "true")
        return

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(fetch, sources))
    ok = [s["name"] for s, posts, err in results if not err and posts]
    failed = {s["name"]: err or "empty" for s, posts, err in results if err or not posts}

    # Across Substack: the top newsletters in categories you like
    across_cfg = prefs.get("across_substack") or {}
    across_srcs, across_failed = [], {}
    if across_cfg.get("categories"):
        mine = {s["feed"].split("//")[-1].split("/")[0] for s in sources}
        with ThreadPoolExecutor(max_workers=4) as pool:
            boards = list(pool.map(leaderboard, across_cfg["categories"].items()))
        taken = set(mine)
        for cat, pubs, err in boards:
            if err:
                across_failed[cat] = err
            n = 0
            for src in pubs:
                host = src["feed"].split("//")[-1].split("/")[0]
                if host in taken:
                    continue
                taken.add(host)
                across_srcs.append(src)
                n += 1
                if n >= across_cfg.get("per_category", 6):
                    break
        with ThreadPoolExecutor(max_workers=8) as pool:
            across_results = list(pool.map(fetch, across_srcs))
    else:
        across_results = []
    across_ok = sum(1 for _, posts, err in across_results if posts and not err)

    seen_path = OUT / "seen.json"
    seen = json.loads(seen_path.read_text()) if seen_path.exists() else {}
    cutoff_seen = (now.date() - timedelta(days=prefs["dont_repeat_for_days"])).isoformat()
    # Keep three weeks of history, but forget today's picks so a rebuild of
    # today's edition can choose them again instead of skipping them.
    seen = {u: d for u, d in seen.items() if cutoff_seen <= d < today}

    fresh_after = now - timedelta(days=prefs["new_within_days"])
    pool_all = [p for _, posts, _ in results for p in posts]

    # Posts Substack emailed you: these arrive even when Substack blocks the feeds.
    sections_by_host = {s["feed"].split("//")[-1].split("/")[0].lower(): s["section"] for s in sources}
    inbox_posts, inbox_err = read_inbox(prefs["new_within_days"] + 2, clean, cut, prefs["excerpt_words"], sections_by_host)
    have_urls = {p["url"] for p in pool_all}
    inbox_new = [p for p in inbox_posts if p["url"] not in have_urls]
    pool_all += inbox_new
    if inbox_err:
        print(inbox_err)
    elif inbox_posts:
        print(f"Inbox: {len(inbox_posts)} Substack emails, {len(inbox_new)} not already in the feeds")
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

    across_pool = [p for _, posts, _ in across_results for p in posts
                   if p["published"] and p["published"] >= fresh_after and p["url"] not in seen and not p["paywalled"]]
    for p in across_pool:
        p["score"] = score(p)
    across_pool.sort(key=lambda p: p["score"], reverse=True)
    across, across_per = [], set()
    for p in across_pool:
        if p["publication"] in across_per:
            continue
        across.append(p)
        across_per.add(p["publication"])
        if len(across) >= across_cfg.get("stories", 8):
            break

    # From the stacks: one older piece, chosen by the date so reruns agree.
    older = [p for p in pool_all if p["published"] and p["published"] < fresh_after
             and p["url"] not in seen and not p["paywalled"] and p not in picks]
    rabbit = random.Random(today).choice(older) if older else None

    sections = {}
    for p in picks[1:]:
        sections.setdefault(p["section"], []).append(p)

    for p in picks + across + ([rabbit] if rabbit else []):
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
        "across": across,
        "across_read": across_ok,
        "across_total": len(across_srcs),
        "count": len(picks) + len(across),
        "minutes": minutes,
        "read_ok": len(ok),
        "inbox": len(inbox_posts),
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
        {k: v for k, v in edition.items() if k not in ("lead", "sections", "rabbit", "across")}
        | {"stories": [{k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in p.items()} for p in picks + across]},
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
    write_feed()
    write_opml()
    seen_path.write_text(json.dumps(seen, indent=0, sort_keys=True))
    (OUT / ".nojekyll").write_text("")

    print(f"Edition {number} for {today}: {len(picks)} stories, {len(ok)}/{len(sources)} feeds read; "
          f"across Substack {len(across)} stories from {across_ok}/{len(across_srcs)} newsletters")
    if across_failed:
        print("Category pages that failed:", ", ".join(f"{k} ({v})" for k, v in across_failed.items()))
    if failed:
        print("Feeds that failed:", ", ".join(f"{k} ({v})" for k, v in failed.items()))
    gh_output("skipped", "false")


if __name__ == "__main__":
    sys.exit(main())
