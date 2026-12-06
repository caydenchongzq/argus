---
id: 20261129094742-browse-the-watchlist-in-stock-profile
title: Browse the watchlist in Stock Profile
---

Diagrams: a mermaid block for a flow or design, then a table with columns Component and Description.

## Brief

Show the existing Argus watchlist in a sidebar on Stock Profile. Select a ticker to open its saved profile in the same page. Use the existing **Refresh data** action to pull public data for the selected ticker when needed. Keep manual ticker entry available.

## Discovery

The researcher confirmed that `GET /api/watchlist` returns the same held names and saved candidates Argus displays on Watchlist, including mixed instrument types. The handler enriches rows from local files. Stock Profile already opens saved data through `openStockProfile(ticker)` and refreshes the selected ticker through its existing confirmed endpoint.

Argus can reuse the Reports history layout and responsive styling for a selectable list. The stock profile page and watchlist data are already served by Argus, so this follow-up fits the Argus checkout. The stock scope message and individual refresh behavior can use the existing Stock Profile contract.

## Plan

### Summary

Show the existing Watchlist beside Stock Profile. Selecting a ticker opens its saved snapshot. **Refresh data** pulls public data for that ticker. Manual entry stays available.

### Approach

Use the existing Watchlist endpoint and preserve the order of its items. The sidebar and the manual form share the existing profile-opening function. Reuse the Reports sidebar layout and keep profile data and provider refreshes tied to explicit user actions. Argus owns the change.

### Tasks

- [x] T1: Add a selectable Watchlist to Stock Profile
  - static/index.html: Add the named sidebar beside the existing ticker form and profile. Version the changed assets.
  - static/styles.css: Reuse the Reports list and responsive layout.
  - static/app.js: Load the list through the Stock Profile page lifecycle. Show its loading, empty and error messages independently of the profile. Keep focus on a selected list button, announce the current ticker, and use the existing busy guard. Keep mixed instruments visible and explain entries whose symbols the profile input cannot accept.
- [x] T2: Verify selection and individual refresh in Chromium
  - .opmentix/harness/plans/20261129094742-browse-the-watchlist-in-stock-profile/browser-check.py: Use an isolated watchlist and profile fixture. Verify request methods and targets, keyboard selection, mobile layout, error handling, and manual entry. Rerun the existing Stock Profile browser check and JavaScript syntax check.

### Acceptance criteria

1. Opening `/stocks` reads the Watchlist once and displays the same tickers, including mixed instruments. The page makes zero profile reads and refresh requests before selection. Manual ticker entry works while the Watchlist is loading, empty, or unavailable.
2. Selecting a ticker by pointer or keyboard reads that ticker’s saved snapshot once, updates the form and selected row, and opens a different ticker on Overview. Keyboard focus stays on the chosen row. A missing snapshot shows the existing refresh instruction, and unsupported instruments retain the current scope behavior.
3. **Refresh data** sends one confirmed request for the active ticker and preserves the current tab. A busy or stale selection cannot refresh a different ticker. Opening a manually entered ticker outside the Watchlist works as before.
4. On a narrow screen, the list, ticker form and all five tabs remain keyboard reachable. Financials contains its horizontal scrolling and keeps its metric labels visible.

## Implementation

The sidebar uses the existing Watchlist API and Stock Profile open and refresh actions. The [Chromium fixture](./browser-check.py) serves the app, Watchlist and profile worker from a temporary data root.

The developer tied Watchlist reads to the current page navigation and expanded the fixture to verify a successful worker response for the selected ticker. The sidebar and existing Stock Profile Chromium checks, JavaScript syntax, three existing Argus Node checks, and the diff check passed.

### Review loop

- round 1
  - reviewer: opmentix-reviewer
  - result: findings
  - tests: passed
  - findings: A delayed Watchlist response from an earlier visit could populate a newer visit. The browser fixture checked the refresh HTTP status and selected tab without detecting that the worker refresh returned failure.

- round 2
  - reviewer: opmentix-reviewer
  - result: clean
  - tests: passed
  - findings: none

## Review

The independent reviewer cleared the changes. Chromium verified that leaving and reopening Stock Profile while a Watchlist read was pending kept the newer rows when the older response arrived. It also verified a successful refresh for the selected ticker, retained tab selection, and the existing narrow-screen layout. All review checks used isolated local fixtures.

## Acceptance

The independent verifier passed all four criteria using local Chromium fixtures.

1. Stock Profile made one Watchlist read on entry and zero profile requests until selection. The fixture displayed holdings, candidates and mixed instruments. Manual entry worked during loading, an empty list, and a failed request.
2. A pointer selection read the missing TEST profile once and displayed the refresh instruction. Keyboard selection of the saved ETF retained focus on its row, showed Overview and its scope notice, and made an individual cache read.
3. Explicit TEST refreshes returned success for the selected ticker and preserved Financials. Manual ZERO entry worked outside the list. The verifier inspected the busy guard and ticker match used to scope the confirmed refresh.
4. Both browser fixtures verified narrow-screen controls and tab reachability. The original Stock Profile fixture also verified horizontal scrolling inside Financials and sticky metric labels at 375 px.

The browser fixture now holds the Watchlist response while it opens ZERO manually, then releases the response and verifies the sidebar. The independent reviewer reran the stabilized Chromium check successfully. The project guide records the sidebar’s cache-read and individual refresh behavior.

## Logs

- 2026-11-29 13:39 UTC — Recorded the stabilized browser check and the project guide update.

- 2026-11-29 13:36 UTC — Recorded all four independent acceptance results and the fixture timing finding.

- 2026-11-29 10:51 UTC — Recorded review evidence and moved the plan to Acceptance.

- 2026-11-29 10:50 UTC — Completed both tasks and recorded the clean independent review.

- 2026-11-29 10:43 UTC — Recorded independent findings and assigned the request-order and refresh-proof corrections.

- 2026-11-29 09:52 UTC — Recorded each task file in the harness format.

- 2026-11-29 09:52 UTC — Recorded the approved interaction choice and prepared the Argus implementation gate.

- 2026-11-29 09:50 UTC — Recorded the existing watchlist endpoint, profile actions, and sidebar layout.

- 2026-11-29 09:48 UTC — Opened the Argus follow-up for watchlist browsing and individual refresh.
