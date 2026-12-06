---
id: 20261122145936-sort-and-filter-the-fund-manager-trades
title: Sort and filter the Fund Manager Trades table
---

Diagrams: a mermaid block for a flow or design, then a table with columns Component and Description.

## Brief

Make trade rows easier to find and compare within the selected Fund Manager run. Add one follow-up task for column sorting and a small set of filters on the Trades tab. The approved report redesign is already in acceptance. [Report redesign](../20261122114236-redesign-stock-and-fund-manager-report/plan.md)

## Discovery

The discovery review confirmed that the Trades tab renders the selected saved run's `validated_trades` or legacy `trades`. Its headers are static, and the date and status filters above apply to the run history. The table already exposes discrete trade attributes, numeric values, and expandable saved notes. Sorting should use the same source values and legacy fallbacks as the displayed cells. Missing quantities and fees are currently distinct from zero. [Trades table](../../../static/index.html#L235) · [Trade renderer](../../../static/fund-trade-render.js)

## Plan

### Summary

Add sortable headers and quick filters to the selected run's Trades table. Reuse the existing trade renderer and expandable notes.

### Tasks

- [x] T1: Add sorting and filters to Fund Manager Trades
  - static/index.html: Add sortable headers, ticker search, status and action filters, and Reset within the Trades tab.
  - static/styles.css: Style the sort indicator, keyboard focus and responsive filter controls using dashboard tokens.
  - static/app.js: Apply sorting and filters to the selected run and clear them on run changes. Distinguish empty runs from filters with no matches.
  - static/fund-trade-render.js: Use the same raw values and legacy fallbacks for sorting as for display. Preserve expandable notes.
  - check_fund_manager_ui_offline.js: Verify ordering, missing values, combined filters and reset. Check the controls by pointer and keyboard in a browser fixture.
  - .opmentix/harness/plans/20261122145936-sort-and-filter-the-fund-manager-trades/browser-check.py: Exercise the real saved-report path, including PDF export from a filtered table.

### Acceptance criteria

1. Status, Account, Ticker, Action, Intent, Requested, Target, Effective, Est. price, Fee and Cash effect sort in both directions. The active header conveys direction visually and to assistive technology.
2. Compare quantities and money numerically, including fractional shares, negative cash effects and zero. Unknown values sort last in either direction. Ties retain the saved order.
3. Ticker search combines with status and action filters. Reset and selection of a different run start with all rows in saved order. An empty run and a filter with no matches have distinct messages.
4. The controls work with pointer and keyboard at desktop and narrow widths. Expandable notes and run-history filters still work. Sort and filter state applies to the table view, and PDF export uses the complete saved report.

## Implementation

Added client-side sort and filter controls to the Trades panel. Numeric selection works from the raw rows, with unknown values last and ties in saved order. The table resets on run selection, and the renderer retains expandable reason and rationale text.

### Review loop

- round 1
  - reviewer: opmentix-reviewer
  - result: clean
  - tests: passed
  - findings: none

## Review

Independent review found no actionable defects. The reviewer verified numeric and legacy ordering, keyboard sort state, combined filters, run reset, note disclosure and full-report PDF export in the browser. Offline Fund Manager and export checks and `git diff --check` passed.

## Acceptance

Independent verification passed all four criteria.

1. The browser activated Cash effect by keyboard in both directions and checked the accessible sort state.
2. Negative values and zero sorted numerically. Unknown values stayed last and ties retained saved order. Offline fixtures covered fractional shares and legacy fields.
3. Ticker, status and action filters combined correctly. Reset restored saved order and another run cleared the controls. Empty runs and empty filter results used distinct messages.
4. The browser covered narrow layout, expandable notes and actual full-report PDF export after filtering. Fund Manager, export, run-scenario and original report-browser regressions passed. A live smoke check exercised sorting and reset without browser errors.

The curator updated [the project guide](../../knowledge/project-guide.md) with filter scope, sorting and reset semantics, and PDF behavior.

## Logs

- 2026-11-22 15:56 UTC — Recorded independent acceptance and live smoke check, and requested closure.
- 2026-11-22 15:54 UTC — Implemented the trade controls and recorded clean independent review and passing browser and offline checks.
- 2026-11-22 15:02 UTC — Added one implementation task and acceptance criteria for trade sorting and filters.
- 2026-11-22 15:00 UTC — Recorded the Trades data sources and existing controls.
