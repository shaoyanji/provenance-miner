"""A static HTML report viewer.

One self-contained file: no JavaScript framework, no CDN, no build step. Open
it in a browser and you get the accepted evidence, the rejection log, and the
provenance chain — the same information as the markdown report, but scannable.

The point of the viewer is that the rejection log is *visible by default*, not
buried under a "show dropped items" toggle. A reader who only sees what was
kept cannot audit the pipeline; a reader who sees the drops can.
"""

from __future__ import annotations

import html
import json
from typing import Any

from .models import MiningReport

_CSS = """
:root {
  --bg: #ffffff; --fg: #16181d; --muted: #6b7280; --line: #e5e7eb;
  --card: #f9fafb; --accent: #1f6feb; --bad: #b42318; --good: #067647;
  --warn: #b54708; --mono: ui-monospace, SFMono-Regular, Menlo, monospace;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0d1117; --fg: #e6edf3; --muted: #8b949e; --line: #30363d;
    --card: #161b22; --accent: #58a6ff; --bad: #ff7b72; --good: #3fb950;
    --warn: #d29922;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 2rem 1.25rem 4rem; background: var(--bg); color: var(--fg);
  font: 15px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
}
main { max-width: 60rem; margin: 0 auto; }
h1 { font-size: 1.5rem; margin: 0 0 .25rem; letter-spacing: -.01em; }
h2 { font-size: 1.05rem; margin: 2.5rem 0 .75rem; text-transform: uppercase;
     letter-spacing: .06em; color: var(--muted); font-weight: 600; }
h3 { font-size: 1rem; margin: 0 0 .5rem; }
.sub { color: var(--muted); margin: 0 0 1.5rem; }
.stats { display: flex; flex-wrap: wrap; gap: .5rem; margin-bottom: 1rem; }
.stat { background: var(--card); border: 1px solid var(--line); border-radius: 8px;
        padding: .5rem .75rem; font-size: .85rem; }
.stat b { font-variant-numeric: tabular-nums; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 10px;
        padding: 1rem 1.15rem; margin-bottom: .75rem; }
.meta { display: flex; flex-wrap: wrap; gap: .35rem 1rem; font-size: .82rem;
        color: var(--muted); margin: .35rem 0 .6rem; }
.meta code { font-family: var(--mono); font-size: .78rem; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
.chain { font-family: var(--mono); font-size: .78rem; color: var(--muted);
         word-break: break-word; }
.excerpt { border-left: 3px solid var(--line); padding-left: .75rem; color: var(--muted);
           font-size: .88rem; margin: .5rem 0 0; }
table { width: 100%; border-collapse: collapse; font-size: .85rem; }
th, td { text-align: left; padding: .5rem .6rem; border-bottom: 1px solid var(--line);
         vertical-align: top; }
th { color: var(--muted); font-weight: 600; font-size: .78rem;
     text-transform: uppercase; letter-spacing: .04em; }
td.claim { max-width: 26rem; }
.pill { display: inline-block; padding: .05rem .45rem; border-radius: 999px;
        font-size: .72rem; font-family: var(--mono); border: 1px solid currentColor; }
.pill.bad { color: var(--bad); } .pill.warn { color: var(--warn); }
.pill.good { color: var(--good); }
.bar { height: 4px; background: var(--line); border-radius: 2px; overflow: hidden;
       margin-top: .4rem; }
.bar > span { display: block; height: 100%; background: var(--accent); }
.empty { color: var(--muted); font-style: italic; }
footer { margin-top: 3rem; color: var(--muted); font-size: .78rem;
         border-top: 1px solid var(--line); padding-top: .75rem; }
"""

_REASON_CLASS = {
    "duplicate": "warn",
    "already_known": "warn",
    "stale": "warn",
    "opinion": "bad",
    "no_source": "bad",
    "unverifiable": "bad",
    "low_confidence": "bad",
    "out_of_scope": "warn",
}


def _e(value: Any) -> str:
    return html.escape(str(value), quote=True)


def render_html(report: MiningReport, *, title: str | None = None) -> str:
    """Render one report as a self-contained HTML document."""
    data = report.to_dict()
    summary = data["summary"]
    page_title = title or f"Evidence report: {report.query}"

    parts: list[str] = []
    parts.append("<!doctype html>")
    parts.append('<html lang="en"><head><meta charset="utf-8">')
    parts.append('<meta name="viewport" content="width=device-width, initial-scale=1">')
    parts.append(f"<title>{_e(page_title)}</title>")
    parts.append(f"<style>{_CSS}</style>")
    parts.append("</head><body><main>")

    parts.append(f"<h1>{_e(report.query)}</h1>")
    parts.append(
        f'<p class="sub">{summary["accepted"]} accepted, {summary["rejected"]} rejected '
        f"({summary['acceptance_rate']:.0%} acceptance)</p>"
    )

    parts.append('<div class="stats">')
    parts.append(f'<div class="stat">accepted <b>{summary["accepted"]}</b></div>')
    parts.append(f'<div class="stat">rejected <b>{summary["rejected"]}</b></div>')
    for reason, count in summary["rejection_counts"].items():
        parts.append(f'<div class="stat">{_e(reason)} <b>{count}</b></div>')
    parts.append("</div>")

    # -- accepted evidence
    parts.append("<h2>Accepted evidence</h2>")
    if not report.evidence:
        parts.append('<p class="empty">Nothing passed every gate.</p>')
    for i, ev in enumerate(report.evidence, 1):
        parts.append('<article class="card">')
        parts.append(f"<h3>{i}. {_e(ev.claim)}</h3>")
        parts.append('<div class="meta">')
        label = ev.source.title or ev.source.domain or ev.source.url
        parts.append(f'<span>source <a href="{_e(ev.source.url)}">{_e(label)}</a></span>')
        if ev.observed_at:
            parts.append(f"<span>observed {_e(ev.observed_at)}</span>")
        parts.append(f"<span>confidence {ev.confidence:.2f}</span>")
        if ev.impact:
            parts.append(f"<span>impact {ev.impact:.2f}</span>")
        parts.append(f"<span>fingerprint <code>{_e(ev.fingerprint)}</code></span>")
        if ev.extraction_note:
            parts.append(f"<span>extracted by {_e(ev.extraction_note)}</span>")
        parts.append("</div>")
        if ev.impact:
            pct = max(0, min(100, round(ev.impact * 100)))
            parts.append(f'<div class="bar"><span style="width:{pct}%"></span></div>')
        if ev.excerpt:
            parts.append(f'<p class="excerpt">{_e(ev.excerpt)}</p>')
        if ev.provenance:
            chain = " → ".join(f"{s.gate.value}:{s.action}" for s in ev.provenance)
            parts.append(f'<p class="chain">{_e(chain)}</p>')
        parts.append("</article>")

    # -- rejection log
    parts.append("<h2>Rejection log</h2>")
    if not report.rejections:
        parts.append('<p class="empty">Nothing was rejected.</p>')
    else:
        parts.append("<table><thead><tr>")
        parts.append("<th>Claim</th><th>Reason</th><th>Gate</th><th>Detail</th>")
        parts.append("</tr></thead><tbody>")
        for r in report.rejections:
            cls = _REASON_CLASS.get(r.reason.value, "bad")
            parts.append("<tr>")
            parts.append(f'<td class="claim">{_e(r.claim)}</td>')
            parts.append(f'<td><span class="pill {cls}">{_e(r.reason.value)}</span></td>')
            parts.append(f"<td>{_e(r.gate.value)}</td>")
            parts.append(f"<td>{_e(r.detail)}</td>")
            parts.append("</tr>")
        parts.append("</tbody></table>")

    parts.append(
        f"<footer>Generated by provenance-miner · started {_e(report.started_at)} · "
        f"finished {_e(report.finished_at)}</footer>"
    )
    parts.append("</main></body></html>")
    return "\n".join(parts)


def render_html_from_dict(data: dict[str, Any], *, title: str | None = None) -> str:
    """Render from a report dict (as returned by the API) without rebuilding models."""
    from .models import Evidence, Gate, MiningReport, ProvenanceStep, Rejection, RejectionReason, Source

    report = MiningReport(query=data.get("query", ""))
    report.started_at = data.get("started_at", "")
    report.finished_at = data.get("finished_at", "")

    for e in data.get("evidence", []):
        src = e.get("source", {})
        report.evidence.append(
            Evidence(
                claim=e.get("claim", ""),
                source=Source(
                    url=src.get("url", ""),
                    title=src.get("title", ""),
                    publisher=src.get("publisher", ""),
                    published_at=src.get("published_at", ""),
                    retrieved_at=src.get("retrieved_at", ""),
                ),
                observed_at=e.get("observed_at", ""),
                confidence=float(e.get("confidence", 0)),
                excerpt=e.get("excerpt", ""),
                tags=list(e.get("tags", [])),
                impact=float(e.get("impact", 0)),
                extraction_note=e.get("extraction_note", ""),
                provenance=[
                    ProvenanceStep(
                        gate=Gate(p.get("gate", "ingest")),
                        action=p.get("action", ""),
                        detail=p.get("detail", ""),
                        at=p.get("at", ""),
                    )
                    for p in e.get("provenance", [])
                ],
            )
        )

    for r in data.get("rejections", []):
        report.rejections.append(
            Rejection(
                claim=r.get("claim", ""),
                reason=RejectionReason(r.get("reason", "unverifiable")),
                gate=Gate(r.get("gate", "ingest")),
                detail=r.get("detail", ""),
                source_url=r.get("source_url", ""),
            )
        )

    return render_html(report, title=title)


def write_html(report: MiningReport, path: str, *, title: str | None = None) -> None:
    """Write the rendered report to ``path``."""
    from pathlib import Path

    Path(path).write_text(render_html(report, title=title), encoding="utf-8")


def report_json(report: MiningReport) -> str:
    """The report as pretty JSON, for embedding or piping."""
    return json.dumps(report.to_dict(), indent=2, ensure_ascii=False)
