# Brief: why Avantor's Investor Day never reached TickTick, and the fix

Date: 2026-12-08. Repo: `analyst-days`. Read `CLAUDE.md` first; it documents every rule this brief refers to.

## What happened

Avantor (AVTR, Core=Y, CIK 1722482) held an Investor Day on 2026-12-08 at 9 AM ET. It was never
pushed to TickTick or Google Calendar. Edwards (EW) missed the same way for 2026-12-04.

JP's words (2026-12-08):

> ask Codex to figure out the cause of issues and then yes fix it. You should be able to
> corroborate well before the day of the event by looking at a filed 8-K at the least or
> monitoring the web page for the company. In the description in TickTick you should have a link
> to the document that confirms the analyst day. Also I think yesterday for LLY was R&D day? If
> that is true then I want it to be labeled as such. Also in the TickTick list keep the label for
> the company sector - Healthcare services, medtech, etc and then include the name of the company.
> so Veev (Veeva) - Investor Day. Start with the ticker not the bracketed thing and then in the
> header for the list include a hyperlink to the analyst day artifact.

## Evidence (all collected 2026-12-08; do not re-fetch, you have no network)

- `plans/evidence_avtr_2026-12-08/codex_cache_history.txt`: the AVTR / EW entries of
  `search_cache/web_hits.json` in each weekly commit. AVTR was found with the right date on
  2026-11-13, 11-19 and 11-26, citing `https://ir.avantorsciences.com/investors/news-and-events/events/`
  with `snippet: ""`, `verified: true`, `date_on_page: false`. On 2026-12-03 the cited page changed
  to the Q3 deck on `s202.q4cdn.com` and the snippet carried the date.
- `plans/evidence_avtr_2026-12-08/monday_runs_before.txt`: the Monday runs of 2026-11-16, 11-23
  and 12-01 print `EDGAR: 0 hit(s)  Web: 1 hit(s)` for AVTR and then no event line. No row was
  written.
- `plans/evidence_avtr_2026-12-08/monday_run_2026-12-08.txt`: the 2026-12-08 run extracted the
  event (confidence 0.85, grounded) and held it: `! only a generic web source -> held tentative`.
  Source type stored: `TAVILY_HIT`.
- `data/ci_snapshot/diag_2026-12-08_events.db`: the production database after that run
  (gitignored; read-only for you). AVTR is event id 232; EW is ids 119 and 227; LLY is 73 and 88.
- EDGAR, measured with `scan_edgar_fts.scan_universe`: the only AVTR filing that matches the
  trigger phrases in the last 130 days is an 8-K (Items 7.01, 9.01) filed **2026-12-08**, the day
  of the event. EW has none. So for these two an 8-K could not have given lead time; the company's
  own web page is the only early source.
- Both companies' investor relations sites are on the Q4 Inc platform (file host
  `s<NNN>.q4cdn.com/<site id>/files/...`). Their events pages are rendered by script, so a plain
  fetch returns no event text. Q4 sites normally also serve the events as JSON at
  `<ir host>/feed/Event.svc/GetEventList` (parameters such as `LanguageId=1`, `eventSelection=1`
  for upcoming, `includeTags=true`, `pageSize=...`); treat that as a lead to verify in code, with
  the fetch sealed in tests, not as a fact.
- LLY: Lilly's own pages call the 2026-12-07 event "Lilly Innovation Day 2026", and its 2026-11-23
  release describes R&D strategy and scientific leadership presentations. The `rd_day` row (id 73)
  was retired as `superseded` on 2026-12-03 and the `investor_day` row (id 88) was kept. JP wants
  the R&D Day label.

## Part 1. Diagnose (write this before changing code)

Write `plans/diagnosis_avtr_2026-12-08.md`. For each question give the file and line that
causes it, and say which claims you verified by running code and which you inferred.

1. Why did three Monday runs with a cached AVTR hit (right date, company's own page, empty
   snippet) write no row at all? `CLAUDE.md` says such a hit "stays tentative until EDGAR or a
   readable page corroborates". Find where the claimed date and type are lost.
2. Why was a document on the company's own Q4-hosted file host stored as `TAVILY_HIT`? Who decides
   `source_type` today, the model or code? What other company-controlled hosts have the same
   problem (`gcs-web.com`, `q4web.com`, `q4cdn.com`, others you find in the DB's `event_sources`)?
3. Why does the EDGAR pass not help here, and is there any case in the DB where an 8-K existed
   earlier than the row's first confirmation?
4. How many current rows in the diagnostic DB are in the same held state for the same two
   reasons? Name them (ticker, type, date, source host).
5. Anything else you find that would make a real, dated, company-announced marquee event miss
   TickTick. Say so plainly even if it is outside the fix below.

## Part 2. Fix

Scope: `src/discovery/`, `src/state/events_repo.py`, `src/cli.py`, `src/outputs/ticktick.py`,
`src/outputs/gcal.py` only if a label change needs it, `scripts/retire_events.py`,
`.github/workflows/monday.yml`, `scripts/codex_web_search.py` only if the diagnosis requires it,
`tests/`, `CLAUDE.md`.

### 2a. A dated company announcement must confirm well before the day

- **Code decides whether a source is the company's own, not the model.** Derive it from the URL:
  the company's `Website` domain from the universe, its investor relations subdomains, and
  investor-relations hosting platforms tied to that company. A platform host shared by many
  issuers (`q4cdn.com`, `gcs-web.com`) must be tied to THIS company before it counts; do not
  trust the bare host. State in the diagnosis how you tie it (for example: the same Q4 site id
  appears on a page under the company's own domain, or the document names the company and the
  hit came from that company's search). A wrong tie confirms a wrong event, so prefer refusing.
- **The date-grounding gate and the 0.85 bar stay exactly as they are.** Do not relax either.
- **An unreadable company page must not lose the claim.** When the search names a date and type
  but the page text could not be read, write a `tentative` row that carries the claimed date as
  an imprecise hint only (never as `start_date`, never into text the grounding gate reads), so it
  shows on the Friday radar and is counted in the weekly heartbeat by ticker. It must not reach
  TickTick or Calendar until a readable source grounds the date.
- **Read script-rendered events pages.** Add a reader for the Q4 events feed (and any other
  platform you can support from evidence in the DB) so the company's own events page can ground
  the date. Text from the feed is page text, not model text, so the grounding gate may read it.
  Seal the fetch in `tests/conftest.py` like the other providers.
- **Corroboration for held events.** Each weekly run, for every dated marquee row held at
  `tentative`/`discovered`, try the company's own events page / feed and the EDGAR pass for that
  CIK with a window long enough to cover the announcement (not just 14 days). Promotion still
  goes through the existing gates.
- **A held event close to its date must be loud.** If a dated marquee row is still unconfirmed
  within 14 days of its date, name it in the weekly heartbeat (`partial`) and in the Monday digest
  as "unconfirmed, check by hand" with its source link. It still does not go to TickTick or
  Calendar.

### 2b. TickTick format

- **Title:** `VEEV (Veeva) - Investor Day`. Ticker first, short company name in brackets, then
  the event label. No leading `[Investor Day]`.
  - Short name: strip legal and generic suffixes (`Inc`, `Corp`, `Co`, `plc`, `Ltd`, `SA`, `AG`,
    `NV`, `Holdings`, `Holding`, `Group`, `Systems`, `Laboratories`, `And Co`, trailing commas and
    periods), plus a small override map for names the rule gets wrong (`LLY` -> `Eli Lilly`,
    `JNJ` -> `Johnson & Johnson`, `BDX` -> `BD`). Never return an empty name; fall back to the
    ticker alone: `VEEV - Investor Day`.
- **Sector tag:** attach the company's `Sector (JP)` from Coverage Manager's `universe.csv` as a
  TickTick tag, the way `earnings_agent/ticktick.py` does (`sector_tag`, `_merge_tags`), plus the
  `REIT` tag for subsector `Healthcare Real Estate`. Tags are **merged, never assigned**: keep
  any tag already on the task. TickTick lowercases tags, so compare case-insensitively. If the
  universe cannot be read at fan-out time, push with no tag and count it; never fail the push.
  Do not import from `earnings_agent` (separate repo, CI cannot see it); re-implement.
- **Description:** first line the full company name, then the event date (and the range for a
  multi-day event), then `Confirming document: [<short label>](<url>)` using the row's most
  authoritative stored source (8-K, then company page / press release, then anything else), then
  the other stored source URLs one per line, then the rationale, and last the unchanged
  `analyst-days key: ...` marker line.
- **Adoption must keep working.** `find_existing_task` matches a task by the key marker, else by
  title. Accept BOTH the old title (`[Investor Day] CI`) and the new one, so a task created under
  either format is adopted and rewritten, never duplicated. A task with a stored id is rewritten
  to the new format on its next update.
- **Do not touch** tasks that carry neither the marker nor a matching title (JP's hand-made ones,
  and a pinned link task titled `Analyst day listing (all events)`).

### 2c. Relabel an event's type in production

`--retire` cannot change a type, and the production DB is only reachable through the Monday
workflow. Add a `retype` dispatch input beside `retire`
(`retype` = `LLY investor_day 2026-12-07 rd_day; ...`), handled by a script in the style of
`scripts/retire_events.py`: check every listed event exists before changing any; refuse if a live
row of the target type already exists for that ticker and date (a retired one is fine); update the
row, then rewrite its Calendar title and TickTick title (the key marker changes with the type:
update the stored key on both surfaces so adoption still finds them); append one line to
`events.notes`. `dry_run=true` prints what it would do.

## Out of scope

Conference channels and briefs, the backfill modules, the listing page, Slack layouts, the scan
set, the classifier's confidence scale, `PUSHABLE_EVENT_TYPES`.

## Invariants

- `exports/upcoming_events.json` schema v1 is read by other repos: do not change its shape.
- The event key `ticker|event_type|start|end` and the `analyst-days key: ` marker text.
- Nothing a model wrote may become text the date-grounding gate reads.
- No new blind inserts: every TickTick and Calendar write goes through the existing lookup.
- A lookup or fetch failure is counted and named in the heartbeat; it never reads as "no event".
- No schema change unless the diagnosis shows one is required; if so, a migration plus the
  fresh-DB statement, and say so at the top of your report.

## Tests you may run

`python -m pytest tests/ -q` only. The suite seals web search, page fetches and child processes
(`tests/conftest.py`). **Do not run** `python -m src.cli` in any mode, any `scripts/*.py`, or
anything that reads `.env`: the local `.env` holds live TickTick, Slack and Calendar credentials.
Never open a network connection. Never commit, push, or touch git refs.

New behaviour needs tests that fail without it. In particular:
- the AVTR case: cached hit with empty snippet and a claimed date -> a tentative row with the
  hint, no `start_date`, not pushable;
- the AVTR 2026-12-03 case: a grounded date in a Q4-hosted document tied to the company ->
  authoritative -> confirmed -> fan-out builds the new title, tag and description;
- a Q4-hosted document that cannot be tied to the company stays non-authoritative;
- a task with the old bracket title and no marker is adopted, not duplicated;
- existing tags survive an update;
- retype: missing event refuses everything; live duplicate of the target type refuses.

## Done means

`python -m pytest tests/ -q` passes, `plans/diagnosis_avtr_2026-12-08.md` answers the five
questions, and your final report lists every file changed and anything you chose not to do.
All files are text with LF endings; no `.ps1`, `.bat` or `.sh` should need to change.
