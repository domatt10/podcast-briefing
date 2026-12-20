"""Offline tests for the highest-risk pure logic: tier budget, clustering
assembly, quote reconstitution and rendering. No API calls, no network.

Run: .venv\\Scripts\\python -m pytest tests -q     (or: python tests/test_briefing.py)
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from in_print import _looks_like_boilerplate, clean_title, fetch_candidates, hashes_to_mark
from render import build_stories, reconstitute, render_briefing
from run import _innermost, is_total_failure
from summarise import MAX_SIGNIFICANT_PER_EPISODE, _enforce_tier_budget, repair_anchors


def _item(stream="top_of_government", tier="significant", ids=None, inst=False, why="why"):
    return {
        "tier": tier,
        "stream": stream,
        "why": why,
        "segment_ids": ids if ids is not None else [0, 1, 2, 3, 4],
        "institutional_memory": inst,
    }


def _transcript(show="Test Show", n=40):
    return {
        "metadata": {
            "show": show,
            "title": "An Episode",
            "published": "2026-07-24",
            "author": "Someone",
            "whisper_model": "medium",
        },
        # 20s segments, each a complete sentence (long runs cross the paragraph
        # threshold). Real Whisper segments often are NOT complete sentences —
        # see the ellipsis tests below for that case.
        "segments": [
            {"id": i, "start": i * 20, "end": (i + 1) * 20, "text": f"Sentence{i}."} for i in range(n)
        ],
    }


def test_tier_budget_caps_and_prioritises_core_patch():
    items = [
        _item(stream="top_of_government", why="westminster"),
        _item(stream="treasury_fiscal", why="treasury"),
        _item(stream="parliamentary_colour", why="colour"),
        _item(stream="crown_estate", why="core patch"),
        _item(stream="energy_desnz", why="energy"),
        _item(stream="top_of_government", inst=True, why="institutional memory"),
    ]
    kept = [i for i in _enforce_tier_budget(items) if i["tier"] == "significant"]
    assert len(kept) == MAX_SIGNIFICANT_PER_EPISODE
    whys = {i["why"] for i in kept}
    # Core patch beats Westminster; institutional memory beats plain items.
    assert {"core patch", "energy"} <= whys, whys
    assert "institutional memory" in whys, whys


def test_tier_budget_demotes_verbatim_not_paraphrase():
    items = [_item(ids=list(range(10)), why=f"item{n}") for n in range(5)]
    out = _enforce_tier_budget(items)
    demoted = [i for i in out if i["tier"] == "fragment"]
    assert demoted, "expected demotions"
    for d in demoted:
        # Still a consecutive run starting at the original opening: verbatim,
        # just shorter. Never rewritten.
        assert d["segment_ids"] == list(range(d["segment_ids"][0], d["segment_ids"][0] + len(d["segment_ids"])))
        assert len(d["segment_ids"]) <= 3


def test_tier_budget_leaves_small_episodes_alone():
    items = [_item(why="a"), _item(tier="fragment", why="b")]
    assert [i["tier"] for i in _enforce_tier_budget(items)] == ["significant", "fragment"]


def test_reconstitute_is_verbatim_and_paragraphed():
    t = _transcript()
    quote, ts = reconstitute(_item(ids=list(range(9))), t)
    assert ts == "~00:00"
    # Every word survives, in order — paragraphing adds whitespace only.
    assert quote.split() == [f"Sentence{i}." for i in range(9)]
    assert "\n\n" in quote, "long passage should be broken into paragraphs"
    short, _ = reconstitute(_item(ids=[0, 1]), t)
    assert "\n\n" not in short, "short passage should stay in one paragraph"


def test_midsentence_quote_is_marked_with_an_ellipsis():
    """39% of real quotes opened mid-clause. Mark the clip honestly rather than
    pretending the speaker started there — and never drop words to tidy it."""
    t = _transcript()
    t["segments"][4]["text"] = "and helping ferment the revolt that took place"
    t["segments"][5]["text"] = "which nobody expected"
    quote, _ = reconstitute(_item(ids=[4, 5]), t)
    assert quote.startswith("… and helping ferment"), quote
    assert quote.rstrip().endswith("…"), quote
    # Lossless: every original word is still present.
    for word in ("ferment", "revolt", "nobody", "expected"):
        assert word in quote


def test_clean_sentence_quote_gets_no_ellipsis():
    t = _transcript()
    quote, _ = reconstitute(_item(ids=[2, 3]), t)
    assert not quote.startswith("…") and not quote.rstrip().endswith("…"), quote


def test_build_stories_picks_fullest_treatment_as_primary():
    t1, t2 = _transcript("Show A"), _transcript("Show B")
    episodes = [
        {"transcript": t1, "items": [_item(tier="fragment", ids=[0, 1], why="brief mention")]},
        {"transcript": t2, "items": [_item(ids=list(range(8)), why="full treatment")]},
    ]
    stories = build_stories(episodes, [[0, 1]])
    assert len(stories) == 1
    assert stories[0]["primary"][0]["why"] == "full treatment"
    assert stories[0]["primary"][1]["metadata"]["show"] == "Show B"
    assert len(stories[0]["others"]) == 1


def test_render_shows_corroboration_only_for_multi_source():
    t1, t2 = _transcript("Show A"), _transcript("Show B")
    episodes = [
        {"transcript": t1, "items": [_item(why="shared story")]},
        {"transcript": t2, "items": [_item(why="shared story too")]},
        {"transcript": t1, "items": [_item(stream="treasury_fiscal", why="solo story")]},
    ]
    stories = build_stories(episodes, [[0, 1], [2]])
    _, text, html = render_briefing("Friday 24 July 2026", stories)
    assert "Also on: Show" in text
    assert text.count("Also on:") == 1, "solo story must not claim corroboration"
    assert "2 stories" in text, "orientation line missing"
    for body in (text, html):
        assert "shared story" in body and "solo story" in body


def test_multiple_passages_from_one_episode_are_grouped():
    """Several quotes from one episode should read as one source with several
    extracts — cited once, not three times over."""
    t = _transcript("Political Currency")
    episodes = [{"transcript": t, "items": [
        _item(ids=[0, 1, 2], why="first point"),
        _item(ids=[10, 11, 12], why="second point"),
        _item(ids=[20, 21, 22], why="third point"),
    ]}]
    stories = build_stories(episodes, [[0], [1], [2]])
    _, text, html = render_briefing("Friday 24 July 2026", stories)

    # The episode title is stated once, not once per passage.
    assert text.count("An Episode") == 1, text
    assert "3 passages" in text and "3 passages" in html
    assert text.count("same episode") == 3, "each passage should cite its timestamp only"
    assert "dotted" in html, "passages should be separated by a dotted rule"
    for why in ("first point", "second point", "third point"):
        assert why in text and why in html


def test_single_passage_keeps_its_full_citation():
    t1, t2 = _transcript("Show A"), _transcript("Show B")
    episodes = [
        {"transcript": t1, "items": [_item(why="only item here")]},
        {"transcript": t2, "items": [_item(why="other show item")]},
    ]
    stories = build_stories(episodes, [[0], [1]])
    _, text, _ = render_briefing("Friday 24 July 2026", stories)
    assert "same episode" not in text, "lone passages must keep the full source line"
    assert "passages" not in text
    assert "Show A" in text and "Show B" in text


def test_anchor_repairs_a_mispointed_quote():
    """The model's note and its segment IDs sometimes disagree; trust the note's
    locator and re-point the quote rather than shipping a mismatch."""
    segs = _transcript(n=60)["segments"]
    segs[40]["text"] = "The Treasury is quietly cooling on carbon capture."
    item = _item(ids=[10, 11, 12], why="Treasury cooling on CCS")
    item["anchor"] = "The Treasury is quietly cooling"
    stats = repair_anchors([item], segs)
    assert stats["repaired"] == 1, stats
    assert item["segment_ids"][0] == 40, item["segment_ids"]
    assert len(item["segment_ids"]) == 3, "keeps the original passage length"


def test_anchor_leaves_correct_items_alone():
    segs = _transcript(n=60)["segments"]
    segs[10]["text"] = "The Treasury is quietly cooling on carbon capture."
    item = _item(ids=[10, 11], why="Treasury cooling")
    item["anchor"] = "The Treasury is quietly cooling"
    stats = repair_anchors([item], segs)
    assert stats["ok"] == 1 and stats["repaired"] == 0
    assert item["segment_ids"] == [10, 11]


def test_unlocatable_anchor_never_drops_the_item():
    """Dom's call: a slightly mismatched item beats a missing one."""
    segs = _transcript(n=30)["segments"]
    item = _item(ids=[5, 6], why="something")
    item["anchor"] = "words that appear nowhere in this transcript at all"
    stats = repair_anchors([item], segs)
    assert stats["unlocatable"] == 1
    assert item["segment_ids"] == [5, 6], "item must survive unchanged"


def test_render_survives_empty_day():
    _, text, _ = render_briefing("Friday 24 July 2026", [])
    assert "Nothing notable today" in text


# --- Total-failure tripwire ---------------------------------------------------
# Regression guard for 30 Sept - 2 Oct 2026: PyAV 19 broke faster-whisper, every
# episode failed, and the run reported success for three days because the news
# layer still produced an email.


def test_total_failure_detects_a_wipeout():
    assert is_total_failure(n_new=24, n_briefed=0, n_failed=13, n_gave_up=11)


def test_total_failure_ignores_a_quiet_day():
    """No new episodes is healthy, not a failure."""
    assert not is_total_failure(n_new=0, n_briefed=0, n_failed=0, n_gave_up=0)


def test_total_failure_ignores_partial_losses():
    """Some episodes failing is normal; the footer reports it, not the tripwire."""
    assert not is_total_failure(n_new=10, n_briefed=9, n_failed=1, n_gave_up=0)


def test_total_failure_ignores_a_fully_deferred_day():
    """Time budget deferrals bank the work for tomorrow — nothing is lost."""
    assert not is_total_failure(n_new=8, n_briefed=0, n_failed=0, n_gave_up=0)


# --- "In print" research tier -------------------------------------------------


def test_consent_wall_is_not_mistaken_for_an_article():
    """A Google News redirect yields ~900 chars of cookie policy — over
    MIN_BODY_CHARS — which the quote stage would attribute to the publisher."""
    wall = (
        "We use cookies and data, including IP addresses, to deliver and maintain "
        "Google services. If you choose to Accept all, we will also use cookies "
        "and data to develop and improve new services."
    )
    assert _looks_like_boilerplate(wall)


def test_real_article_is_not_flagged_as_boilerplate():
    body = (
        "The Institute for Fiscal Studies said savings from triple lock reform "
        "could be large but will not be able to fund social care, because the "
        "commitment was unfunded to begin with. Pensions have risen by over £16bn."
    )
    assert not _looks_like_boilerplate(body)


def test_one_cookie_mention_in_a_real_article_is_tolerated():
    """A piece about cookie law shouldn't be discarded; two markers are needed."""
    body = (
        "New guidance changes how publishers we use cookies notices must be worded, "
        "the regulator said, in a ruling that affects every UK news website."
    )
    assert not _looks_like_boilerplate(body)


def test_google_news_publisher_suffix_is_stripped():
    raw = "What do you need to know about the triple lock? - IFS | Institute for Fiscal Studies"
    assert (
        clean_title(raw, "IFS | Institute for Fiscal Studies")
        == "What do you need to know about the triple lock?"
    )


def test_clean_title_leaves_ordinary_titles_alone():
    raw = "Burnham should follow triple lock reforms with more boldness"
    assert clean_title(raw, "Institute for Government") == raw
    assert clean_title(raw, "") == raw


def test_clean_title_never_empties_a_title():
    """A headline that IS just the publisher name must survive intact."""
    assert clean_title("IFS", "IFS") == "IFS"


def test_unselected_research_stays_eligible_but_commentary_does_not():
    cands = [
        {"url_hash": "comm1", "kind": "commentary"},
        {"url_hash": "res1", "kind": "research"},
        {"url_hash": "res2", "kind": "research"},
    ]
    marked = hashes_to_mark(cands, delivered=["res1"])
    assert "comm1" in marked, "commentary is one-shot once considered"
    assert "res1" in marked, "a research item that was delivered is done"
    assert "res2" not in marked, "an unselected report must get another look"


def test_hashes_to_mark_does_not_duplicate():
    cands = [{"url_hash": "comm1", "kind": "commentary"}]
    assert hashes_to_mark(cands, delivered=["comm1"]) == ["comm1"]


def test_innermost_reports_location_and_not_the_message():
    """Public CI logs: a Gemini error can echo the prompt, and the prompt
    contains transcript text. Location only."""
    try:
        raise TypeError("SECRET transcript text that must never be logged")
    except TypeError as e:
        where = _innermost(e)
    assert where.startswith("test_briefing.py:"), where
    assert "SECRET" not in where


# --- marine nature lane ------------------------------------------------------


def test_nature_items_get_a_second_look_like_research():
    """Three slots means crowding out is normal, not exceptional. An
    unselected nature item must stay in the pool."""
    cands = [
        {"url_hash": "nat1", "kind": "nature"},
        {"url_hash": "nat2", "kind": "nature"},
        {"url_hash": "comm1", "kind": "commentary"},
    ]
    marked = hashes_to_mark(cands, delivered=["nat1"])
    assert "nat1" in marked, "a delivered nature item is done"
    assert "nat2" not in marked, "an unselected nature item must get another look"
    assert "comm1" in marked, "commentary is still one-shot"


def test_updated_only_feed_entries_are_still_ingested(monkeypatch=None):
    """gov.uk atom carries <updated> and no <published>. Before the fallback
    these feeds parsed cleanly and yielded nothing, every single day - the
    worst kind of failure, because the log said the feed was healthy."""
    import time

    import feedparser

    import in_print as mod

    recent = time.gmtime(time.time() - 3600)

    class FakeParsed:
        entries = [
            {
                "link": "https://www.gov.uk/government/news/a",
                "title": "Defra announces a thing",
                "updated_parsed": recent,
                "summary": "<p>Body text.</p>",
            },
            {
                "link": "https://www.gov.uk/government/news/b",
                "title": "No date at all",
                "summary": "<p>Body.</p>",
            },
        ]

    real = mod.feedparser.parse
    mod.feedparser.parse = lambda url, agent=None: FakeParsed()
    try:
        cfg = {
            "in_print": {"lookback_hours": 30},
            "filtering": {"flag_feed_after_failures": 3},
            "print_feeds": [{"name": "Defra", "url": "x", "kind": "nature"}],
        }
        items, _ = fetch_candidates(cfg, {})
    finally:
        mod.feedparser.parse = real

    assert len(items) == 1, "the updated-only entry must be ingested, the undated one dropped"
    assert items[0]["kind"] == "nature"
    assert items[0]["published"], "a date must be recorded for the quote footer"


def test_nature_feeds_get_the_long_lookback_not_the_daily_one():
    """A Defra announcement keeps its value for days. Driven off `kind`, so
    this breaks loudly if the window table and the config drift apart."""
    import time

    import in_print as mod

    four_days_ago = time.gmtime(time.time() - 4 * 86400)

    class FakeParsed:
        entries = [
            {
                "link": "https://www.gov.uk/government/news/old-but-live",
                "title": "Marine Recovery Fund opens",
                "updated_parsed": four_days_ago,
                "summary": "<p>Body text.</p>",
            }
        ]

    real = mod.feedparser.parse
    mod.feedparser.parse = lambda url, agent=None: FakeParsed()
    try:
        base = {"in_print": {"lookback_hours": 30, "nature_lookback_hours": 168},
                "filtering": {"flag_feed_after_failures": 3}}
        nature, _ = fetch_candidates(
            {**base, "print_feeds": [{"name": "Defra", "url": "x", "kind": "nature"}]}, {}
        )
        daily, _ = fetch_candidates(
            {**base, "print_feeds": [{"name": "Blog", "url": "x"}]}, {}
        )
    finally:
        mod.feedparser.parse = real

    assert len(nature) == 1, "four days old is inside the 168h nature window"
    assert daily == [], "the same item is stale against the 30h commentary window"


def test_nature_in_print_renders_under_its_own_label_after_the_general_items():
    """The two come from separate selection calls with separate budgets.
    Interleaving them would hide that, and bury nature mid-list."""
    def _p(source, lane):
        return {
            "source": source,
            "title": f"{source} headline",
            "published": "2026-11-20",
            "url": f"https://example.com/{source}",
            "why": f"Why {source} matters.",
            "quote": f"A sentence from {source}.",
            "lane": lane,
        }

    # deliberately nature-first on the way in
    items = [_p("Defra", "nature"), _p("Carbon Brief", "general")]
    _, text, html = render_briefing("21 November 2026", [], in_print=items)

    body = text[text.index("IN PRINT"):]
    assert body.index("Carbon Brief") < body.index("Marine nature") < body.index("Defra"), (
        "general items, then the sub-label, then nature"
    )
    after = html[html.index(">In print"):]
    assert after.index("Carbon Brief") < after.index("Marine nature") < after.index("Defra")


def test_in_print_items_without_a_lane_still_render():
    """Catch-up and any older state can hand over items predating the lane
    field. They must render as general, with no stray sub-label."""
    item = {
        "source": "Carbon Brief",
        "title": "Headline",
        "published": "2026-11-20",
        "url": "https://example.com/a",
        "why": "Why it matters.",
        "quote": "A sentence.",
    }
    _, text, _ = render_briefing("21 November 2026", [], in_print=[item])
    body = text[text.index("IN PRINT"):]
    assert "Carbon Brief" in body
    assert "Marine nature" not in body, "no sub-label without a nature item"


def test_every_registered_stream_has_a_render_section_and_a_colour():
    """A stream the model can emit but render cannot place would be dropped
    silently. This is the guard that caught marine_nature mid-build."""
    import render as r

    from summarise import STREAMS

    sectioned = [k for k, _ in r.SECTIONS]
    for stream in STREAMS:
        assert stream in sectioned, f"{stream} has no section in render.SECTIONS"
        assert stream in r.STREAM_COLOURS, f"{stream} has no lane colour"
    assert len(sectioned) == len(STREAMS), "render.SECTIONS has a section for a dead stream"


# --- Whisper glossary budget -------------------------------------------------


def test_glossary_fits_whispers_prompt_budget():
    """faster-whisper keeps only the LAST 223 tokens of the prompt and drops
    the front in silence. An over-long glossary does not degrade gracefully:
    it discards whichever terms are listed first, which is where the core
    vocabulary sits. This is a real regression that shipped on 2026-11-21."""
    import tomllib

    from transcribe import GLOSSARY_CHAR_BUDGET

    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    glossary = cfg["whisper"]["glossary"]
    assert len(glossary) <= GLOSSARY_CHAR_BUDGET, (
        f"glossary is {len(glossary)} chars, over the {GLOSSARY_CHAR_BUDGET}-char "
        "proxy for Whisper's 223-token prompt cap. Trim it, and check the "
        "'[transcribe] glossary N/223 tokens' line in the next run log."
    )


def test_glossary_holds_the_terms_whisper_actually_gets_wrong():
    """The budget is tight enough that it has to be spent on acronyms and
    awkward proper nouns, not on ordinary English. Guards both directions:
    the must-haves stay, and the padding does not creep back."""
    import tomllib

    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    glossary = cfg["whisper"]["glossary"]
    for term in ("DESNZ", "NESO", "SSEP", "Ofgem", "CfD", "Fahnbulleh", "Senedd",
                 "ap Iorwerth", "ReMeMaRe", "JNCC", "Cefas"):
        assert term in glossary, f"{term} is exactly what the glossary is for"
    for padding in ("offshore wind", "natural capital", "net zero",
                    "marine protected area", "contracts for difference"):
        assert padding not in glossary, (
            f"'{padding}' is ordinary English - Whisper gets it right unaided, and "
            "the tokens it costs push a real term off the front of the prompt"
        )


def test_a_feed_yielding_nothing_is_flagged_and_a_quiet_one_is_not():
    """LabourList served a valid 1.1KB RSS document with zero items for an
    unknown length of time. It logged "0 fresh" every run, which is exactly
    what a quiet feed logs, so nothing ever surfaced."""
    import in_print as mod

    class Empty:
        entries = []
        def get(self, k, d=None): return {"status": 200, "bozo": False}.get(k, d)

    class Quiet:  # has content, just nothing inside the lookback window
        entries = [{"link": "https://x/old", "title": "Old", "published_parsed": (2020, 1, 1, 0, 0, 0, 0, 1, 0)}]
        def get(self, k, d=None): return {"status": 200, "bozo": False}.get(k, d)

    cfg = {
        "in_print": {"lookback_hours": 30},
        "filtering": {"flag_feed_after_failures": 1},
        "print_feeds": [{"name": "DeadFeed", "url": "e"}, {"name": "QuietFeed", "url": "q"}],
    }
    real = mod.feedparser.parse
    mod.feedparser.parse = lambda url, agent=None: Empty() if url == "e" else Quiet()
    try:
        items, empty = mod.fetch_candidates(cfg, {})
    finally:
        mod.feedparser.parse = real

    assert items == [], "neither feed has anything fresh"
    assert empty == ["DeadFeed (empty at source)"], empty


def test_a_blocked_feed_is_not_reported_as_empty():
    """THE BUG THIS REPLACES. feedparser does not raise on HTTP errors - a 429
    comes back as a normal result with zero entries, so the first version of
    this check called three healthy-but-blocked feeds "empty at source" and
    sent the reader looking for a publisher problem that did not exist.
    offshoreWIND.biz answers 429 to an identified feed reader; it is NOT
    empty, and the footer has to say so."""
    import in_print as mod

    class Blocked:
        entries = []
        def get(self, k, d=None): return {"status": 429, "bozo": True}.get(k, d)

    class Broken:
        entries = []
        def get(self, k, d=None):
            return {"status": 200, "bozo": True, "bozo_exception": ValueError("bad xml")}.get(k, d)

    cfg = {
        "in_print": {"lookback_hours": 30},
        "filtering": {"flag_feed_after_failures": 1},
        "print_feeds": [{"name": "Blocked", "url": "b"}, {"name": "Broken", "url": "x"}],
    }
    real = mod.feedparser.parse
    mod.feedparser.parse = lambda url, agent=None: Blocked() if url == "b" else Broken()
    try:
        _, empty = mod.fetch_candidates(cfg, {})
    finally:
        mod.feedparser.parse = real

    assert empty == ["Blocked (unreachable, HTTP 429)", "Broken (unparseable (ValueError))"], empty
    assert not any("empty at source" in n for n in empty), (
        "a blocked or malformed feed must never be reported as empty at source"
    )


def test_empty_feed_notes_reach_the_footer_even_on_a_blank_day():
    """The note has to survive the early return, or a day where nothing at all
    is selected swallows the warning - which is the likeliest kind of day for
    a feed to be broken on."""
    import in_print as mod

    class Empty:
        entries = []
        def get(self, k, d=None): return {"status": 200, "bozo": False}.get(k, d)

    cfg = {
        "in_print": {"lookback_hours": 30},
        "filtering": {"flag_feed_after_failures": 1},
        "print_feeds": [{"name": "DeadFeed", "url": "e"}],
        "gemini": {},
    }
    real = mod.feedparser.parse
    mod.feedparser.parse = lambda url, agent=None: Empty()
    try:
        items, hashes, notes = mod.fetch_in_print(cfg, ROOT, {})
    finally:
        mod.feedparser.parse = real

    assert items == [] and hashes == []
    assert notes == ["Print feed yielding nothing: DeadFeed (empty at source)"], notes


# --- backfill show filter ----------------------------------------------------


def test_backfill_shows_filter_rejects_an_unknown_name():
    """A typo must stop the run, not plan zero episodes. "0 to transcribe"
    reads as "already done", and transcription is expensive enough that the
    difference matters before 50 hours of audio is committed to."""
    import subprocess

    r = subprocess.run(
        [sys.executable, str(ROOT / "src" / "backfill_plan.py"),
         "--days", "30", "--shows", "No Such Podcast",
         "--archive", str(ROOT), "--out", str(ROOT / "tests" / "_unused.json")],
        capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert r.returncode != 0, "an unknown show name must exit non-zero"
    assert "no such show" in (r.stdout + r.stderr).lower()
    assert not (ROOT / "tests" / "_unused.json").exists(), "it must not write a plan"


def test_backfill_shows_filter_is_case_insensitive_and_trims():
    """The names are typed by hand into a workflow input box, so tolerate
    casing and stray spaces - but never tolerate a name that does not exist."""
    import tomllib

    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    names = {f["name"].lower() for f in cfg["feeds"]}
    typed = "  the green alliance podcast , PLANET POSSIBLE,Senedd Sources  "
    wanted = {s.strip().lower() for s in typed.split(",") if s.strip()}
    assert wanted <= names, f"these should all resolve: {wanted - names}"
    assert len(wanted) == 3


# --- Constituency Watch backup cron ------------------------------------------


def test_backup_cron_does_not_send_a_second_digest():
    """Dom was getting two Constituency Watch emails every Monday. Two crons
    fire by design, ~1h apart, and the backup is meant to be a FAILOVER. The
    old check only skipped when the backup found nothing new - and an hour
    later the local feeds have always published something, so it sent a
    second, thinner digest every week."""
    import datetime as dt

    from constituency import hours_since_last_digest

    now = dt.datetime.now(dt.timezone.utc)

    def state(delta):
        return {"last_digest_at": (now - delta).isoformat()}

    assert hours_since_last_digest(state(dt.timedelta(minutes=62)), 3) is not None, (
        "the backup cron, ~1h behind the primary, must NOT send"
    )
    assert hours_since_last_digest(state(dt.timedelta(minutes=40)), 3) is not None


def test_a_week_later_and_a_first_ever_run_both_send():
    """The guard must not be so wide that it eats next Monday, or so narrow
    that a fresh install never sends at all."""
    import datetime as dt

    from constituency import hours_since_last_digest

    now = dt.datetime.now(dt.timezone.utc)
    assert hours_since_last_digest({}, 3) is None, "no digest ever sent - must send"
    assert hours_since_last_digest(
        {"last_digest_at": (now - dt.timedelta(days=7)).isoformat()}, 3
    ) is None, "next Monday must send"


def test_the_primary_failing_still_lets_the_backup_through():
    """The whole point of the second cron. If the primary never sent,
    last_digest_at is untouched and the backup must do the full run."""
    import datetime as dt

    from constituency import hours_since_last_digest

    stale = {"last_digest_at": (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)).isoformat()}
    assert hours_since_last_digest(stale, 3) is None


if __name__ == "__main__":
    passed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"  ok  {name}")
            passed += 1
    print(f"\n{passed} tests passed")


# --- Network waits are bounded (2026-12-18 regression guard) ---------------
#
# feedparser passes no timeout to urllib and Python's default socket timeout is
# None, so a feed that accepts the connection and then goes silent blocks
# forever. On 2026-12-18 that killed the 03:47 run at the 300-minute job
# timeout, which banks nothing, so no morning briefing went out. These tests
# fail if the bound is removed or if an entry point stops applying it.


def test_bound_network_waits_sets_a_finite_default():
    import socket

    from config import FEED_TIMEOUT_SECONDS, bound_network_waits

    before = socket.getdefaulttimeout()
    try:
        socket.setdefaulttimeout(None)  # the unsafe state we are guarding against
        bound_network_waits()
        assert socket.getdefaulttimeout() == FEED_TIMEOUT_SECONDS
        assert 0 < FEED_TIMEOUT_SECONDS <= 120, "a feed fetch must not be able to eat the run"
    finally:
        socket.setdefaulttimeout(before)


def test_every_networked_entry_point_bounds_its_waits():
    """Each entry point that fetches anything must call bound_network_waits().

    Checked as source text, not by running main(): these are the five scripts
    that reach the network, and a new one added without the call is the exact
    way 2026-12-18 comes back.
    """
    networked = [
        "run.py",
        "constituency.py",
        "catchup.py",
        "backfill_plan.py",
        "backfill_transcribe.py",
    ]
    missing = [
        f for f in networked
        if "bound_network_waits()" not in (ROOT / "src" / f).read_text(encoding="utf-8")
    ]
    assert not missing, f"entry points not bounding network waits: {missing}"


def test_workflows_run_python_unbuffered():
    """A buffered log dies with the process and tells you nothing afterwards."""
    unset = [
        wf.name
        for wf in sorted((ROOT / ".github" / "workflows").glob("*.yml"))
        if "PYTHONUNBUFFERED" not in wf.read_text(encoding="utf-8")
    ]
    assert not unset, f"workflows that would lose their log on a kill: {unset}"
