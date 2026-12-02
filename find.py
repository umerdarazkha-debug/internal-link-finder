#!/usr/bin/env python3
"""Internal link finder.

Reads a Search Console export (query and page on the same row) and the pages.jsonl
file that crawl.py writes, then suggests internal links to add: which page, which
sentence, which anchor text, and which related terms the target page is missing.
It also builds topic clusters, picks a hub for each, and models internal PageRank
before and after the suggested links.

    python find.py gsc.csv pages.jsonl --out report/ --brand "acme"

Standard library only. Python 3.9+.
"""
import argparse
import csv
import datetime
import html
import io
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

VERSION = "1.0.0"

ALIASES = {
    "query": ["query", "queries", "topqueries", "keyword", "keywords", "searchquery",
              "searchqueries", "searchterm", "searchterms"],
    "page": ["page", "pages", "toppages", "landingpage", "landingpages", "url", "urls",
             "address", "pageurl", "landingpageurl"],
    "clicks": ["clicks", "click", "urlclicks", "totalclicks"],
    "impressions": ["impressions", "impression", "impr", "urlimpressions", "totalimpressions"],
    "position": ["position", "averageposition", "avgposition", "avgpos", "averagepos", "pos"],
}
REQUIRED = ["query", "page", "clicks", "impressions", "position"]

STOP = set("""a about above after again all also am an and any are as at be because been before being below
between both but by can could did do does doing down during each few for from further had has have having he her
here hers him his how i if in into is it its just me more most my no nor not now of off on once only or other our
out over own same she should so some such than that the their them then there these they this those through to
too under until up very was we were what when where which while who whom why will with would you your yours vs
versus etc get gets got let lets us per via often every without within""".split())

GENERIC_ANCHORS = {"click here", "read more", "here", "this", "learn more", "more", "link", "this link",
                   "this page", "this article", "this post", "click", "visit", "website", "check it out",
                   "find out more", "see more", "view more", "read this", "go here", "source", "page",
                   "more info", "read on", "continue reading", "this guide"}

TYPE_ORDER = ["exact", "partial", "related", "title"]
BUCKETS = ["exact", "partial", "related", "title_branded", "generic"]
# heuristic target mix for the TOTAL of existing + new body inlinks: (low %, high %)
MIX = {"exact": (10, 25), "partial": (30, 45), "related": (20, 35), "title_branded": (5, 15), "generic": (0, 0)}
MAX_SAME_ANCHOR = 0.30
BOILERPLATE_WEIGHT = 0.2
HEADING_TAGS = {"h2", "h3", "h4", "h5", "h6"}
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")

# cluster vector weights: search queries, title/h1, body text
W_QUERY, W_TITLE, W_BODY = 1.0, 0.5, 2.0
BODY_TERMS = 60  # top TF-IDF body terms per page used for clustering
DEFAULT_THRESHOLD = 0.22


class InputError(Exception):
    pass


# ---------- reading the export ----------

def decode(raw):
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def sniff_delimiter(text):
    first = next((ln for ln in text.splitlines() if ln.strip()), "")
    counts = {d: first.count(d) for d in (",", ";", "\t", "|")}
    best = max(counts, key=counts.get)
    return best if counts[best] else ","


def slug(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def map_columns(header, overrides):
    found = {}
    lowered = [h.strip().lower() for h in header]
    for field, wanted in overrides.items():
        if not wanted:
            continue
        if wanted.strip().lower() not in lowered:
            raise InputError('Column "%s" is not in the file. Columns found: %s' % (wanted, ", ".join(header)))
        found[field] = lowered.index(wanted.strip().lower())
    slugs = [slug(h) for h in header]
    for field, names in ALIASES.items():
        if field in found:
            continue
        for name in names:
            if name in slugs:
                found[field] = slugs.index(name)
                break
    missing = [f for f in REQUIRED if f not in found]
    if missing:
        flags = " ".join("--%s-col" % m for m in missing)
        hint = ""
        if "query" in missing or "page" in missing:
            hint = ("\nThe file needs the query and the page on the same row. The standard Search Console "
                    "download (Queries.csv, Pages.csv) does not have that. See the README for three ways to get it.")
        raise InputError("Could not find a column for: %s.\nColumns found: %s\nName them with %s.%s"
                         % (", ".join(missing), ", ".join(header) or "(none)", flags, hint))
    return found


def to_number(value):
    s = re.sub(r"[\s  %]", "", value or "")
    if not s or s in ("-", "--", "null", "NULL", "None", "nan", "NaN"):
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", "") if re.fullmatch(r"-?\d{1,3}(,\d{3})+", s) else s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def to_count(value):
    s = re.sub(r"[\s  ]", "", value or "")
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", s):
        return int(re.sub(r"[.,]", "", s))
    n = to_number(value)
    return int(round(n)) if n is not None and n >= 0 else 0


def page_key(url):
    """One key for http/https, www, a trailing slash, upper-case hosts, #fragments and utm_* parameters."""
    u = (url or "").strip()
    try:
        p = urlsplit(u)
    except ValueError:
        return u.lower()
    if not p.netloc:
        return u.split("#")[0].rstrip("/") or "/"
    host = p.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = p.path
    for index in ("/index.html", "/index.htm", "/index.php"):
        if path.lower().endswith(index):
            path = path[: -len(index) + 1]
    path = path.rstrip("/") or "/"
    params = sorted((k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not k.lower().startswith("utm_"))
    return host + path + ("?" + urlencode(params) if params else "")


def read_rows(path, overrides=None):
    raw = Path(path).read_bytes()
    text = decode(raw)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=sniff_delimiter(text))
    header = None
    for row in reader:
        if any(c.strip() for c in row):
            header = [c.strip() for c in row]
            break
    if header is None:
        raise InputError("The file is empty.")
    cols = map_columns(header, overrides or {})
    need = max(cols.values())
    rows, bad = [], 0
    for row in reader:
        if not any(c.strip() for c in row):
            continue
        if len(row) <= need:
            bad += 1
            continue
        query = " ".join(row[cols["query"]].split()).lower()
        page = row[cols["page"]].strip()
        if not page or not query or query in ("(not set)", "(other)", "null"):
            bad += 1
            continue
        pos = to_number(row[cols["position"]])
        if pos is None:
            bad += 1
            continue
        rows.append((query, page, to_count(row[cols["clicks"]]), to_count(row[cols["impressions"]]), pos))
    if not rows:
        raise InputError("No usable rows in the file. Columns found: %s" % ", ".join(header))
    return rows, bad


def read_pages(path):
    pages = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                raise InputError("%s line %d is not valid JSON." % (path, n))
            if "url" not in rec:
                raise InputError("%s line %d has no \"url\" field." % (path, n))
            pages.append(rec)
    if not pages:
        raise InputError("The pages file is empty: %s" % path)
    return pages


# ---------- text helpers ----------

def tokens(text):
    return re.findall(r"[a-z0-9]+", re.sub(r"['’]", "", (text or "").lower()))


def stem(w):
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def stems(text):
    return tuple(stem(t) for t in tokens(text))


def qkey(text):
    return " ".join(stems(text))


def is_numeric(t):
    return t.isdigit()


def phrase_regex(words):
    """Word-boundary, case-insensitive, tolerant of a plural s. 'tea' never matches inside 'teapot'."""
    parts = [re.escape(stem(w)) + "s?" for w in words]
    return re.compile(r"(?<![A-Za-z0-9])" + r"[\s\-]+".join(parts) + r"(?![A-Za-z0-9])", re.I)


def count_term(text, phrase):
    words = tokens(phrase)
    if not words:
        return 0
    return len(phrase_regex(words).findall(text))


def overlaps(span, spans):
    return any(span[0] < e and span[1] > s for s, e in spans)


def find_mentions(blocks, rx):
    """Matches of a phrase in body blocks that do not touch already linked text.
    Paragraph-like blocks come before headings. Returns (block index, start, end, tag)."""
    para, head = [], []
    for i, b in enumerate(blocks):
        text = b["text"]
        for m in rx.finditer(text):
            span = (m.start(), m.end())
            if overlaps(span, b.get("linked_spans") or []):
                continue
            (head if b.get("tag") in HEADING_TAGS else para).append((i, span[0], span[1], b.get("tag", "p")))
    return para + head


def sentence_at(text, start, end):
    pos = 0
    for part in SENTENCE_RE.split(text):
        i = text.find(part, pos)
        if i < 0:
            i = pos
        if i <= start < i + len(part) + 1:
            return i, i + len(part)
        pos = i + len(part)
    return 0, len(text)


def valid_ngram(toks, generic):
    if not toks or toks[0] in STOP or toks[-1] in STOP:
        return False
    if all(is_numeric(t) or t in STOP for t in toks):
        return False
    if all(stem(t) in generic for t in toks):
        return False
    return all(len(t) > 1 or is_numeric(t) for t in toks)


def contained(small, big):
    n = len(small)
    return n > 0 and any(big[i:i + n] == small for i in range(len(big) - n + 1))


def cosine(a, b):
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    dot = sum(v * b.get(k, 0.0) for k, v in a.items())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def unit(vec):
    n = math.sqrt(sum(v * v for v in vec.values()))
    return {k: v / n for k, v in vec.items()} if n else {}


def path_depth(url):
    return len([s for s in urlsplit(url).path.split("/") if s])


def short(url):
    p = urlsplit(url)
    return (p.path or "/") + (("?" + p.query) if p.query else "")


# ---------- internal PageRank ----------

def pagerank(nodes, edges, damping=0.85, iters=50):
    """edges: {(source, target): weight}. Dangling pages spread their mass evenly. Sums to 1."""
    n = len(nodes)
    if n == 0:
        return {}
    idx = {u: i for i, u in enumerate(nodes)}
    out = defaultdict(list)
    total = [0.0] * n
    for (a, b), w in edges.items():
        if a in idx and b in idx and a != b:
            out[idx[a]].append((idx[b], w))
            total[idx[a]] += w
    pr = [1.0 / n] * n
    for _ in range(iters):
        new = [(1.0 - damping) / n] * n
        dangling = sum(pr[i] for i in range(n) if total[i] == 0)
        for i in range(n):
            if total[i] > 0:
                share = damping * pr[i] / total[i]
                for j, w in out[i]:
                    new[j] += share * w
        add = damping * dangling / n
        pr = [x + add for x in new]
    return {u: pr[i] for u, i in idx.items()}


def ranks(pr):
    order = sorted(pr, key=lambda u: -pr[u])
    return {u: i + 1 for i, u in enumerate(order)}


# ---------- the analysis ----------

def analyse(rows, page_recs, opts):
    brands = [b.strip().lower() for b in (opts.get("brand") or "").split(",") if b.strip()]
    excludes = [e.strip().lower() for e in (opts.get("exclude") or "").split(",") if e.strip()]
    min_pos, max_pos = opts.get("min_position", 4.0), opts.get("max_position", 20.0)
    min_impr = opts.get("min_impressions", 50)
    max_src = opts.get("max_new_per_source", 3)
    max_tgt_links = opts.get("max_new_per_target", 8)
    max_targets = opts.get("max_targets", 50)
    threshold = opts.get("cluster_threshold", DEFAULT_THRESHOLD)
    forced_hubs = [page_key(h) for h in (opts.get("hub") or [])]

    def is_brand(q):
        return any(b in q for b in brands)

    def excluded(url):
        u = url.lower()
        return any(e in u for e in excludes)

    # ---- step 0: load + match
    pages = {}
    for rec in page_recs:
        k = page_key(rec["url"])
        if k in pages:
            continue
        pages[k] = rec
    dropped = {"noindex": 0, "non_200": 0, "excluded": 0}
    index_keys = []
    for k, rec in pages.items():
        if excluded(rec["url"]):
            dropped["excluded"] += 1
        elif rec.get("status", 200) != 200:
            dropped["non_200"] += 1
        elif rec.get("noindex"):
            dropped["noindex"] += 1
        else:
            index_keys.append(k)
    index_keys.sort()
    idxset = set(index_keys)
    N = len(index_keys)

    cell = {}  # (query, key) -> [clicks, impressions, pos*weight, weight]
    gsc_page_impr = defaultdict(int)
    gsc_example = {}
    for query, page, clicks, impr, pos in rows:
        if excluded(page):
            continue
        k = page_key(page)
        gsc_page_impr[k] += impr
        gsc_example.setdefault(k, page)
        if k not in idxset:
            continue
        c = cell.setdefault((query, k), [0, 0, 0.0, 0])
        c[0] += clicks
        c[1] += impr
        w = impr if impr > 0 else 1
        c[2] += pos * w
        c[3] += w
    gsc_keys = set(gsc_page_impr)
    matched = [k for k in gsc_keys if k in pages]
    unmatched = sorted((k for k in gsc_keys if k not in pages), key=lambda k: -gsc_page_impr[k])
    match_rate = len(matched) / len(gsc_keys) if gsc_keys else 0.0

    entries = defaultdict(list)  # qkey -> list of dict
    brand_queries = set()
    page_impr_nonbrand = defaultdict(int)
    for (query, k), (clicks, impr, pw, w) in cell.items():
        if is_brand(query):
            brand_queries.add(query)
            continue
        e = dict(query=query, key=k, clicks=clicks, impr=impr, pos=pw / w if w else 0.0)
        entries[qkey(query)].append(e)
        page_impr_nonbrand[k] += impr

    # ---- step 1: ownership
    owner = {}
    multi = 0
    owned = defaultdict(list)
    for qk, lst in entries.items():
        if len(lst) > 1:
            multi += 1
        best = sorted(lst, key=lambda e: (-e["clicks"], -e["impr"], e["pos"]))[0]
        owner[qk] = best["key"]
        owned[best["key"]].append(best)
    for k in owned:
        owned[k].sort(key=lambda e: (-e["impr"], e["query"]))

    def in_band(e):
        return min_pos <= e["pos"] <= max_pos and e["impr"] >= min_impr

    # ---- step 2: targets
    opp = {}
    for k, lst in owned.items():
        s = sum(e["impr"] * (1 - (e["pos"] - 1) / 30.0) for e in lst if in_band(e))
        if s > 0:
            opp[k] = s
    target_keys = sorted(opp, key=lambda k: (-opp[k], k))[:max_targets]
    max_opp = max(opp.values()) if opp else 1.0

    def main_keyword(k):
        lst = owned.get(k) or []
        band = [e for e in lst if in_band(e)]
        if band:
            return band[0]["query"]
        return lst[0]["query"] if lst else ""

    # ---- site text: tokens, df, surface forms
    surface = defaultdict(Counter)
    body_text = {}
    body_tokens = {}
    for k in index_keys:
        text = "\n".join(b["text"] for b in pages[k].get("blocks", []))
        body_text[k] = text
        toks = tokens(text)
        body_tokens[k] = toks
        for t in toks:
            surface[stem(t)][t] += 1
    df = Counter()
    for k in index_keys:
        seen_terms = set(stem(t) for t in body_tokens[k] if t not in STOP and not is_numeric(t))
        seen_terms |= set(t for t in stems((pages[k].get("title") or "") + " " + (pages[k].get("h1") or ""))
                          if t not in STOP and not is_numeric(t))
        df.update(seen_terms)
    idf = lambda d: math.log((N + 1.0) / (d + 0.5))  # noqa: E731
    generic_terms = {t for t, d in df.items() if N >= 6 and d / float(N) >= 0.5}

    def term_idf(t):
        return idf(df.get(t, 0))

    def rare(t):
        return N < 10 or df.get(t, 0) / float(N) <= 0.2

    # how many pages own a query that contains each 1-3 word phrase (very common phrases are poor anchors)
    q_gram_pages = defaultdict(set)
    for k, lst in owned.items():
        for e in lst:
            tk = [stem(x) for x in tokens(e["query"])]
            for n in (1, 2, 3):
                for i in range(len(tk) - n + 1):
                    q_gram_pages[tuple(tk[i:i + n])].add(k)

    # ---- step 5: vectors, clusters, hubs
    vec = {}
    for k in index_keys:
        qv = Counter()
        for e in owned.get(k, []):
            for t in stems(e["query"]):
                if t not in STOP and not is_numeric(t):
                    qv[t] += e["impr"]
        tv = Counter()
        rec = pages[k]
        for t in stems((rec.get("title") or "") + " " + (rec.get("h1") or "")):
            if t not in STOP and not is_numeric(t):
                tv[t] += 1
        bc = Counter(stem(t) for t in body_tokens[k] if t not in STOP and not is_numeric(t) and len(t) > 1)
        bv = {t: (1 + math.log(c)) * term_idf(t) for t, c in bc.items()}
        bv = dict(sorted(bv.items(), key=lambda kv: -kv[1])[:BODY_TERMS])
        comb = defaultdict(float)
        for weight, comp in ((W_QUERY, {t: c * term_idf(t) for t, c in qv.items()}),
                             (W_TITLE, {t: c * term_idf(t) for t, c in tv.items()}),
                             (W_BODY, bv)):
            for t, v in unit(comp).items():
                comb[t] += weight * v
        vec[k] = dict(comb)

    parent = {k: k for k in index_keys}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    sims = {}
    for i, a in enumerate(index_keys):
        for b in index_keys[i + 1:]:
            s = cosine(vec[a], vec[b])
            sims[(a, b)] = s
            if s >= threshold:
                parent[find(a)] = find(b)
    groups = defaultdict(list)
    for k in index_keys:
        groups[find(k)].append(k)
    raw_clusters = [sorted(v) for v in groups.values() if len(v) >= 2]

    def page_total(k):
        return page_impr_nonbrand.get(k, 0)

    cluster_defs = []
    for members in raw_clusters:
        hub = sorted(members, key=lambda k: (-page_total(k), path_depth(pages[k]["url"]), k))[0]
        for fh in forced_hubs:
            if fh in members:
                hub = fh
        weight = defaultdict(float)
        pres = Counter()
        for k in members:
            for t, v in vec[k].items():
                weight[t] += v
                pres[t] += 1
        cand = [t for t in weight if pres[t] >= 2 and t not in STOP and t not in generic_terms]
        cand.sort(key=lambda t: (-pres[t] * weight[t], t))
        name = " ".join(surface[t].most_common(1)[0][0] if surface[t] else t for t in cand[:2]) if cand else pages[hub].get("h1", "")
        cluster_defs.append(dict(members=members, hub=hub, name=name, impr=sum(page_total(k) for k in members)))
    cluster_defs.sort(key=lambda c: (-c["impr"], c["hub"]))
    cluster_of = {}
    for i, c in enumerate(cluster_defs, 1):
        c["id"] = i
        for k in c["members"]:
            cluster_of[k] = i
    cluster_by_id = {c["id"]: c for c in cluster_defs}

    # ---- step 4: link graph
    body_out = {k: set() for k in index_keys}
    boil_out = {k: set() for k in index_keys}
    body_in = defaultdict(list)  # target -> [(source, anchor)]
    for k in index_keys:
        seen_pair = set()
        for l in pages[k].get("links", []):
            t = page_key(l["href"])
            if t == k or t not in idxset:
                continue
            if l.get("zone") == "body":
                body_out[k].add(t)
                if (t, (l.get("anchor") or "").lower()) not in seen_pair:
                    seen_pair.add((t, (l.get("anchor") or "").lower()))
                    body_in[t].append((k, l.get("anchor") or ""))
            else:
                boil_out[k].add(t)
    edges = {}
    for k in index_keys:
        for t in boil_out[k]:
            edges[(k, t)] = BOILERPLATE_WEIGHT
        for t in body_out[k]:
            edges[(k, t)] = 1.0
    pr_before = pagerank(index_keys, edges)
    rank_before = ranks(pr_before)
    max_pr = max(pr_before.values()) if pr_before else 1.0

    # ---- profiles: anchor phrase pools and related terms
    ngram_cache = {}

    def page_ngrams(k):
        if k not in ngram_cache:
            c = Counter()
            for seg in re.split(r"[.!?;:,()\n\"]+", body_text[k]):  # never join words across punctuation
                toks = tokens(seg)
                for n in (1, 2, 3):
                    for i in range(len(toks) - n + 1):
                        g = toks[i:i + n]
                        if valid_ngram(g, generic_terms):
                            c[tuple(stem(x) for x in g)] += 1
                            surface[("ng",) + tuple(stem(x) for x in g)][" ".join(g)] += 1
            ngram_cache[k] = c
        return ngram_cache[k]

    ng_df = None

    def site_ng_df():
        nonlocal ng_df
        if ng_df is None:
            ng_df = Counter()
            for k in index_keys:
                ng_df.update(page_ngrams(k).keys())
        return ng_df

    def clean_title(t):
        return re.split(r"\s+[|\u2013\u2014-]\s+", (t or "").strip())[0].strip()

    def title_phrases(k):
        rec = pages[k]
        texts = [rec.get("h1") or "", clean_title(rec.get("title"))]
        out = []
        for t in texts:
            tk = tokens(t)
            if 2 <= len(tk) <= 8 and not all(x in STOP for x in tk):
                out.append(" ".join(tk))
            content = [x for x in tk if x not in STOP and not is_numeric(x)]
            rarest = min(content, key=lambda x: (df.get(stem(x), 0), x)) if content else None
            for seg in re.split(r"[:;,.!?()\u2013\u2014|]", t):  # never join words across punctuation
                st = tokens(seg)
                for n in (2, 3, 4):
                    for i in range(len(st) - n + 1):
                        g = st[i:i + n]
                        if valid_ngram(g, set()) and not any(x in STOP for x in g) and rarest in g:
                            out.append(" ".join(g))
        seen, res = set(), []
        for p in out:
            if p not in seen:
                seen.add(p)
                res.append(p)
        return res

    related_cache = {}

    def related_terms(k):
        if k in related_cache:
            return related_cache[k]
        main = main_keyword(k)
        main_st = stems(main)
        words = pages[k].get("word_count") or len(body_tokens[k])
        scores = defaultdict(lambda: [0.0, 0.0, set()])  # key -> [sc score, cluster score, sources]
        # (a) Search Console
        for e in owned.get(k, []):
            toks = tokens(e["query"])
            for n in (1, 2, 3):
                for i in range(len(toks) - n + 1):
                    g = toks[i:i + n]
                    gs = tuple(stem(x) for x in g)
                    if not valid_ngram(g, set()) or all(x in generic_terms for x in gs):
                        continue
                    if n > 1 and any(x in STOP for x in g):
                        continue
                    if contained(gs, main_st) or not any(rare(x) for x in gs) or len(q_gram_pages[gs]) >= 3:
                        continue
                    scores[gs][0] += e["impr"]
                    scores[gs][2].add("Search Console")
                    surface[("ng",) + gs][" ".join(g)] += 3
        # (b) other pages in the same cluster
        cid = cluster_of.get(k)
        if cid:
            peers = [p for p in cluster_by_id[cid]["members"] if p != k]
            d = site_ng_df()
            tot = Counter()
            present = Counter()
            for p in peers:
                for g, c in page_ngrams(p).items():
                    tot[g] += c
                    present[g] += 1
            need = min(2, len(peers))
            own_terms = set(t for e in owned.get(k, []) for t in stems(e["query"])) | set(
                stems((pages[k].get("title") or "") + " " + (pages[k].get("h1") or "")))
            own_terms -= STOP
            own_terms -= generic_terms
            peer_topic = set()
            for p in peers:
                peer_topic |= set(t for e in owned.get(p, []) for t in stems(e["query"]))
                peer_topic |= set(stems((pages[p].get("title") or "") + " " + (pages[p].get("h1") or "")))
            peer_topic -= STOP
            for g, c in tot.items():
                if present[g] < need or contained(g, main_st):
                    continue
                if len(g) == 1:
                    if present[g] < 0.5 * len(peers) or len(g[0]) < 5 or c < 3:
                        continue
                    if g[0] not in peer_topic and g[0] not in own_terms:
                        continue  # single words must be topic words from the cluster's titles or queries
                elif not any(rare(x) for x in set(g) & own_terms) or any(x in STOP for x in g):
                    continue
                if not any(rare(x) for x in g):
                    continue
                outside = d[g] - present[g] - (1 if g in page_ngrams(k) else 0)
                if outside / float(max(N, 1)) > 0.25:
                    continue
                s = math.log(1 + c) * idf(d[g]) * (present[g] / float(len(peers)))
                if set(g) & peer_topic:
                    s *= 2.5  # the cluster's own titles and queries use this word
                scores[g][1] += s
                scores[g][2].add("Cluster pages")
        max_a = max([v[0] for v in scores.values()] + [1e-9])
        max_b = max([v[1] for v in scores.values()] + [1e-9])
        ranked = sorted(scores.items(), key=lambda kv: (-round(kv[1][0] / max_a + 0.8 * kv[1][1] / max_b, 6), -len(kv[0]), kv[0]))
        chosen = []
        for g, (a, b, src) in ranked:
            if any(contained(g, c[0]) for c in chosen):
                continue
            term = surface[("ng",) + g].most_common(1)[0][0] if surface[("ng",) + g] else " ".join(g)
            srcname = " + ".join(s for s in ("Search Console", "Cluster pages") if s in src)
            chosen.append((g, term, srcname, a / max_a + 0.8 * b / max_b))
            if len(chosen) >= 12:
                break
        text = body_text[k]
        out = []
        if main:
            out.append(term_row(main, "main", "Search Console", 99.0, text, words))
        for g, term, srcname, sc in chosen:
            out.append(term_row(term, "related", srcname, sc, text, words))
        related_cache[k] = out
        return out

    def term_row(term, role, source, score, text, words):
        count = count_term(text, term)
        if role == "main":
            low, high = max(2, words // 300), max(3, words // 150)
        else:
            low, high = 1, max(2, words // 400)
        status = "missing" if count == 0 else "under" if count < low else "over" if count > high else "ok"
        return dict(term=term, role=role, source=source, score=score, current=count, low=low, high=high, status=status)

    profile_cache = {}
    main_stems = {k: stems(main_keyword(k)) for k in owned if main_keyword(k)}

    def profile(k):
        if k in profile_cache:
            return profile_cache[k]
        main = main_keyword(k)
        main_toks = tokens(main)
        lst = owned.get(k, [])
        partial = []
        for e in lst:
            if e["query"] != main and len(tokens(e["query"])) >= 2:
                partial.append(e["query"])
        for i in range(len(main_toks)):
            v = main_toks[:i] + main_toks[i + 1:]
            if len(v) >= 2 and valid_ngram(v, set()):
                partial.append(" ".join(v))
        topic_words = set(t for e in lst for t in stems(e["query"])) | set(
            stems((pages[k].get("title") or "") + " " + (pages[k].get("h1") or ""))) - STOP
        related = []
        for r in related_terms(k):
            rt = tokens(r["term"])
            if r["role"] != "related" or len(rt) < 2:
                continue
            # cluster-page terms make an anchor only when they end on one of the target's own topic
            # words (English noun phrases end on the noun), so "thick clay holds" is not an anchor
            if "Search Console" not in r["source"] and (stem(rt[-1]) not in topic_words
                    or sum(stem(x) in topic_words for x in rt) < 2):
                continue
            related.append(r["term"])
        titles = title_phrases(k)
        pool, seen = [], set()

        def add(phrase, typ):
            key = qkey(phrase)
            if not key or key in seen or phrase in GENERIC_ANCHORS:
                return
            if len(tokens(phrase)) < 1 or all(t in STOP for t in tokens(phrase)):
                return
            ok = owner.get(key)
            if ok is not None and ok != k:
                return  # ownership: another page owns this exact query
            if ok != k:
                ps = stems(phrase)
                for p_, ms in main_stems.items():
                    if p_ != k and len(ps) < len(ms) and contained(ps, ms):
                        return  # a piece of another page's main keyword
            seen.add(key)
            pool.append((phrase, typ))

        if main:
            add(main, "exact")
        for p in partial:
            add(p, "partial")
        for p in related:
            add(p, "related")
        for p in titles:
            add(p, "title")
        prof = dict(key=k, main=main, pool=pool,
                    sets={"exact": {qkey(main)} if main else set(), "partial": {qkey(p) for p in partial},
                          "related": {qkey(p) for p in related}, "title": {qkey(p) for p in titles}},
                    h1=qkey(pages[k].get("h1") or ""), title=qkey(clean_title(pages[k].get("title"))))
        profile_cache[k] = prof
        return prof

    def classify(anchor, prof):
        a = " ".join(tokens(anchor))
        raw = (anchor or "").strip().lower()
        if not a or raw.startswith(("http://", "https://", "www.")) or raw == "[image]":
            return "other"
        if raw in GENERIC_ANCHORS or a in GENERIC_ANCHORS:
            return "generic"
        if any(b in raw for b in brands):
            return "branded"
        ak = qkey(anchor)
        s = prof["sets"]
        main = qkey(prof["main"]) if prof["main"] else ""
        if main and ak == main:
            return "exact"
        if ak in s["partial"] or (main and contained(tuple(main.split()), tuple(ak.split()))):
            return "partial"
        if ak in s["related"]:
            return "related"
        if (prof["h1"] and contained(tuple(prof["h1"].split()), tuple(ak.split()))) or ak in s["title"] \
                or (len(ak.split()) >= 2 and (contained(tuple(ak.split()), tuple(prof["h1"].split()))
                                               or contained(tuple(ak.split()), tuple(prof["title"].split())))):
            return "title"
        return "other"

    def bucket_of(typ):
        return "title_branded" if typ in ("title", "branded") else typ

    # ---- hub / spoke gaps (needed before candidates)
    gaps = []  # dict(cluster, kind, source, target)
    gap_pairs = {}
    for c in cluster_defs:
        hub = c["hub"]
        for k in c["members"]:
            if k == hub:
                continue
            if hub not in body_out[k]:
                gaps.append(dict(cluster=c["id"], kind="spoke_missing_hub_link", source=k, target=hub))
                gap_pairs[(k, hub)] = "spoke_to_hub"
            if k not in body_out[hub]:
                gaps.append(dict(cluster=c["id"], kind="hub_missing_spoke_link", source=hub, target=k))
                gap_pairs[(hub, k)] = "hub_to_spoke"

    inlink_count = {k: len({s for s, _ in body_in.get(k, [])}) for k in index_keys}
    orphans = [k for k in index_keys if inlink_count[k] == 0]

    # ---- step 6: candidates
    pair_list = []
    for t in target_keys:
        for s in index_keys:
            if s != t:
                pair_list.append((s, t))
    have = set(pair_list)
    for pair in gap_pairs:
        if pair not in have:
            pair_list.append(pair)
    cands = []
    for s, t in pair_list:
        if t in body_out[s]:
            continue  # already has a body link
        prof = profile(t)
        gap = gap_pairs.get((s, t))
        blocks = pages[s].get("blocks", [])
        source_low = body_text[s].lower()
        options = []
        for phrase, typ in prof["pool"]:
            words = tokens(phrase)
            if stem(words[0]) not in source_low and words[0] not in source_low:
                continue
            ms = find_mentions(blocks, phrase_regex(words))
            if ms:
                options.append(dict(phrase=phrase, type=typ, matches=ms))
        order = {t_: i for i, t_ in enumerate(TYPE_ORDER)}
        options.sort(key=lambda o: (order[o["type"]], -len(o["phrase"])))
        new_sentence = not options
        if gap and prof["pool"]:
            # fallback when no mention fits the anchor limits: say which anchor to use in a new sentence
            fallback = [dict(phrase=ph, type=ty, matches=[None]) for ph, ty in prof["pool"][:10]]
            fallback.sort(key=lambda o: order[o["type"]])
            options = options + fallback
        if not options:
            continue
        rel = cosine(vec[s], vec[t])
        base = rel * 0.5 + (pr_before[s] / max_pr) * 0.3 + (0.2 if cluster_of.get(s) and cluster_of.get(s) == cluster_of.get(t) else 0.0)
        share = opp.get(t, 0.0) / max_opp
        if gap:
            share = max(share, 0.5)
        score = base * share
        if new_sentence:
            score *= 0.7
        if gap:
            score += 0.1
        cands.append(dict(source=s, target=t, options=options, score=score, gap=gap, new_sentence=new_sentence))
    cands.sort(key=lambda c: (-c["score"], c["source"], c["target"]))

    # ---- step 7: anchor state, greedy selection
    existing = {}  # target -> Counter of (anchor lower) and bucket counts
    ex_text = defaultdict(Counter)
    ex_bucket = defaultdict(Counter)
    ex_display = defaultdict(dict)
    for t in set(t for _, t in pair_list) | set(target_keys):
        prof = profile(t)
        for s, anchor in body_in.get(t, []):
            typ = classify(anchor, prof)
            low = " ".join(anchor.lower().split())
            ex_text[t][(low, typ)] += 1
            ex_bucket[t][bucket_of(typ)] += 1
            ex_display[t].setdefault(low, anchor)
    new_text = defaultdict(Counter)
    new_bucket = defaultdict(Counter)
    new_by_source = Counter()
    new_by_target = Counter()
    used_spans = defaultdict(list)
    suggestions = []

    def total_links(t):
        return sum(ex_bucket[t].values()) + sum(new_bucket[t].values())

    def text_count(t, low):
        return sum(c for (l, _), c in ex_text[t].items() if l == low) + new_text[t][low]

    for c in cands:
        s, t = c["source"], c["target"]
        if new_by_source[s] >= max_src or new_by_target[t] >= max_tgt_links:
            continue
        chosen = None
        after = total_links(t) + 1
        for o in c["options"]:
            b = bucket_of(o["type"])
            hi = MIX[b][1] / 100.0
            if ex_bucket[t][b] + new_bucket[t][b] + 1 > max(1.0, hi * after):
                continue
            low = " ".join(o["phrase"].lower().split())
            if text_count(t, low) + 1 > max(1.0, MAX_SAME_ANCHOR * after):
                continue
            for m in o["matches"]:
                if m is None or not overlaps((m[1], m[2]), [(sp[1], sp[2]) for sp in used_spans[s] if sp[0] == m[0]]):
                    chosen = (o, m)
                    break
            if chosen:
                break
        if not chosen:
            continue
        o, m = chosen
        if m is None:
            sentence, anchor = "", o["phrase"]
            parts = ("", anchor, "")
        else:
            blk = pages[s]["blocks"][m[0]]["text"]
            ss, se = sentence_at(blk, m[1], m[2])
            sentence = blk[ss:se]
            anchor = blk[m[1]:m[2]]
            parts = (blk[ss:m[1]], anchor, blk[m[2]:se])
            used_spans[s].append((m[0], m[1], m[2]))
        low = " ".join(anchor.lower().split())
        b = bucket_of(o["type"])
        new_text[t][low] += 1
        new_bucket[t][b] += 1
        new_by_source[s] += 1
        new_by_target[t] += 1
        suggestions.append(dict(source=s, target=t, anchor=anchor, type=o["type"], sentence=sentence, parts=parts,
                                score=c["score"], new_sentence=m is None, gap=c["gap"] or ""))
    suggestions.sort(key=lambda x: (-x["score"], x["source"], x["target"]))
    for i, sg in enumerate(suggestions, 1):
        sg["priority"] = i
        near = ""
        tk = sg["target"]
        own = set(t for e in owned.get(tk, []) for t in stems(e["query"])) | set(
            stems((pages[tk].get("title") or "") + " " + (pages[tk].get("h1") or ""))) - STOP
        # a term from a sister page counts only if it shares a word with the target's own topic,
        # so a kettle page is not told to mention "yixing"
        cands = [r for r in related_terms(tk) if r["role"] == "related"
                 and ("Search Console" in r["source"] or set(stems(r["term"])) & own)]
        # terms from the target's own Search Console queries first, then cluster terms
        cands.sort(key=lambda r: (0 if "Search Console" in r["source"] else 1,
                                  0 if r["status"] in ("missing", "under") else 1))
        for r in cands:
            if count_term(sg["sentence"], r["term"]) or contained(stems(r["term"]), stems(sg["anchor"])) \
                    or contained(stems(sg["anchor"]), stems(r["term"])):
                continue
            near = r["term"]
            break
        sg["near_term"] = near

    # ---- PageRank after
    edges_after = dict(edges)
    for sg in suggestions:
        edges_after[(sg["source"], sg["target"])] = 1.0
    pr_after = pagerank(index_keys, edges_after)
    rank_after = ranks(pr_after)

    # ---- anchor plan rows
    plan_targets = sorted(set(target_keys) | {sg["target"] for sg in suggestions},
                          key=lambda k: (-opp.get(k, 0.0), k))
    anchor_plan = []
    for t in plan_targets:
        prof = profile(t)
        rows_t = defaultdict(lambda: dict(existing=0, new=0, type="other", display=""))
        for (low, typ), cnt in ex_text[t].items():
            r = rows_t[low]
            r["existing"] += cnt
            r["type"] = typ
            r["display"] = ex_display[t].get(low, low)
        for sg in suggestions:
            if sg["target"] == t:
                low = " ".join(sg["anchor"].lower().split())
                r = rows_t[low]
                r["new"] += 1
                r["type"] = sg["type"]
                r["display"] = r["display"] or sg["anchor"]
        total = sum(r["existing"] + r["new"] for r in rows_t.values())
        arows = []
        for low, r in sorted(rows_t.items(), key=lambda kv: (-(kv[1]["existing"] + kv[1]["new"]), kv[0])):
            tot = r["existing"] + r["new"]
            arows.append(dict(anchor=r["display"] or low, key=low, type=r["type"], existing=r["existing"], new=r["new"],
                              total=tot, share=100.0 * tot / total if total else 0.0))
        bsum = Counter()
        bnew = Counter()
        for r in arows:
            bsum[bucket_of(r["type"])] += r["total"]
            bnew[bucket_of(r["type"])] += r["new"]
        summary = []
        for b in BUCKETS + ["other"]:
            share = 100.0 * bsum[b] / total if total else 0.0
            if b == "other":
                status, rng = "info", ""
            else:
                lo, hi = MIX[b]
                rng = "%d-%d%%" % (lo, hi) if b != "generic" else "0%"
                status = "over" if share > hi + 1e-9 else "under" if share < lo - 1e-9 else "ok"
            summary.append(dict(bucket=b, total=bsum[b], new=bnew[b], share=share, range=rng, status=status))
        anchor_plan.append(dict(target=t, total=total, rows=arows, summary=summary))

    # ---- related-terms output set
    related_out = []
    for t in plan_targets:
        if owned.get(t):
            related_out.append(dict(target=t, main=main_keyword(t), terms=related_terms(t)))

    # ---- clusters output
    cross_share = {}
    for k in index_keys:
        srcs = {s for s, _ in body_in.get(k, [])}
        if srcs:
            other = [s for s in srcs if cluster_of.get(s) != cluster_of.get(k)]
            cross_share[k] = 100.0 * len(other) / len(srcs)
    sugg_inlinks = Counter(sg["target"] for sg in suggestions)

    return dict(
        pages=pages, index_keys=index_keys, N=N, dropped=dropped, rows=len(rows),
        gsc_pages=len(gsc_keys), matched=len(matched), match_rate=match_rate,
        unmatched=[(gsc_example[k], gsc_page_impr[k]) for k in unmatched],
        owner=owner, multi_page_queries=multi, queries=len(entries), brand_queries=len(brand_queries),
        owned=owned, opp=opp, targets=target_keys, main_keyword=main_keyword, in_band=in_band,
        clusters=cluster_defs, cluster_of=cluster_of, gaps=gaps, orphans=orphans, inlinks=inlink_count,
        body_in=body_in, body_out=body_out, pr_before=pr_before, pr_after=pr_after, rank_before=rank_before,
        rank_after=rank_after, suggestions=suggestions, anchor_plan=anchor_plan, related=related_out,
        cross_share=cross_share, sugg_inlinks=sugg_inlinks, opts=dict(opts), vec=vec, threshold=threshold,
        sims=sims, edges=edges,
    )


# ---------- outputs ----------

def fmt_pct(x):
    return "%.1f" % x


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def url_of(R, k):
    return R["pages"][k]["url"]


def title_of(R, k):
    return R["pages"][k].get("title") or R["pages"][k].get("h1") or ""


def write_csvs(R, out):
    pages = R["pages"]
    write_csv(out / "links_to_add.csv",
              ["priority", "source_url", "source_title", "target_url", "target_title", "target_main_keyword", "anchor",
               "anchor_type", "sentence", "related_term_to_mention", "needs_new_sentence", "hub_spoke_gap", "score"],
              [[s["priority"], url_of(R, s["source"]), title_of(R, s["source"]), url_of(R, s["target"]),
                title_of(R, s["target"]), R["main_keyword"](s["target"]), s["anchor"], s["type"], s["sentence"],
                s["near_term"], "yes" if s["new_sentence"] else "no", s["gap"] or "no", "%.4f" % s["score"]]
               for s in R["suggestions"]])
    rows = []
    for ap in R["anchor_plan"]:
        for r in ap["rows"]:
            rows.append([url_of(R, ap["target"]), "anchor", r["anchor"], r["type"], r["existing"], r["new"], r["total"],
                         fmt_pct(r["share"]), "", ""])
        for r in ap["summary"]:
            rows.append([url_of(R, ap["target"]), "type_summary", "", r["bucket"], r["total"] - r["new"], r["new"],
                         r["total"], fmt_pct(r["share"]), r["range"], r["status"]])
    write_csv(out / "anchor_plan.csv", ["target_url", "row_kind", "anchor", "type", "existing", "new", "total",
                                         "share_pct", "target_range", "status"], rows)
    rows = []
    for rt in R["related"]:
        for t in rt["terms"]:
            rows.append([url_of(R, rt["target"]), rt["main"], t["term"], t["role"], t["source"], t["current"], t["low"],
                         t["high"], t["status"]])
    write_csv(out / "related_terms.csv", ["target_url", "main_keyword", "term", "role", "source", "current_count",
                                           "suggested_min", "suggested_max", "status"], rows)
    rows = []
    for c in R["clusters"]:
        members = c["members"]
        gaps_c = [g for g in R["gaps"] if g["cluster"] == c["id"]]
        orph = [k for k in members if k in R["orphans"]]
        shares = [R["cross_share"][k] for k in members if k in R["cross_share"]]
        avg = sum(shares) / len(shares) if shares else 0.0
        rows.append([c["id"], c["name"], url_of(R, c["hub"]), "summary", "", "%d pages, %d link gaps, %d orphans"
                     % (len(members), len(gaps_c), len(orph)), "", fmt_pct(avg)])
        for g in gaps_c:
            sug = next((s for s in R["suggestions"] if s["source"] == g["source"] and s["target"] == g["target"]), None)
            if g["kind"] == "spoke_missing_hub_link":
                detail = "spoke has no body link to the hub"
                page_ = g["source"]
            else:
                detail = "hub has no body link to this spoke"
                page_ = g["target"]
            if sug:
                text = "anchor \"%s\"%s" % (sug["anchor"], " (needs a new sentence)" if sug["new_sentence"] else "")
            else:
                text = "no suggestion fitted the limits"
            rows.append([c["id"], c["name"], url_of(R, c["hub"]), g["kind"], url_of(R, page_), detail, text, ""])
        for k in orph:
            rows.append([c["id"], c["name"], url_of(R, c["hub"]), "orphan", url_of(R, k), "no body inlinks", "", ""])
        for k in members:
            if k in R["cross_share"]:
                rows.append([c["id"], c["name"], url_of(R, c["hub"]), "cross_cluster_share", url_of(R, k),
                             "share of body inlinks from outside the cluster", "", fmt_pct(R["cross_share"][k])])
    write_csv(out / "clusters.csv", ["cluster_id", "cluster_name", "hub", "row_type", "page", "detail", "suggestion",
                                      "cross_cluster_share_pct"], rows)
    imp = defaultdict(int)
    for k in R["index_keys"]:
        for e in R["owned"].get(k, []):
            imp[k] += e["impr"]
    cid = R["cluster_of"]
    write_csv(out / "orphans.csv", ["page_url", "title", "impressions", "cluster_id", "suggested_inlinks"],
              [[url_of(R, k), title_of(R, k), imp[k], cid.get(k, ""), R["sugg_inlinks"].get(k, 0)] for k in R["orphans"]])


def build_summary(R, exit_code, reason):
    top = []
    for t in R["targets"][:50]:
        top.append(dict(url=url_of(R, t), main_keyword=R["main_keyword"](t), opportunity=round(R["opp"][t], 1),
                        new_links=sum(1 for s in R["suggestions"] if s["target"] == t),
                        pagerank_before=R["pr_before"][t], pagerank_after=R["pr_after"][t],
                        rank_before=R["rank_before"][t], rank_after=R["rank_after"][t]))
    body_inlinks = {url_of(R, k): sorted(url_of(R, s) for s, _ in R["body_in"].get(k, [])) for k in R["index_keys"]}
    return {
        "version": VERSION, "generated": datetime.date.today().isoformat(), "exit_code": exit_code, "reason": reason,
        "counts": {"gsc_rows": R["rows"], "gsc_pages": R["gsc_pages"], "crawled_pages": len(R["pages"]),
                   "indexable_pages": R["N"], "matched_pages": R["matched"], "queries": R["queries"],
                   "queries_with_more_than_one_page": R["multi_page_queries"], "brand_queries_ignored": R["brand_queries"],
                   "targets": len(R["targets"]), "suggestions": len(R["suggestions"]), "clusters": len(R["clusters"]),
                   "orphans": len(R["orphans"]), "needs_new_sentence": sum(1 for s in R["suggestions"] if s["new_sentence"])},
        "match_rate": round(R["match_rate"], 4),
        "dropped_pages": R["dropped"],
        "unmatched_gsc_pages": [{"url": u, "impressions": i} for u, i in R["unmatched"][:20]],
        "options": {k: v for k, v in R["opts"].items()},
        "pagerank_sum_before": round(sum(R["pr_before"].values()), 6),
        "pagerank_sum_after": round(sum(R["pr_after"].values()), 6),
        "targets": top,
        "clusters": [{"id": c["id"], "name": c["name"], "hub": url_of(R, c["hub"]),
                      "pages": [url_of(R, k) for k in c["members"]]} for c in R["clusters"]],
        "orphans": [url_of(R, k) for k in R["orphans"]],
        "body_inlinks": body_inlinks,
    }


CSS = """
:root { --bg:#f6f7f9; --panel:#ffffff; --fg:#17202b; --mute:#5b6675; --line:#e2e6eb; --accent:#0f766e; --chip:#eef1f4; --bad:#b42318; --warn:#9a5b00; --good:#1f7a4c; --bar:#cfd6de; --mark:#fff0b3;
  --font:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif; --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; color-scheme:light }
@media (prefers-color-scheme: dark) { :root { --bg:#0f1318; --panel:#161b22; --fg:#e6ebf1; --mute:#9aa5b4; --line:#272f39; --accent:#2cc9b4; --chip:#1f2630; --bad:#f97066; --warn:#f2b54a; --good:#4ade80; --bar:#33404d; --mark:#5c4a00; color-scheme:dark } }
* { box-sizing:border-box }
body { margin:0; background:var(--bg); color:var(--fg); font:15px/1.5 var(--font) }
.wrap { max-width:1180px; margin:0 auto; padding:28px 16px 64px }
h1 { font-size:26px; line-height:1.2; margin:0 0 6px; letter-spacing:-.01em }
h2 { font-size:18px; margin:26px 0 10px }
h3 { font-size:16px; margin:0 0 6px; overflow-wrap:anywhere }
.sub { color:var(--mute); margin:0 0 22px; overflow-wrap:anywhere }
.tiles { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:10px; margin-bottom:16px }
.tile { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:14px 16px }
.tile b { display:block; font-size:26px; line-height:1.1; font-variant-numeric:tabular-nums }
.tile span { color:var(--mute); font-size:13px }
.box { background:var(--panel); border:1px solid var(--line); border-left:3px solid var(--accent); border-radius:10px; padding:14px 16px; margin-bottom:18px }
.box.warn { border-left-color:var(--warn) }
.box p { margin:0 0 6px } .box p:last-child { margin:0 }
.box ul { margin:6px 0 0; padding-left:20px; color:var(--mute) }
.tabs { display:flex; gap:6px; flex-wrap:wrap; margin:22px 0 12px; border-bottom:1px solid var(--line) }
.tabs button { font:inherit; font-weight:600; color:var(--mute); background:none; border:0; border-bottom:2px solid transparent; padding:10px 12px; cursor:pointer }
.tabs button[aria-selected="true"] { color:var(--fg); border-bottom-color:var(--accent) }
.tools { display:flex; gap:8px; flex-wrap:wrap; margin-bottom:12px }
.tools input, .tools select { font:inherit; color:var(--fg); background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:8px 10px; min-width:0; max-width:100% }
.tools input { flex:1 1 220px }
.scroll { overflow-x:auto; background:var(--panel); border:1px solid var(--line); border-radius:10px }
table { border-collapse:collapse; width:100%; font-size:14px }
th, td { text-align:left; padding:8px 10px; border-top:1px solid var(--line); vertical-align:top }
thead th { border-top:0; color:var(--mute); font-size:12px; text-transform:uppercase; letter-spacing:.04em; white-space:nowrap }
td.num, th.num { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap }
.url { font:13px/1.4 var(--mono); overflow-wrap:anywhere }
mark { background:var(--mark); color:inherit; padding:0 2px; border-radius:3px }
.card { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:14px 16px; margin-bottom:12px }
.meta { color:var(--mute); font-size:13px }
.chip { display:inline-block; background:var(--chip); border-radius:99px; padding:1px 9px; font-size:12px; font-weight:600; color:var(--mute); white-space:nowrap }
.chip.ok, .ok { color:var(--good) } .chip.over, .over, .chip.missing, .missing { color:var(--bad) } .chip.under, .under { color:var(--warn) }
.mix { display:grid; grid-template-columns:110px minmax(120px,1fr) 150px; gap:4px 10px; align-items:center; margin:8px 0 12px; font-size:13px }
.track { position:relative; height:12px; background:var(--chip); border-radius:99px; overflow:hidden }
.band { position:absolute; top:0; bottom:0; background:var(--bar); opacity:.9 }
.fill { position:absolute; top:3px; bottom:3px; left:0; background:var(--accent); border-radius:99px }
.note { color:var(--mute); font-size:13px }
.count { color:var(--mute); font-size:13px; margin:0 0 10px }
.empty { color:var(--mute); padding:24px 0 }
ol.how li, ul.how li { margin:6px 0 }
footer { color:var(--mute); font-size:13px; margin-top:28px }
[hidden] { display:none !important }
@media (max-width:600px) { .mix { grid-template-columns:90px 1fr } .mix .rng { grid-column:1 / -1 } .wrap { padding:20px 16px 48px } }
"""

JS = """
(function(){
  var tabs=[].slice.call(document.querySelectorAll('.tabs button')), panels=[].slice.call(document.querySelectorAll('.panel'));
  document.documentElement.className+=' js';
  function show(id){
    tabs.forEach(function(b){b.setAttribute('aria-selected', b.dataset.tab===id ? 'true':'false');});
    panels.forEach(function(p){p.hidden = p.id!==id;});
    try{history.replaceState(null,'','#'+id);}catch(e){}
  }
  tabs.forEach(function(b){b.addEventListener('click',function(){show(b.dataset.tab);});});
  var start=(location.hash||'').slice(1);
  show(tabs.some(function(b){return b.dataset.tab===start;})?start:'summary');
  var sel=document.getElementById('filter-target'), q=document.getElementById('filter-text');
  function filt(){
    var t=sel?sel.value:'', s=(q?q.value:'').toLowerCase(), n=0;
    [].slice.call(document.querySelectorAll('#plan-body tr')).forEach(function(r){
      var ok=(!t||r.dataset.target===t)&&(!s||r.textContent.toLowerCase().indexOf(s)>-1);
      r.hidden=!ok; if(ok)n++;
    });
    var c=document.getElementById('plan-count'); if(c)c.textContent=n+' suggestions shown';
  }
  if(sel)sel.addEventListener('change',filt); if(q)q.addEventListener('input',filt);
})();
"""


def esc(s):
    return html.escape(str(s), quote=True)


def link(R, k):
    u = url_of(R, k)
    return '<a class="url" href="%s" rel="noopener noreferrer" target="_blank">%s</a>' % (esc(u), esc(short(u)))


def render_html(R, brand, exit_code):
    S = R["suggestions"]
    n_targets = len(R["targets"])
    opts = R["opts"]
    out = []
    w = out.append
    w("<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
      "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n<title>Internal link plan</title>\n<style>%s</style>\n</head>\n<body>\n<div class=\"wrap\">" % CSS)
    w("<h1>Internal link plan</h1>")
    w("<p class=\"sub\">%d pages crawled, %d matched to Search Console. Made with internal-link-finder %s on %s.</p>"
      % (len(R["pages"]), R["matched"], esc(VERSION), datetime.date.today().isoformat()))
    pr_gain = [R["pr_after"][t] / R["pr_before"][t] - 1 for t in R["targets"] if R["pr_before"][t] > 0]
    tiles = [(len(R["pages"]), "pages crawled"), (n_targets, "target pages"), (len(S), "links to add"),
             (len(R["clusters"]), "topic clusters"), (len(R["orphans"]), "orphan pages"),
             ("%d%%" % round(R["match_rate"] * 100), "GSC pages found in crawl")]
    w("<div class=\"tiles\">%s</div>" % "".join("<div class=\"tile\"><b>%s</b><span>%s</span></div>" % (esc(a), esc(b)) for a, b in tiles))
    w("<div class=\"tabs\" role=\"tablist\">%s</div>" % "".join(
        '<button role="tab" data-tab="%s" aria-selected="false">%s</button>' % (i, n) for i, n in
        [("summary", "Summary"), ("plan", "Link plan"), ("anchors", "Anchor plan"), ("terms", "Related terms"),
         ("clusters", "Clusters"), ("how", "How it works")]))

    # ---- summary
    w('<section class="panel" id="summary">')
    if n_targets == 0:
        w('<div class="box warn"><p><strong>No target pages found.</strong> No page owns a query with an average position between %s and %s and at least %s impressions. '
          'Try a wider band with --min-position and --max-position, or a lower --min-impressions, and check that the page URLs in the export match the crawl.</p></div>'
          % (esc(opts.get("min_position")), esc(opts.get("max_position")), esc(opts.get("min_impressions"))))
    if R["match_rate"] < 0.8:
        w('<div class="box warn"><p><strong>Only %d%% of the pages in your Search Console export were found in the crawl.</strong> '
          'Suggestions only cover matched pages. Check the --base value and the URL form (www, https, trailing slash). Pages with the most impressions that were not found:</p>' % round(R["match_rate"] * 100))
        w("<ul>%s</ul></div>" % "".join("<li class=\"url\">%s (%d impressions)</li>" % (esc(u), i) for u, i in R["unmatched"][:8]))
    elif R["unmatched"]:
        w('<div class="box"><p><strong>%d page%s in the export %s not in the crawl</strong> (deleted, redirected, blocked or not crawled):</p><ul>%s</ul></div>'
          % (len(R["unmatched"]), "" if len(R["unmatched"]) == 1 else "s", "is" if len(R["unmatched"]) == 1 else "are",
             "".join("<li class=\"url\">%s (%d impressions)</li>" % (esc(u), i) for u, i in R["unmatched"][:8])))
    w('<div class="box"><p><strong>These are suggestions, not instructions.</strong> The tool checks text mentions and numbers. Read each sentence before you add a link. Every numeric range in this report is a rule of thumb, not a Google rule.</p>'
      '<ul><li>%d queries were seen, %d of them on more than one page. Each query counts for one owner page only.</li>'
      '<li>Pages dropped as sources and targets: %d noindex, %d with a status other than 200, %d excluded by --exclude.</li></ul></div>'
      % (R["queries"], R["multi_page_queries"], R["dropped"]["noindex"], R["dropped"]["non_200"], R["dropped"]["excluded"]))
    w("<h2>Top target pages</h2>")
    if R["targets"]:
        w('<div class="scroll"><table><thead><tr><th>Target</th><th>Main keyword</th><th class="num">Opportunity</th><th class="num">New links</th><th class="num">PageRank before</th><th class="num">PageRank after</th><th class="num">Rank</th></tr></thead><tbody>')
        for t in R["targets"][:25]:
            nl = sum(1 for s in S if s["target"] == t)
            w('<tr><td>%s<div class="meta">%s</div></td><td>%s</td><td class="num">%d</td><td class="num">%d</td><td class="num">%.4f</td><td class="num">%.4f</td><td class="num">%d to %d</td></tr>'
              % (link(R, t), esc(title_of(R, t)), esc(R["main_keyword"](t)), R["opp"][t], nl, R["pr_before"][t],
                 R["pr_after"][t], R["rank_before"][t], R["rank_after"][t]))
        w("</tbody></table></div>")
        w('<p class="note">Opportunity = sum of impressions x (1 - (position - 1) / 30) for the queries the page owns inside the %s to %s position band (heuristic). PageRank is a model of your internal links only, and the numbers sum to 1 across the crawled pages.</p>'
          % (esc(opts.get("min_position")), esc(opts.get("max_position"))))
    else:
        w('<p class="empty">Nothing to show.</p>')
    w("</section>")

    # ---- link plan
    w('<section class="panel" id="plan">')
    w("<h2>Link plan</h2>")
    if S:
        tlist = sorted({s["target"] for s in S}, key=lambda k: url_of(R, k))
        w('<div class="tools"><select id="filter-target" aria-label="Filter by target"><option value="">All targets</option>%s</select>'
          '<input id="filter-text" type="search" placeholder="Search source, sentence or anchor" aria-label="Search"></div>'
          % "".join('<option value="%s">%s</option>' % (esc(url_of(R, k)), esc(short(url_of(R, k)))) for k in tlist))
        w('<p class="count" id="plan-count">%d suggestions shown</p>' % len(S))
        w('<div class="scroll"><table><thead><tr><th class="num">#</th><th>Source page</th><th>Sentence</th><th>Anchor</th><th>Type</th><th>Target page</th><th>Related term near the link</th><th class="num">Score</th></tr></thead><tbody id="plan-body">')
        for s in S:
            if s["new_sentence"]:
                sent = '<span class="meta">Add a sentence that uses the anchor "<mark>%s</mark>".</span>' % esc(s["anchor"])
            else:
                a, b, c = s["parts"]
                sent = "%s<mark>%s</mark>%s" % (esc(a), esc(b), esc(c))
            note = ""
            if s["new_sentence"]:
                note = ' <span class="chip">needs new sentence</span>'
            if s["gap"]:
                note += ' <span class="chip">%s</span>' % ("spoke to hub" if s["gap"] == "spoke_to_hub" else "hub to spoke")
            near = ("mention <b>%s</b> in this sentence or the next one" % esc(s["near_term"])) if s["near_term"] else '<span class="meta">none needed</span>'
            w('<tr data-target="%s"><td class="num">%d</td><td>%s</td><td>%s%s</td><td>%s</td><td><span class="chip">%s</span></td><td>%s</td><td>%s</td><td class="num">%.3f</td></tr>'
              % (esc(url_of(R, s["target"])), s["priority"], link(R, s["source"]), sent, note, esc(s["anchor"]), esc(s["type"]),
                 link(R, s["target"]), near, s["score"]))
        w("</tbody></table></div>")
        w('<p class="note">Score = (relevance x 0.5 + source PageRank x 0.3 + same-cluster bonus 0.2) x target opportunity share. A heuristic for ordering, not a prediction.</p>')
    else:
        w('<p class="empty">No link suggestions. Every mention is already linked, or no page mentions a target phrase.</p>')
    w("</section>")

    # ---- anchor plan
    w('<section class="panel" id="anchors"><h2>Anchor plan</h2>')
    w('<p class="note">Target mix for the total of existing plus new body inlinks (heuristic): exact 10-25%, partial 30-45%, related 20-35%, title or branded 5-15%, generic 0%. No single anchor above 30% of a page\'s inlinks (at least one is always allowed).</p>')
    shown = [ap for ap in R["anchor_plan"] if ap["total"] > 0]
    if not shown:
        w('<p class="empty">No anchors to show.</p>')
    for ap in shown:
        t = ap["target"]
        w('<div class="card"><h3>%s</h3><div class="meta">%s. Main keyword: %s. %d body inlinks after the new links.</div>'
          % (link(R, t), esc(title_of(R, t)), esc(R["main_keyword"](t) or "none"), ap["total"]))
        w('<div class="mix">')
        for r in ap["summary"]:
            if r["bucket"] == "other":
                continue
            lo, hi = MIX[r["bucket"]]
            scale = 60.0
            band = ('<div class="band" style="left:%.1f%%;width:%.1f%%"></div>' % (lo / scale * 100, max(hi - lo, 0.8) / scale * 100))
            fill = '<div class="fill" style="width:%.1f%%"></div>' % min(100.0, r["share"] / scale * 100)
            label = r["bucket"].replace("_", " / ")
            w('<div>%s</div><div class="track">%s%s</div><div class="rng"><span class="%s">%s%%</span> <span class="meta">of %s, %s, %s</span></div>'
              % (esc(label), band, fill, esc(r["status"]), fmt_pct(r["share"]), esc(ap["total"]), esc(r["range"]), esc(r["status"])))
        w("</div>")
        w('<div class="scroll"><table><thead><tr><th>Anchor text</th><th>Type</th><th class="num">Existing</th><th class="num">New</th><th class="num">Total</th><th class="num">Share</th></tr></thead><tbody>')
        for r in ap["rows"]:
            w('<tr><td>%s</td><td><span class="chip">%s</span></td><td class="num">%d</td><td class="num">%d</td><td class="num">%d</td><td class="num">%s%%</td></tr>'
              % (esc(r["anchor"]), esc(r["type"]), r["existing"], r["new"], r["total"], fmt_pct(r["share"])))
        w("</tbody></table></div></div>")
    w("</section>")

    # ---- related terms
    w('<section class="panel" id="terms"><h2>Related terms</h2>')
    w('<p class="note">Often called "LSI keywords". These come from your own Search Console queries and from other pages in the same cluster. Suggested ranges are rules of thumb: main keyword %s, related term %s.</p>'
      % ("max(2, words/300) to max(3, words/150) uses", "1 to max(2, words/400) uses"))
    if not R["related"]:
        w('<p class="empty">No related terms to show.</p>')
    for rt in R["related"]:
        w('<div class="card"><h3>%s</h3><div class="meta">Main keyword: %s</div><div class="scroll"><table><thead><tr><th>Term</th><th>Role</th><th>Source</th><th class="num">Now</th><th class="num">Suggested</th><th>Status</th></tr></thead><tbody>'
          % (link(R, rt["target"]), esc(rt["main"])))
        for t in rt["terms"]:
            w('<tr><td>%s</td><td>%s</td><td>%s</td><td class="num">%d</td><td class="num">%d to %d</td><td><span class="chip %s">%s</span></td></tr>'
              % (esc(t["term"]), esc(t["role"]), esc(t["source"]), t["current"], t["low"], t["high"], esc(t["status"]), esc(t["status"])))
        w("</tbody></table></div></div>")
    w("</section>")

    # ---- clusters
    w('<section class="panel" id="clusters"><h2>Clusters</h2>')
    w('<p class="note">Pages are grouped by how similar their search queries, titles and body text are (cosine similarity of at least %s). The hub is the page with the most impressions. A person should check each cluster and each hub.</p>' % esc(R["threshold"]))
    if not R["clusters"]:
        w('<p class="empty">No clusters found.</p>')
    for c in R["clusters"]:
        gaps_c = [g for g in R["gaps"] if g["cluster"] == c["id"]]
        orph = [k for k in c["members"] if k in R["orphans"]]
        shares = [R["cross_share"][k] for k in c["members"] if k in R["cross_share"]]
        avg = sum(shares) / len(shares) if shares else 0.0
        w('<div class="card"><h3>Cluster %d: %s</h3><div class="meta">Hub: %s. %d pages, %d link gaps, %d orphans. Average share of body inlinks from other clusters: %s%%.</div>'
          % (c["id"], esc(c["name"]), link(R, c["hub"]), len(c["members"]), len(gaps_c), len(orph), fmt_pct(avg)))
        w('<div class="scroll"><table><thead><tr><th>Page</th><th>Role</th><th class="num">Body inlinks</th><th class="num">From other clusters</th><th>Flags</th></tr></thead><tbody>')
        for k in c["members"]:
            flags = []
            if k in orph:
                flags.append("orphan")
            for g in gaps_c:
                if g["kind"] == "spoke_missing_hub_link" and g["source"] == k:
                    flags.append("no link to hub")
                if g["kind"] == "hub_missing_spoke_link" and g["target"] == k:
                    flags.append("hub does not link here")
            w('<tr><td>%s</td><td>%s</td><td class="num">%d</td><td class="num">%s</td><td>%s</td></tr>'
              % (link(R, k), "hub" if k == c["hub"] else "spoke", R["inlinks"][k],
                 (fmt_pct(R["cross_share"][k]) + "%") if k in R["cross_share"] else "-",
                 " ".join('<span class="chip over">%s</span>' % esc(f) for f in flags) or "-"))
        w("</tbody></table></div></div>")
    lone = [k for k in R["orphans"] if k not in R["cluster_of"]]
    if lone:
        w('<div class="card"><h3>Orphan pages outside any cluster</h3><div class="meta">No body links point to these pages.</div><ul>%s</ul></div>'
          % "".join("<li>%s</li>" % link(R, k) for k in lone))
    w("</section>")

    # ---- how it works
    w('<section class="panel" id="how"><h2>How it works</h2><ol class="how">')
    steps = [
        "<b>Match.</b> Search Console rows are summed per query and page (position weighted by impressions). URLs are normalised: http and https, www, trailing slash, #fragment and utm_ parameters count as one page. noindex pages and pages with a status other than 200 are never a source or a target.",
        "<b>Query ownership.</b> The owner of a query is the page with the most clicks for it (then impressions, then best position). A query can be an anchor or target term only for its owner. This avoids pointing two pages at the same phrase.",
        "<b>Targets.</b> A target is a page that owns at least one query with an average position in the band (default 4 to 20) and enough impressions (default 50). Opportunity = sum of impressions x (1 - (position - 1) / 30). Top %d targets are kept. Brand queries are ignored." % opts.get("max_targets", 50),
        "<b>Related terms.</b> 1 to 3 word phrases from the target's own queries and from high TF-IDF phrases on other pages in its cluster that are rare elsewhere. Top 12 are kept. Counts use word boundaries and ignore a plural s. Ranges: main keyword max(2, words/300) to max(3, words/150); related term 1 to max(2, words/400). \"over\" can mean keyword stuffing.",
        "<b>Link graph and PageRank.</b> Body links count 1.0 and boilerplate links (menu, header, footer, sidebar) count 0.2. Self links are ignored and several links from one page to another count once. Damping 0.85, 50 iterations, pages with no outlinks spread their score evenly. It is a model of your internal links only.",
        "<b>Clusters and hubs.</b> Each page gets a vector from its owned queries (weight %.1f), title and h1 (weight %.1f) and its top %d body TF-IDF terms (weight %.1f). Pages with cosine similarity of at least %s are linked, and connected groups are clusters. The hub is the page with the most impressions. Spokes should link to the hub in the body, and the hub should link to its spokes. An orphan has no body inlinks." % (W_QUERY, W_TITLE, BODY_TERMS, W_BODY, esc(R["threshold"])),
        "<b>Link suggestions.</b> For each target, every other indexable page that has no body link to it is searched for a sentence that already contains an anchor candidate: exact (main keyword), partial (other owned queries, or the main keyword with one word dropped), related (a related term of 2+ words) or title (the h1 or title, or a 2 to 4 word piece). The match must be a whole word, must not overlap text that is already a link, and prefers paragraphs over headings. Generic anchors (click here, read more) are never used. Score = (relevance x 0.5 + source PageRank x 0.3 + same-cluster 0.2) x target opportunity share. Selection is greedy: at most %d new links per source page and %d per target page (heuristics)." % (opts.get("max_new_per_source", 3), opts.get("max_new_per_target", 8)),
        "<b>Anchor mix.</b> Existing body anchors to the target are counted and classified. A suggestion is skipped in favour of the next anchor type when it would push a type above its upper bound (exact 25%, partial 45%, related 35%, title or branded 15%, generic 0%) or one anchor text above 30%. The bounds always let the first anchor of a type through.",
        "<b>Hub gaps.</b> Spoke to hub and hub to spoke gaps go through the same anchor search. When no sentence mentions the anchor, the row is marked <i>needs new sentence</i> and gives the anchor to use.",
    ]
    for s in steps:
        w("<li>%s</li>" % s)
    w("</ol>")
    w('<p class="note">None of the numbers above are Google rules. "LSI keywords" is the popular name for related terms. Google does not use latent semantic indexing. These terms come from your own queries and your own cluster pages. This report has only been run on made-up data.</p>')
    w("</section>")
    w("<footer>internal-link-finder %s. One offline file: no scripts from the web, no fonts to download.</footer>" % esc(VERSION))
    w("</div>\n<script>%s</script>\n</body>\n</html>\n" % JS)
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Suggest internal links, anchor texts and related terms from Search Console data.")
    ap.add_argument("gsc", help="Search Console export (CSV) with query and page on the same row")
    ap.add_argument("pages", help="pages.jsonl written by crawl.py")
    ap.add_argument("--out", default="report", help="output folder (default: report)")
    ap.add_argument("--brand", default="", help="brand terms, comma separated; matching queries are ignored")
    ap.add_argument("--exclude", default="", help="URL substrings to leave out, comma separated")
    ap.add_argument("--hub", action="append", default=[], help="force a hub page (repeatable)")
    ap.add_argument("--min-position", type=float, default=4.0)
    ap.add_argument("--max-position", type=float, default=20.0)
    ap.add_argument("--min-impressions", type=int, default=50)
    ap.add_argument("--max-new-per-source", type=int, default=3)
    ap.add_argument("--max-new-per-target", type=int, default=8)
    ap.add_argument("--max-targets", type=int, default=50)
    ap.add_argument("--cluster-threshold", type=float, default=DEFAULT_THRESHOLD)
    for f in ("query", "page", "clicks", "impressions", "position"):
        ap.add_argument("--%s-col" % f, default="", help="exact header name of the %s column" % f)
    args = ap.parse_args(argv)

    overrides = {f: getattr(args, "%s_col" % f) for f in ("query", "page", "clicks", "impressions", "position")}
    try:
        rows, bad = read_rows(args.gsc, overrides)
        recs = read_pages(args.pages)
    except InputError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 2
    except (OSError, UnicodeError) as e:
        print("Error: could not read the input: %s" % e, file=sys.stderr)
        return 2
    opts = dict(brand=args.brand, exclude=args.exclude, hub=args.hub, min_position=args.min_position,
                max_position=args.max_position, min_impressions=args.min_impressions,
                max_new_per_source=args.max_new_per_source, max_new_per_target=args.max_new_per_target,
                max_targets=args.max_targets, cluster_threshold=args.cluster_threshold)
    R = analyse(rows, recs, opts)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    exit_code, reason = 0, ""
    if not R["targets"]:
        exit_code = 1
        reason = ("No page owns a query with an average position between %s and %s and at least %s impressions."
                  % (args.min_position, args.max_position, args.min_impressions))
    write_csvs(R, out)
    (out / "summary.json").write_text(json.dumps(build_summary(R, exit_code, reason), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "links.html").write_text(render_html(R, args.brand, exit_code), encoding="utf-8")
    print("%d pages crawled, %d matched, %d targets, %d links to add, %d clusters, %d orphans."
          % (len(R["pages"]), R["matched"], len(R["targets"]), len(R["suggestions"]), len(R["clusters"]), len(R["orphans"])))
    if bad:
        print("%d rows in the export were skipped (empty query, empty page or no position)." % bad)
    if exit_code:
        print(reason)
    print("Report: %s" % (out / "links.html"))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
