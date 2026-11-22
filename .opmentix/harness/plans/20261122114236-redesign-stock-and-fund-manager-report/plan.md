---
id: 20261122114236-redesign-stock-and-fund-manager-report
title: Redesign stock and fund manager report views
---

Diagrams: a mermaid block for a flow or design, then a table with columns Component and Description.

## Brief

Redesign the Argus stock and fund report pages so readers can find a saved report, open it on Summary, and read it one section at a time. Use existing report content and metadata. Keep the full-report PDF available on both pages. This plan covers Argus presentation and read-only report access.

## Discovery

The research handoff traced both report views, their saved inputs, and PDF export.

- Stock Reports currently filters by ticker and opens one Markdown document. Argus serves a metadata index and a detail response with the original Markdown. The TradingAgents report writer controls the outer numbered headings and provides research-only and older portfolio-aware variants. Agent-written headings inside those sections vary. An inspected saved HDB report contains an Instrument Research Brief and analyst-level summary tables. A validated saved research brief is an existing source for a stock overview. An analyst-level table alone only summarizes that analyst's section. [Stock viewer](../../../static/app.js#L1205) · [Report API](../../../server.py#L1979)
- Saved themes are available from the local TradingAgents theme membership file and watchlist tags. The stock report index has no dated theme field. This supports a current-metadata theme filter with an explicit unclassified case.
- Fund Manager already serves headline, decision summary or diagnosis, confidence, cash and validation data, history, Markdown, and explicit incomplete/snapshot states. Its writer has named sections for committee discussion, research coverage, and appendices. Historical runs can contain fewer fields. [Fund API](../../../server.py#L2039) · [Fund viewer](../../../static/app.js#L1263)
- Both export controls send the selected report's full stored Markdown to the existing PDF endpoint. Tab content can be rendered independently from that source. [PDF request](../../../static/app.js#L1329)

## Plan

### Summary

Give Stock Reports and Fund Manager a consistent report browser with a filterable history, a readable detail pane, and section tabs. Open each selected report on Summary and keep a Full report tab and full PDF export.

### Approach

Use a list and detail layout on desktop and stack the controls and reader on narrow screens. Reuse Argus design tokens and Markdown rendering. Use native buttons for report selection and keyboard-operable tabs with visible focus and selection. Stock theme filters use current local classifications and show an Unclassified option. Fund history filters apply to runs by date and status.

Use saved content for Summary. A stock report can use the outlook, thesis, and counter-thesis already written in its Instrument Research Brief section, or a clearly identifiable report-wide summary if present. Build the stock overview from the existing Markdown so the report detail route can keep serving its original payload. Fund reports use the saved headline and decision summary or diagnosis, alongside available confidence, cash and warnings. Show “No summary available for this report” when the selected report lacks an overview.

```mermaid
flowchart LR
  history["Filtered history"] --> selected["Selected saved report"]
  selected --> summary["Summary"]
  selected --> sections["Section tabs and Full report"]
  selected --> pdf["Export full PDF"]
```

| Component | Description |
| --- | --- |
| Filtered history | Ticker and current theme for stocks. Run date and status for the fund. |
| Selected saved report | Keeps the detail header, tab state, and export bound to one report or run. |
| Summary | Default tab containing the saved overview or a placeholder. |
| Section tabs and Full report | Display available sections and provide the complete original document. |
| Export full PDF | Sends the selected original Markdown through the existing export path. |

### Tasks

- [x] T1: Add current theme metadata to the stock report index
  - server.py: Add optional current theme memberships from the configured theme file and saved watchlist tags. Normalize ticker matching, deduplicate tags, and tolerate missing or unusable optional data. Preserve report ordering, existing fields, and `latest_by_ticker` for Runs.
- [x] T2: Build the stock report browser
  - static/index.html: Place ticker and current theme controls with the history list. Keep ticker, analysis date, and export in the detail header. Use a comfortable reading width and contain wide tables within the pane.
  - static/styles.css: Place ticker and current theme controls with the history list. Keep ticker, analysis date, and export in the detail header. Use a comfortable reading width and contain wide tables within the pane.
  - static/app.js: Combine filters and provide clear empty and loading states. Open on Summary. Recognize report-writer section boundaries for analyst reports, research debate, instrument hypothesis, risk review, and final brief, plus their legacy equivalents. Leave nested Markdown headings inside their parent section. Include Full report for archives with irregular headings. Use existing source text for Summary and retain its wording.
- [x] T3: Build the fund manager report browser
  - static/index.html: Reuse the list and reader layout. Keep dated run selection and show run status in history and the selected report header. Organize saved content into Summary, Trades, Decision Context, Risk Review, and Full report, plus evidence or appendix sections when present. Preserve validated trade and context renderers. Clearly label snapshot and incomplete runs and keep available raw output in a separate, explicitly unvalidated view.
  - static/styles.css: Reuse the list and reader layout. Keep dated run selection and show run status in history and the selected report header. Organize saved content into Summary, Trades, Decision Context, Risk Review, and Full report, plus evidence or appendix sections when present. Preserve validated trade and context renderers. Clearly label snapshot and incomplete runs and keep available raw output in a separate, explicitly unvalidated view.
  - static/app.js: Reuse the list and reader layout. Keep dated run selection and show run status in history and the selected report header. Organize saved content into Summary, Trades, Decision Context, Risk Review, and Full report, plus evidence or appendix sections when present. Preserve validated trade and context renderers. Clearly label snapshot and incomplete runs and keep available raw output in a separate, explicitly unvalidated view.
- [x] T4: Preserve full export and verify report browsing
  - static/app.js: Bind export to the selected report's complete original Markdown across tab changes. Handle out-of-order responses and failed loads so the visible selection, content, and export agree.
  - check_offline.py: Exercise the contracts with offline fixtures. Use an isolated browser check for keyboard, responsive layout, and actual PDF download on both pages.
  - check_fund_manager_ui_offline.js: Exercise the contracts with offline fixtures. Use an isolated browser check for keyboard, responsive layout, and actual PDF download on both pages.
  - check_watchlist_export_ui_offline.js: Exercise the contracts with offline fixtures. Use an isolated browser check for keyboard, responsive layout, and actual PDF download on both pages.
  - .opmentix/harness/plans/20261122114236-redesign-stock-and-fund-manager-report/browser-check.py: Exercise both report views against an isolated FastAPI fixture and download actual PDFs.

### Acceptance criteria

1. A saved stock research brief opens on Summary with its existing overview. An archived report with only an internal analyst summary shows a placeholder. Full report displays the original Markdown for both.
2. A user can combine ticker and current theme filters, find unclassified stocks, and clear filters. Missing theme data leaves the report list usable. Existing Runs report freshness still works.
3. Each available stock section is reachable by pointer and keyboard in current and legacy formats. Nested headings stay with their section, and a report with unknown headings remains readable in Full report.
4. Fund Manager opens the selected run on Summary. Changing the run updates its status, summary, trades, and full report together. Completed reviews, quantitative snapshots, and incomplete reviews are visually distinct. Raw output keeps its unvalidated label.
5. From any tab, stock and fund PDF export sends the selected report's original full Markdown. A slow or failed report fetch cannot enable export for the wrong selection.
6. Both pages work at desktop and narrow widths, retain sanitized Markdown, and show loading, empty, and error states for report selection. Browsing and exporting perform no analysis runs or writes to saved reporting artifacts.

## Implementation

Implemented report history filters, section tabs, saved summaries, and full-document export in Argus. The isolated browser fixture runs against the real FastAPI server and PDF generator with temporary report data.

### Review loop

- round 1
  - reviewer: opmentix-reviewer
  - result: findings
  - tests: passed
  - findings: Earlier fund tabs could show stale financial content during selection; date filtering and independent history state were missing. Incomplete raw Markdown could enter extracted fund sections. Nested analyst Summary headings could split the analyst panel, and rebuilding the history buttons could drop keyboard focus.
- round 2
  - reviewer: opmentix-reviewer
  - result: findings
  - tests: passed
  - findings: The fund history highlighted the previous run while a new request was pending or failed. Keep the requested run selected and preserve its pressed state when changing filters.
- round 3
  - reviewer: opmentix-reviewer
  - result: clean
  - tests: passed
  - findings: none

## Review

Independent review completed in three rounds. The final round confirmed that fund history retains the requested run during loading and failure, including when a filter changes. The prior rounds verified the fixes for hidden stale content, incomplete raw output, nested stock headings, and keyboard focus. The reviewer ran the Chromium fixture and `git diff --check` successfully.

## Acceptance

Independent acceptance verification passed all six criteria.

1. The stock Summary used the saved instrument brief or a saved report-wide summary. A legacy report with an analyst-only summary showed the placeholder. Original Markdown remained readable in Full report.
2. Ticker and current-theme filters combined correctly. Unclassified rows were reachable and malformed optional metadata left the list usable. The Runs checks passed.
3. Pointer and keyboard navigation worked. Nested analyst headings and fenced examples stayed in their parent section. An irregular archived report rendered in Full report.
4. Fund date and status filters, history selection and Summary worked across completed, incomplete and snapshot runs. Raw model content stayed labeled and outside extracted risk and evidence sections.
5. Both viewers downloaded PDFs through the real export endpoint using the exact selected report's complete original Markdown. Slow and failed selections did not enable export for a stale report.
6. Both layouts passed desktop and narrow-width checks. Markdown sanitization and loading, empty and error states held. The isolated browser made only read requests and the two PDF requests, and fixture data stayed byte-identical.

The FastAPI offline check, fund manager UI check, watchlist and export UI check, run-scenario UI check, syntax checks and `git diff --check` passed. The local Argus service was restarted after confirming the dashboard and runner were idle. Both pages served the updated assets and the live stock index returned theme metadata.

A live Chromium smoke check opened both report pages and confirmed that Summary rendered without browser errors. The curator updated [the project guide](../../knowledge/project-guide.md) with summary provenance, current theme semantics, raw fund output handling, and full PDF export.

## Logs

- 2026-11-22 12:16 UTC — Independent acceptance passed, verified both live report pages, and recorded the knowledge update.
- 2026-11-22 12:12 UTC — Independent review passed after the history selection fix. Browser and offline checks passed.
- 2026-11-22 12:10 UTC — Confirmed the first review fixes in the browser and recorded the remaining history selection finding.
- 2026-11-22 12:07 UTC — Recorded first independent review findings and added isolated browser coverage.
- 2026-11-22 11:44 UTC — Added the stock and fund browser design, implementation tasks, and acceptance criteria.
- 2026-11-22 11:43 UTC — Recorded data sources and report compatibility findings from discovery.
