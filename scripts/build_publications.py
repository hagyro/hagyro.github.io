#!/usr/bin/env python3
"""Regenerate the Publications section of index.html from publications.json.

Single source of truth: publications.json. This script rewrites everything
between the PUBLICATIONS:START/END markers and the hero article counter
between HERO-ARTICLES:START/END, then lints stale claims:
  - in_press older than 12 months since accepted_date -> BUILD FAILS
  - under_review older than 18 months since `since`    -> BUILD FAILS
  - revise_resubmit without `journal` or `since`       -> BUILD FAILS
  - entry without `themes`, or an unknown theme id      -> BUILD FAILS
It also rewrites the Research cards between RESEARCH:START/END from the
`themes` block (title + blurb) with live counts of articles and working
papers per theme, and tags every publication with data-themes so the
on-page filter (static JS in index.html) can narrow the list by theme.
It also rewrites the quality panel between QUALITY:START/END (KPI tiles,
Scimago-quartile and AJG segmented bars, journal table) from `journal_ranks`;
every article venue and R&R journal must have an entry there (lint), and the
ranks must have been checked within 18 months.
So an "(in press)" can never silently rot on the site again.

Working papers are ordered revise_resubmit -> under_review -> other, newest
`since` first; the journal is shown only for revise_resubmit entries.

Usage: python3 scripts/build_publications.py [--check]
  --check: verify index.html is up to date with the JSON (CI mode), no writes.
"""

from __future__ import annotations

import html
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JSON_PATH = ROOT / "publications.json"
HTML_PATH = ROOT / "index.html"

PUB_START = "<!-- PUBLICATIONS:START (generated from publications.json — do not edit by hand) -->"
PUB_END = "<!-- PUBLICATIONS:END -->"
HERO_START = "<!-- HERO-ARTICLES:START -->"
HERO_END = "<!-- HERO-ARTICLES:END -->"
CIT_START = "<!-- HERO-CITATIONS:START -->"
CIT_END = "<!-- HERO-CITATIONS:END -->"
HIDX_START = "<!-- HERO-HINDEX:START -->"
HIDX_END = "<!-- HERO-HINDEX:END -->"
RESEARCH_START = "<!-- RESEARCH:START (generated from publications.json themes — do not edit by hand) -->"
RESEARCH_END = "<!-- RESEARCH:END -->"
QUALITY_START = "<!-- QUALITY:START (generated from publications.json journal_ranks — do not edit by hand) -->"
QUALITY_END = "<!-- QUALITY:END -->"
RANKS_MAX_DAYS = 548  # journal ranks are annual; unchecked for >18 months fails the lint
METRICS_MAX_DAYS = 365  # metrics unchecked for >12 months fail the monthly lint

BOLD_SELF = re.compile(r"(Agiropoulos, C\.L\.|Agiropoulos, C\.)")

IN_PRESS_MAX_DAYS = 365
UNDER_REVIEW_MAX_DAYS = 548
# display order of working-paper statuses; anything else sorts last
WP_STATUS_RANK = {"revise_resubmit": 0, "under_review": 1}


def esc(s: str) -> str:
    return html.escape(s, quote=False)


def rank_attrs(e: dict, ranks: dict | None) -> str:
    """data-q / data-ajg on journal articles, so the quality bars can filter the list."""
    if ranks is None:
        return ""
    r = ranks[e["venue"]]
    return f' data-q="{r["sjr"] or "none"}" data-ajg="{r["ajg"] or "none"}"'


def render_entry(num: str, e: dict, ranks: dict | None = None) -> str:
    authors = BOLD_SELF.sub(r"<strong>\1</strong>", esc(e["authors"]))
    detail = f", {esc(e['detail'])}" if e.get("detail") else ""
    status = e.get("status", "published")
    badge = ""
    if status == "in_press":
        badge = ' <span class="pub-badge">(in press)</span>'
    elif status == "under_review":
        badge = ' <span class="pub-badge">(under review)</span>'
    elif status == "revise_resubmit":
        badge = f' <span class="pub-badge">(revise &amp; resubmit, <em>{esc(e["journal"])}</em>)</span>'
    links = "".join(
        f' <a href="{html.escape(l["url"])}" target="_blank" rel="noopener">{esc(l["label"])}</a>.'
        for l in e.get("links", [])
    )
    # titles that already end in terminal punctuation (e.g. a question) take no extra period
    title = esc(e["title"])
    title_end = "" if title.endswith(("?", "!", ".")) else "."
    themes_attr = " ".join(e.get("themes", []))
    return (
        f'      <div class="pub-item" data-themes="{themes_attr}"{rank_attrs(e, ranks)}>\n'
        f'        <div class="pub-num">{num}</div>\n'
        f'        <div class="pub-text">{authors} ({e["year"]}). {title}{title_end} '
        f'<em>{esc(e["venue"])}</em>{detail}.{badge}{links}</div>\n'
        f"      </div>"
    )


def render_category(title: str, entries: list[dict], count: int | None = None,
                    ranks: dict | None = None) -> str:
    n = count if count is not None else sum(e.get("count", 1) for e in entries)
    items = []
    num = 1
    for e in entries:
        c = e.get("count", 1)
        label = str(num) if c == 1 else f"{num}&ndash;{num + c - 1}"
        items.append(render_entry(label, e, ranks))
        num += c
    body = "\n".join(items)
    return (
        f'    <div class="pub-category">\n'
        f"      <h3>{title} <span>{n}</span></h3>\n{body}\n    </div>"
    )


def lint(data: dict, today: date) -> list[str]:
    errors = []
    m = data.get("metrics", {})
    if m:
        if "checked" not in m:
            errors.append("metrics without a checked date")
        elif (today - date.fromisoformat(m["checked"])).days > METRICS_MAX_DAYS:
            errors.append(f"citation metrics last checked {m['checked']} (>12 months) — "
                          f"re-check Google Scholar and update metrics.checked")
    ranks = data.get("journal_ranks")
    if not ranks:
        errors.append("no `journal_ranks` block in publications.json")
    else:
        chk = ranks.get("_source", {}).get("checked")
        if not chk:
            errors.append("journal_ranks._source without a checked date")
        elif (today - date.fromisoformat(chk)).days > RANKS_MAX_DAYS:
            errors.append(f"journal ranks last checked {chk} (>18 months) — refresh SJR and AJG")
        needed = {e["venue"] for e in data.get("articles", [])}
        needed |= {e["journal"] for e in data.get("working_papers", [])
                   if e.get("status") == "revise_resubmit" and e.get("journal")}
        for v in sorted(needed - set(ranks)):
            errors.append(f"journal without SJR/AJG entry in journal_ranks: {v}")
        for v, r in ranks.items():
            if v.startswith("_"):
                continue
            if r.get("sjr") not in SJR_LEVELS or r.get("ajg") not in AJG_LEVELS:
                errors.append(f"bad rank values for {v}: {r}")
    theme_ids = {t["id"] for t in data.get("themes", [])}
    if not theme_ids:
        errors.append("no `themes` block in publications.json")
    for cat in ("articles", "working_papers", "book_chapters", "monographs"):
        for e in data.get(cat, []):
            status = e.get("status", "published")
            ref = f"{e['title'][:50]}… ({e['venue']})"
            if not e.get("themes"):
                errors.append(f"entry without themes: {ref}")
            for t in e.get("themes", []):
                if t not in theme_ids:
                    errors.append(f"unknown theme id '{t}': {ref}")
            if status == "in_press":
                if "accepted_date" not in e:
                    errors.append(f"in_press without accepted_date: {ref}")
                elif (today - date.fromisoformat(e["accepted_date"])).days > IN_PRESS_MAX_DAYS:
                    errors.append(f"in_press for >12 months — verify or update: {ref}")
            elif status in ("under_review", "revise_resubmit"):
                if "since" not in e:
                    errors.append(f"{status} without since: {ref}")
                elif (today - date.fromisoformat(e["since"])).days > UNDER_REVIEW_MAX_DAYS:
                    errors.append(f"{status} for >18 months — verify or reclassify: {ref}")
                if status == "revise_resubmit" and not e.get("journal"):
                    errors.append(f"revise_resubmit without journal: {ref}")
    return errors


def sort_working_papers(entries: list[dict]) -> list[dict]:
    # newest `since` first, then a stable sort by status rank (R&R on top)
    by_date = sorted(entries, key=lambda e: e.get("since", ""), reverse=True)
    return sorted(by_date, key=lambda e: WP_STATUS_RANK.get(e.get("status"), 9))


def build_section(data: dict) -> str:
    parts = [render_category("Peer-Reviewed Journal Articles", data["articles"],
                             ranks=data.get("journal_ranks"))]
    if data.get("working_papers"):
        parts.append(render_category("Working Papers", sort_working_papers(data["working_papers"])))
    if data.get("book_chapters"):
        parts.append(render_category("Book Chapters", data["book_chapters"]))
    if data.get("monographs"):
        parts.append(render_category("Scientific Monograph", data["monographs"]))
    return "\n\n".join(parts)


def build_research(data: dict) -> str:
    """One card per theme, with live counts; the card is the filter trigger."""
    def n(cat: str, tid: str) -> int:
        return sum(e.get("count", 1) for e in data.get(cat, []) if tid in e.get("themes", []))

    cards = []
    for t in data["themes"]:
        na, nw = n("articles", t["id"]), n("working_papers", t["id"])
        if na + nw == 0:
            sys.exit(f"ERROR: theme '{t['id']}' has no articles or working papers")
        parts = []
        if na:
            parts.append(f"{na} journal article{'s' if na != 1 else ''}")
        if nw:
            parts.append(f"{nw} working paper{'s' if nw != 1 else ''}")
        cards.append(
            f'      <div class="exp-card theme-card" role="button" tabindex="0" '
            f'data-theme="{t["id"]}" data-title="{esc(t["title"])}">\n'
            f'        <h3>{esc(t["title"])}</h3>\n'
            f'        <p>{esc(t["blurb"])}</p>\n'
            f'        <span class="theme-count">{" &middot; ".join(parts)} &rarr;</span>\n'
            f"      </div>"
        )
    return "\n".join(cards)


# Quality panel: one sequential ramp (site blues, darkest = best), neutral hatched grey for
# "not ranked". Ramp validated with the dataviz validator (adjacent normal-vision dE >= 15).
SJR_LEVELS = ["Q1", "Q2", "Q3", "Q4", None]
AJG_LEVELS = ["4*", "4", "3", "2", "1", None]
RAMP = ["#0f2b46", "#1d5a85", "#3a8fca", "#8fc1e3"]
NONE_CLASS = "seg-none"


def _segments(counts: list[tuple], kind: str, label_of) -> tuple[str, str]:
    """Tall segmented bar + legend. counts = [(level, n)] in display order, n > 0 only."""
    blocks, legend = [], []
    ramp_i = 0
    for level, n in counts:
        name = label_of(level)
        if level is None:
            style, cls = "", f"seg {NONE_CLASS}"
        else:
            colour = RAMP[min(ramp_i, len(RAMP) - 1)]
            ramp_i += 1
            ink = "#ffffff" if colour in RAMP[:3] else "#13222f"
            style, cls = f"background:{colour};color:{ink};", "seg"
        value = level or "none"
        tip = f"{name}: {n} article{'s' if n != 1 else ''}"
        blocks.append(
            f'<button type="button" class="{cls}" style="flex:{n} 1 0;{style}" '
            f'data-filter="{kind}" data-value="{value}" data-title="{esc(name)}" '
            f'data-tip="{esc(tip)}" aria-label="{esc(tip)}. Show these articles">{n}</button>'
        )
        swatch = f'<i class="sw {NONE_CLASS}"></i>' if level is None else f'<i class="sw" style="background:{colour}"></i>'
        legend.append(f"<li>{swatch}{esc(name)}</li>")
    return "".join(blocks), "".join(legend)


def build_quality(data: dict) -> str:
    ranks = data["journal_ranks"]
    arts = data["articles"]
    total = len(arts)
    sjr = [ranks[a["venue"]]["sjr"] for a in arts]
    ajg = [ranks[a["venue"]]["ajg"] for a in arts]
    n_q1 = sjr.count("Q1")
    n_q12 = n_q1 + sjr.count("Q2")
    n_3up = sum(ajg.count(x) for x in ("3", "4", "4*"))
    cit = data.get("metrics", {}).get("citations")

    def kpi(value, label):
        return f'<div class="kpi"><div class="kpi-value">{value}</div><div class="kpi-label">{label}</div></div>'

    kpis = [kpi(n_q1, "articles in Scimago Q1 journals"),
            kpi(n_q12, "articles in Q1&ndash;Q2 journals"),
            kpi(n_3up, "articles in AJG 3&#9733;+ journals")]
    if cit is not None:
        kpis.append(kpi(cit, "Google Scholar citations"))

    def counts(values, levels):
        # unranked venues (not indexed / not listed) stay out of the bars by design (ΧΑ 25/12/2026);
        # those articles remain in the publication list below
        return [(lv, values.count(lv)) for lv in levels if lv is not None and values.count(lv)]

    sjr_bar, sjr_leg = _segments(counts(sjr, SJR_LEVELS), "q",
                                 lambda lv: lv or "Not indexed")
    ajg_bar, ajg_leg = _segments(counts(ajg, AJG_LEVELS), "ajg",
                                 lambda lv: f"AJG {lv.rstrip('*')}\u2605{'*' if lv.endswith('*') else ''}" if lv else "Not listed")

    rr = [w for w in data.get("working_papers", []) if w.get("status") == "revise_resubmit"]
    rr_q1 = sum(1 for w in rr if ranks[w["journal"]]["sjr"] == "Q1")
    rr_3 = sum(1 for w in rr if ranks[w["journal"]]["ajg"] in ("3", "4", "4*"))
    pipeline = (f'<p class="quality-pipeline">In revise &amp; resubmit: <strong>{len(rr)}</strong> papers, '
                f"<strong>{rr_q1}</strong> at Q1 journals and <strong>{rr_3}</strong> at AJG 3&#9733;+ journals.</p>"
                if rr else "")

    by_venue: dict[str, int] = {}
    for a in arts:
        by_venue[a["venue"]] = by_venue.get(a["venue"], 0) + 1
    order = {lv: i for i, lv in enumerate(SJR_LEVELS)}
    rows = sorted(((v, n) for v, n in by_venue.items() if ranks[v]["sjr"] or ranks[v]["ajg"]),
                  key=lambda kv: (order[ranks[kv[0]]["sjr"]], -kv[1], kv[0]))
    trs = "".join(
        f"<tr><td>{esc(v)}</td><td>{n}</td><td>{ranks[v]['sjr'] or '&ndash;'}</td>"
        f"<td>{(ranks[v]['ajg'] + '&#9733;') if ranks[v]['ajg'] else '&ndash;'}</td></tr>"
        for v, n in rows
    )
    checked = datetime.strptime(ranks["_source"]["checked"], "%Y-%m-%d").strftime("%-d %B %Y")
    return f"""    <div class="quality" aria-labelledby="quality-title">
      <div class="quality-head">
        <h3 id="quality-title">Publication quality profile</h3>
        <span>{total} peer-reviewed journal articles, by the rank of the journal</span>
      </div>
      <div class="kpi-row">{''.join(kpis)}</div>
      <div class="seg-row">
        <div class="seg-name">Scimago quartile</div>
        <div class="seg-bar" role="group" aria-label="Articles by Scimago quartile">{sjr_bar}</div>
        <ul class="seg-legend">{sjr_leg}</ul>
      </div>
      <div class="seg-row">
        <div class="seg-name">AJG 2024 rating</div>
        <div class="seg-bar" role="group" aria-label="Articles by AJG 2024 rating">{ajg_bar}</div>
        <ul class="seg-legend">{ajg_leg}</ul>
      </div>
      {pipeline}
      <details class="quality-table">
        <summary>Journal-level data</summary>
        <table><thead><tr><th>Journal</th><th>Articles</th><th>SJR quartile</th><th>AJG 2024</th></tr></thead>
        <tbody>{trs}</tbody></table>
      </details>
      <p class="quality-source">Click a segment to filter the list. Sources: SCImago Journal Rank 2025 (best quartile) and
        Chartered ABS Academic Journal Guide 2024. Current journal ranks are applied to articles of every year. Checked {checked}.</p>
    </div>"""


def splice(text: str, start: str, end: str, replacement: str, label: str) -> str:
    i, j = text.find(start), text.find(end)
    if i == -1 or j == -1 or j < i:
        sys.exit(f"ERROR: {label} markers not found in index.html")
    return text[: i + len(start)] + "\n" + replacement + "\n" + text[j:]


def main() -> None:
    check = "--check" in sys.argv
    data = json.loads(JSON_PATH.read_text(encoding="utf-8"))
    errors = lint(data, datetime.now().date())
    if errors:
        print("PUBLICATION LINT FAILURES:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        sys.exit(1)

    html_text = HTML_PATH.read_text(encoding="utf-8")
    n_articles = str(len(data["articles"]))
    new = splice(html_text, PUB_START, PUB_END, build_section(data), "PUBLICATIONS")
    new = splice(new, HERO_START, HERO_END, n_articles, "HERO-ARTICLES")
    new = splice(new, RESEARCH_START, RESEARCH_END, build_research(data), "RESEARCH")
    new = splice(new, QUALITY_START, QUALITY_END, build_quality(data), "QUALITY")
    m = data.get("metrics", {})
    if m:
        new = splice(new, CIT_START, CIT_END, str(m["citations"]), "HERO-CITATIONS")
        new = splice(new, HIDX_START, HIDX_END, str(m["h_index"]), "HERO-HINDEX")

    if check:
        if new != html_text:
            sys.exit("index.html is out of date with publications.json — run scripts/build_publications.py")
        print("check OK: index.html matches publications.json")
        return
    if new != html_text:
        HTML_PATH.write_text(new, encoding="utf-8")
        print(f"rebuilt publications section ({n_articles} articles)")
    else:
        print("no changes")


if __name__ == "__main__":
    main()
