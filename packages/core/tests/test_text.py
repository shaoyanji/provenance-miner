from __future__ import annotations

from provminer.text import (
    EntityResolver,
    canonical_fingerprint,
    canonical_key,
    canonical_tokens,
    numbers_conflict,
    numeric_facts,
)


class TestNumericFacts:
    def test_percent_sign(self):
        assert numeric_facts("gas storage at 94%") == frozenset({"94pct"})

    def test_percent_word(self):
        assert numeric_facts("gas storage at 94 percent") == frozenset({"94pct"})

    def test_pct_abbreviation(self):
        assert numeric_facts("gas storage at 94 pct") == frozenset({"94pct"})

    def test_fraction_equals_percent(self):
        assert numeric_facts("gas storage at 0.94") == frozenset({"94pct"})

    def test_thousands_separator(self):
        assert numeric_facts("1,200 MW of capacity") == frozenset({"1200mw"})

    def test_unit_attached(self):
        assert numeric_facts("a 1.2 GW order") == frozenset({"1.2gw"})

    def test_compound_unit(self):
        assert numeric_facts("82 EUR/MWh") == frozenset({"82eur/mwh"})

    def test_bare_year(self):
        assert numeric_facts("in November 2026") == frozenset({"2026"})

    def test_no_numbers(self):
        assert numeric_facts("no numbers here") == frozenset()

    def test_multiple_numbers(self):
        assert numeric_facts("180 turbines, 1.2 GW, 94%") == frozenset(
            {"180", "1.2gw", "94pct"}
        )


class TestNumbersConflict:
    def test_same_dimension_different_value_conflicts(self):
        assert numbers_conflict("gas storage at 94%", "gas storage at 84%")

    def test_same_dimension_same_value_does_not_conflict(self):
        assert not numbers_conflict("gas storage at 94%", "gas storage at 0.94")

    def test_different_dimensions_do_not_conflict(self):
        assert not numbers_conflict("gas storage at 94%", "price 82 EUR/MWh")

    def test_no_numbers_never_conflicts(self):
        assert not numbers_conflict("Nordex won an order", "Nordex won a contract")

    def test_one_side_without_numbers(self):
        assert not numbers_conflict("gas storage at 94%", "storage levels")


class TestCanonicalTokens:
    def test_percent_and_fraction_agree(self):
        a = canonical_tokens("EU gas storage at 94 percent")
        b = canonical_tokens("EU gas storage at 0.94")
        assert a == b == ["eu", "gas", "storage", "94pct"]

    def test_corporate_suffix_dropped(self):
        assert canonical_tokens("Nordex SE won the order") == ["nordex", "won", "order"]

    def test_different_suffixes_agree(self):
        assert canonical_tokens("Nordex SE won") == canonical_tokens("Nordex AG won")

    def test_stopwords_removed(self):
        assert "the" not in canonical_tokens("the price of the gas")

    def test_numeric_aware_off(self):
        toks = canonical_tokens("gas at 94%", numeric_aware=False)
        assert "94pct" not in toks

    def test_drop_numbers(self):
        toks = canonical_tokens("gas at 94%", drop_numbers=True)
        assert "94pct" not in toks
        assert "gas" in toks


class TestEntityResolver:
    def test_alias_resolution(self):
        r = EntityResolver({"nordex": ["nordex se", "nordex ag"]})
        assert r.resolve("Nordex SE") == "nordex"
        assert r.resolve("NORDEX AG") == "nordex"

    def test_canonical_resolves_to_itself(self):
        r = EntityResolver({"nordex": ["nordex se"]})
        assert r.resolve("Nordex") == "nordex"

    def test_suffix_stripping_without_aliases(self):
        r = EntityResolver()
        assert r.resolve("Siemens AG") == "siemens"

    def test_unknown_entity_passes_through(self):
        r = EntityResolver()
        assert r.resolve("Vestas") == "vestas"

    def test_multiword_phrase_resolution(self):
        r = EntityResolver({"nordex": ["nordex se"]})
        toks = r.resolve_tokens(["nordex", "se", "won"])
        assert toks == ["nordex", "won"]

    def test_resolver_in_canonical_tokens(self):
        r = EntityResolver({"nordex": ["nordex se"]})
        assert canonical_tokens("Nordex SE won", resolver=r) == ["nordex", "won"]


class TestCanonicalFingerprint:
    def test_word_order_insensitive(self):
        assert canonical_fingerprint("Solar output rose 12% in Q3") == canonical_fingerprint(
            "in Q3, solar output rose 12 percent"
        )

    def test_fraction_matches_percent(self):
        assert canonical_fingerprint("storage at 94%") == canonical_fingerprint("storage at 0.94")

    def test_different_numbers_differ(self):
        assert canonical_fingerprint("storage at 94%") != canonical_fingerprint("storage at 84%")

    def test_entity_suffix_insensitive(self):
        assert canonical_fingerprint("Nordex SE won") == canonical_fingerprint("Nordex won")

    def test_is_16_hex_chars(self):
        fp = canonical_fingerprint("anything")
        assert len(fp) == 16
        assert all(c in "0123456789abcdef" for c in fp)

    def test_canonical_key_is_sorted(self):
        key = canonical_key("beta alpha gamma")
        assert key == "alpha beta gamma"


# --- Regression tests for the review findings -----------------------------


class TestSubOnePercent:
    """An explicit percent value is already a percentage."""

    def test_half_a_percent_is_not_fifty_percent(self):
        assert numeric_facts("output rose 0.5%") == frozenset({"0.5pct"})

    def test_half_a_percent_conflicts_with_fifty(self):
        # After the fix these are different facts, so the numeric guard must
        # see a conflict and stop dedupe from discarding one of them.
        assert numbers_conflict("output rose 0.5%", "output rose 50%")

    def test_bare_fraction_still_meets_its_percent_form(self):
        assert numeric_facts("storage at 0.94") == frozenset({"94pct"})
        assert numeric_facts("storage at 94%") == frozenset({"94pct"})

    def test_bare_fraction_and_percent_do_not_conflict(self):
        assert not numbers_conflict("storage at 0.94", "storage at 94%")


class TestCorporateSuffixStripping:
    """Suffixes are only meaningless in suffix position."""

    def test_trailing_suffix_is_stripped(self):
        r = EntityResolver()
        assert r.resolve_tokens(["nordex", "se"]) == ["nordex"]

    def test_leading_group_is_kept(self):
        r = EntityResolver()
        # "the group reported" — "group" is a real noun here, not a suffix.
        assert "group" in r.resolve_tokens(["group", "reported", "losses"])

    def test_company_as_a_standalone_word_is_kept(self):
        r = EntityResolver()
        assert "company" in r.resolve_tokens(["the", "company", "cut", "guidance"])

    def test_distinct_claims_do_not_collapse(self):
        r = EntityResolver()
        a = r.resolve_tokens(["the", "group", "reported", "losses"])
        b = r.resolve_tokens(["the", "company", "reported", "losses"])
        assert a != b
