from __future__ import annotations

import json

import pytest

from provminer.cli import build_parser, main


class TestParser:
    def test_mine_requires_query(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["mine"])

    def test_mine_defaults(self):
        args = build_parser().parse_args(["mine", "--query", "q", "--input", "x.json"])
        assert args.max_age_days == 90
        assert args.duplicate_threshold == 0.85
        assert args.format == "auto"

    def test_score_requires_claim(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["score"])

    def test_calibrate_requires_outcomes(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["calibrate"])

    def test_serve_defaults(self):
        args = build_parser().parse_args(["serve"])
        assert args.port == 8080
        assert args.host == "127.0.0.1"

    def test_no_command_errors(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args([])


class TestDemoCommand:
    def test_demo_prints_markdown(self, capsys):
        assert main(["demo"]) == 0
        out = capsys.readouterr().out
        assert "Accepted evidence" in out
        assert "Rejection log" in out

    def test_demo_writes_json(self, tmp_path, capsys):
        p = tmp_path / "r.json"
        main(["demo", "--json", str(p)])
        assert json.loads(p.read_text())["summary"]["accepted"] == 1

    def test_demo_writes_html(self, tmp_path):
        p = tmp_path / "r.html"
        main(["demo", "--html", str(p)])
        assert "Accepted evidence" in p.read_text(encoding="utf-8")


class TestMineCommand:
    def test_mines_json_file(self, tmp_path, capsys):
        cands = tmp_path / "c.json"
        cands.write_text(json.dumps([
            {"claim": "EU gas storage at 94 percent in November 2026", "url": "https://e.com/a", "confidence": 0.9},
            {"claim": "I think prices fall", "url": "https://e.com/b"},
        ]))
        assert main(["mine", "--query", "energy", "--input", str(cands)]) == 0

    def test_mine_writes_outputs(self, tmp_path):
        cands = tmp_path / "c.json"
        cands.write_text(json.dumps([
            {"claim": "EU gas storage at 94 percent in November 2026", "url": "https://e.com/a", "confidence": 0.9},
        ]))
        md, js, ht = tmp_path / "r.md", tmp_path / "r.json", tmp_path / "r.html"
        main([
            "mine", "--query", "energy", "--input", str(cands),
            "--out", str(md), "--json", str(js), "--html", str(ht),
        ])
        assert md.exists() and js.exists() and ht.exists()
        assert json.loads(js.read_text())["summary"]["accepted"] == 1

    def test_missing_input_errors(self):
        with pytest.raises(SystemExit, match="input not found"):
            main(["mine", "--query", "q", "--input", "/nope/missing.json"])

    def test_requires_a_source(self):
        with pytest.raises(SystemExit, match="one of --input, --url or --urls"):
            main(["mine", "--query", "q"])

    def test_known_file_filters(self, tmp_path):
        cands = tmp_path / "c.json"
        cands.write_text(json.dumps([
            {"claim": "EU gas storage at 94 percent of capacity in November 2026", "url": "https://e.com/a", "confidence": 0.9},
        ]))
        known = tmp_path / "k.txt"
        known.write_text("# comment\nEU gas storage at 94 percent of capacity in November 2026\n")
        js = tmp_path / "r.json"
        main(["mine", "--query", "q", "--input", str(cands), "--known", str(known), "--json", str(js)])
        assert json.loads(js.read_text())["summary"]["accepted"] == 0

    def test_aliases_file(self, tmp_path):
        cands = tmp_path / "c.json"
        cands.write_text(json.dumps([
            {"claim": "Nordex SE won a 1.2 GW order", "url": "https://e.com/a", "confidence": 0.9},
            {"claim": "Nordex won a 1.2 GW order", "url": "https://e.com/b", "confidence": 0.9},
        ]))
        aliases = tmp_path / "a.json"
        aliases.write_text(json.dumps({"nordex": ["nordex se"]}))
        js = tmp_path / "r.json"
        main(["mine", "--query", "q", "--input", str(cands), "--aliases", str(aliases), "--json", str(js)])
        assert json.loads(js.read_text())["summary"]["accepted"] == 1

    def test_bad_aliases_errors(self, tmp_path):
        cands = tmp_path / "c.json"
        cands.write_text("[]")
        aliases = tmp_path / "a.json"
        aliases.write_text("[]")
        with pytest.raises(SystemExit, match="must be a JSON object"):
            main(["mine", "--query", "q", "--input", str(cands), "--aliases", str(aliases)])

    def test_rss_format(self, tmp_path):
        feed = tmp_path / "f.xml"
        feed.write_text(
            '<?xml version="1.0"?><rss version="2.0"><channel>'
            "<item><title>Nordex wins 1.2 GW order</title><link>https://e.com/a</link></item>"
            "</channel></rss>"
        )
        js = tmp_path / "r.json"
        main(["mine", "--query", "q", "--input", str(feed), "--format", "rss", "--json", str(js)])
        assert json.loads(js.read_text())["summary"]["accepted"] == 1

    def test_auto_detects_rss(self, tmp_path):
        feed = tmp_path / "f.xml"
        feed.write_text(
            '<?xml version="1.0"?><rss version="2.0"><channel>'
            "<item><title>Nordex wins 1.2 GW order</title><link>https://e.com/a</link></item>"
            "</channel></rss>"
        )
        js = tmp_path / "r.json"
        main(["mine", "--query", "q", "--input", str(feed), "--json", str(js)])
        assert json.loads(js.read_text())["summary"]["accepted"] == 1

    def test_window_flags(self, tmp_path):
        cands = tmp_path / "c.json"
        cands.write_text(json.dumps([
            {"claim": "gas at 94 percent", "url": "https://e.com/a", "observed_at": "2020-01-01T00:00:00Z"},
        ]))
        js = tmp_path / "r.json"
        main([
            "mine", "--query", "q", "--input", str(cands),
            "--max-age-days", "0", "--since", "2026-01-01T00:00:00Z", "--json", str(js),
        ])
        assert json.loads(js.read_text())["rejections"][0]["reason"] == "out_of_scope"

    def test_min_impact_flag(self, tmp_path):
        cands = tmp_path / "c.json"
        cands.write_text(json.dumps([
            {"claim": "gas at 94 percent", "url": "https://e.com/a", "confidence": 0.4},
        ]))
        js = tmp_path / "r.json"
        main(["mine", "--query", "q", "--input", str(cands), "--min-impact", "0.99", "--json", str(js)])
        assert json.loads(js.read_text())["summary"]["accepted"] == 0


class TestScoreCommand:
    def test_prints_fingerprint_and_tokens(self, capsys):
        assert main(["score", "--claim", "EU gas storage at 94%"]) == 0
        out = capsys.readouterr().out
        assert "fingerprint:" in out
        assert "canonical:" in out
        assert "numbers:" in out

    def test_with_known_file(self, tmp_path, capsys):
        known = tmp_path / "k.txt"
        known.write_text("EU gas storage at 94 percent of capacity\n")
        main(["score", "--claim", "EU gas storage at 94%", "--known", str(known)])
        assert "closest known claims" in capsys.readouterr().out


class TestCalibrateCommand:
    def test_reports_bands(self, tmp_path, capsys):
        p = tmp_path / "o.json"
        p.write_text(json.dumps([
            {"claim": "a", "confidence": 0.85, "held": True},
            {"claim": "b", "confidence": 0.85, "held": False},
        ]))
        assert main(["calibrate", "--outcomes", str(p)]) == 0
        assert "Calibration report" in capsys.readouterr().out

    def test_writes_json(self, tmp_path):
        p = tmp_path / "o.json"
        p.write_text(json.dumps([{"claim": "a", "confidence": 0.85, "held": True}]))
        out = tmp_path / "c.json"
        main(["calibrate", "--outcomes", str(p), "--json", str(out)])
        assert json.loads(out.read_text())["total"] == 1

    def test_rejects_non_array(self, tmp_path):
        p = tmp_path / "o.json"
        p.write_text("{}")
        with pytest.raises(SystemExit, match="must be a JSON array"):
            main(["calibrate", "--outcomes", str(p)])

    def test_rejects_missing_fields(self, tmp_path):
        p = tmp_path / "o.json"
        p.write_text(json.dumps([{"claim": "a"}]))
        with pytest.raises(SystemExit, match="needs 'confidence' and 'held'"):
            main(["calibrate", "--outcomes", str(p)])
