# analyst-days — Claude notes

Tracks upcoming Investor Days, Analyst Days, R&D Days, Capital Markets Days, and selected industry conferences across the coverage universe. Discovery runs weekly; output goes to Slack `#analyst-days`, Google Calendar, TickTick, and email.

## Three systems of record

- **Coverage Manager** = universe + tier assignment (which tickers to track). Consumed via local Dropbox path (`COVERAGE_MANAGER_PATH`) for dev or sparse-checkout of `exports/` from the **private** `jroypeterson/coverage-manager-private` repo in CI (deploy key secret `CM_DEPLOY_KEY`, board #517, 2026-10-05).
- **Google Calendar** = published event state. Dedicated "Other Investing" calendar in `floridabusinessman@gmail.com` (split off the legacy shared earnings calendar 2026-05-28; titles prefixed with event type). Auth via the shared earnings-agent service account.
- **SQLite (`data/events.db`)** = workflow state + historical memory + source provenance.

## Missed-announcement recovery and TickTick format (2026-12-08)

Diagnosis: `plans/diagnosis_avtr_2026-12-08.md`. AVTR's cache contained the right
date for three weeks, but the loader discarded the claim beside the empty hit;
its later Q4 PDF then failed the model-assigned authority check. EW had the same
platform problem. These changes supersede the older descriptions below:

- **Code assigns source authority** (`discovery/company_sources.py`), using CM's
  Website domain and its subdomains. A shared IR platform needs an issuer tie:
  a company-site link to its tenant/site id, or fetched text naming the company
  or its domain. A shared host or ticker in a filename alone is insufficient.
  Q4 CDN, GCS Web, Q4 Web, InvestorRoom and IRM hosts are recognized as platforms,
  not automatically trusted. Model titles/rationales are never ownership evidence.
- **Unverified dates survive as hints**, `Unverified search claim: YYYY-MM-DD`,
  with NULL `start_date`, `date_imprecise=1`, zero confidence and no grounding.
  They are tentative even if the classifier returns nothing. Claimed dates/types
  are separate metadata, never source text. Friday radar shows them; the weekly
  heartbeat counts/names their tickers. No Calendar or TickTick until the normal
  date-grounding, authority and 0.85 confidence gates pass.
- **Held dated marquee events are rechecked weekly**, including claimed-date
  hints and stored names no longer in the scan scope. The scope itself does not
  change. Retry issuer pages/IR links, plus a CIK-matched EDGAR pass covering at
  least 180 days (or first-seen age + 90 days). No CIK means web only. Issuer
  lookup, page/feed and EDGAR errors are counted/named in the heartbeat.
- **The company's own events calendar is a PRIMARY source, polled every run**
  (`discovery/ir_feeds.py`). JP 2026-12-08: *"Given investors need to prepare for
  the Investor day it is not true that there was no confirmation the event was
  happening before today. figure out how to confirm the event from the company
  before the day happens and then use that to confirm the day."* Avantor's day was
  on its investor site's calendar for weeks; the page is drawn by script, but the
  same site serves the calendar as JSON at `/feed/Event.svc/GetEventList` (Q4 Inc
  platform). Measured live 2026-12-08: **100 of 369** scan-set names answer it on
  their own domain (`discovery/ir_event_feeds.json`, built by
  `python scripts/build_ir_feed_map.py`; re-run it when the scan set changes).
  Replayed as of 2026-11-16 it confirms AVTR (three weeks early) and IQV, and hands
  EW's "Investor Conference" to the classifier as a company-page hit.
  - One request per mapped company; **no model reads the answer.** A title that
    names a marquee day outright (`company_sources.event_title_kind` -> strict)
    is typed and dated by code at `FEED_CONFIDENCE` 0.95 with source `IR_PAGE`. It
    still confirms only through the date-grounding gate, run against the feed's own
    text. A title that might be one ("Investor Conference", "Innovation Day") goes
    to the classifier. A title naming a bank or exchange is never typed by code.
  - The reader uses Q4's real field names (`Title`, `StartDate` as
    `MM/DD/YYYY HH:MM:SS`, `Body`, `LinkToDetailPage`), from the live response saved
    as `tests/fixtures_q4_avtr_events_2026-12-08.json`. Query is
    `eventSelection=3&eventDateFilter=3&pageSize=-1` (all events, all years);
    `eventSelection=0` left out exactly the upcoming Investor Day.
  - A mapped feed that fails, or a mapped host that is not under the company's
    Website domain, is a named error in the heartbeat every run, never "no events".
  - **The other 269 names have no such feed** and still depend on search, the
    company-page crawl and EDGAR. Other platforms (gcs-web and others) are not read.
- **"Last held"** (JP 2026-12-08: *"let me know the last time they had this event.
  So it's relevant if LLY has an annual R&D day vs just one every 4 years"*): past
  strict calendar entries are unioned into `exports/company_event_history.json`
  (committed back by the Monday job; never replaced). `ticktick.prior_events` reads
  that file, the 2-year backfill export and this database's held rows, drops
  anything within 7 days of the event itself, and the task says the last date, the
  gap, and up to three earlier dates, or "none on record (records start 2024-11)".
- The company-page crawl for held events also reads the Q4 feed when a controlled
  page shows Q4 markers (at most six pages per company).
- **Holds due in 0–14 days** appear as “unconfirmed, check by hand” with the
  source link in Monday Outlook (Slack follow-on blocks and email), and cause a
  `partial` heartbeat. Dates already past are not automatically backfilled/pushed.
- Source refresh retains prior evidence and updates authority on the same URL;
  new rows retain raw source text plus a labeled classifier rationale. Stored
  model rationales are never reused as grounding input. An adjacent-date merge
  cannot ground the retained date with evidence for a different date.
- **TickTick:** `VEEV (Veeva) - Investor Day`, short legal/generic suffixes removed,
  with LLY/JNJ/BDX overrides. The description is **one fact per bullet** (JP
  2026-12-08): Company, Event, Date, `Confirmed by: [doc](url)` (8-K first), Last
  held, `Also:` other source links, `Why:` the one-line reason, then the unchanged
  key marker. The list's first item is a hand-made note task, "Analyst day listing
  (all events)", linking the listing artifact (TickTick's API has no list
  description); code never touches it. CM `Sector (JP)` and Healthcare Real Estate's `REIT` tags merge with
  existing tags case-insensitively. Missing universe metadata never blocks the
  push; affected tickers are counted/named. Existing owned tasks are refreshed
  when their content changes, without repeated identical writes. Both legacy
  bracket titles and new titles are adoptable. Unmatched hand-made tasks and the
  pinned listing-link task are untouched; this change does not edit list headers.

### After the day: file the materials, five takeaways in TickTick (2026-12-08)

JP: *"After the day happens I want you to process the materials as well and also
download them to the company specific folder. In the TickTick put in the description
5 takeaways focused on updates to long-term financial targets, growth algorithm, any
strategic changes or updates or reiteration of what the strategy is."*

- **Local and interactive, never in GitHub Actions**: the company folders are in
  Dropbox on JRazerP and Claude reads the materials. Interactive job
  `analyst-day-materials` (root `scripts/interactive_jobs.json`); its due-check
  `materials_check.bat` exits 10 while any event held in the last 21 days has no
  takeaways, so the session-start card nags only when there is work.
- `python scripts/event_materials.py pending | fetch T DATE [--url U] | takeaways T DATE --file F`.
  `fetch` takes the files the company attached to its own Q4 calendar entry (the
  100 mapped names) or explicit `--url`s, and files them under their downloaded
  names in `<Ticker>_<Name>\Company Docs\` (`downloads_mover/CONVENTIONS.md` 4b),
  never overwriting a different file of the same name.
- **Every material from the day, with a status** (JP 2026-12-08, second message: *"I want
  you to download all of the materials ... including the transcript as well as the
  decks ... let me know all the materials that were provided as part of the day. So for
  every day there should be some sort of transcript and you can say whether or not it
  has been posted ... if there isn't a transcript then a week after the event ... we
  need to create one on our own by listening to the audio."*). Each event has a record,
  `exports/event_materials/<TICKER>_<date>.json` (committed): materials, where each
  came from, the takeaways. The task's top block is rendered from it: `Takeaways`,
  then `Materials from the day` with one line per item and a line for Deck, Press
  release, Transcript and Webcast even when there is none.
  - `add T DATE --kind transcript --file F --source "Fiscal.ai (Quartr)"` files a file
    already on this PC; `mark T DATE --kind K --status link|not_posted|none` records a
    link or an absence; `refresh` re-renders. `fetch` records what it files.
  - **Transcripts come from the Fiscal.ai WEB platform** (its API has earnings calls
    only): `https://fiscal.ai/company/NYSE-<T>/investor-relations/`, in JP's logged-in
    Chrome. On 2026-12-08 it had AVTR's the same day, LLY's a day later, IQV and ARE;
    JNJ was listed with audio and no text. Chrome allows ONE scripted download per
    site, so inject a link whose `href` is a Blob of the article text and click it
    with the computer tool; the file lands in `Dropbox\DownloadsDropbox`.
  - An event stays pending while a transcript is neither filed nor ruled out
    (`--status none`), or while anything is marked `not_posted`; the daily due-check
    asks once a day. From day 7 with no transcript the task says so in capitals and
    the job stays due: make one with `scripts/transcribe_audio.py` (below).
- **Fiscal.ai gives the whole day in one answer (found 2026-12-09).** Each company's
  Investor Relations page embeds its full event list with exact dates, and opening one
  event makes the app request `.../quartr-events/<id>/detail`: the slide deck, the
  release, the audio file and the transcript with speakers and time stamps.
  `scripts/fiscalai_events.js` (keep it in `localStorage`, `eval` it on each page):
  `adFx.list(key)`, `adFx.detail(id)` records the APP's own detail answer (the request
  needs the app's sign-in header, so the helper never issues it itself), `adFx.button`
  saves the transcript by a real click. The PDFs and the audio on `files.quartr.com`
  download with plain curl. The company key is Fiscal.ai's (`NYSE_JNJ`, `NASDAQ_IDXX`,
  MIC codes abroad: `XASX_COH`). Its labels are not consistent: J&J's Enterprise
  Business Review is "Investor update", Affirm's Investor Forum is "Status update".
- **Own transcript from the audio: `python scripts/transcribe_audio.py T DATE AUDIO_URL`**
  (JP 2026-12-09: *"See if you can direct and try it there"*). Run from JRazerP; over
  Tailscale SSH the Mac Studio downloads the audio and runs `mlx_whisper`
  (large-v3-turbo; installed 2026-12-09 with `uv tool install --python 3.12 mlx-whisper`,
  ffmpeg was already there). Measured on J&J's 2026-12-08 day: 7.1 hours of audio in
  4.3 minutes; against Fiscal.ai's transcript of the same audio, 94% of the words and
  89% of the number tokens match. No speaker names. Whisper repeats a short line
  through silences; runs are collapsed with a count. Its time stamps drop the hour
  field in the first hour, which lost the first hour of the first run until
  `parse_log` read both forms. Not wired to run by itself: the audio link still comes
  from the logged-in browser.
- **Our own transcript first, Fiscal.ai's when it comes, and a score for ours** (JP
  2026-12-09: *"why don't you just do a local processing on mac studio for all of them as
  soon as the recording is out? And then we can grab the official transcript later if
  available ... assume the fiscal.ai is the source of truth and keep a log of how well our
  model is doing ... enrich it with speaker if possible and then at some cadence ... see if
  there is a newer model or better workflow"*). This replaces the 7-day wait above.
  - **Two transcript lines on every task**: `Transcript` (Fiscal.ai's) and `Own transcript`
    (kind `own_transcript`). An event is pending until BOTH are filed or ruled out; an own
    transcript is owed from day 0. `mark --kind own_transcript --status not_posted` means the
    recording is not out yet (asked again tomorrow), `--status none` means there never will
    be one. Only a file we made is ever overwritten (`file_into(replace=True)`).
  - **`transcribe_audio.py`** runs Whisper for the words and `scripts/mac/diarize.py`
    (sherpa-onnx: pyannote segmentation 3.0 + NeMo TitaNet-large voice prints, open
    downloads, no account) for who spoke when, joins them here, and writes the transcript in
    Fiscal.ai's own layout (`[HH:MM:SS] Speaker` then the text). The recording stays on the
    Mac in `~/work/event_transcribe/<T>_<date>/`. Speaker labelling takes about 6 minutes
    for a 2.3-hour day; clustering threshold 0.85, tuned on Veeva's 2026 day against
    Fiscal.ai's 22 speakers (0.5 heard 76 voices, 1.0 merged people).
  - **Names are put on by Claude, with evidence**: the script writes a "speakers to name"
    sheet (each voice's first turns and the words just before them); Claude reads it with
    the deck agenda and writes `{"speakers": {"Speaker 1": "Full Name"}, "corrections":
    {"Viva": "Veeva"}}`; `--reuse --names` applies it. Corrections are whole-word, counted,
    and printed in the transcript's header.
  - **`transcript_quality.py`** scores ours against Fiscal.ai's and appends
    `exports/transcription_quality.jsonl` (never rewritten). `event_materials.py add` calls
    it the moment both transcripts are filed and prints the result on the task's `Own
    transcript` line. Fiscal.ai is the reference by JP's instruction; it is itself a machine
    transcript. Three measures: word accuracy (1 minus word error rate), numbers found,
    speaker accuracy (with `speaker_ceiling` = what perfect naming of our voices would give).
  - **Style is not counted as error.** Fiscal.ai writes "it is" for "it's", drops "you know"
    and opening "and"/"so", prints "6" for "six". Both sides are put into one style before
    comparing; `raw_word_accuracy` keeps the unadjusted figure (Veeva 2026: 90.9% raw,
    95.8% in one style).
  - **`transcript_bench.py`** tries another model on the recordings already held, against
    the same Fiscal.ai transcripts (`run --engine whisper|parakeet --model <hf id>`), and
    logs rows with note `bench`. Quarterly interactive job `transcription-model-review`
    (root `scripts/interactive_jobs.json`) is the cadence.
  - **Measured 2026-12-09** (`python scripts/transcript_quality.py report`): 27 events,
    757,302 reference words: word accuracy 95.8%, numbers found 95.8%, about half a minute
    of Whisper per hour of audio. Speakers on the 8 events that were named: 76.9% of words
    under the right person, ceiling 97.6% (range 47% on J&J's 7-hour, 73-voice day to 96% on
    Waystar). The loss is naming, not voice separation: a voice introduced by first name
    only, or holding two people, is left unnamed by rule. First model test, five events:
    whisper-large-v3-turbo 95.3% / 96.3% numbers at 0.55 min per hour; whisper-large-v3
    95.4% / 96.1% at 1.59; parakeet-tdt-0.6b-v3 91.5% / 92.3% at 0.56. Turbo stays.
    Second model test, 2026-12-11, same five events (JP: *"try and download the new
    software"*), both through the mlx-audio library (new `--engine mlxaudio`; installed from
    GitHub into `~/work/event_transcribe/venv_mlxaudio` on the Mac because Cohere support
    was merged 2026-12-07 and not yet released): **cohere-transcribe-2.0** (released
    2026-12-07) 95.4% words / 94.6% numbers at 0.48 min per hour: level with turbo on words,
    1.7 points worse on numbers, so turbo stays. It was better on Waystar (97.0% vs 96.1%)
    and worse on numbers on all five. **Qwen3-ASR-1.7B** failed in this runner: 19.7% words,
    5.83 min per hour; on three of the five long recordings its output filled with repeated
    text (Waystar scored below zero). That is a verdict on the mlx-audio port on multi-hour
    audio, not on the model; Revvity and Veeva, where it did not loop, gave 91-94%.
  - **The company's own transcript is a second score, and Fiscal.ai's is scored against it
    too** (JP 2026-12-14: keep Fiscal.ai as the reference, *"it would be good to see if
    fiscal.ai and the company provided one are different"*). Where a company posts a
    transcript (filed as kind `other`, a PDF), `add` and `python scripts/event_materials.py
    company-scores` score OURS and FISCAL.AI'S each against it, log both rows with
    `reference: company transcript`, and print them on the task's two transcript lines.
    `transcript_quality.py report` lists them apart; they never enter a model's average.
    The PDF reader (`company_blocks`) assumes no layout: a line of up to 12 words that
    recurs 3 times, a bare page number, a clock time, or any line printed on 40% of the
    pages is a header, speaker label or footer and is dropped; the rest is speech. Words
    and numbers only, no speakers. Measured 2026-12-14 on eight events: against the
    company's transcript ours scores 90.6% words / 92.2% numbers and Fiscal.ai's 90.3% /
    90.9% (the seven without Boston Scientific: 93.3% / 95.6% and 93.1% / 94.3%). The two machine
    transcripts agree with each other (96-97%) more than either agrees with the edited
    one, so about four points of our "error" against Fiscal.ai is a ceiling set by how
    much any verbatim transcript differs from an edited one, and Fiscal.ai is no closer to
    the company's text than we are. `missing_stretches` reports runs of 150+ reference
    words with nothing beside them: **Boston Scientific 2025's recording lacks about 7,500
    of the company transcript's 39,600 words (one stretch of 5,874)**, which is why both
    score 77% there; that is the recording, not the model.
  - A transcript saved from Fiscal.ai's reading view on 2026-12-08 (AVTR, IQV, ARE, LLY) has
    names and paragraphs but no time stamps; `parse_article` reads it as a reference.
    IQVIA's 90.3% is against that form.
  - **A task JP typed by hand** ("HUM IR Day", no description) is an event only when listed
    in `exports/event_materials/_hand_tasks.json` with its real ticker, type and date; the
    16 from 2025 were registered 2026-12-09 on his yes. Three of his dates differed from the
    day held (SOLV 2025-03-20, ESTA 2025-06-12, PODD 2025-11-20); the block uses the day
    held and his due date is left alone.
  - Fiscal.ai's file for an event can be the wrong year's: its "2025" IDEXX deck is dated
    August 15, 2024. Check the deck's own date before filing, and **when Fiscal.ai's deck is
    wrong or missing, look on the company's own site before recording "none"** (JP
    2026-12-11: *"IDEXX 2025 does have a deck. Find it."* It was at
    `idexx.com/files/2025-08-14-idexx-investor-day.pdf`, linked from the company's
    past-events page; a web search for the event name plus "presentation pdf" found it).
- **The company's own site is ALWAYS read, and the check is recorded** (JP 2026-12-11:
  *"You need to look at ROIV website. you should always check the website to see if they
  have more documents than what is on fiscal.ai."*). `python scripts/event_materials.py
  site T DATE --url <page read> --found "<what was there>"` writes `site_check` into the
  record and a `- Company website: checked ...` line on the task. **An event stays on
  `pending` ("company website not checked for more documents") until that is recorded**,
  for 21 days, even with every transcript filed. First sweep, 2026-12-11, nine December
  events: four had more than Fiscal.ai. J&J's event microsite had 11 files (six session
  decks, one-page overviews, infographic, agenda, speaker biographies; Fiscal.ai had one
  deck); BD a market-outlook supplement; Takeda an all-slides file of 192 pages against
  Fiscal.ai's 177; **Humana posts its own transcript of the day** (filed as kind `other`).
  Roivant, IQVIA, Avantor, Alexandria and Lilly had nothing more. Second sweep the same
  day, the 23 older events back to 2025-03 (JP: *"get the stuff for older investor days
  from past year as well"*): 21 more files from 13 of them. **Seven companies post a
  transcript of their own day** (Affirm, AtriCure, Boston Scientific, Cigna (an LSEG one),
  Humana, McKesson, Solventum), filed as kind `other`; Quest's site had three session
  decks where Fiscal.ai had only the chief executive's; McKesson's release gave the prior
  EPS target (12-14%) that the deck and transcript did not. A site deck that is the filed
  one re-exported (Waters, Ypsomed, McKesson, Cochlear) is noted in the check, not filed
  twice. A company with a mapped Q4 feed: file extras with `add`, since `fetch` would also
  re-file the deck under a second name. Where to look: the
  events page and the event's own detail page; a separate event microsite when one is
  linked; on Q4 sites the `Event.svc` and `Presentation.svc` feeds. Sites that answer 403
  to curl (Roivant, Humana, Align, Lilly) open in Chrome, and `download` then fetches a
  `/static-files/<id>` link. Compare a site deck with the filed one by hash before filing
  it twice. A replay behind a registration form is noted, not registered for.
- **Own transcript within 3 hours of the day ending** (JP 2026-12-11: *"we should do our
  own transcript for ROIV if there isn't a transcript available within 3 hours after the
  analyst day ends"*). If Fiscal.ai has no transcript by then, make ours from whatever
  recording exists: Fiscal.ai's audio first, else the replay on the company's site. Not
  timed by itself: nothing starts this job at hour 3, it runs when a session on JRazerP
  runs the daily job, and the event's end time is not stored (only its date).
- **Stock reaction and storage folder in the block** (JP 2026-12-09: *"include the stock
  reaction to the event on that day. Also include where the materials are stored"*).
  `Stock reaction (close to close)`: prior close to the close of the event's last day,
  then the next trading day, each beside the S&P 500 and, for a healthcare name, XLV
  (a local index for a foreign listing). Yahoo daily closes through `yfinance`; a bar
  dated today is a live price and is ignored. Looked up by `refresh` once the day has
  ended and again until the next day's close is in. `- Stored in:` is the first line
  under `Materials from the day`.
  - **Key comp beside the indexes** (JP 2026-12-11: *"include the relevant broad index that
    day as well as 1 key comp, if easy to know. So for DGX I would want to know how LH did
    that day. For HUM ... UNH. for CAH ... MCK or COR"*). The closest listed peers are a
    judgement, so they are hand-kept in `exports/event_materials/_key_comps.json`
    (`"DGX": ["LH"]`, price-source symbols, at most two are used). The line ends
    `; key comp LH +0.0%`. No entry prints no comp (on 2026-12-11: ATRC, ESTA, ROIV, SOLV,
    TAK, WAY, MDT have none). **When a new company's day is processed, add its comp to the
    file**; a comp added later is looked up on the next `refresh`, also for an event already
    complete. The picks other than JP's three examples are Claude's and are his to change.
- **Older events still on the list** (JP 2026-12-09: *"make the historical events
  updated as well that are still in there. So from the last year"*): done 2026-12-09
  for IDXX, WAY, CI, VEEV, RVTY, COH.AX and AFRM. A task in the pre-2026-10-04 format
  (`[Investor Day] AFRM`, no key line) is still read as an event (`_parse_legacy`).
- **"Last held" reads a deeper record.** `scripts/import_event_history.py` unions the
  marquee days from the sibling project `company_events` (every dated event Fiscal.ai
  lists per company, back to 2005 for the oldest) into
  `exports/company_event_history.json`, and writes
  `exports/company_event_coverage.json`, so "none" reads "none found back to 2005-04
  (N dated company events checked)" instead of naming a 2-year window. Re-run it after
  `company_events` is refreshed; the GitHub job reads only the committed files.
- Learned on the first five (2026-12-08: AVTR, IQV, JNJ, ARE, LLY). When no calendar
  title names a marquee day, `fetch` takes the company's same-day entry and prints
  its title (J&J: "Enterprise Business Review"). An "online" attachment is a web page
  and is printed as a link, never saved. A file name that says nothing
  (`Press-Release.pdf`) becomes `<TICKER> <year> <event> press release.pdf`; a URL
  with no file name (`/static-files/<uuid>`) is passed as `--url "File name=URL"`.
  Lilly's event site answers 403 to `requests` and 200 to curl with a browser's full
  headers plus a same-site Referer, so `download` falls back to curl on a 403; its
  file list still had to be read in Chrome. Alexandria's deck was found through
  `/feed/Presentation.svc/GetPresentationList` on its Q4 site, which `fetch` does
  not query yet.
- **Exactly five bullets, written from the materials with page references**, never
  from memory or press coverage. They go FIRST in the description, under
  `Takeaways (materials read <date>)`; `ticktick.write_task` keeps everything above
  its own `- Company:` line, so the weekly rewrite cannot erase them.
- Limits: "pending" is read from the list's OPEN tasks, so an event JP ticks off
  before it is processed is not picked up. Transcripts are not fetched. No
  comparison with the previous event's targets is made unless the deck states one.

### Retype in production

Monday workflow dispatch: `retype = LLY investor_day 2026-12-07 rd_day` (semicolon
separated for several). Use `dry_run=true` first. Retype and retire are mutually
exclusive; neither runs discovery/reminders/digests. Dry-run does not export or
save state. `scripts/retire_events.py` handles both operations through environment
variables. It validates every retype before any changes, refuses live target
duplicates, changes the row and rewrites existing Calendar/TickTick titles and
natural keys. It never inserts a missing output during a retype.

The unique key includes retired rows. For LLY, retired R&D row #73 conflicts
with live Investor Day row #88: their types are swapped transactionally, keeping
IDs, dates, sources and retirement status; notes record original identities.
Dry-run explicitly prints the retired-row swap. No schema migration is needed.
Surface failures heartbeat `partial` and preserve the changed DB in a successful
run (only successful artifacts restore). **Repeat the same retype dispatch** to
retry either key safely, including past events; notes identify the already-retyped
row. Normal weekly fan-out only visits future events, so it cannot finish a failed
past-event retype. No live LLY retype was performed during implementation.

## Conference channels (2026-11-17) — read this before the older conference sections

JP 2026-11-17: *"I want to know what topics are on the expert minds and if there are any new
topics or topics that are no longer coming up ... let me know before hand for key medical
conferences where something significant is happening ... afterwards for most conferences
provide a 4 line at most summary ... I want a conferences-wall-st channel separate from the
medical/clinical/Mainstreet insider one."*

| Channel | What posts | From |
|---|---|---|
| `#conferences-industry` | pre-conference alert, post-conference summary, Monday look-ahead (6 weeks) | `conference-briefs.yml` (Mon + Thu), `monday.yml` |
| `#conferences-wall-st` (the old `#conferences`, renamed) | Monday look-ahead (8 weeks) with presenters from JP's lists; a post-conference summary for JPM only | `monday.yml`, `conference-briefs.yml` |

```
python -m src.cli --conference-briefs [--dry-run] [--only "AHA 2026"] [--phase pre|post]
python -m src.cli --conferences-digest [--dry-run]     # re-seed + both look-aheads
python -m src.cli --conference-pins [--dry-run]        # pinned overview + inventory bookmark
python scripts/build_conference_inventory.py           # the bookmarked page; re-publish to the SAME artifact URL
```

- **The list.** 108 series, 180 dated instances. The 39 original instances stay in
  `CONFERENCES` in `src/seed_conferences.py`; everything added on 2026-11-17 and the
  per-series facts live in `src/conference_circuit.json` (committed, source of truth, edited by
  hand from now on). `scripts/build_conference_circuit.py` plus `docs/research_2026-11-17/`
  record how it was built: three web-research passes, every date with its source URL.
- **Per-series facts** (`SeriesMeta`): what the name stands for, organizer, who attends,
  standing (the main meeting for its group, or 1 of N), attendance, category, and the phrases
  that identify it in a company press release. Every post prints them, so
  `test_every_series_has_meta_and_every_field_a_reader_prints` fails the build on a gap.
  JP: *"I am not going to know what AHA stands for."*
- **Which channel** is `channel_for`: `kind == Investor conference` goes to Wall Street,
  everything else to industry. AdvaMed was re-typed from investor conference to trade show
  for this reason: it is the device industry's own meeting, not a bank's.
- **A series with no confirmed next date has facts and no upcoming instance.** The look-ahead
  lists it under "Next date not published yet". On 2026-11-17 that was 21 of the 28 bank
  series: banks publish dates late, and a single-source date was not accepted.
- **Briefs: the model researches, code renders** (`src/conference_briefs.py`). Claude Opus 5.5
  with web search returns JSON; the Slack layout JP approved is built in code. The prompt
  requires the number a clinician or investor would judge a result by (effect size with CI or
  p-value, n). An answer with zero web searches behind it is refused, and so is a brief with
  no source URL.
- **Brief state is committed files**, `exports/conference_briefs/<slug>.<phase>.json`, never
  `events.db`: a lost DB artifact must not re-post or re-buy a year of summaries. The file is
  written before the Slack post and stamped `posted_ts` after, so a failed post retries the
  post only. Its `topics` list is next year's baseline for new vs. dropped topics; the first
  year of a series has no stored baseline and the model is told to return nothing rather than
  guess.
- **Windows.** Pre-alert: 0 to 7 days before the start, scientific meetings only, posted only
  if `significant`. Post summary: 2 to 21 days after the end. At most 5 briefs a run; the rest
  are named in the heartbeat and picked up by the next run. A conference more than 21 days
  past is not backfilled.
- **Cost, measured 2026-11-17.** First run (AASLD): 770,918 input tokens, about USD 3.30,
  with uncapped page fetches. After capping fetches (4 pages, 5,000 tokens each) and turning
  on prompt caching (TCT): about USD 0.41. Do not raise the fetch caps without re-measuring.
- **Presenters** (`conference_calendar.presenters`): a company is listed when its
  `events.event_type='conference'` row falls inside the conference dates AND a stored source
  excerpt names the conference as a whole word. Date overlap alone is wrong (Piper Sandler,
  Citi and Evercore share one week) and a bare substring is wrong ("Citi" inside "Cities").
  It is the scan set's own announcements, not the bank's attendee list (board #58, still open).
- **Posting is the ClaudeBot token** (`src/outputs/slack_bot.py`), secrets `SLACK_BOT_TOKEN`,
  `SLACK_CONFERENCES_INDUSTRY_CHANNEL_ID`, `SLACK_CONFERENCES_WALLST_CHANNEL_ID`. The
  `SLACK_WEBHOOK_CONFERENCES` webhook described further down was never created and is gone
  from the code; the post was skipped every week from 2026-08-17 to 2026-11-17 (board #333).
  Slack's read methods (`pins.list`, `bookmarks.list`) need form-encoded arguments, not JSON.
- **Pins are bullets** (root `SLACK_STYLE.md` section 6). The bookmark in both channels is the
  inventory page, https://claude.ai/artifact/SEkWwJ9WceuymgtfQdCiBF (private to JP).
- **Not built:** the banks' own attendee lists; topic tracking from session programs rather
  than press coverage; a calendar entry per conference.

## The conference calendar is CONFERENCE-anchored; `events` is COMPANY-anchored

Two different questions, and only one of them the discovery pipeline can answer.

`events.event_type='conference'` means **a covered company is presenting somewhere** —
the classifier is explicit: *"use this only when the bundle says THIS company is
presenting at a named external conference; do not include the conference itself if the
company isn't presenting."* Conferences are also non-pushable, so they don't alert. That
answers *"is ISRG at JPM?"* and cannot answer *"what are the key HC conferences this
year?"*.

The `conferences` / `conference_presentations` tables answer the second question. They
existed with the right columns and **zero rows** until 2026-08-05; `src/seed_conferences.py`
now populates them (board #58, JP's ask).

```
python -m src.seed_conferences --dry-run    # print, write nothing
python -m src.seed_conferences              # upsert
```

- **Curated, not scraped, on purpose.** #58 asks for a sell-side-sourced calendar and that
  half is genuinely hard (bank pages inconsistent, several gated). The *medical* circuit is
  stable, published 12–18 months ahead, and is what moves the names — seeding it delivers
  the calendar now and makes the scraper a refinement rather than a prerequisite.
- **The seeder constant is the source of truth, not the table.** DB rows are a pure
  projection of `CONFERENCES` in `src/seed_conferences.py` and the upsert is idempotent, so
  edit there and re-run. This matters more than it looks: `events.db` is gitignored and
  lives between CI runs as an *expiring* GitHub Actions artifact. `events` rebuilds from
  discovery if that artifact is lost — **`conferences` does not, because nothing discovers
  it.** `--conferences-digest` therefore re-seeds on every run, and `--weekly` calls it.
- **The seeder carries NO DDL of its own** (removed 2026-08-12). It routes through
  `init_db`. It used to define the table itself, and that duplicate definition is the
  documented cause of the "17 added / 0 written" incident below.
- **⚠ Dates are evidence, not memory.** Every entry carries `verified`/`unconfirmed` and a
  verification date. **Unconfirmed conferences are NOT written** — a wrong conference date
  silently mis-anchors every catalyst hung off it, which is the one failure a calendar must
  not have. They print each run as work-to-do (currently TCT, SABCS, ACC, ADA, HIMSS,
  AdvaMed, AGBT). 10 seeded, 7 outstanding.
- **The table is STRICTER than it looks** — `name NOT NULL UNIQUE`, `start_date NOT NULL`,
  `end_date NOT NULL`. `CREATE TABLE IF NOT EXISTS` silently no-ops against an existing
  table, so the seeder's first version appeared to define the schema and did not: the dry
  run claimed 17 added and the real run wrote **0**, rolling back on the NOT NULL. Respect
  the constraint; do not relax it.
- **`name UNIQUE` is per INSTANCE, not per series** — "J.P. Morgan 45th Annual Healthcare
  Conference" (`JPM 2027`). Next year's meeting is a *new row* with no intrinsic link to
  this one, which is what `series` (schema v3) exists for: the digest's "Rollover needed"
  section lists any series whose latest instance has gone past-dated, because otherwise the
  calendar just silently empties as the year turns.

### Multi-sector columns (schema v3, 2026-08-12)

Healthcare-only today and it will dominate, but tech and consumer are planned, so
`conferences` gained `sector`, `series`, `host_ticker` while it was still 10 rows.

**`host_ticker` is why company-owned events still live here.** The healthcare circuit is
entirely third-party — ASCO owns ASCO and hundreds of companies present, so `host_ticker`
is NULL on every current row. The tech circuit splits: CES/MWC are neutral, but WWDC is
Apple's and GTC is Nvidia's. Those are *not* routed to `events` even though they have a
ticker, because **`event_type='conference'` is excluded from `PUSHABLE_EVENT_TYPES`** — an
`events` row for a conference fans out nowhere, so routing there buys zero and costs a
calendar split across two tables. One home; fan-out stays a downstream policy call.

**Sector display order** is `Healthcare → Technology → Consumer`, then `Unclassified` for
NULL/unknown (`SECTOR_ORDER` in `src/outputs/slack.py`).

**The dateless backlog grows as sectors expand.** `start_date NOT NULL` is correct and
stays, but it was calibrated to a medical circuit that publishes 12–18 months ahead; tech
and consumer publish later and less regularly. The digest's "Dates needed" section imports
`unconfirmed()` straight from the seeder so that backlog is visible every run instead of
only when someone runs the seeder by hand.

### Output: `#conferences`, not `#analyst-days`

```
python -m src.cli --conferences-digest [--dry-run]     # re-seed + post
```

Separate channel because it answers a different question (which meetings matter, not which
of our companies is doing something). **Superseded 2026-11-17:** there are now two channels
posted with the bot token; see "Conference channels" above. The degrade-not-fail rule below
still holds, keyed on `SLACK_BOT_TOKEN` and the two channel ids.

**Unset webhook degrades, it does not fail.** The seed still runs (the half that cannot be
skipped, and the only path that rebuilds this table), the post is skipped, and the reason
is carried into the weekly heartbeat as a warning → `partial`. Deliberately *not* a raise:
one missing secret would otherwise red-line the Monday cron every week and bury real
failures behind a known one. It is still not silent — `partial` plus a named warning lands
in `#status-reports` on every run until the secret exists.

**Until 2026-08-12 this table had no reader at all.** Seeded 2026-08-05, and nothing but
the seeder ever touched it: no CLI mode, no digest, no calendar. Ten verified dates sat in
a gitignored SQLite file that nothing rendered.

### Held instances — the calendar carries history (2026-08-12)

The seeder was **forward-only** until then, so the entire 2025 circuit and all of H1-2026
were missing: meetings that had already happened were recorded nowhere. 15 held instances
were backfilled with web-verified dates (2025 ×10, H1-2026 ×5), taking the table to 25
dated rows across 2025–2027.

That is also what makes `series` load-bearing rather than decorative — `jpm-healthcare`
now has three instances (43rd/44th/45th), `asco` has three, and the digest's rollover
check has real data to work against.

### `kind` — the second axis (schema v4, 2026-08-12)

`sector` says which book a meeting belongs to; `kind` says what actually happens there.
They are orthogonal and the pair is why both exist:

| | Sector | Kind |
|---|---|---|
| ASCO | Healthcare | Scientific meeting (trial data drops) |
| JPM | Healthcare | Investor conference (guidance resets) |
| CAGNY | Consumer | Investor conference |
| CES | Technology | Industry trade show |
| GTC | Technology | Vendor event (one company's launch) |

Collapsed into one field, *"show me every venue where DATA lands"* — which cuts across
sectors — becomes unaskable. `kind` was deliberately deferred while the table had no
reader (designing schema against an imagined query is what left this table empty for a
year); the published page's filters are the concrete consumer that earned it. Current
split: 32 scientific · 5 investor · 2 trade show.

### The dateless backlog is currently EMPTY — the mechanism is not

All seven second-wave series (TCT, SABCS, ACC, ADA, HIMSS, AdvaMed, AGBT) were dated on
2026-08-12 and are now full rows. The `start_date NOT NULL` policy and the digest's
"Dates needed" section both remain live and are pinned by
`test_undated_backlog_renders_when_there_IS_one`, which fakes an undated entry rather
than relying on live data — tech and consumer meetings will land under that policy and it
must not rot while the backlog happens to be empty.

One row shows the policy generalizing past dates: **AGBT 2026 has a NULL location**
because sources disagree (Marco Island vs Orlando) while agreeing on the date. The same
rule that governs dates governs every other field — don't assert a disputed fact.

### The published page

```
python scripts/build_conference_page.py [--years 2025 2026] [--out PATH]
```

Renders `exports/conference_calendar.html` — a self-contained page published as a Claude
Artifact at **https://claude.ai/code/artifact/cc5ff40a-6b3c-49d0-981d-9fdce2c0986e**.
Re-run the script and re-publish **the same file path** to update that URL in place;
publishing a different path creates a second artifact instead.

The page is a *projection* of `data/events.db`, never a hand-maintained copy — that is the
whole reason the generator exists. Artifact CSP blocks every external host, so all CSS and
JS are inline and nothing is fetched.

**Shape:** a quarterly grid — four boxes per year, each listing `Name (dates)` on one line.
Held meetings recede, the current quarter carries an accent rule, and the full name, venue
and rationale ride on each row's `title` so detail is one hover away instead of costing
vertical space. The whole 2025+2026 circuit fits on one screen.

**Filters** across both axes (sector, kind) are plain inline JS. The slug contract between
the chips' `data-value` and the items' `data-sector`/`data-kind` is load-bearing and fails
*silently* if broken — a mismatched chip filters to zero, an unslugged item can never be
shown. `test_published_page_filters_are_wired_to_the_data` pins both directions plus the
element ids the script addresses.

⚠ **Clicks cannot be tested through Claude-in-Chrome.** The artifact renders in an
out-of-process iframe, so synthesized CDP input never reaches it and the a11y tree stops at
the host shell. The interaction was verified by running the page's own script under jsdom
(`npm i --no-save jsdom`, dispatch `click` on the chips, assert visible counts) — worth
repeating that way after changing the script, since neither screenshots nor the Python test
can catch a broken event handler.

**Bookmarked** on `#conferences` as "Conference Calendar". Note the artifact is **private**
by default — the bookmark resolves only for viewers who can open it; share from the page's
share menu to widen that.

## The analyst-day listing page (board #439, 2026-10-04)

```
python scripts/build_analyst_day_page.py --fetch      # pull the CI DB (gh), then render
python scripts/build_analyst_day_page.py              # re-render from the last fetched snapshot
```

Renders `exports/analyst_day_listing.html` (gitignored) — every investor / analyst / R&D /
capital-markets day recorded for last year and this year, tagged Portfolio / Researching /
Core / Following from CM's exports, each row linking its stored sources. Published as a
private Claude Artifact at **https://claude.ai/artifact/QEoTg9x9PsD1wYjnsz598D**; re-publish
the same file path to update in place. Plan + Fable reviews: `plans/439_*`.

**It never reads `data/events.db`.** The real database exists only as the `analyst-days-db`
GitHub Actions artifact; the local file is an April-2026 sandbox with 3 rows that would
render plausibly and wrongly. `--fetch` picks the newest non-expired artifact from a
**successful** master run — the same choice `monday.yml`'s restore makes, because the DB is
uploaded `if: always()` and the newest artifact can be from a failed run production will
discard. Skipped newer-failed runs are recorded in `data/ci_snapshot/provenance.json` and
announced on the page. Without a snapshot the script exits 2; it does not fall back.

**What the data can answer, measured 2026-10-04:** 55 rows, first record 2026-07-06, 14
analyst-day rows shown (10 dated 2026, 0 dated 2025, 4 undated), 37 conference
appearances, 2 retired, 2 in 2027. **2025 is empty by design** — `classify.py` rule 1 drops
past events, and `status='historical'` is defined but never set — so the page says "not
searched, a gap not an absence" rather than listing a year it never looked at. The Phase 4
backfill is what closes that, and it needs a past-events classifier mode.

**Guards, all tested with mutations (`tests/test_analyst_day_page.py`):** every row lands in
exactly one bucket by precedence (retired → conference → unknown type → undated/imprecise →
listed → other year), asserted disjoint and exhaustive by `events.id`; a `min(first_seen_at)`
later than `HISTORY_FLOOR` (2026-07-06) + 1 day renders a red "history is missing" banner
(board #456's silent reset, or deleted rows); a skipped failed run renders amber; an
explicit `--db` with no sibling `provenance.json` renders "unverified". **Staleness is
measured from the newest successful *scheduled* run** (`last_scheduled_success_at`), never
a `workflow_dispatch`: a dry-run dispatch re-uploads the unchanged DB under a new date, and
the run API does not expose the `dry_run` input. **It is re-checked in the viewer's
browser** by the page's inline script, because the page is static and outlives its build
(older than 8 days → amber, even if nobody rebuilds). Source URLs are classifier output
over web results, so only `http(s)` ever becomes a link. (Codex rounds 1-2, 2026-10-04.)
Discovery scans watchlist Core=Y ∪ FFI (75); the page names the 19 Portfolio/Researching
and counts the 277 Core-coverage tickers that are **not scanned**, with an EDGAR full-text
link per unscanned or empty name as the manual check.

## CLI modes

```
python -m src.cli --discover              # Pull EDGAR 8-Ks + Tavily; classify; insert/update events + fan-out
python -m src.cli --remind                # T-30 / T-7 / day-of pings for confirmed events
python -m src.cli --monday-digest         # Monday "forward 30/7" digest → Slack + email
python -m src.cli --friday-digest         # Friday "on the radar" digest → Slack (read-only)
python -m src.cli --conferences-digest    # Re-seed the conference calendar + post the look-ahead to both conference channels
python -m src.cli --conference-briefs     # Research + post the pre-conference alerts and post-conference summaries that are due
python -m src.cli --conference-pins       # Refresh the pinned overview + inventory bookmark in both conference channels
python -m src.cli --weekly                # discover → remind → Monday digest → conference calendar (the Monday cron entry point)
python -m src.cli --status                # Print upcoming events + DB stats
python -m src.cli --slack-test            # Sanity ping to #analyst-days
python -m src.cli --gcal-test             # Verify Google Calendar auth (no writes)
python -m src.cli --gmail-test            # Verify Gmail auth (no send) — prints authorized address
python -m src.cli --ticktick-test         # Verify TickTick auth + find/create the Analyst Days list
python -m src.cli --health-test           # Post a sample health/v1 heartbeat to #status-reports (verify webhook + Block Kit)
python -m src.cli --fanout                # Re-run output fan-out without scanning
python -m src.cli --retire TICKER EVENT_TYPE START_DATE   # Retire an event off calendar/digests (deletes Calendar+TickTick, sets terminal status); --retire-as cancelled|superseded, --reason "..."
python -m src.cli --dry-run               # Preview; no DB writes / no Slack/Calendar/TickTick/Email
python -m src.cli --no-slack/--no-gcal/--no-ticktick/--no-email   # Per-channel skips (combine with any mode)
```

Manual test entry points (verify without waiting for cron): `--weekly`
locally, or the `workflow_dispatch` button on either workflow (`monday.yml`
has a `dry_run` input). `--gmail-test` / `--gcal-test` / `--ticktick-test`
verify auth in isolation.

## Tier semantics (phase plan)

- **Current (2026-11-13)** — the `analyst_days` scope of Coverage Manager's `exports/lists.json`: Portfolio + Researching + Ready to Buy + **every Core=Y name** + Following for Interest. 368 names on 2026-11-13; it moves with the lists, no edit here. See "The scan set" below.
- **Not built** — the full coverage universe (~1,360).
- **History** — a bounded 2-year backfill ran 2026-11-14 (see "Historical backfill" below). The 10-year version is not built.

## The scan set — read CM's scope by name, never compose it here (2026-11-13)

Revvity (RVTY, Core=Y) held an Investor Day on 2026-11-13 that this lane never saw. It was
announced by press release on 2026-10-06 and repeated in the Q3 8-K on 2026-11-03. RVTY was
not scanned: `load_core_watchlist` read the legacy `watchlist.csv` (Portfolio + Researching)
filtered to Core=Y, plus Following for Interest — **75 names**, while `earnings_review`
covered **351** (Portfolio + Researching + Ready to Buy + all Core). It also dropped 19 held
or researched names for not being Core. Each lane had composed "what I cover" by hand.

JP 2026-11-13: *"I want all of my core stocks to be flagged. I think we are getting rid of the
watch list concept. I have discrete lists and the same stocks that we flag for earnings review
I want to flag here."* And on alerts for Core names he does not hold: *"of course full slack,
calendar and TickTick. Core means I want to stay up on it and if there is one thing to pay
attention to for a stock each year it is the analyst day."* So there is **no lighter tier**:
every confirmed marquee event fans out the same way whatever list the name is on.

- `src/universe.py::load_scan_universe` reads `scopes.analyst_days` from `lists.json` and joins
  `universe.csv` for name / CIK / website. **No fallback** to the watchlist or any smaller set:
  a missing file, an unknown `schema_version`, a scope that does not contain the Core list, or
  a member with no universe row raises `ScanUniverseError`. A scope that lost Core is ~90
  position names — plausible, non-empty, and the exact miss.
- The schema gate reads `universe_status.json` (it read `watchlist_status.json` first).
- Nothing in this repo reads `watchlist.csv` any more.

### EDGAR is one full-text pass, matched on CIK (`src/discovery/scan_edgar_fts.py`)

The per-ticker scan (`scan_edgar.scan_ticker`, kept for its regex and types, no longer called)
produced **0, 1, 1, 0, 1** hits over the five Monday runs to 2026-11-09 across 75 names, for
two reasons the full-text pass removes:

- It kept only 8-Ks tagged Item 7.01 / 8.01. An earnings release is 2.02 + 9.01, and that
  release is where "we will host our Investor Day on ..." is written. First live run of the
  new scanner, 2026-11-13: **24 hits across 23 names in 10 seconds**, including BDX's
  2.02-only release.
- It resolved the company **by ticker** and ignored the CIK. `CSL` is Carlisle at the SEC and
  CSL Ltd here; `MED` is Medifast. Matching is now on CIK only. The 58 scan-set names with no
  CIK are not looked up (`edgar_no_cik` in the summary) and rely on web search.

A failed search page, a short page set or a result past EDGAR's 10,000 paging ceiling raises
`EdgarScanError` — one counted error, `partial` heartbeat, web search still runs. The excerpt
carries up to three trigger windows because a release names the event in its headline and
states the date paragraphs later, and the date-grounding gate reads only the excerpt.

⚠ **EDGAR could not have given Revvity lead time**: the 2026-10-06 release was never filed.
Only web search sees an unfiled press release, which is why it runs for every name.

### Web search is a model that searches, on JP's ChatGPT subscription (2026-11-13)

JP: *"is there a way to get this websearch to happen through my subscription for chatgpt? ...
I can literally just type in the same query to the website and it will return the answers."*
Yes. Three sources, tried per name in this order (`src/discovery/web_source.py`):

| # | Source | Where it runs | Cost |
|---|---|---|---|
| 1 | **Codex cache** `search_cache/web_hits.json` | Mac Studio, `scripts/codex_web_search.py`, **Thu 04:30 New York** (launchd lane `analyst_days_codex_search`) | ChatGPT subscription quota |
| 2 | **Perplexity `sonar`** | this GitHub job, only for names the cache does not cover | about USD 0.005 a name |
| 3 | Tavily (the old path) | this GitHub job, only if `PERPLEXITY_API_KEY` is unset | free tier, 1,000 a month |

Measured on 12 known cases, 2026-11-13: Codex 12 of 12 (one call, 37 s), Perplexity 10 of 10
plus 2 clean controls, Claude Haiku 5.5 and gpt-5-mini 10 of 10 at USD 39-60 a month, Tavily
7 of 10. Tavily's free allowance cannot carry 368 names a week.

- **The Mac asks Codex 12 companies a call** (`codex --search exec`, read-only sandbox, low
  effort, prompt on stdin) and uploads the result through the GitHub contents API. It writes
  OUTSIDE Dropbox: this checkout is a Dropbox-synced tree whose git directory is on JRazerP.
- ⛑ **Nothing the model wrote reaches the snippet** (`src/discovery/web_answers.py`). The model's
  answer is a claim (type, date, URL). Code fetches the cited page and cuts the snippet from the
  page's own text; the date-grounding gate then reads that. A page that cannot be read yields a
  hit with **no date anywhere, title included** -- the gate reads `title + snippet`, and an ISO
  date in a title built from the answer would ground the model against itself. Such an event
  stays tentative until EDGAR or a readable page corroborates.
- ⚠ **A backup that works hides a dead primary.** Every name served by 2 or 3 is counted
  (`web_perplexity` / `web_tavily` in the summary) and the weekly heartbeat goes `partial` with
  the reason: cache missing, older than 6 days, or more than a handful of names it lacks. A stale cache is never
  served -- last week's "no event" is not this week's.
- ⚠ **The subscription quota is finite and shared with the Codex review loop** (a ~6-day
  lockout on 2026-10-21). A usage-limit error stops the pass at once: no retry, never buy
  credits. Names not reached are absent from the cache and Perplexity covers them.
  One batch of 12 used ~320-490k input tokens (85% cached); a full pass is ~31 batches.
- ⛑ **An answer is evidence of a search only if a search ran.** The first full pass on the Mac (2026-11-13)
  recorded 68 names as "searched, no event" and uploaded that: its Codex install had no
  `codex-code-mode-host` beside the binary, so the web-search tool could not start, and Codex still
  replied (one batch with twelve tidy nulls). The cache was deleted from the repo the same hour. The pass
  now counts `web_search` items in Codex's event stream and raises `SearchUnavailable` on a reply with
  none behind it, which stops the pass after ONE call and uploads nothing. The helper was installed on the
  Mac from the matching official release (`rust-v0.164.0`, sha256 checked against the release digest) at
  `~/.local/bin/codex-code-mode-host`. **If Codex is upgraded on the Mac, upgrade the helper with it.**
  I had tested the pass on JRazerP, not on the Mac it was built to run on.
- A ticker the reply leaves out, a batch that fails twice, and a source URL that is not a
  public http(s) address are all "not searched", never "no event".
- **Thursday, not Monday** (JP 2026-11-13: his ChatGPT usage resets on Wednesdays, so Thursday is early in
  the fresh allowance). The Monday GitHub job therefore reads answers 4.3-4.5 days old, and `CACHE_MAX_AGE`
  is 6 days. The cost: an event announced Thursday-Monday that is not in an SEC filing is picked up a week
  later. The EDGAR pass is still fresh every Monday.
- **Non-English sources are read in their own language, never translated** (`date_grounding._foreign_grounded`).
  JP: *"For foreign language ones why don't you translate and read the source?"* A translation is text a
  model wrote, and the gate checks a date against text nobody generated. So the gate itself reads
  `2026年12月11日`, `2026년 12월 11일`, `11. Dezember 2026`, `11.12.2026`, `1er mars 2027`, `11 de diciembre de
  2026` and the Nordic / Dutch / Italian / Portuguese month names. Year-bearing forms only; dotted numerics
  are day-first (or year-first), never the US order. The search prompt accepts a page in any language.
- Known limits, seen on the first real batch: IQVIA's cited page is script-rendered, so its
  date was not in text the gate could read; it confirmed through its 8-K. (Takeda's Japanese events page
  was the other miss that day and is what the foreign-date patterns above were added for.)
- Tests seal every provider and the page fetch (`tests/conftest.py::_no_live_web_search`).
  Manual: `python -m scripts.codex_web_search --tickers RVTY BDX --no-upload`.

### First run after the scan set grows

`monday.yml` has a `lookback_days` dispatch input. A name added to the scan set today was not
being scanned when its event was announced, so run once with a long window (e.g. 90) and
`dry_run=true`, read the output, then run it live. Fan-out floors on `start_date >= today`,
so past events do not post.

## Historical backfill — the last 2 years (2026-11-14)

Events HELD 2024-11-14 to 2026-11-14, in their own database `data/backfill_2yr.db` (gitignored,
never the production DB, never under GitHub Actions). Published as `exports/backfill_last2yr.json`
(backfill rows merged with the live system's, live preferred) and `backfill_summary.md`.

```
python -m src.backfill     --db data/backfill_2yr.db --event-start 2024-11-14 --event-end 2026-11-14 --filings-from 2024-09-01
python -m src.backfill_web --db data/backfill_2yr.db --event-start 2024-11-14 --event-end 2026-11-14
python scripts/export_backfill.py --event-start 2024-11-14 --event-end 2026-11-14 --fetch
```

- **Two passes.** `src/backfill.py` sweeps EDGAR month by month and classifies in a separate
  past-events prompt (`classify_ticker(past_events=True)`). `src/backfill_web.py` asks Codex (JP's
  ChatGPT subscription) for every such day each company held, 8 companies a call, for what EDGAR
  cannot see: unfiled announcements and the 58 names with no SEC registration.
- ⛑ **In the web pass the model finds and code decides.** A row is `historical` only when the cited
  page was read, states the date, names the event (the weekly trigger phrases) and the company, and
  is the company's own site, an SEC filing or a press-release wire. A news article or transcript
  site is a lead (`discovered`), never proof. There is no classifier call and no model confidence:
  0.90 when the checks pass, 0.70 otherwise.
- **`historical` is a terminal, silent status.** `upsert_event(historical=True)` can produce only
  `historical` or `discovered`; neither is selected by fan-out, reminders, digests or the events feed.
  Both modules import no output channel (asserted on a fresh interpreter).
- **One marquee day per company per date.** The web pass reuses the type of a row already stored
  for that day, and the export drops a backfill row when the live DB holds the same day under
  another type.
- **Known gaps:** events a company calls something the trigger phrases do not cover ("Investor
  Conference" at Humana and UnitedHealth, Roche's "Pharma Day") are held as leads; a multi-day
  event can be stored once per day; today's scan set is applied to the past.
- `fetch_snapshot` used to delete the old local snapshot before downloading; a failed download on
  2026-11-14 cost the only local copy. It now downloads beside it and swaps.

## Event lifecycle (state machine)

```
discovered → tentative   (imprecise date, Slack/email mention only)
            → confirmed   (precise date, single authoritative source)
              → reminded_30
                → reminded_7
                  → day_of
                    → completed
```

- **Tentative** events are surfaced in Slack + email but never get Calendar / TickTick.
- **Confirmation rule**: one authoritative source counts (8-K *or* IR-page press release *or* investor relations site), provided the date is precise AND **grounded in the raw source text** (see Date-grounding gate below). For **pushable (marquee) types**, the source must actually *be* authoritative — a generic `TAVILY_HIT` web hit (not on the company IR domain, not a PR wire) can't single-source-confirm; it stays tentative until an 8-K / IR / press-release source corroborates. Conferences are exempt (tracked-only). See "Source-sensitive bar" below.
- **Confidence threshold** for auto-confirm: per-type bar (0.85 marquee / 0.70 conference) from the Claude classifier on a precise date string — *and* the date must be grounded, else the event holds at `tentative`.
- **Reminders** fire from `confirmed` only. Each transition is one-shot — once `reminded_30` is set it never re-pings.
- **Retiring an event.** To fix a wrong-date confirm or record a called-off event, use `--retire` → a terminal `cancelled` (called off) or `superseded` (replaced by a corrected row) status. `recompute_statuses` never reconsiders these, and `export_upcoming_events.py` hides them, so the row drops off calendar/digests while preserving provenance. Prefer this over deleting the row.

### One marquee day per company per date, and how to retire in production (2026-12-02)

Two pairs were on JP's calendar at once: LLY's "Innovation Day" on 2026-12-07 as an R&D Day
(found 2026-10-26) and again as an Investor Day (2026-11-09), and TAK's Capital Markets Day on
2026-12-10 (Takeda's events page, 6:30 PM EST) and 2026-12-11 (the press release, Tokyo date).
The dedup key was `(ticker, event_type, start_date)`, so a second type or a date one day off
made a second row, Calendar entry, TickTick task and set of reminders.

- **`upsert_event` now merges** a marquee candidate with no exact row into a live marquee row
  for the same ticker on that date or one day either side (`find_sibling_event`). The stored
  row keeps its type and date; what the new source said is appended to `events.notes` once.
  Not applied to conferences, to retired or `historical` rows, or in `historical=True` mode.
- **A one-day merge is reported, every run** (`_date_conflict` -> heartbeat `partial`, "date
  differs by one day between sources"). It is usually a time zone. It is also what a moved
  date looks like, and then the calendar holds the old date, so it is never silent.
- **`--retire` on a laptop cannot reach production**: the real DB is the Actions artifact.
  Retire with the Monday workflow instead: Actions -> Monday weekly -> Run workflow ->
  `retire` = `LLY rd_day 2026-12-07; TAK capital_markets_day 2026-12-11` (set `dry_run=true`
  first to see what it would do). Nothing else runs on that dispatch; the export and the DB
  save do. `scripts/retire_events.py` checks every listed event exists before retiring any.
- Pairs created before 2026-12-02 are not cleaned up automatically. Retire them by hand.

## Output formatting

| Channel | Title format | Behavior |
|---|---|---|
| Slack | `:calendar: New {Event Type}: {TICKER}` (bold) + date + multi-day flag + source link | Per-confirm ping; Monday digest summary |
| Calendar | `Investor Day: TICKER` / `Analyst Day: TICKER` / `R&D Day: TICKER` / `Capital Markets Day: TICKER` / `Conference: TICKER @ JPM Healthcare 2027` | Multi-day → multi-day all-day block |
| TickTick | `[Event Type] TICKER` in **"Analyst Days" list** (auto-create on first run); description includes company name + source URL + multi-day flag | Due date = event start |
| Email | Weekly Monday digest: forward 30-day + 7-day view tables | Gmail API via OAuth (reuses daily-reads token) |

## Discovery flow

```python
edgar_hits  = edgar_by_ticker[ticker]   # ONE full-text pass for the whole scan set, by CIK
tavily_hits = tavily_search(f'"{company}" "investor day" OR "analyst day" OR "R&D day" OR "capital markets day" {YEAR}')
candidates  = claude_extract(edgar_hits + tavily_hits)
    # → [{event_type, start_date, end_date, multi_day, source_url, source_type, confidence, raw_evidence}]
for c in candidates:
    if dup_in_db(c): merge_source_provenance(c)
    elif c.confidence >= 0.80 and c.date.precise:
        insert_confirmed(c)  # → slack + cal + ticktick
    elif c.date.imprecise:
        insert_tentative(c)  # → slack + email mention only
```

Discovery does **not** touch the conference calendar. (This line used to claim "conferences
are a parallel iterator over `data/conferences.csv`" — no such file and no such lane has
ever existed in this repo. Corrected 2026-08-12.) Company-anchored conference *events* come
out of the same EDGAR/Tavily pass as everything else; the conference *calendar* is seeded,
not discovered.

## Cadence (two weekly fires)

| Workflow | Cron (UTC) | Local ET | Purpose |
|---|---|---|---|
| `monday.yml` | `13 12 * * 1` | Monday ~07:13 ET | `--weekly`: discover → remind → Monday "forward 30/7" digest (Slack + email); refresh + commit-back `exports/upcoming_events.json`; persist DB artifact |
| `friday.yml` | `13 12 * * 5` | Friday ~07:13 ET | `--friday-digest` (read-only — no discovery); reads the DB artifact the Monday run persisted |
| `conference-briefs.yml` | `43 14 * * 1,4` | Mon + Thu ~09:43 ET | `--conference-briefs`: conference alerts and summaries; no DB; commits `exports/conference_briefs/` back |

Minute is off-`:00` deliberately (top-of-hour GH Actions crons get delayed/
skipped). The `events.db` is gitignored and persisted between runs as the
`analyst-days-db` GitHub Actions artifact (cross-run restore via the pinned
`dawidd6/action-download-artifact`, 90-day retention = the repo maximum). Both
workflows have an `if: failure()` Slack ping + an inline SMTP email backup
(for the Slack-itself-is-down case).

### The state guard — a missing artifact is a LOSS, not a first run (board #456, 2026-10-04)

This paragraph used to say *"a lost artifact rebuilds from discovery — fan-out is
idempotent so the worst case is re-posting confirmed events."* Both halves were false
(Codex quarterly review 2026-09-23, reproduced with fakes 2026-10-04): `init_db` on a
missing path creates an empty DB without a word, the 14-day scan became the new state
and `Save events database` (`if: always()`) uploaded it; and `gcal.find_existing_by_event_key`
— the function that was supposed to make fan-out idempotent — had **zero callers**, so a
rebuilt DB posted every confirmed event to Calendar, TickTick and Slack a second time.

- **`Require events database`** (`python -m src.state_guard --db data/events.db`) runs between
  the restore and the weekly run: exit 1 unless `events` has **>= 1 row**. Not "file exists":
  a conferences-only DB is a ~100 KB SQLite file and is exactly the shape a silent reset
  produces. Not "earliest row <= HISTORY_FLOOR": after any legitimate bootstrap that would
  block every run forever. `cmd_weekly` and `cmd_discover` re-check the same predicate under CI
  before any phase can create the file (the conferences phase calls `init_db` too), and the
  `Save events database` step is gated on the guard step succeeding **and** `dry_run != 'true'`.
- **Bootstrap is a `workflow_dispatch` input, `bootstrap_db=true`, never a repo variable.**
  Polarity is deliberately the opposite of earnings_agent's `EA_CONSENSUS_BOOTSTRAPPED`
  (inert until set): the artifact has existed since 2026-07-06, so the guard is armed by
  default and production passes with nothing for JP to set. A dispatch input cannot outlive
  its run and a scheduled run cannot set it, so the inert window `EA_DB_BOOTSTRAPPED` left
  open for ~85 days cannot recur here. A bootstrap *permits* a fresh DB (uses the restored one
  if present), stamps `schema_meta.bootstrapped_at`, and heartbeats `partial` with a named
  warning; the #439 page reads the stamp and renders an amber "restarted on <date>" instead
  of the red "history is missing".
- **Realistic loss path:** the restore takes only `workflow_conclusion: success` runs, so
  **13 consecutive weeks without a successful master Monday run** expires every restorable
  artifact (12 live artifacts on 2026-10-04, newest 2026-09-28, last 8 scheduled runs green).
  If it fires: Actions → Monday weekly → Run workflow → `bootstrap_db=true`, once. Then expect
  one burst of duplicate T-30/T-7 reminders (stamps are DB-only) — nothing else duplicates.
- **Fan-out is now idempotent across a rebuild.** Per row the order is Calendar → TickTick →
  Slack. Calendar is looked up by the natural key `ticker|type|start|end` in a private
  extendedProperty (`showDeleted=true`) and adopted; TickTick carries the same key as a trailing
  `analyst-days key: …` content line and is matched against the list's open tasks (fetched once
  per run; tasks created before 2026-10-04 match on exact title + due day ±1, excluding task ids
  another row already holds); Slack has no lookup, so an adoption on either surface sets
  `slack_posted_at` without re-pinging. A **cancelled** Calendar match means the event was
  retired after fan-out (`--retire` or by hand) and the DB that knew it was lost: the row is
  **auto-retired as `cancelled`** (so this same run's reminders, digests and export skip it —
  Codex r2: naming it alone left it remindable), nothing is pushed, the heartbeat names it, and
  `events.notes` carries the one-line SQL to undo it if the deletion was an accident. Google
  purges trashed events after ~30 days, so that window is bounded. Nothing ever blind-inserts: a lookup error propagates and
  is retried next run, and a stored id is re-created only on 404/410.
- **Fan-out failures reach the heartbeat (`partial`, named) but NOT the exit code.** Deliberate
  (Fable review r1): a red Monday run's DB is never restored, so failing the job over a Calendar
  outage would roll state back a week, and a 180-day TickTick token expiry would chain into the
  13-week loss path. `--fanout` (manual) does return 1. **Follow-up, not done:** that rollback
  is pre-existing for *any* rc-1 Monday; now that every upload passes the guard, the restore
  could take the newest artifact by `created_at` regardless of conclusion (earnings_agent's
  `ci_restore_db_artifact.sh` does), mirrored in `scripts/build_analyst_day_page.py`.

No daily reminder cron. Reminders are checked once per week against current date — events crossing the T-30 or T-7 thresholds in the past 7 days are pinged on the Monday fire. Day-of pings cover anything happening this week.

**The Monday digest EMAIL goes out once per ISO week (2026-12-11).** The scheduled run
emailed it on 2026-12-08 (GitHub started the Monday job 13.5 hours late, so the subject
carries Tuesday's UTC date) and a manual full re-run emailed it again on 2026-12-09.
`cmd_monday_digest` records the week in `schema_meta.monday_digest_emailed_week` after a
send that worked and skips the email when that week is already recorded; a failed send
records nothing, so the next run retries. `--resend-email` overrides (CLI only, not a
workflow input). The Slack digest is not guarded and still posts on every full run.

**Two distinct digest shapes** in `#analyst-days`:
- **Monday Outlook** — what's *imminent*. Forward 30-day + forward 7-day tables. Drives prep.
- **Friday Radar** — *all* future events on the watchlist (confirmed + suspected, precise + imprecise). Wider inventory snapshot for the weekend reading window. Compact monospace table sorted by date.

## Required secrets (GitHub Actions)

| Secret | Source | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | New | Claude API for classify.py |
| `TAVILY_API_KEY` | Reused (daily-reads, 13F Analyzer) | Last-resort web search, only if `PERPLEXITY_API_KEY` is unset |
| `PERPLEXITY_API_KEY` | Reused (deep_dd, portfolio_daily) | Backup web search for names the Mac's Codex cache does not cover |
| `SLACK_WEBHOOK_ANALYST_DAYS` | New (earnings_agent Slack app, new webhook) | `#analyst-days` channel |
| `SLACK_WEBHOOK_STATUS_REPORTS` | Reused (shared earnings-agent #status-reports webhook) | health/v1 heartbeat → `#status-reports` (set on the repo 2026-06-30) |
| `SLACK_BOT_TOKEN` | Reused (ClaudeBot, copied from `portfolio_daily/.env` 2026-11-17) | Posts, pins and bookmarks in the two conference channels |
| `SLACK_CONFERENCES_INDUSTRY_CHANNEL_ID`, `SLACK_CONFERENCES_WALLST_CHANNEL_ID` | New 2026-11-17 | Channel ids (secrets because the repo is public). Unset: the calendar is still seeded, the post is skipped, and the heartbeat is `partial` with a named warning. |
| `GOOGLE_CALENDAR_ID` | Dedicated "Other Investing" calendar (floridabusinessman) | Separate from earnings since 2026-05-28 |
| `GOOGLE_CREDENTIALS_JSON` | Reused (earnings_agent) | Service account JSON blob |
| `TICKTICK_ACCESS_TOKEN` | Reused (earnings_agent) | TickTick API |
| `GMAIL_OAUTH_JSON` | Reused (daily-reads) | Full token JSON content; reuses `gmail.send` scope. Locally use `GMAIL_OAUTH_JSON_PATH` instead. |
| `EMAIL_TO` | New | "to" address — `jroypeterson@gmail.com` |
| `SEC_EDGAR_USER_AGENT` or `EDGAR_IDENTITY` | Reused | Required by EDGAR |
| `GMAIL_ADDRESS` + `GMAIL_APP_PASSWORD` | Reused (earnings_agent / 13F) | Out-of-band failure email backup (inline SMTP in both workflows' `if: failure()` — fires when Slack itself is the failure point). Sends to `jroypeterson+alerts@gmail.com`. Opt-in: unset → no-op. |

CI also sparse-checks out `exports/` from the private `jroypeterson/coverage-manager-private` repo (via `CM_DEPLOY_KEY`) for `lists.json` and `universe.csv`. The Coverage Manager exports schema gate is `_ACCEPTED_CM_SCHEMA = frozenset({3, 4})` in `src/universe.py` (v4 = raw-ticker `universe_metadata.json` keys, accepted since `5cb51dd` 2026-07-30; the narrowing history below predates that) (bumped 2→3 on 2026-06-29 to match CM, mirroring sa-monitor 565af1c). **Adding a CSV column does not bump CM's `EXPORTS_SCHEMA_VERSION`** — the `LEI` and `IPO Date`/`Est Lockup` backfills all propagated into the CSVs and `portfolio.json` entries with no bump; only a change to `universe_metadata.json`'s entry shape bumps it (that is what v3 was). It was briefly widened to `{3, 4}` on 2026-07-28 for an anticipated v4 that was disproven the same night, and narrowed straight back; the frozenset form was kept because the error message names the set. `tests/test_universe_schema.py` pins the gate.

## Local `.env`

Same keys; Google creds via file path (`GOOGLE_CREDENTIALS_PATH=credentials.json`) instead of JSON blob; `COVERAGE_MANAGER_PATH=C:/Users/jroyp/Dropbox/Claude Folder/Coverage Manager`.

## Module map

- `src/cli.py` — CLI entry + top-level flows (`cmd_discover`, `cmd_remind`, `cmd_monday_digest`, `cmd_friday_digest`, `cmd_weekly`, the `*-test` modes).
- `src/universe.py` — `load_scan_universe`: the `analyst_days` scope of CM's `lists.json`, joined to `universe.csv`; schema version assert.
- `src/discovery/scan_edgar_fts.py` — **the EDGAR scanner in use**: one full-text search for the whole scan set, matched on CIK, every 8-K item type and exhibit.
- `src/discovery/scan_edgar.py` — the retired per-ticker scanner; still owns `TRIGGER_RE`, `EdgarHit`, `EdgarScanError`. What follows describes it: Pulls 8-K (US issuers, Items 7.01/8.01) AND 6-K (foreign private issuers, no item filter) within the lookback window. For each kept filing, walks every HTML attachment (cover doc + Ex-99 exhibits — the press releases where investor-day announcements typically live) and matches against the trigger regex. First hit per filing wins.
- `src/discovery/web_source.py` — picks each name's web hits: the Mac's Codex cache, else Perplexity, else Tavily; counts which.
- `src/discovery/web_answers.py` — the search question, reply parsing, and the page fetch that turns a model's answer into a hit cut from the page's own text.
- `src/discovery/scan_perplexity.py` — Perplexity `sonar`, the backup.
- `scripts/codex_web_search.py` — the Mac Studio's weekly Codex pass that writes and uploads `search_cache/web_hits.json`.
- `src/discovery/scan_tavily.py` — Tavily search per ticker (last resort).
- `src/discovery/classify.py` — Claude API: extract event_type/dates/multi_day/confidence from raw hits.
- `src/discovery/date_grounding.py` — deterministic date-grounding gate: does the extracted ISO date appear (in any recognizable textual form) in the raw source text? Gates confirmation; see "Date-grounding gate" above.
- `src/seed_conferences.py` — the curated conference calendar (`CONFERENCES` is the source
  of truth) + its idempotent upsert. No DDL of its own; routes through `init_db`.
  _(This slot previously listed `src/discovery/conferences.py`, "Parallel discovery for
  seeded conferences" — a file that has never existed here.)_
- `src/state/schema.py` — SQLite schema + migrations.
- `src/state/events_repo.py` — insert/update/dedupe/source-provenance.
- `src/outputs/slack.py` — `#analyst-days` webhook poster.
- `src/outputs/gcal.py` — Calendar CRUD with type-prefixed titles, multi-day support.
- `src/outputs/ticktick.py` — "Analyst Days" list management.
- `src/outputs/gmail.py` — Gmail API send via OAuth (`get_gmail_service()` reads `GMAIL_OAUTH_JSON` in CI or `GMAIL_OAUTH_JSON_PATH` locally; mirrors `daily-reads/gmail_reader.py`).
- `src/digest.py` — forward 30/7-day views, HTML + Slack blocks.
- `src/reminders.py` — T-30 / T-7 / day-of state machine.
- `src/health.py` — health/v1 heartbeat to `#status-reports` (Block Kit; `.health/posted` sentinel + `.health/last_run.json` fallback). See "Health reporting" below.

## Pushable vs tracked-only event types

`PUSHABLE_EVENT_TYPES` in `src/state/events_repo.py` controls which event types fan out to Slack / Google Calendar / TickTick. Currently:

| Event type | Tracked in DB | Pushed to Slack | On Calendar | In digests |
|---|---|---|---|---|
| Investor Day | ✓ | ✓ | ✓ | ✓ |
| Analyst Day | ✓ | ✓ | ✓ | ✓ |
| R&D Day | ✓ | ✓ | ✓ | ✓ |
| Capital Markets Day | ✓ | ✓ | ✓ | ✓ |
| Conference | ✓ | — | — | — |

Conferences are still discovered, classified, and stored — visible via `--status` — but they don't drive prep, so they're kept off the user-facing channels. To change the policy, edit `PUSHABLE_EVENT_TYPES` then run `python -m src.cli --prune-non-pushable` to clean up calendar entries / slack-posted markers for the now-excluded types.

## Confidence thresholds (per event type)

`src/state/events_repo.py` holds the type-specific bar at which `discovered` / `tentative` events promote to `confirmed` and fan out to Slack / Calendar / TickTick.

| Event type | Threshold | Rationale |
|---|---|---|
| Investor Day | **0.85** | Headline event; high bar — wrong-date confirms drive prep on the wrong day |
| Analyst Day | **0.85** | Same |
| R&D Day | **0.85** | Same |
| Capital Markets Day | **0.85** | Same |
| Conference | **0.70** | Tavily snippets are the typical signal; failure mode is an extra calendar entry, not a wrong-date confirmation |
| (default for unknown types) | 0.80 | |

`recompute_statuses(conn)` is run at the start of `--fanout` (and at end of `--discover`). It's promotion-only — events that have already been fanned out stay confirmed even if you tighten thresholds later. Tighten the universe by deleting a row, not by demoting status.

Imprecise dates ("Q3 2026", "Fall 2026") never auto-confirm regardless of threshold — they stay `tentative` and surface in the Friday Radar (Slack/email mention only) without Calendar / TickTick fan-out until a precise corroborating source arrives.

### Date-grounding gate (the wrong-date guard)

A precise date clears the confidence bar **and** must be *grounded in the raw source text* before it confirms. `src/discovery/date_grounding.py` renders the extracted ISO date into the textual forms filings actually use (e.g. `September 15, 2026`, `Sept 15`, `9/15/2026`, `15 September 2026`, `2026-09-15`) and word-boundary-matches them against the EDGAR excerpt / Tavily snippet — **not** the classifier's own `rationale` (that would be circular). Month-day-only mentions ("September 15") count only if the year also appears in the text. A precise, high-confidence event whose date isn't found in source stays `tentative` (radar-only); a later grounded source promotes it. The decision is persisted as `events.date_grounded` (schema v2) so `recompute_statuses` enforces it too. This catches the classifier transcribing a real announcement's date wrong — which `confidence` alone does not. Grounding is computed in `cli._to_candidate` from the raw hit text and shown in `--discover` output (`grounded=…`).

### Source-sensitive bar (the weak-source guard)

Orthogonal to grounding: a **pushable** event only auto-confirms if it has an **authoritative** source — `8K`, `IR_PAGE`, `PRESS_RELEASE`, or `MANUAL` (`AUTHORITATIVE_SOURCE_TYPES` in `events_repo.py`). A generic `TAVILY_HIT` (web result not on the company's IR domain and not a PR wire) is too weak to single-source-confirm a prep-driving event, so it stays `tentative` until an authoritative source corroborates the same `(ticker, type, date)`. Authoritativeness is accretive on merge (a later 8-K promotes a web-only tentative), and `recompute_statuses` enforces it via `event_has_authoritative_source` (an `EXISTS` over `event_sources`). **Conferences are exempt** — they're tracked-only / never fanned out, and Tavily snippets are their normal signal. `--discover` flags a held event with `! only a generic web source -> held tentative`.

## Backlog (not in v1)

- **Conference list expansion** beyond JPM Healthcare (ASCO, AACR, RSNA, HIMSS, ITC, HLTH, etc.).
- **10-year historical backfill** of past analyst days.
- **Webcast / replay link capture** at announcement time.
- **Slack-reply commands** (`lock`, `snooze`, `ignore`) — would require migrating from webhook to bot token + `conversations.history` scope.
- **Per-company conference slot detection** ("MRNA presenting at JPM 2027 on Day 2 at 14:30").
- **Reverse-channel to Coverage Manager**: surface tickers with no IR website populated in CM.

## Health reporting

Both scheduled runs post a `health/v1` Block Kit heartbeat to `#status-reports`
(per root `HEALTH_REPORTING.md`), so a missing or red heartbeat is visible
fleet-wide.

- **Cadence:** Monday weekly (`--weekly`) and Friday radar (`--friday-digest`)
  — one heartbeat each, at end of run. `next_expected` points Mon→Fri and
  Fri→Mon so a reader spots a skipped run.
- **Status:** `ok` = clean; `partial` = ran + primary output usable but a
  sub-unit degraded (discovery source errors, reminder post errors, email
  digest failed, Friday DB-not-restored, 0 tickers scanned, or a phase that
  reported failure by return code without raising); `error` = a `--weekly`
  phase raised an exception, or the run aborted before the heartbeat.
- **Phase isolation (`--weekly`).** `_run_phase` wraps each of discover /
  remind / digest, catches `Exception`, records `(phase, traceback)`, and lets
  the next phase run — a bare call handles a phase's *return code*, not an
  *exception*, which is how a `KeyError` in discover took out the entire
  2026-07-27 run **and** its heartbeat. `_post_weekly_health` is called from a
  `finally`, so the heartbeat fires even if the isolation driver itself
  breaks, and it carries `error_text` = the failing phase name + the last
  ~20 traceback lines (`ERROR_TAIL_LINES`), ASCII-sanitized — the BOM that
  caused that abort is *inside* the traceback text. Pinned by
  `tests/test_cli_weekly_isolation.py`.
- **Three distinguishable failure shapes**, not one:
  1. *phase exception* — caught by `_run_phase`; a real `error` heartbeat from
     the CLI naming the phase, with the traceback tail.
  2. *post-heartbeat crash* — `.health/posted` exists, so the workflow
     fallback stands down; the CLI's own heartbeat already told the story.
     ⚠ **One case this oversells** (adversarial review, 2026-07-29): if the
     crash is in a *workflow step after* the phases — the export commit-back or
     the DB save — an `ok` heartbeat has already gone out, so **`#status-reports`
     alone is indistinguishable from a clean run**. The red signal still lands,
     but only in `#analyst-days` and the SMTP backup via `if: failure()`. That
     is within the heartbeat's declared scope (it reports on the weekly phases,
     not on the job's post-processing) and it is still alarmed — but do not read
     a green `#status-reports` as proof the whole job succeeded.
  3. *pre-`main` crash* — no `.health/crash.txt`, because `src/cli.py`'s
     top-level `except BaseException` never got installed. The fallback's
     generic message is now itself the diagnosis (import-time crash, dependency
     install failure, cancelled/timed-out job).
  Anything else that aborts mid-run writes `.health/crash.txt`; both workflows'
  `Health heartbeat fallback` steps `tail -n 20` it into the Slack error block
  instead of posting a constant sentence (HEALTH_REPORTING.md §4.1).
- **Counters (weekly):** tickers·hits · new·merged·fanned · reminders·errors.
- **Secret:** `SLACK_WEBHOOK_STATUS_REPORTS` (shared earnings-agent webhook).
  Verify with `--health-test`. Locally (no webhook, not CI) the post logs +
  skips; under CI an unset webhook raises.
- `src/health.py` is the poster; `.health/` (sentinel + fallback payload) is
  gitignored.

## Testing

`python -m pytest tests/ -q` before pushing. Tests should cover schema migrations, dedup logic, date precision parsing, and reminder state transitions.

## Git workflow

After making code changes, commit and push to GitHub (`origin master`). Follow the same "let's finish" pattern as Coverage Manager / earnings_agent / sigma-alert: save memory, update docs, run tests, commit, push.

