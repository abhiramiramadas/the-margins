# The Margins

**A newspaper that builds itself every morning out of the Substacks I read.**

### → [Read today's edition](https://abhiramiramadas.github.io/the-margins/)

Every day at 06:13 IST a GitHub Action checks about thirty newsletters (literary essays, internet culture, psychology, girlhood and style, art and odd history), picks the best new posts, and lays them out as a front page with a lead story, sections, and one older piece "from the stacks". Past editions are kept in a searchable archive.

It's the sister paper of [The Daily Abby](https://github.com/abhiramiramadas/newspaper), which does the same for news. The difference: The Daily Abby rewrites news into short articles, while The Margins doesn't rewrite anything. Essays are the point, so every headline and subtitle is the writer's own, with a short excerpt and a link to read the whole piece on their site.

## How it works

1. **Read.** [`sources.json`](sources.json) lists the newsletters and the section each belongs to. Every Substack has an RSS feed at `/feed`, so adding one is one line.
2. **Pick.** [`scripts/build.py`](scripts/build.py) keeps posts from the last three days that haven't run in the past three weeks, and scores them: interest keywords from [`preferences.json`](preferences.json), freshness, length (essays over quick notes), and a penalty for paywalled posts so the lead is something you can actually read. Only one piece per newsletter per day, so no single writer takes over.
3. **Lay out.** Jinja renders [`app/edition.html`](app/edition.html): the lead with a drop cap, then a section for each topic, then a random older post from the stacks.
4. **Publish.** The edition is saved to `output/editions/YYYY-MM-DD/`, the archive page is rebuilt, and everything is deployed to GitHub Pages.

No API keys, no AI, nothing to pay for: just feeds, Python and GitHub's free tier.

## Across Substack

Besides the newsletters in `sources.json` (including everyone you follow on Substack, under "People you follow", who get a head start in the ranking), each edition reads Substack's public category pages (Culture, Literature, Technology, Philosophy, Science, Design, Art, History, Fashion, Film & TV, Fiction), takes the top 6 newsletters in each, and runs the 8 best new posts as an **Across Substack** section, one per newsletter, paywalled posts left out. Change the categories or numbers under `across_substack` in `preferences.json` (category ids come from `https://substack.com/api/v1/categories`).

## Make it yours

1. Fork it and turn on **Settings → Pages → Source: GitHub Actions**.
2. Edit `sources.json` with the newsletters you read, and `preferences.json` with the masthead and the words you care about.
3. Run **Actions → The Margins → Run workflow**.

To build locally:

```bash
pip install -r requirements.txt
python scripts/build.py      # writes output/index.html
```

## Limitations

- **Substack blocks GitHub's servers** from most `*.substack.com` feeds, so on GitHub Actions only newsletters on their own domains (e.g. Experimental History, Blood in the Machine, Vittles) come through. Blocked feeds are skipped, not worked around. Built on your own machine (`python scripts/build.py`), every feed works.
- **Feeds only show recent posts** (usually the last 10–20), so "from the stacks" can only reach back that far.
- **Paid posts** show their public preview; the paper marks them *Paid* and won't lead with one.
- **Quiet days happen.** If nobody publishes, the edition is short, or says so.
- **Interest scoring is keyword matching**, so it's a nudge, not taste. Who's in `sources.json` matters far more.
- **Scheduled runs aren't guaranteed** on GitHub, hence the second time slot.

## Credits

The writing belongs to the writers in `sources.json`. If you like a piece, subscribe to them.

Built by [Abhirami Ramadas](https://github.com/abhiramiramadas).

## Follow it in a reader app

The paper has its own RSS feed at https://abhiramiramadas.github.io/the-margins/feed.xml with every story from the last week. Add that address to any RSS reader (Feedly, Inoreader, NetNewsWire, Readwise Reader) and each morning's stories arrive there.

## Reading from your Gmail (recommended)

Substack often blocks GitHub's servers, so the feeds come back empty. But Substack also **emails** you every post from newsletters you subscribe to, with the full article inside. If you add two repository secrets (Settings → Secrets and variables → Actions), the paper also reads those emails:

- `GMAIL_USER`: your Gmail address
- `GMAIL_APP_PASSWORD`: a Google app password from https://myaccount.google.com/apppasswords (needs 2-step verification). Not your normal password.

The mailbox is opened read-only: nothing is marked read, moved or deleted ([`scripts/inbox.py`](scripts/inbox.py)). Only newsletters you're *subscribed* to send email, so subscribe (free) to the writers you follow. Delete the secrets or revoke the app password to turn it off.

## All the newsletters in a reader app

https://abhiramiramadas.github.io/the-margins/newsletters.opml lists every newsletter (and the paper's own feed). Import it into Feedly, Inoreader or NetNewsWire to follow them all in one go.

## What I learned

**When a source blocks you, find a second road in, not a way around the wall.** Substack often refuses requests from GitHub's shared servers, so some mornings the paper came out almost empty. The tempting move was to disguise the requests. Instead I found an honest second route: Substack already emails me every post I subscribe to, with the full article inside. The paper now reads my Gmail too (read-only, with an app password), and it fills up even on blocked days.

The whole build story, step by step, is on [View Source](https://abhiramiramadas.github.io/view-source/projects/the-margins.html), where I explain the tech behind my projects in plain words.
