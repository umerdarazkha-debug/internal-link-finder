"""Tests for internal-link-finder. No network. Run: python -m unittest discover -s tests -v"""
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import crawl  # noqa: E402
import find  # noqa: E402

BASE = "https://www.example.com"


def run(*args):
    return subprocess.run([sys.executable] + [str(a) for a in args], capture_output=True, text=True, cwd=str(ROOT))


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def u(path):
    return BASE + path


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = Path(cls.tmp.name)
        r = run(ROOT / "examples" / "make_sample.py", t)
        assert r.returncode == 0, r.stderr
        cls.pages_file = t / "pages.jsonl"
        r = run(ROOT / "crawl.py", "--folder", t / "site", "--base", BASE, "--out", cls.pages_file)
        assert r.returncode == 0, r.stderr
        cls.gsc = t / "gsc.csv"
        cls.out = t / "report"
        r = run(ROOT / "find.py", cls.gsc, cls.pages_file, "--out", cls.out, "--brand", "tealark")
        cls.find_result = r
        cls.links = read_csv(cls.out / "links_to_add.csv")
        cls.plan = read_csv(cls.out / "anchor_plan.csv")
        cls.terms = read_csv(cls.out / "related_terms.csv")
        cls.clusters = read_csv(cls.out / "clusters.csv")
        cls.orphans = read_csv(cls.out / "orphans.csv")
        cls.summary = json.loads((cls.out / "summary.json").read_text(encoding="utf-8"))
        cls.records = {find.page_key(json.loads(l)["url"]): json.loads(l)
                       for l in cls.pages_file.read_text(encoding="utf-8").splitlines() if l.strip()}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def pair(self, src, tgt):
        return [r for r in self.links if r["source_url"] == u(src) and r["target_url"] == u(tgt)]

    # ---- run + files
    def test_01_pipeline_runs_and_writes_every_file(self):
        self.assertEqual(self.find_result.returncode, 0, self.find_result.stderr)
        for name in ("links.html", "links_to_add.csv", "anchor_plan.csv", "related_terms.csv", "clusters.csv",
                     "orphans.csv", "summary.json"):
            self.assertTrue((self.out / name).is_file(), name)
        self.assertGreaterEqual(len(self.links), 10)

    # ---- planted cases
    def test_02_case1_missing_link_is_suggested(self):
        rows = self.pair("/blog/matcha-latte-recipe/", "/blog/ceremonial-vs-culinary-matcha/")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["anchor"].lower(), "ceremonial grade matcha")
        self.assertIn("ceremonial grade matcha", rows[0]["sentence"].lower())
        self.assertEqual(rows[0]["needs_new_sentence"], "no")

    def test_03_case2_already_linked_is_not_suggested(self):
        self.assertEqual(self.pair("/blog/matcha-whisk-guide/", "/blog/how-to-make-matcha/"), [])
        links = self.records[find.page_key(u("/blog/matcha-whisk-guide/"))]["links"]
        self.assertTrue(any(l["zone"] == "body" and l["href"] == u("/blog/how-to-make-matcha/") for l in links))

    def test_04_case3_no_anchor_on_text_that_is_already_a_link(self):
        rows = [r for r in self.links if r["source_url"] == u("/blog/matcha-caffeine/")]
        for r in rows:
            self.assertNotEqual(r["anchor"].lower(), "how to make matcha")
            self.assertNotIn("how to make matcha faq", r["anchor"].lower())
        rec = self.records[find.page_key(u("/blog/matcha-caffeine/"))]
        block = next(b for b in rec["blocks"] if "how to make matcha" in b["text"])
        s = block["text"].index("how to make matcha")
        self.assertTrue(any(a <= s < b for a, b in block["linked_spans"]))
        self.assertEqual(self.pair("/blog/matcha-caffeine/", "/blog/how-to-make-matcha/"), [])

    def test_05_case4_footer_link_is_boilerplate_not_body(self):
        rec = self.records[find.page_key(u("/blog/sencha-guide/"))]
        footer = [l for l in rec["links"] if l["href"] == u("/matcha/") and l["anchor"] == "matcha"]
        self.assertEqual(len(footer), 1)
        self.assertEqual(footer[0]["zone"], "boilerplate")
        inl = self.summary["body_inlinks"][u("/matcha/")]
        self.assertNotIn(u("/blog/sencha-guide/"), inl)
        self.assertIn(u("/blog/how-to-make-matcha/"), inl)
        for r in self.plan:
            if r["target_url"] == u("/matcha/") and r["row_kind"] == "anchor":
                self.assertNotEqual(r["anchor"].lower(), "matcha")

    def test_06_case5_no_suggestion_from_a_page_to_itself(self):
        for r in self.links:
            self.assertNotEqual(r["source_url"], r["target_url"])
        mentions = [b["text"].lower().count("sencha") for b in self.records[find.page_key(u("/blog/sencha-guide/"))]["blocks"]]
        self.assertGreaterEqual(sum(mentions), 5)

    def test_07_case6_query_ownership(self):
        for r in self.links:
            if r["anchor"].lower() == "oolong tea":
                self.assertEqual(r["target_url"], u("/oolong-tea/"))
        self.assertEqual([r for r in self.links if r["target_url"] == u("/blog/oolong-vs-green-tea/")
                          and r["anchor"].lower() == "oolong tea"], [])
        self.assertGreaterEqual(self.summary["counts"]["queries_with_more_than_one_page"], 1)

    def test_08_case7_orphan_page_is_listed(self):
        self.assertEqual([r["page_url"] for r in self.orphans], [u("/blog/peppermint-tea/")])
        self.assertEqual(self.summary["orphans"], [u("/blog/peppermint-tea/")])
        self.assertTrue(any(r["row_type"] == "orphan" and r["page"] == u("/blog/peppermint-tea/") for r in self.clusters))

    def test_09_case8_hub_gap_is_listed(self):
        gap = [r for r in self.clusters if r["row_type"] == "spoke_missing_hub_link"
               and r["page"] == u("/blog/kyusu-teapot-guide/")]
        self.assertEqual(len(gap), 1)
        self.assertEqual(gap[0]["hub"], u("/teaware/"))
        # a spoke that does link to the hub is not listed
        self.assertFalse(any(r["row_type"] == "spoke_missing_hub_link" and r["page"] == u("/blog/yixing-teapot-guide/")
                             for r in self.clusters))

    def test_10_case9_keyword_stuffing_is_flagged_over(self):
        row = [r for r in self.terms if r["target_url"] == u("/blog/rooibos-guide/") and r["role"] == "main"]
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0]["term"], "rooibos tea")
        self.assertGreaterEqual(int(row[0]["current_count"]), 25)
        self.assertEqual(row[0]["status"], "over")

    def test_11_case10_noindex_page_is_never_source_or_target(self):
        old = u("/blog/old-tea-sale/")
        self.assertTrue(self.records[find.page_key(old)]["noindex"])
        for r in self.links:
            self.assertNotIn(old, (r["source_url"], r["target_url"]))
        self.assertEqual(self.summary["dropped_pages"]["noindex"], 1)
        self.assertNotIn(old, [x for c in self.summary["clusters"] for x in c["pages"]])

    def test_12_case11_unmatched_gsc_page_is_reported(self):
        un = [x["url"] for x in self.summary["unmatched_gsc_pages"]]
        self.assertIn(u("/blog/deleted-post/"), un)
        self.assertLess(self.summary["counts"]["matched_pages"], self.summary["counts"]["gsc_pages"])
        self.assertGreater(self.summary["match_rate"], 0.8)
        self.assertIn("not in the crawl", (self.out / "links.html").read_text(encoding="utf-8"))

    def test_13_url_variants_merge_onto_one_page(self):
        # http://example.com/matcha?utm_source=x must land on /matcha/, so no extra GSC page appears
        un = [x["url"] for x in self.summary["unmatched_gsc_pages"]]
        self.assertEqual(un, [u("/blog/deleted-post/")])
        self.assertEqual(self.summary["counts"]["gsc_pages"], 34)

    def test_14_five_topic_clusters_come_out(self):
        hubs = {"/matcha/": ["/blog/how-to-make-matcha/", "/blog/ceremonial-vs-culinary-matcha/", "/blog/matcha-latte-recipe/",
                             "/blog/matcha-whisk-guide/", "/blog/matcha-caffeine/"],
                "/green-tea/": ["/blog/sencha-guide/", "/blog/gyokuro-guide/", "/blog/green-tea-brewing-temperature/",
                                "/blog/green-tea-benefits/"],
                "/oolong-tea/": ["/blog/tieguanyin-guide/", "/blog/roasted-oolong/", "/blog/gongfu-brewing-oolong/",
                                 "/blog/oolong-vs-green-tea/"],
                "/teaware/": ["/blog/yixing-teapot-guide/", "/blog/kyusu-teapot-guide/", "/blog/gaiwan-how-to-use/",
                              "/blog/tea-kettle-temperature/"],
                "/herbal-tea/": ["/blog/chamomile-guide/", "/blog/rooibos-guide/", "/blog/peppermint-tea/",
                                 "/blog/caffeine-free-tea/"]}
        by_hub = {c["hub"]: set(c["pages"]) for c in self.summary["clusters"]}
        self.assertEqual(len(by_hub), 5)
        for hub, spokes in hubs.items():
            self.assertIn(u(hub), by_hub)
            self.assertEqual(by_hub[u(hub)] >= {u(s) for s in spokes} | {u(hub)}, True, hub)

    # ---- generic properties of the output
    def test_15_every_anchor_appears_in_its_sentence(self):
        for r in self.links:
            if r["needs_new_sentence"] == "yes":
                self.assertEqual(r["sentence"], "")
                continue
            self.assertIn(r["anchor"].lower(), r["sentence"].lower())
            blocks = self.records[find.page_key(r["source_url"])]["blocks"]
            self.assertTrue(any(r["sentence"] in b["text"] for b in blocks), r["sentence"])

    def test_16_anchor_never_overlaps_existing_link(self):
        for r in self.links:
            if r["needs_new_sentence"] == "yes":
                continue
            for b in self.records[find.page_key(r["source_url"])]["blocks"]:
                at = b["text"].find(r["sentence"])
                if at < 0:
                    continue
                s = b["text"].lower().find(r["anchor"].lower(), at)
                self.assertGreaterEqual(s, 0)
                self.assertFalse(find.overlaps((s, s + len(r["anchor"])), b["linked_spans"]), r)

    def test_17_anchor_plan_new_counts_equal_suggestion_rows(self):
        expected = Counter((r["target_url"], " ".join(r["anchor"].lower().split())) for r in self.links)
        got = Counter()
        for r in self.plan:
            if r["row_kind"] == "anchor" and int(r["new"]):
                got[(r["target_url"], " ".join(r["anchor"].lower().split()))] += int(r["new"])
        self.assertEqual(got, expected)
        for r in self.plan:
            if r["row_kind"] == "anchor":
                self.assertEqual(int(r["existing"]) + int(r["new"]), int(r["total"]))

    def test_18_caps_per_source_and_per_target(self):
        per_source = Counter(r["source_url"] for r in self.links)
        per_target = Counter(r["target_url"] for r in self.links)
        self.assertLessEqual(max(per_source.values()), 3)
        self.assertLessEqual(max(per_target.values()), 8)
        self.assertEqual(len({(r["source_url"], r["target_url"]) for r in self.links}), len(self.links))

    def test_19_no_generic_anchors(self):
        for r in self.links:
            self.assertNotIn(r["anchor"].lower(), find.GENERIC_ANCHORS)
        for r in self.plan:
            if r["row_kind"] == "anchor" and int(r["new"]):
                self.assertNotIn(r["anchor"].lower(), find.GENERIC_ANCHORS)

    def test_20_no_single_new_anchor_goes_over_30_percent(self):
        totals = defaultdict(int)
        for r in self.plan:
            if r["row_kind"] == "anchor":
                totals[r["target_url"]] += int(r["total"])
        checked = 0
        for r in self.plan:
            if r["row_kind"] == "anchor" and int(r["new"]):
                checked += 1
                self.assertLessEqual(int(r["total"]), max(1.0, find.MAX_SAME_ANCHOR * totals[r["target_url"]]), r)
        self.assertGreater(checked, 5)

    def test_21_pagerank_sums_to_one_and_new_links_do_not_lower_targets(self):
        self.assertAlmostEqual(self.summary["pagerank_sum_before"], 1.0, places=4)
        self.assertAlmostEqual(self.summary["pagerank_sum_after"], 1.0, places=4)
        new_links = Counter(r["target_url"] for r in self.links)
        sources = {r["source_url"] for r in self.links}
        checked, gain = 0, 0.0
        for t in self.summary["targets"]:
            if new_links.get(t["url"]):
                gain += t["pagerank_after"] - t["pagerank_before"]
                # A page that also gets a new outlink hands some of its own score to its neighbours, so it can
                # dip even when it gains an inlink. Pages that only receive links must not lose score.
                if t["url"] not in sources:
                    checked += 1
                    self.assertGreaterEqual(t["pagerank_after"], t["pagerank_before"] - 1e-12, t["url"])
        self.assertGreater(checked, 3)
        self.assertGreater(gain, 0)

    def test_22_html_is_offline_and_complete(self):
        html = (self.out / "links.html").read_text(encoding="utf-8")
        for tab in ("Summary", "Link plan", "Anchor plan", "Related terms", "Clusters", "How it works"):
            self.assertIn(">%s<" % tab, html)
        self.assertIn("<mark>", html)
        self.assertIn("prefers-color-scheme: dark", html)
        self.assertNotIn("http://", html.replace("http://www.w3.org", ""))
        self.assertNotRegex(html, r"<script[^>]+src=")
        self.assertNotRegex(html, r"<link[^>]+href=")

    def test_23_csv_rows_have_the_documented_columns(self):
        self.assertEqual(list(self.links[0].keys())[:4], ["priority", "source_url", "source_title", "target_url"])
        self.assertEqual([r["priority"] for r in self.links], [str(i) for i in range(1, len(self.links) + 1)])
        self.assertIn("related_term_to_mention", self.links[0])
        near = [r for r in self.links if r["related_term_to_mention"]]
        self.assertGreater(len(near), 3)

    # ---- crawl.py
    def test_24_crawl_uses_canonical_then_og_url_then_base(self):
        self.assertIn(find.page_key(u("/matcha/")), self.records)
        self.assertEqual(self.records[find.page_key(u("/matcha/"))]["canonical"], u("/matcha/"))
        about = self.records[find.page_key(u("/about/"))]  # og:url only
        self.assertEqual(about["url"], u("/about/"))
        self.assertEqual(about["canonical"], "")
        ship = self.records[find.page_key(u("/shipping/"))]  # nothing: base + path
        self.assertEqual(ship["url"], u("/shipping/"))
        self.assertEqual(self.records[find.page_key(u("/"))]["url"], u("/"))

    def test_25_crawl_body_text_skips_nav_footer_and_scripts(self):
        rec = self.records[find.page_key(u("/blog/sencha-guide/"))]
        text = " ".join(b["text"] for b in rec["blocks"])
        self.assertNotIn("tracking", text)
        self.assertNotIn("Join the list", text)
        self.assertNotIn("Home", text)
        zones = Counter(l["zone"] for l in rec["links"])
        self.assertGreater(zones["boilerplate"], 5)
        self.assertEqual(zones["body"], 1)

    # ---- exit codes
    def test_26_exit_code_2_when_page_column_is_missing(self):
        bad = Path(self.tmp.name) / "bad.csv"
        bad.write_text("query,clicks,impressions,position\nfoo,1,10,5\n", encoding="utf-8")
        r = run(ROOT / "find.py", bad, self.pages_file, "--out", Path(self.tmp.name) / "bad-out")
        self.assertEqual(r.returncode, 2)
        self.assertIn("page", r.stderr)
        self.assertIn("Columns found: query, clicks, impressions, position", r.stderr)

    def test_27_exit_code_2_for_empty_files(self):
        empty = Path(self.tmp.name) / "empty.csv"
        empty.write_text("", encoding="utf-8")
        r = run(ROOT / "find.py", empty, self.pages_file, "--out", Path(self.tmp.name) / "e-out")
        self.assertEqual(r.returncode, 2)
        empty_pages = Path(self.tmp.name) / "empty.jsonl"
        empty_pages.write_text("", encoding="utf-8")
        r = run(ROOT / "find.py", self.gsc, empty_pages, "--out", Path(self.tmp.name) / "e-out")
        self.assertEqual(r.returncode, 2)

    def test_28_exit_code_1_when_no_targets_but_report_is_written(self):
        out = Path(self.tmp.name) / "none-out"
        r = run(ROOT / "find.py", self.gsc, self.pages_file, "--out", out, "--brand", "tealark", "--min-impressions", "999999999")
        self.assertEqual(r.returncode, 1)
        html = (out / "links.html").read_text(encoding="utf-8")
        self.assertIn("No target pages found", html)

    def test_29_html_escapes_page_titles_and_sentences(self):
        recs = [json.loads(l) for l in self.pages_file.read_text(encoding="utf-8").splitlines() if l.strip()]
        for r in recs:
            if r["url"] == u("/blog/matcha-latte-recipe/"):
                r["title"] = "<script>alert(1)</script> Latte"
                r["h1"] = "<img src=x onerror=alert(2)>"
                for b in r["blocks"]:
                    if "ceremonial grade matcha" in b["text"]:
                        b["text"] = b["text"].replace("Use ", "Use <b>bold</b> ")
        crafted = Path(self.tmp.name) / "crafted.jsonl"
        crafted.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
        out = Path(self.tmp.name) / "crafted-out"
        r = run(ROOT / "find.py", self.gsc, crafted, "--out", out, "--brand", "tealark")
        self.assertEqual(r.returncode, 0, r.stderr)
        html = (out / "links.html").read_text(encoding="utf-8")
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn("<img src=x", html)
        self.assertNotIn("<b>bold</b>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertEqual(html.count("<script"), 1)  # only the report's own tab script

    def test_30_hub_option_forces_a_hub(self):
        out = Path(self.tmp.name) / "hub-out"
        forced = u("/blog/matcha-latte-recipe/")
        r = run(ROOT / "find.py", self.gsc, self.pages_file, "--out", out, "--brand", "tealark", "--hub", forced)
        self.assertEqual(r.returncode, 0, r.stderr)
        s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        hubs = [c["hub"] for c in s["clusters"] if forced in c["pages"]]
        self.assertEqual(hubs, [forced])

    def test_31_max_new_per_source_option_is_respected(self):
        out = Path(self.tmp.name) / "cap-out"
        r = run(ROOT / "find.py", self.gsc, self.pages_file, "--out", out, "--brand", "tealark", "--max-new-per-source", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = read_csv(out / "links_to_add.csv")
        self.assertLessEqual(max(Counter(x["source_url"] for x in rows).values()), 1)


class UnitTests(unittest.TestCase):
    def test_page_key_normalisation(self):
        k = find.page_key
        self.assertEqual(k("http://example.com/matcha?utm_source=x"), k("https://www.example.com/matcha/"))
        self.assertEqual(k("HTTPS://WWW.EXAMPLE.COM/matcha/#reviews"), "example.com/matcha")
        self.assertEqual(k("https://example.com/"), "example.com/")
        self.assertEqual(k("https://example.com/a/index.html"), "example.com/a")
        self.assertEqual(k("https://example.com/a?b=2&utm_medium=m&a=1"), "example.com/a?a=1&b=2")
        self.assertNotEqual(k("https://example.com/a?b=2"), k("https://example.com/a"))

    def test_phrase_matching_respects_word_boundaries(self):
        rx = find.phrase_regex(["tea"])
        self.assertIsNone(rx.search("A yixing teapot is a clay pot."))
        self.assertIsNotNone(rx.search("A cup of Tea is nice."))
        self.assertIsNotNone(find.phrase_regex(["teapot"]).search("Two teapots on a shelf."))
        self.assertEqual(find.count_term("Tea teapot tea. TEA", "tea"), 3)
        self.assertEqual(find.count_term("how to make matcha at home", "how to make matcha"), 1)

    def test_linked_spans_are_excluded(self):
        text = "Read how to make matcha today. Also how to make matcha again."
        blocks = [{"tag": "p", "text": text, "linked_spans": [[5, 23]]}]
        rx = find.phrase_regex(["how", "to", "make", "matcha"])
        hits = find.find_mentions(blocks, rx)
        self.assertEqual(len(hits), 1)
        self.assertGreater(hits[0][1], 23)
        self.assertEqual(find.find_mentions([{"tag": "p", "text": "how to make matcha", "linked_spans": [[0, 18]]}], rx), [])
        # a partial overlap also counts as linked
        self.assertEqual(find.find_mentions([{"tag": "p", "text": "how to make matcha", "linked_spans": [[8, 12]]}], rx), [])

    def test_paragraph_matches_come_before_headings(self):
        blocks = [{"tag": "h2", "text": "Matcha whisk", "linked_spans": []},
                  {"tag": "p", "text": "Use a matcha whisk.", "linked_spans": []}]
        hits = find.find_mentions(blocks, find.phrase_regex(["matcha", "whisk"]))
        self.assertEqual(hits[0][0], 1)
        self.assertEqual(hits[1][3], "h2")

    def test_pagerank_sums_to_one_and_ranks_the_hub_first(self):
        nodes = ["a", "b", "c", "d"]
        edges = {("a", "d"): 1.0, ("b", "d"): 1.0, ("c", "d"): 1.0, ("d", "a"): 0.2}
        pr = find.pagerank(nodes, edges)
        self.assertAlmostEqual(sum(pr.values()), 1.0, places=6)
        self.assertEqual(max(pr, key=pr.get), "d")
        pr2 = find.pagerank(nodes, {**edges, ("b", "a"): 1.0})
        self.assertAlmostEqual(sum(pr2.values()), 1.0, places=6)
        self.assertGreater(pr2["a"], pr["a"])

    def test_pagerank_handles_dangling_pages(self):
        pr = find.pagerank(["x", "y", "z"], {("x", "y"): 1.0})
        self.assertAlmostEqual(sum(pr.values()), 1.0, places=6)
        self.assertTrue(all(v > 0 for v in pr.values()))

    def test_column_matching_and_error_message(self):
        cols = find.map_columns(["Top queries", "Top pages", "Clicks", "Impressions", "Position"], {})
        self.assertEqual(cols, {"query": 0, "page": 1, "clicks": 2, "impressions": 3, "position": 4})
        with self.assertRaises(find.InputError) as cm:
            find.map_columns(["Query", "Clicks", "Impressions", "Position"], {})
        self.assertIn("Columns found: Query, Clicks, Impressions, Position", str(cm.exception))

    def test_crawl_parser_records_linked_spans_and_zones(self):
        html = ('<html><head><title>T</title><link rel="canonical" href="/x/"></head><body>'
                '<nav><a href="/n/">Nav</a></nav><main><h1>H</h1>'
                '<p>See <a href="/a/">this guide</a> and <a href="https://other.test/">off site</a> or <a href="/b/">more</a>.</p>'
                '</main><footer><a href="/f/">Foot</a></footer></body></html>')
        d = crawl.parse_html(html, "https://www.example.com/x/")
        self.assertEqual(d["canonical"], "/x/")
        self.assertEqual(len(d["blocks"]), 1)
        b = d["blocks"][0]
        self.assertEqual(b["text"], "See this guide and off site or more.")
        self.assertEqual([b["text"][s:e] for s, e in b["linked_spans"]], ["this guide", "more"])
        zones = {l["anchor"]: l["zone"] for l in d["links"]}
        self.assertEqual(zones, {"Nav": "boilerplate", "this guide": "body", "more": "body", "Foot": "boilerplate"})
        self.assertNotIn("H", [bb["text"] for bb in d["blocks"]])

    def test_crawl_body_fallback_removes_boilerplate_when_there_is_no_main(self):
        html = ('<body><header><p>Menu text</p></header><div><p>Real text here.</p></div>'
                '<aside><p>Side text</p></aside><footer><p>Foot text</p></footer></body>')
        d = crawl.parse_html(html, "https://example.com/")
        self.assertEqual([b["text"] for b in d["blocks"]], ["Real text here."])

    def test_crawl_noindex_and_url_for_file(self):
        d = crawl.parse_html('<html><head><meta name="robots" content="noindex,follow"></head><body><main><p>x</p></main></body></html>',
                             "https://example.com/")
        self.assertTrue(d["noindex"])
        self.assertEqual(crawl.url_for_file(Path("blog/post/index.html"), "https://example.com/"), "https://example.com/blog/post/")
        self.assertEqual(crawl.url_for_file(Path("index.html"), "https://example.com"), "https://example.com/")
        self.assertEqual(crawl.url_for_file(Path("a/b.html"), "https://example.com"), "https://example.com/a/b.html")


if __name__ == "__main__":
    unittest.main()
