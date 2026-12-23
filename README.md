# Internal Link Finder: internal linking suggestions, anchor text plan and related keywords from your Search Console data

A free, open-source Python tool that reads a Google Search Console export and a crawl of your own pages, then tells you which internal links to add. For each page worth boosting you get the source page, the exact sentence, the anchor text and the target page. You also get an anchor text plan (how many times to use each anchor so the mix looks natural), the related terms the target page should use, topic clusters with a hub page for each, orphan pages, and a model of internal PageRank before and after the new links.

Use it as an internal link checker before a content refresh, after you publish a batch of posts, or when you have pages sitting at positions 4 to 20 that need a push.

![Sample report: the link plan with the anchor highlighted in each sentence](docs/link-plan.png)

> **Made-up data only.** The screenshots and the files in `examples/` come from a made-up loose-leaf tea shop called Tealark on `example.com`. This tool has only been run on made-up data, never on a real site or a real Search Console export. Treat the first real run as a test and read the results with care.

## What you get

- **Links to add:** source page, the sentence that already mentions the phrase, the anchor to link (highlighted), the target page and a score for ordering.
- **Anchor plan:** per target, the existing anchors, the new ones, and the mix of exact, partial, related, title or branded and generic anchors against a target range.
- **Related terms** (often called "LSI keywords"): for each target, the related terms it could use, how often it uses them now, a suggested range, and one term to place near each new link.
- **Topical authority:** topic clusters, a hub for each, spoke to hub and hub to spoke gaps, orphan pages, and the share of inlinks that come from other clusters.
- **Internal PageRank:** each target before and after the suggested links, with its rank among all pages.
- **Query ownership:** one page owns each query, so two pages are never pointed at the same phrase.
- **Files:** `links.html` (one offline page: no CDN, no web fonts, light and dark mode, works on a phone), `links_to_add.csv`, `anchor_plan.csv`, `related_terms.csv`, `clusters.csv`, `orphans.csv` and `summary.json`.

![The Anchor plan tab: the anchor mix against the target range for each page](docs/anchor-plan.png)

## Quick start

You need Python 3.9 or newer. There is nothing to install: both scripts use the standard library only.

Download this repo (Code > Download ZIP, or `git clone`), open a terminal in the folder and run the sample end to end:

```bash
python examples/make_sample.py
python crawl.py --folder examples/site --base https://www.example.com --out examples/pages.jsonl
python find.py examples/gsc.csv examples/pages.jsonl --out examples/sample-report --brand tealark
```

Open `examples/sample-report/links.html` in a browser. The files that `examples/make_sample.py` writes are already in the repo, so you can skip the first command.

Run the tests (no network needed):

```bash
python -m unittest discover -s tests -v
```

## Getting your data

You need two things: a Search Console export and the text of your pages.

### 1. Search Console export with query and page on one row

The normal Search Console downloads give you queries or pages, never both on one row. This tool needs the query and the page together, with `clicks`, `impressions` and `position`. Three ways to get that:

1. **Data Studio (formerly Looker Studio).** Connect the Search Console data source and choose the **URL Impression** table (the Site Impression table has no page column), make a table with the dimensions Query and Landing Page and the metrics Clicks, Impressions and Average position, and export it as CSV.
2. **Google Sheets add-on or the API.** Any tool that calls the Search Analytics API with the dimensions `query` and `page` gives you the same table.
3. **Your own script** against the Search Analytics API, with the dimensions `query` and `page`, saved as CSV.

Headers are matched by name (`query`, `page`, `clicks`, `impressions`, `position` and common variants). If yours differ, name them with `--query-col`, `--page-col` and so on. Commas, semicolons and tab separators all work.

### 2. Your pages

**Live site:**

```bash
python crawl.py --sitemap https://www.example.com/sitemap.xml --out pages.jsonl
# or follow links from a start page
python crawl.py --start https://www.example.com/ --out pages.jsonl
```

The crawler stays on one host, obeys `robots.txt`, waits 1 second between requests (`--delay`), stops at 500 pages (`--max-pages`), skips files that are not HTML and records pages with a `noindex` meta tag as `"noindex": true` so they are never used.

**Folder of saved HTML:**

```bash
python crawl.py --folder saved-pages --base https://www.example.com --out pages.jsonl
```

The URL of each file comes from its `<link rel="canonical">`, else `og:url`, else `--base` plus its path. This is the route to use for a JavaScript site: save the rendered HTML, not the raw source.

A Screaming Frog "Bulk Export > Web > All Page Source" folder should work with this mode, because the canonical tags give the URLs. **That route is untested.**

## How it decides

Every number below is a heuristic. None of them is a Google rule. All are repeated in the report under "How it works".

**Step 0, match.** Search Console rows are summed per query and page, with position weighted by impressions. URLs are normalised: `http` and `https`, `www`, a trailing slash, `#fragment` and `utm_*` parameters count as one page. The report shows how many export pages were found in the crawl and lists the biggest ones that were not. Pages with `noindex` or a status other than 200 are never a source or a target.

**Step 1, query ownership.** The owner of a query is the page with the most clicks for it (then impressions, then best position). A query can be an anchor or target term only for its owner. Brand queries (`--brand`) are ignored.

**Step 2, targets.** A target owns at least one query with an average position between `--min-position` (4) and `--max-position` (20) and at least `--min-impressions` (50) impressions. Opportunity = sum of impressions x (1 - (position - 1) / 30) over those queries. The top `--max-targets` (50) are kept. The main keyword is the owned in-band query with the most impressions.

**Step 3, related terms.** One to three word phrases from two sources: the target's own Search Console queries (weighted by impressions), and phrases with a high TF-IDF on the other pages in the same cluster that are rare elsewhere on the site. Phrases already inside the main keyword are dropped, plurals count as one, and the top 12 are kept. A single word from the cluster pages is kept only if it appears in the cluster's own titles or queries, so filler words do not make the list. For each term the report shows the current count and a suggested range: main keyword `max(2, words/300)` to `max(3, words/150)` uses, related term 1 to `max(2, words/400)` uses. Status is missing, under, ok or over; "over" can mean keyword stuffing.

A short honest note: "LSI keywords" is the popular name for this. Google does not use latent semantic indexing. These are related terms taken from your own Search Console queries and your own cluster pages, nothing more.

**Step 4, link graph and PageRank.** Body links count 1.0. Links from the menu, header, footer and sidebar count 0.2. Self links are ignored and several links from one page to another count once. Damping 0.85, 50 iterations, and pages with no outlinks spread their score evenly. The scores sum to 1.

**Step 5, clusters and hubs.** Each page gets a vector from its owned queries (weight 1.0), its title and h1 (0.5) and its top 60 body terms by TF-IDF (2.0). Pages with a cosine similarity of at least 0.22 are linked, and the connected groups are the clusters. On the sample this threshold gives exactly the five planted clusters. On a real site, check the clusters and try `--cluster-threshold` between 0.15 and 0.35. The hub is the page with the most impressions (tie: the shortest URL path); force one with `--hub URL`. The report lists spokes with no body link to the hub, hubs with no body link to a spoke, orphans (no body inlinks) and the share of a page's inlinks that come from other clusters.

**Step 6, link suggestions.** For each target, every other indexable page with no body link to it is searched for a sentence that already contains an anchor candidate, in this order of type: **exact** (the main keyword), **partial** (another owned query, or the main keyword with one word dropped), **related** (a related term of two or more words; a term from the cluster pages must end on one of the target's own topic words and contain at least two of them, so a fragment like "warm clay" is not used) and **title** (the h1 or title, or a 2 to 4 word piece of them). The match must be a whole word, must not touch text that is already a link, and prefers paragraphs over headings. Generic anchors such as "click here" are never used, and a phrase that is a query owned by another page (or a piece of another page's main keyword) is never used. Score = (relevance x 0.5 + source PageRank x 0.3 + 0.2 if same cluster) x the target's share of the top opportunity. Selection is greedy, with at most `--max-new-per-source` (3) new links per source page and at most 8 per target. Next to each link the report names one related term to mention in that sentence or the next: the target's own Search Console terms come first, and a cluster term is used only if it shares a word with the target's topic. Hub gaps use the same search; when no sentence mentions the anchor, the row says `needs_new_sentence = yes` and gives the anchor to use.

**Step 7, anchor plan.** Existing body anchors to the target are counted and sorted into exact, partial, related, title, branded (contains a `--brand` word), generic and other. The target mix for the total of existing plus new inlinks is: exact 10-25%, partial 30-45%, related 20-35%, title or branded 5-15%, generic 0%, and no single anchor text above 30%. A bound always lets the first anchor of a type through. If a suggestion would push a type or a text over its bound, the next best anchor type for that source is tried, and if none fits the source is skipped. `anchor_plan.csv` has the new counts, and they equal the number of rows in `links_to_add.csv` for that target and anchor.

## Options

| Option | Default | What it does |
| --- | --- | --- |
| `--out` | `report` | Output folder |
| `--brand` | none | Brand terms, comma separated; matching queries are ignored |
| `--exclude` | none | URL substrings to leave out, comma separated |
| `--hub URL` | auto | Force a hub page (repeat for several) |
| `--min-position`, `--max-position` | 4, 20 | The opportunity band |
| `--min-impressions` | 50 | Minimum impressions for an in-band query |
| `--max-new-per-source` | 3 | New links per source page |
| `--max-new-per-target` | 8 | New links per target page |
| `--max-targets` | 50 | Number of target pages |
| `--cluster-threshold` | 0.22 | Similarity needed to join two pages |
| `--query-col`, `--page-col`, `--clicks-col`, `--impressions-col`, `--position-col` | auto | Exact header names, if auto matching fails |

Exit codes: 0 ok, 1 no target pages found (the report is still written and says why), 2 bad input (the message lists the columns found).

`crawl.py` options: `--folder` with `--base`, or `--sitemap` / `--start`; `--out`, `--delay` (1.0), `--max-pages` (500).

## Limits

- **Only run on made-up data.** It has never seen a real site or a real export.
- It checks text mentions and numbers. A person should read each sentence before adding a link: the same words can mean different things, and a link can read badly even when the words match.
- JavaScript sites need saved, rendered HTML. The crawler reads the HTML the server sends.
- PageRank here is a model of your internal links only. It ignores external links and everything Google does beyond that.
- Related terms are only as good as your data. A page with few queries gets few terms.
- Single-link clustering can chain two topics together on a real site. Check the clusters and move the threshold.
- Matching is English-oriented (the stopword list and the plural handling).
- The crawler is simple on purpose: one host, polite, no JavaScript, no login.

## Who made this

Built by [Umer Daraz Khan](https://umerdarazkha-debug.github.io/), an SEO and AI search consultant. If you'd like me to check how ChatGPT, Gemini, Perplexity and Google AI Overviews describe your business, see the [AI Search Visibility Audit](https://umerdarazkha-debug.github.io/#audit).

## License

MIT. See `LICENSE`.
