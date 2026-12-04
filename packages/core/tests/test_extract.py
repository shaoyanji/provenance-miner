from __future__ import annotations

from provminer.extract import (
    ClaimExtraction,
    LLMClaimExtractor,
    PageClaimExtractor,
    extract_body,
    extract_claims,
    is_claim_sentence,
    split_sentences,
)

ARTICLE = """
<html><head><title>Energy market update</title></head>
<body>
  <nav><a href="/">Home</a> <a href="/about">About</a> <a href="/contact">Contact</a></nav>
  <script>var x = 1;</script>
  <article>
    <p>EU gas storage stood at 94 percent of capacity at the start of November 2026.</p>
    <p>Nordex received a 1.2 GW turbine order from a Spanish utility in November 2026.</p>
    <p>I think prices will probably fall next year.</p>
    <p>Will the market recover?</p>
  </article>
  <footer>Copyright 2026 Example Wire. All rights reserved.</footer>
</body></html>
"""


class TestExtractBody:
    def test_keeps_article_text(self):
        body = extract_body(ARTICLE)
        assert "94 percent" in body
        assert "1.2 GW" in body

    def test_drops_script(self):
        assert "var x" not in extract_body(ARTICLE)

    def test_drops_nav_links(self):
        body = extract_body(ARTICLE)
        assert "Contact" not in body

    def test_drops_footer(self):
        assert "All rights reserved" not in extract_body(ARTICLE)

    def test_falls_back_to_whole_document(self):
        body = extract_body("<html><body><span>short text here now</span></body></html>")
        assert "short text here now" in body

    def test_plain_text_passthrough(self):
        assert "hello world" in extract_body("hello world")


class TestSplitSentences:
    def test_basic_split(self):
        assert len(split_sentences("One thing. Two things. Three things.")) == 3

    def test_decimal_not_split(self):
        got = split_sentences("Storage hit 94.5 percent today.")
        assert len(got) == 1

    def test_abbreviation_not_split(self):
        got = split_sentences("Nordex Inc. won the order.")
        assert len(got) == 1

    def test_empty(self):
        assert split_sentences("") == []


class TestIsClaimSentence:
    def test_accepts_numbered_fact(self):
        kept, _ = is_claim_sentence("EU gas storage stood at 94 percent in November 2026.")
        assert kept

    def test_rejects_question(self):
        kept, reason = is_claim_sentence("Will the market recover next year?")
        assert not kept
        assert reason == "question"

    def test_rejects_hedge(self):
        kept, reason = is_claim_sentence("I think prices will fall in 2027.")
        assert not kept
        assert "hedge" in reason

    def test_rejects_short(self):
        kept, reason = is_claim_sentence("Prices rose.")
        assert not kept
        assert "too short" in reason

    def test_rejects_no_number_or_date(self):
        kept, reason = is_claim_sentence("The company announced a major restructuring plan.")
        assert not kept
        assert "no number or date" in reason

    def test_accepts_date_only(self):
        kept, _ = is_claim_sentence("The plant opened in March last year.")
        assert kept

    def test_rejects_question_opener(self):
        kept, reason = is_claim_sentence("Why did prices rise 12 percent in 2026?")
        assert not kept


class TestExtractClaims:
    def test_marks_kept_and_dropped(self):
        claims = extract_claims(extract_body(ARTICLE))
        kept = [c for c in claims if c.kept]
        dropped = [c for c in claims if not c.kept]
        assert len(kept) >= 2
        assert len(dropped) >= 1

    def test_every_drop_has_a_reason(self):
        for c in extract_claims(extract_body(ARTICLE)):
            if not c.kept:
                assert c.reason

    def test_max_claims_cap(self):
        body = " ".join(f"Item {i} rose {i} percent in 2026." for i in range(50))
        assert len([c for c in extract_claims(body, max_claims=5) if c.kept]) <= 5

    def test_to_dict(self):
        c = ClaimExtraction("a claim", True, "")
        assert c.to_dict()["kept"] is True


class TestPageClaimExtractor:
    def test_yields_one_candidate_per_claim(self):
        got = PageClaimExtractor()(("https://e.com/a"), ARTICLE.encode())
        assert len(got) >= 2
        assert all(c.source.url == "https://e.com/a" for c in got)
        assert all(c.source.title == "Energy market update" for c in got)

    def test_skips_opinions(self):
        got = PageClaimExtractor()(("https://e.com/a"), ARTICLE.encode())
        assert not any("I think" in c.claim for c in got)

    def test_tags_propagate(self):
        got = PageClaimExtractor(tags=("energy",))("https://e.com/a", ARTICLE.encode())
        assert all("energy" in c.tags for c in got)


class TestLLMClaimExtractor:
    def test_parses_lines(self):
        ex = LLMClaimExtractor(complete=lambda p: "- Gas storage hit 94 percent in 2026\n- Prices rose 12 percent")
        got = ex("https://e.com/a", ARTICLE.encode())
        assert len(got) == 2
        assert got[0].claim == "Gas storage hit 94 percent in 2026"

    def test_records_extraction_note(self):
        ex = LLMClaimExtractor(complete=lambda p: "Gas storage hit 94 percent in 2026")
        got = ex("https://e.com/a", ARTICLE.encode())
        assert got[0].extraction_note.startswith("llm:")

    def test_empty_model_output(self):
        ex = LLMClaimExtractor(complete=lambda p: "")
        assert ex("https://e.com/a", ARTICLE.encode()) == []

    def test_skips_short_lines(self):
        ex = LLMClaimExtractor(complete=lambda p: "too short\nGas storage hit 94 percent in 2026")
        assert len(ex("https://e.com/a", ARTICLE.encode())) == 1

    def test_max_claims(self):
        ex = LLMClaimExtractor(complete=lambda p: "\n".join(f"Claim number {i} rose {i} percent" for i in range(50)), max_claims=3)
        assert len(ex("https://e.com/a", ARTICLE.encode())) == 3
