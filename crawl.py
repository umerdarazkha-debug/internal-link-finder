#!/usr/bin/env python3
"""Builds pages.jsonl for find.py from a folder of saved HTML or from a live site.

    python crawl.py --folder examples/site --base https://www.example.com --out examples/pages.jsonl
    python crawl.py --sitemap https://www.example.com/sitemap.xml --out pages.jsonl
    python crawl.py --start https://www.example.com/ --out pages.jsonl

Standard library only. Python 3.9+.
"""
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
import urllib.robotparser
from collections import deque
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

VERSION = "1.0.0"
USER_AGENT = "internal-link-finder/1.0 (+https://github.com)"

BLOCK_TAGS = {"p", "li", "h2", "h3", "h4", "h5", "h6", "td", "blockquote"}
BREAK_TAGS = {"div", "section", "br", "ul", "ol", "table", "tr", "article", "main", "dd", "dt", "th", "figcaption"}
SKIP_TAGS = {"nav", "header", "footer", "aside", "script", "style", "noscript", "form", "template"}
VOID = {"br", "img", "meta", "link", "input", "hr", "area", "base", "col", "embed", "source", "track", "wbr"}
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def host_of(url):
    h = urlsplit(url).netloc.lower().split("@")[-1].split(":")[0]
    return h[4:] if h.startswith("www.") else h


def clean_url(url):
    """Drops the #fragment. Keeps everything else."""
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc, p.path or "/", p.query, ""))


class PageParser(HTMLParser):
    def __init__(self, page_url, has_main):
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.host = host_of(page_url)
        self.has_main = has_main
        self.title = ""
        self.h1 = ""
        self.canonical = ""
        self.og_url = ""
        self.noindex = False
        self.blocks = []
        self.links = []
        self.words = 0
        self._stack = []          # open tags (names)
        self._in_title = False
        self._in_h1 = False
        self._h1_done = False
        self._body_depth = 0
        self._main_depth = 0
        self._skip_depth = 0
        self._buf = None          # current block buffer: dict(text, spans, tag)
        self._a = None            # open link: dict(href, text, start, block, in_region, has_img)

    # -- helpers
    def _in_region(self):
        if self._skip_depth:
            return False
        return self._main_depth > 0 if self.has_main else self._body_depth > 0

    def _open_block(self, tag):
        self._flush()
        self._buf = {"text": "", "spans": [], "tag": tag}

    def _flush(self):
        b = self._buf
        self._buf = None
        if not b:
            return
        text = b["text"]
        if text.endswith(" "):
            text = text[:-1]
        if text.strip():
            spans = [[s, min(e, len(text))] for s, e in b["spans"] if s < len(text) and e > s]
            self.blocks.append({"tag": b["tag"], "text": text, "linked_spans": spans})
            self.words += len(re.findall(r"[A-Za-z0-9']+", text))

    def _append(self, data):
        d = re.sub(r"\s+", " ", data)
        if self._buf is None:
            if not d.strip():
                return
            self._buf = {"text": "", "spans": [], "tag": "text"}
        b = self._buf
        if (not b["text"] or b["text"].endswith(" ")) and d.startswith(" "):
            d = d[1:]
        b["text"] += d

    # -- parser events
    def handle_starttag(self, tag, attrs):
        a = dict((k, (v or "")) for k, v in attrs)
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            name = a.get("name", "").lower()
            if name == "robots" and "noindex" in a.get("content", "").lower():
                self.noindex = True
            if a.get("property", "").lower() == "og:url" and a.get("content"):
                self.og_url = a["content"].strip()
        elif tag == "link":
            if "canonical" in a.get("rel", "").lower().split() and a.get("href") and not self.canonical:
                self.canonical = a["href"].strip()
        if tag in VOID:
            if tag == "img" and self._a is not None and a.get("alt"):
                self._a["has_img"] = True
            return
        self._stack.append(tag)
        if tag == "body":
            self._body_depth += 1
        if tag in ("main", "article"):
            self._main_depth += 1
        if tag in SKIP_TAGS:
            self._skip_depth += 1
        if tag == "h1" and not self._h1_done:
            self._in_h1 = True
        if self._in_region():
            if tag in BLOCK_TAGS:
                self._open_block(tag)
            elif tag in BREAK_TAGS:
                self._flush()
        if tag == "a" and a.get("href"):
            href = a["href"].strip()
            self._a = {"href": href, "text": "", "block": self._buf, "in_region": self._in_region(),
                       "start": len(self._buf["text"]) if self._buf else 0, "has_img": False}

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if tag not in self._stack:
            return
        # close any unclosed children
        while self._stack and self._stack[-1] != tag:
            self._pop(self._stack[-1])
        self._pop(tag)

    def _pop(self, tag):
        if self._stack:
            self._stack.pop()
        if tag == "title":
            self._in_title = False
        if tag == "h1" and self._in_h1:
            self._in_h1 = False
            self._h1_done = True
        if tag == "a" and self._a is not None:
            self._close_link()
        if tag in BLOCK_TAGS and self._in_region():
            self._flush()
        elif tag in BREAK_TAGS and self._in_region():
            self._flush()
        if tag == "body":
            self._body_depth -= 1
        if tag in ("main", "article"):
            self._main_depth -= 1
        if tag in SKIP_TAGS:
            self._skip_depth -= 1

    def _close_link(self):
        a, self._a = self._a, None
        href = a["href"]
        low = href.lower()
        if not href or low.startswith(("mailto:", "tel:", "javascript:", "#", "data:", "sms:")):
            return
        try:
            absolute = clean_url(urljoin(self.page_url, href))
        except ValueError:
            return
        if urlsplit(absolute).scheme not in ("http", "https") or host_of(absolute) != self.host:
            return
        text = re.sub(r"\s+", " ", a["text"]).strip()
        if not text and a["has_img"]:
            text = "[image]"
        zone = "body" if a["in_region"] else "boilerplate"
        in_block = bool(a["in_region"] and a["block"] is not None and a["block"]["tag"] != "text")
        self.links.append({"href": absolute, "anchor": text, "zone": zone, "in_block": in_block})
        # remember the linked characters so find.py never puts a new link on top of them
        b = a["block"]
        if a["in_region"] and b is not None and b is self._buf:
            s = a["start"]
            e = len(b["text"])
            while s < e and b["text"][s] == " ":
                s += 1
            while e > s and b["text"][e - 1] == " ":
                e -= 1
            if e > s:
                b["spans"].append([s, e])

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._in_h1:
            self.h1 += data
        if self._a is not None:
            self._a["text"] += data
        if self._in_region() and "h1" not in self._stack:
            if self._a is not None and self._a["block"] is None and self._buf is None:
                self._a["start"] = 0
            self._append(data)
            if self._a is not None and self._a["block"] is None:
                self._a["block"] = self._buf

    def close(self):
        super().close()
        self._flush()


def parse_html(html_text, page_url):
    has_main = bool(re.search(r"<(main|article)[\s>]", html_text, re.I))
    p = PageParser(page_url, has_main)
    p.feed(html_text)
    p.close()
    return {
        "canonical": p.canonical, "og_url": p.og_url, "noindex": p.noindex,
        "title": re.sub(r"\s+", " ", p.title).strip(), "h1": re.sub(r"\s+", " ", p.h1).strip(),
        "word_count": p.words, "blocks": p.blocks, "links": p.links,
    }


def make_record(url, status, parsed):
    canon = parsed["canonical"]
    if canon:
        canon = clean_url(urljoin(url, canon))
    return {"url": url, "status": status, "noindex": parsed["noindex"], "canonical": canon,
            "title": parsed["title"], "h1": parsed["h1"], "word_count": parsed["word_count"],
            "blocks": parsed["blocks"], "links": parsed["links"]}


# ---------- folder mode ----------

def url_for_file(rel, base):
    parts = list(rel.parts)
    if parts[-1].lower() in ("index.html", "index.htm"):
        parts = parts[:-1]
        path = "/" + "/".join(parts) + ("/" if parts else "")
    else:
        path = "/" + "/".join(parts)
    return base.rstrip("/") + path


def crawl_folder(folder, base, log=print):
    root = Path(folder)
    if not root.is_dir():
        raise SystemExit("Folder not found: %s" % folder)
    records, seen = [], set()
    files = sorted(list(root.rglob("*.html")) + list(root.rglob("*.htm")))
    for f in files:
        rel = f.relative_to(root)
        raw = f.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
        fallback = url_for_file(rel, base)
        first = parse_html(text, fallback)
        url = fallback
        for cand in (first["canonical"], first["og_url"]):
            if cand:
                url = clean_url(urljoin(fallback, cand))
                break
        if url != fallback:  # links resolve against the real URL
            first = parse_html(text, url)
        if url in seen:
            log("skipped duplicate URL %s (%s)" % (url, rel))
            continue
        seen.add(url)
        records.append(make_record(url, 200, first))
    return records


# ---------- live mode ----------

class Fetcher:
    def __init__(self, delay, timeout=20):
        self.delay, self.timeout, self._last = delay, timeout, 0.0

    def get(self, url):
        wait = self.delay - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,application/xml"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body = r.read(5_000_000)
                return r.status, r.headers.get("Content-Type", ""), body, r.geturl()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type", "") if e.headers else "", b"", url
        except (urllib.error.URLError, OSError, ValueError):
            return 0, "", b"", url
        finally:
            self._last = time.time()


def read_sitemap(fetcher, url, host, depth=0, seen=None):
    seen = seen if seen is not None else set()
    if url in seen or depth > 3:
        return []
    seen.add(url)
    status, _, body, _ = fetcher.get(url)
    if status != 200:
        return []
    text = body.decode("utf-8", "replace")
    locs = [u.strip() for u in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", text, re.I)]
    out = []
    if re.search(r"<sitemapindex", text, re.I):
        for loc in locs:
            out.extend(read_sitemap(fetcher, loc, host, depth + 1, seen))
    else:
        out = [clean_url(u) for u in locs if host_of(u) == host]
    return out


def crawl_live(start_urls, sitemap, max_pages, delay, log=print):
    first = sitemap or start_urls[0]
    host = host_of(first)
    scheme_host = urlsplit(first)
    robots = urllib.robotparser.RobotFileParser()
    robots_url = "%s://%s/robots.txt" % (scheme_host.scheme, scheme_host.netloc)
    fetcher = Fetcher(delay)
    status, _, body, _ = fetcher.get(robots_url)
    if status == 200:
        robots.parse(body.decode("utf-8", "replace").splitlines())
    else:
        robots.parse([])
    queue, queued = deque(), set()
    if sitemap:
        for u in read_sitemap(fetcher, sitemap, host):
            if u not in queued:
                queued.add(u)
                queue.append(u)
        log("sitemap gave %d URLs" % len(queue))
    for u in start_urls:
        u = clean_url(u)
        if u not in queued:
            queued.add(u)
            queue.append(u)
    records = []
    while queue and len(records) < max_pages:
        url = queue.popleft()
        if not robots.can_fetch(USER_AGENT, url):
            log("robots.txt says no: %s" % url)
            continue
        status, ctype, body, final = fetcher.get(url)
        if status == 0:
            log("failed: %s" % url)
            records.append({"url": url, "status": 0, "noindex": False, "canonical": "", "title": "", "h1": "",
                            "word_count": 0, "blocks": [], "links": []})
            continue
        if status != 200:
            records.append({"url": url, "status": status, "noindex": False, "canonical": "", "title": "", "h1": "",
                            "word_count": 0, "blocks": [], "links": []})
            continue
        if "html" not in ctype.lower():
            continue
        final = clean_url(final)
        if host_of(final) != host:
            continue
        text = body.decode("utf-8", "replace")
        rec = make_record(final, 200, parse_html(text, final))
        records.append(rec)
        for link in rec["links"]:
            href = link["href"]
            if href not in queued and not re.search(r"\.(pdf|jpe?g|png|gif|webp|svg|zip|css|js|xml|mp4|mp3)(\?|$)", href, re.I):
                queued.add(href)
                queue.append(href)
        if len(records) % 25 == 0:
            log("crawled %d pages" % len(records))
    return records


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build pages.jsonl for find.py from saved HTML or a live site.")
    ap.add_argument("--folder", help="folder of saved .html files (also works on a Screaming Frog 'All Page Source' export)")
    ap.add_argument("--base", help="site root, used for files that have no canonical tag, e.g. https://www.example.com")
    ap.add_argument("--sitemap", help="sitemap or sitemap index URL")
    ap.add_argument("--start", help="start URL for a link crawl")
    ap.add_argument("--out", required=True, help="output file, e.g. pages.jsonl")
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between requests (default 1.0)")
    ap.add_argument("--max-pages", type=int, default=500, help="stop after this many pages (default 500)")
    args = ap.parse_args(argv)

    modes = [bool(args.folder), bool(args.sitemap or args.start)]
    if sum(modes) != 1:
        ap.error("use either --folder (with --base) or --sitemap / --start")
    if args.folder:
        if not args.base:
            ap.error("--folder needs --base, for example --base https://www.example.com")
        records = crawl_folder(args.folder, args.base)
    else:
        starts = [args.start] if args.start else []
        records = crawl_live(starts, args.sitemap, args.max_pages, args.delay)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    ok = sum(1 for r in records if r["status"] == 200)
    noidx = sum(1 for r in records if r["noindex"])
    print("wrote %d pages to %s (%d with status 200, %d noindex)" % (len(records), out, ok, noidx))
    return 0


if __name__ == "__main__":
    sys.exit(main())
