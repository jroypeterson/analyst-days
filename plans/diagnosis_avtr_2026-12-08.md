# AVTR / EW missed Investor Days: diagnosis

2026-12-08. Written before implementation. Line references below describe the original
checkout, before this fix. No network calls, CLI runs, environment-file reads or
production writes were made. Database queries used SQLite `mode=ro` against
`data/ci_snapshot/diag_2026-12-08_events.db`.

## 1. The unreadable-page claim disappears before classification

`scripts/codex_web_search.py:213-214` saves `claimed_date` and `claimed_type` beside
`hit`. `src/discovery/web_source.py:78` returns only `hit`, discarding both fields.
`web_answers.py:220-245` deliberately keeps model dates out of source text. That
guard is correct, but there is no separate claim-to-tentative path.
`classify.py:85` excludes events whose recency cannot be established;
`cli.py:315-351` writes only events returned by that classifier.

Verified from the supplied cache history: AVTR has an empty snippet on November
13, 19 and 26 despite a December 8 claim. The supplied Monday logs show one web
hit and no inserted AVTR event. The code path explains the loss; the historical
model reasoning is an inference, not something recoverable from these logs.
The `CLAUDE.md` promise that unreadable hits stay tentative was therefore false.
`verified=true` means a shell page was readable, not that it contained event text.

## 2. Authority is delegated to the model

`classify.py:101` asks the model to select the source type. `cli.py:159-165`
copies that type, correcting only URLs present in the EDGAR hit set. A shared
Q4 document host is not an IR subdomain, so AVTR's PDF was tagged `TAVILY_HIT`.
`events_repo.py:263-276` requires an authoritative source for promotion.
Read-only SQL verified AVTR #232 and EW #227 have grounded dates, confidence
0.85 and only `TAVILY_HIT` sources. GN DC #134 has the same authority defect on
`www.gn.com` (plus Yahoo), showing this is not limited to platforms.

Platform hosts present in `event_sources`: `s2`, `s27`, `s202`, `s203`, `s206`
under `q4cdn.com`; `fico`, `lilly`, `dropbox`, `conmed`, `myriad` under
`gcs-web.com`; `filecache.investorroom.com`; `coh.live.irmau.com`. No `q4web.com`
source is stored. These are observed hosts, not proof of issuer ownership.
In particular ADI #61's Q4 file concerns ADI Global Distribution, not Analog
Devices; a blanket platform allowlist would make this defect worse.

Fix policy: code checks the Coverage Manager Website domain and its subdomains.
A platform source must additionally be tied to that issuer: a fetched company
page links to the exact platform tenant/site id, or fetched source text explicitly
identifies the company's own domain or sufficiently distinctive company name
and comes from that company's search. A ticker in a URL, model title/rationale,
or shared hostname alone is insufficient. Unknown ties remain non-authoritative.
Q4 feed responses will be parsed and validated as source data; no live feed was
available in the supplied evidence, so fixtures validate the adapter contract,
not production endpoint availability. Other platform feeds are not evidenced.

## 3. EDGAR cannot give these two names advance warning

The supplied 130-day EDGAR measurement found AVTR's first matching filing on
December 8 itself and none for EW. This is supplied evidence, not re-fetched.
`cli.py:118,245` normally searches only 14 days and has no held-row corroboration
pass, so earlier announcements can also age out before a retry succeeds.

SQL verified stored examples of earlier filings: BDX #106 confirmed November 13
with an excerpt describing a November 5 filing; DGX #115 confirmed November 13
with an October 22 filing; IQV #151 confirmed November 13 with an October 27
filing; ROIV #74 confirmed October 26 with an October 21 filing. These filing
dates come from stored classifier rationales, not independently re-read filings.
AGL #98 has a November 16 filing retrieved November 23, after its November 17
event, and never confirmed. This distinguishes delayed discovery from absence
of an advance filing. Existing sources do not preserve the original raw excerpts
(`cli.py:161` stores the rationale); the fix will preserve fetched evidence.

## 4. Affected inventory (snapshot after the December 8 run)

SQL found 58 held marquee rows, 34 dated. Three clear confidence + grounding but
have no authoritative source: AVTR investor_day 2026-12-08 (`s202.q4cdn.com`),
EW investor_day 2026-12-04 (`s27.q4cdn.com`), GN DC capital_markets_day 2027-02-24
(`www.gn.com`, `finance.yahoo.com`). One clears confidence + authority but lacks
grounding: BLCO investor_day 2026-11-13 (`ir.bausch.com`). Past dates are now an
additional bar for EW and BLCO. Missing rows caused by discarded claims cannot
be counted by querying rows that were never written; EW's former undated row
#119 is superseded. AVTR had no placeholder.

For completeness, 23 of the 34 dated held rows lack authority and/or grounding;
the other 19 also have low confidence, stale dates or disputed identity. They
must not all be called proven missed company announcements:

| Ticker | Type | Date | Source hosts |
|---|---|---|---|
| ROIV | investor_day | 2025-12-11 | www.youtube.com |
| BKD | investor_day | 2026-01-30 | brookdaleinvestors.com |
| TSM | investor_day | 2026-04-25 | finance.biggo.com |
| AZN | investor_day | 2026-05-21 | www.astrazeneca.com |
| AMZN | analyst_day | 2026-06-14 | www.marketscreener.com |
| ADI | investor_day | 2026-07-12 | s206.q4cdn.com |
| ADI | investor_day | 2026-07-14 | investor.resideo.com |
| VEEV | investor_day | 2026-10-16 | www.stocktitan.net |
| ZTS | investor_day | 2026-10-22 | www.stocktitan.net |
| 2359.HK | investor_day | 2026-11-06 | stock.finance.sina.com.cn |
| TEVA | rd_day | 2026-11-11 | www.stocktitan.net |
| CP | capital_markets_day | 2026-11-12 | www.boerse-stuttgart.de |
| ZTS | investor_day | 2026-11-13 | www.stocktitan.net |
| BLCO | investor_day | 2026-11-13 | ir.bausch.com |
| HOOD | investor_day | 2026-12-04 | finance.yahoo.com |
| EW | investor_day | 2026-12-04 | s27.q4cdn.com |
| AVTR | investor_day | 2026-12-08 | s202.q4cdn.com |
| ROIV | investor_day | 2026-12-11 | www.youtube.com |
| MMSI | investor_day | 2027-02-11 | finance.yahoo.com, www.fool.com |
| ZTS | investor_day | 2027-02-16 | www.mchanalysis.com |
| GN DC | capital_markets_day | 2027-02-24 | finance.yahoo.com, www.gn.com |
| TRUP | investor_day | 2027-03-01 | aktien.guide, finance.yahoo.com, www.benzinga.com |
| VEEV | rd_day | 2027-05-20 | www.veeva.com |

## 5. Other misses and limitations

- The classifier sees only 800 web-snippet characters (`classify.py:352`) although
  extraction retains 1,400. It can miss a date the grounding gate could see.
- `classify.py:85` says strictly after today, but the repository allows today.
  A day-of announcement can be excluded before reaching the repository.
- Stored source URL conflicts do nothing (`events_repo.py:376`), preventing
  corrected authority/raw evidence from refreshing on the same URL.
- Low classifier confidence still blocks genuine company announcements. INCY
  #144 (December 12, 0.78), YPSN #211 (May 19, 2027, 0.78) are examples of held
  company-site rows, not independently verified announcements. The bar stays.
- The one-day sibling merge preserves the stored date while accumulating grounding
  from the incoming date. That can promote an ungrounded old date. The fix will
  refuse borrowing grounding across different dates, preserving the existing gate.
- Weekly cadence and a Thursday cache can miss a late announcement before an event.
  Search handles only the nearest event. No daily schedule or search expansion is
  included in this change. Completed TickTick tasks remain invisible to its API.
- Fan-out skips tasks with stored IDs (`cli.py:524`); refreshing the new format
  requires evaluating existing owned tasks too. Hand-made tasks remain excluded.
- The schema's UNIQUE(ticker,event_type,start_date) includes retired rows. LLY
  #73 occupies the requested target while live #88 holds the wrong label. No schema
  change is required: retyping can transactionally swap the retired collision's
  type with the old live type, retaining both IDs, sources, dates and retirement
  status and recording both original identities in notes. This must be explicit
  in dry-run output. Surface updates must remain retryable after partial failure.

## Brief contradictions verified by inspection

`PROJECT_BRIEF.md` has no architecture section 7. Its framing still calls history
unbuilt, although `src/backfill.py` and `src/backfill_web.py` implement it. It names
Tavily as the normal web provider despite `web_source.py`'s Codex/Perplexity chain,
claims conference posts are skipped despite bot-token channel routing, and says
there is no automatic sibling detection despite `find_sibling_event`. These are
real documentation defects. The requested scope excludes rewriting the brief;
`CLAUDE.md` and actual code govern this implementation.

## Implementation verification (2026-12-08)

- `python -m pytest tests/ -q`: **462 passed, 3 edgartools deprecation warnings**
  on Windows Python 3.14, 31.95 seconds. The new tests exercise the empty-cache-hit
  path through discovery, issuer ownership/refusal, unchanged confidence and date
  gates, Q4 feed parsing (including publisher timezone), held-event retries and
  alerts, legacy task adoption/tag preservation, and retype refusal/retry behavior.
- The sandbox initially refused edgartools' user-profile cache and Python 3.14's
  mode-0700 temporary directories. The successful run used a disposable cache,
  a dedicated system-temp root and a temporary pytest adapter giving only newly
  created test directories ordinary inherited permissions. Production code and
  network fakes were unchanged by that adapter. `PYTHON_DOTENV_DISABLED=1` was set.
- `git diff --check` passed; all 17 changed deliverables use LF. No separate
  lint/build commands, installations, live API calls, CLI pipeline runs, production
  retype, commits, pushes or ref changes. Local HEAD is 0 ahead / 0 behind the
  existing `origin/master` tracking ref; no fetch was performed.
- Implementation choices: reuse `scripts/retire_events.py` for retype; preserve
  retired collisions by the documented transactional type swap; append Monday
  held-event alerts through CLI orchestration without changing Slack layout code.
  No schema or published-feed shape change. No other platform feed protocol was
  evidenced well enough to implement, and no list-header API mutation is included.
- Live Q4 endpoint availability remains unverified. The requester must perform
  any production dispatch after release. The stale brief findings above remain
  recorded rather than expanding this change into a brief rewrite.
- Test scratch cleanup was refused for the empty project-root directory
  `UsersjroypAppDataLocalTempanalyst-days-avtr-test-20261208-1` (a Windows path
  escaped incorrectly in an early pytest environment option). No permission or
  ACL changes were attempted; it remains outside the implementation files.
