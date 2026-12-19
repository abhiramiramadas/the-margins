"""Read Substack posts from your Gmail instead of from Substack's servers.

Substack emails you every post from the newsletters you subscribe to, with the
whole article inside. Reading those emails means the paper doesn't depend on
Substack letting GitHub's servers in (it often doesn't).

Needs two repository secrets (Settings → Secrets and variables → Actions):
    GMAIL_USER          your Gmail address
    GMAIL_APP_PASSWORD  a Google *app password* (not your normal password)

The mailbox is opened read-only: nothing is marked as read, moved or deleted.
Without the secrets this does nothing and the paper uses RSS feeds as before.
"""
import email
import imaplib
import os
import re
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime

POST_URL = re.compile(r'https?://(?:open\.substack\.com/pub/([\w-]+)|([\w.-]+))/p/([\w-]+)', re.I)
PAID = re.compile(r"(this post is for paid subscribers|upgrade to paid|keep reading with a 7-day free trial)", re.I)
OFFICIAL = {"post", "on", "no-reply", "noreply", "support", "hello", "substack", "news", "reader", "digest", "messages", "notifications"}
SKIP_SUBJECT = re.compile(r"^(welcome to|confirm your|your (weekly|daily) digest|new comment|.* (liked|replied|restacked))", re.I)


def _h(value):
    try:
        return str(make_header(decode_header(value or ""))).strip()
    except Exception:  # noqa: BLE001
        return (value or "").strip()


def _html_of(msg):
    html, text = "", ""
    for part in msg.walk():
        ctype = part.get_content_type()
        if part.get_content_disposition() == "attachment":
            continue
        try:
            payload = part.get_payload(decode=True)
        except Exception:  # noqa: BLE001
            continue
        if not payload:
            continue
        body = payload.decode(part.get_content_charset() or "utf-8", errors="ignore")
        if ctype == "text/html" and not html:
            html = body
        elif ctype == "text/plain" and not text:
            text = body
    return html, text


def _post_url(html, text, list_url):
    """The post's own address, from the links in the email."""
    for blob in (html, text):
        for m in POST_URL.finditer(blob or ""):
            pub, host, slug = m.groups()
            if pub:
                return f"https://{pub}.substack.com/p/{slug}"
            if host and not host.lower().startswith(("substack.com", "email.mg", "eotrx")):
                return f"https://{host}/p/{slug}"
    return list_url or ""


def read_inbox(days, clean, cut, excerpt_words, sections_by_host, log=print):
    user = os.environ.get("GMAIL_USER", "").strip()
    password = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    if not user or not password:
        return [], None
    try:
        box = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=120)
        box.login(user, password)
    except Exception as e:  # noqa: BLE001
        return [], f"Gmail login failed ({type(e).__name__}). Check the app password secret."

    posts = []
    try:
        # "All Mail" has a different name in other languages; find it by its \\All flag.
        folder = '"[Gmail]/All Mail"'
        status, boxes = box.list()
        for line in boxes or []:
            line = line.decode(errors="ignore") if isinstance(line, bytes) else str(line)
            if "\\All" in line:
                folder = line.split(' "/" ')[-1].strip()
                break
        status, _ = box.select(folder, readonly=True)
        if status != "OK":
            box.select("INBOX", readonly=True)
        # Gmail's own search (X-GM-RAW) is fast even on a huge mailbox; plain IMAP
        # header searches scan everything and time out.
        query = f'from:substack.com newer_than:{int(days)}d'
        status, data = box.search(None, "X-GM-RAW", f'"{query}"')
        ids = data[0].split()[-80:] if status == "OK" and data and data[0] else []
        log(f"Inbox: {len(ids)} Substack emails in the last {int(days)} days")
        for num in reversed(ids):
            status, parts = box.fetch(num, "(BODY.PEEK[])")  # PEEK: don't mark as read
            if status != "OK" or not parts or not isinstance(parts[0], tuple):
                continue
            msg = email.message_from_bytes(parts[0][1])
            subject = _h(msg.get("Subject"))
            if not subject or SKIP_SUBJECT.search(subject):
                continue
            from_name, from_addr = parseaddr(_h(msg.get("From")))
            # Substack's own mail (product news, growth tips, The Substack Post) isn't writing you chose
            if from_addr.lower().split("@")[0] in OFFICIAL or from_name.strip().lower() in ("substack", "the substack post", "on substack"):
                continue
            list_url = (re.search(r"<(https?://[^>]+)>", msg.get("List-URL", "") or "") or [None, ""])[1]
            html, text = _html_of(msg)
            url = _post_url(html, text, list_url)
            if "/p/" not in url:
                continue  # notes, digests and receipts have no post
            try:
                published = parsedate_to_datetime(msg.get("Date"))
            except (TypeError, ValueError):
                published = None
            body = clean(html) if html else re.sub(r"\s+", " ", text)
            # Substack puts the subtitle right under the title; take the first real sentence block
            body = re.sub(r"^.*?(View in browser|Read in app|Open in app)\s*", "", body, count=1, flags=re.I)
            words = len(body.split())
            host = url.split("//")[-1].split("/")[0].lower()
            img = re.search(r'<img[^>]+src="(https://substackcdn\.com/image/fetch/[^"]+)"', html or "")
            pub_name = from_name or host.split(".")[0]
            posts.append({
                "title": subject,
                "url": url,
                "author": pub_name,
                "publication": pub_name,
                "section": sections_by_host.get(host, "From your inbox"),
                "follow": True,
                "published": published,
                "subtitle": "",
                "excerpt": cut(body, excerpt_words),
                "image": img.group(1).replace("&amp;", "&") if img else None,
                "minutes": max(1, round(words / 230)) if words > 150 else None,
                "paywalled": bool(PAID.search(body)) and words < 600,
                "via": "email",
            })
    except Exception as e:  # noqa: BLE001
        log(f"Inbox read stopped early: {type(e).__name__}: {str(e)[:160]}")
    finally:
        try:
            box.logout()
        except Exception:  # noqa: BLE001
            pass
    seen, out = set(), []
    for p in posts:
        if p["url"] not in seen:
            seen.add(p["url"])
            out.append(p)
    return out, None
