"""Issuer ownership and bounded, source-only reads of IR pages and Q4 feeds.

No model title, rationale or claimed date establishes ownership. Shared platforms
need a company identity in fetched text or a link from the company's own site.
"""
from __future__ import annotations

import json
import csv
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit, urlencode

from src.discovery import web_answers as web
from src.discovery.scan_edgar_fts import html_to_text

PLATFORMS = ("q4cdn.com", "q4web.com", "gcs-web.com", "investorroom.com", "irmau.com")
WIRES = ("prnewswire.com", "businesswire.com", "globenewswire.com")
MAX_PAGES = 6


def host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _under(name: str, domain: str) -> bool:
    return bool(domain) and (name == domain or name.endswith("." + domain))


def company_domain(company) -> str:
    website = company.website or ""
    return host(website if "://" in website else "https://" + website).removeprefix("www.")


def load_held_companies(tickers):
    """Resolve already-stored holds outside today's scan set, without changing it."""
    from src.universe import _resolve_cm_path, _assert_schema, _row_to_ticker
    root = _resolve_cm_path()
    _assert_schema(root)
    with (root / "exports" / "universe.csv").open(encoding="utf-8-sig", newline="") as f:
        return [_row_to_ticker(r) for r in csv.DictReader(f) if r.get("Ticker", "").strip() in tickers]


def own_url(url: str, company) -> bool:
    return web._safe_url(url) and _under(host(url), company_domain(company))


def _tenant(url: str) -> tuple[str, str]:
    h = host(url)
    # q4cdn shards are shared; the first path component is the issuer's site id.
    if _under(h, "q4cdn.com"):
        site = urlsplit(url).path.strip("/").split("/")[0]
        return ("q4cdn.com", site) if site.isdigit() else ("", "")
    # Filecache and irmau paths can share a host: require the exact URL there.
    if any(_under(h, p) for p in ("gcs-web.com", "q4web.com")):
        return h, ""
    return "", ""


def _names_company(text: str, company) -> bool:
    domain = company_domain(company)
    if domain and re.search(r"(?<![\w.-])(?:[\w-]+\.)*" + re.escape(domain) + r"(?![\w-]|\.[\w-])", text, re.I):
        return True
    name = re.sub(r"\b(?:incorporated|inc|corporation|corp|plc|limited|ltd|holdings?|group|sa|ag|nv)\b",
                  " ", company.company_name or "", flags=re.I)
    words = re.findall(r"[a-z0-9]+", name.lower())
    # Refuse short / generic identities (including a bare ticker such as ADI).
    if not words or (len(words) == 1 and (len(words[0]) < 5 or words[0] in {"health", "medical", "global"})):
        return False
    return bool(re.search(r"\b" + r"[\W_]+".join(map(re.escape, words)) + r"\b", text, re.I))


def source_type(url: str, company, *, text: str = "", edgar_urls=(), company_links=()) -> str:
    if url in edgar_urls:
        return "8K"
    if not url or not web._safe_url(url):
        return "TAVILY_HIT"
    if own_url(url, company):
        return "IR_PAGE"
    links = set(company_links)
    if any(_under(host(url), p) for p in PLATFORMS):
        tenant = _tenant(url)
        linked = url in links or (tenant != ("", "") and any(_tenant(link) == tenant for link in links))
        if linked or _names_company(text, company):
            return "IR_PAGE"
    if any(_under(host(url), p) for p in WIRES) and _names_company(text, company):
        return "PRESS_RELEASE"
    return "TAVILY_HIT"


# --- What an events-feed title says, decided by code ---------------------------------
# A company's own events feed lists earnings calls, bank conferences and annual
# meetings beside its investor day. STRICT titles name a marquee day outright and can
# be typed without a model. LOOSE titles might be one ("Edwards Lifesciences Investor
# Conference" is Edwards' investor day; "Nasdaq London Investor Conference" is a bank
# conference) and go to the classifier with the company page as their source.
_STRICT_TYPES = (
    ("capital_markets_day", re.compile(r"\bcapital\s+markets?\s+day\b", re.I)),
    ("rd_day", re.compile(r"\b(?:r\s*&\s*d|r\s+and\s+d|research\s+(?:and|&)\s+development)\s+day\b", re.I)),
    ("investor_day", re.compile(r"\binvestor\s+(?:(?:and|&)\s+analyst\s+)?day\b", re.I)),
    ("analyst_day", re.compile(r"\banalyst\s+(?:(?:and|&)\s+investor\s+)?day\b", re.I)),
)
_LOOSE = re.compile(
    r"\b(?:investor|analyst)\s+(?:conference|event|meeting|update|session|forum|briefing|summit)\b|"
    r"\b(?:innovation|pipeline|strategy|science|technology|investment\s+community)\s+(?:update\s+)?day\b|"
    r"\bstrategic\s+update\b|\bbusiness\s+update\b|\bteach[- ]in\b", re.I)
# Somebody else's event hosted on the company's calendar: never typed by code.
_THIRD_PARTY = re.compile(
    r"\b(?:j\.?\s?p\.?\s?morgan|morgan\s+stanley|goldman|citi(?:group)?|bofa|bank\s+of\s+america|"
    r"jefferies|barclays|ubs|piper|baird|stifel|wells\s+fargo|evercore|leerink|cowen|"
    r"raymond\s+james|rbc|deutsche|bernstein|guggenheim|truist|keybanc|mizuho|needham|"
    r"oppenheimer|william\s+blair|canaccord|btig|nasdaq|nyse|hsbc|bnp|berenberg|"
    r"wolfe|cantor|securities|capital\s+markets\s+(?:conference|llc)|annual\s+healthcare\s+conference)\b", re.I)


def event_title_kind(title: str) -> tuple[str, str]:
    """('strict', event_type) | ('loose', '') | ('', '') for one feed title."""
    title = title or ""
    # The bank list cannot be complete, so "conference" also blocks typing by code:
    # a company's own marquee day is not called a conference AND an investor day.
    third_party = bool(_THIRD_PARTY.search(title))
    conference = bool(re.search(r"\bconference\b", title, re.I))
    for etype, pattern in _STRICT_TYPES:
        if pattern.search(title):
            return ("loose", "") if third_party or conference else ("strict", etype)
    if _LOOSE.search(title) and not third_party:
        return "loose", ""
    return "", ""


def _get(url: str):
    """Separate seam sealed in conftest; the shared reader enforces public URLs."""
    if not web._safe_url(url):
        raise web.FetchError("not a public http(s) address")
    return web._http_get(url)


def _feed_date(value) -> str:
    """A publisher date as ISO. Unknown shapes raise: a guessed date is worse than none."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    m = re.fullmatch(r"/Date\((-?\d+)([+-]\d{4})?\)/", raw)
    if m:
        zone = timezone.utc
        if m[2]:
            offset = m[2]
            minutes = int(offset[1:3]) * 60 + int(offset[3:])
            zone = timezone(timedelta(minutes=minutes if offset[0] == "+" else -minutes))
        return datetime.fromtimestamp(int(m[1]) / 1000, zone).date().isoformat()
    # Q4's own form, measured live 2026-12-08: "12/08/2026 09:00:00" (month first,
    # the site's local time; the event's calendar day is what the company states).
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})(?: \d{2}:\d{2}:\d{2})?", raw)
    if m:
        return date(int(m[3]), int(m[1]), int(m[2])).isoformat()
    if re.match(r"^\d{4}-\d{2}-\d{2}(?:T| |$)", raw):
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date().isoformat()
    raise ValueError(f"unrecognized feed date {raw!r}")


# eventSelection=3 + eventDateFilter=3 + pageSize=-1 is "every event, every year".
# Measured on ir.avantorsciences.com 2026-12-08: eventSelection=0 returned 39 of 40
# events and the one it left out was the upcoming Investor Day.
Q4_FEED_QUERY = {"LanguageId": 1, "eventSelection": 3, "eventDateFilter": 3,
                 "includeTags": "true", "pageSize": -1, "pageNumber": 0,
                 "includePresentations": "false", "includePressReleases": "false",
                 "sortOperator": 1}


def q4_feed_url(page_url: str) -> str:
    base = urlsplit(page_url if "://" in page_url else "https://" + page_url)
    return f"{base.scheme}://{base.netloc}/feed/Event.svc/GetEventList?" + urlencode(Q4_FEED_QUERY)


def q4_events(page_url: str, company) -> list[dict]:
    """Every event the company's Q4 investor site publishes, as publisher data.

    Field names are Q4's (`Title`, `StartDate`, `EndDate`, `Body`, `LinkToDetailPage`,
    `EventId`), read from a live response saved as
    `tests/fixtures_q4_avtr_events_2026-12-08.json`. An envelope or an item this
    does not recognize raises FetchError: an unreadable feed is never an empty one.
    """
    url = q4_feed_url(page_url)
    body, _ = _get(url)
    try:
        doc = json.loads(body.decode("utf-8-sig") if isinstance(body, bytes) else body)
        if isinstance(doc, dict) and "d" in doc:
            doc = doc["d"]
            if isinstance(doc, str):
                doc = json.loads(doc)
        if isinstance(doc, dict):
            doc = doc["GetEventListResult"]
        if not isinstance(doc, list):
            raise ValueError("unrecognized event list")
        # Month-first is Q4's form, but a date like 12/08 reads either way. The feed
        # proves its own order: some entry with a second field above 12 (so it is a
        # day), and none with a first field above 12. An unproven feed's dates are
        # still reported, flagged, and never confirm on the feed alone.
        firsts, seconds = [], []
        for item in doc:
            m = re.match(r"(\d{2})/(\d{2})/\d{4}", str(item.get("StartDate") or ""))
            if m:
                firsts.append(int(m[1]))
                seconds.append(int(m[2]))
        if any(f > 12 for f in firsts):
            raise ValueError("feed dates are day-first, which this reader does not support")
        order_proven = any(s > 12 for s in seconds) or not firsts
        events = []
        for item in doc:
            title = item["Title"]
            raw_start = item["StartDate"]
            day = _feed_date(raw_start)
            raw_end = item.get("EndDate") or ""
            end = _feed_date(raw_end)
            if not isinstance(title, str) or not title.strip() or not day:
                raise ValueError("event missing title/date")
            if end and end < day:
                raise ValueError(f"event ends before it starts ({title!r})")
            if end and str(raw_end).endswith(" 00:00:00") and \
                    date.fromisoformat(end) - date.fromisoformat(day) == timedelta(days=1):
                end = day      # "through midnight" is one day, not two
            link = (item.get("LinkToDetailPage") or item.get("LinkToUrl") or "").strip()
            event_url = urljoin(url, link) if link else ""
            if not event_url or not own_url(event_url, company):
                event_url = url + "#" + str(item.get("EventId") or len(events))
            # The publisher's own strings, unedited: title, its date fields, its body.
            text = html_to_text(f"{title}. Start: {raw_start} {item.get('TimeZone') or ''}. "
                                f"End: {raw_end}. {item.get('Body') or ''}")
            events.append({"title": title.strip(), "start": day, "end": end or day,
                           "url": event_url, "text": text, "order_proven": order_proven,
                           "webcast": (item.get("WebCastLink") or "").strip()})
        return events
    except (KeyError, TypeError, ValueError, OverflowError, UnicodeDecodeError) as exc:
        raise web.FetchError(f"invalid Q4 events feed: {exc}") from exc


def q4_feed(page_url: str, company) -> list[dict]:
    """`q4_events` in the shape of web hits (for the classifier and the date gate)."""
    return [{"ticker": company.ticker, "title": e["title"], "url": e["url"],
             "snippet": e["text"][:web.SNIPPET_CAP], "score": 1.0, "verified": True,
             "source_text": e["text"], "company_links": [e["url"]]}
            for e in q4_events(page_url, company)]


def read_company_sources(company, urls, claimed_date=None) -> tuple[list[dict], list[str]]:
    """Retry stored sources, find IR links from Website, and read scripted Q4 feeds.

    Only company-controlled pages are crawled. Original shared-platform documents
    may be fetched for identity evidence; unrelated third-party search hits aren't.
    Returns raw hits and named errors, including each failed page/feed fetch.
    """
    queue = list(dict.fromkeys(u for u in urls if u and web._safe_url(u) and (
        own_url(u, company) or any(_under(host(u), p) for p in PLATFORMS))))
    root = company.website or ""
    if root and "://" not in root:
        root = "https://" + root
    if root and root not in queue:
        queue.append(root)
    hits, errors, links, seen, feeds = [], [], set(), set(), set()
    while queue and len(seen) < MAX_PAGES:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        try:
            body, ctype = _get(url)
            raw = body.decode("utf-8", errors="replace") if "pdf" not in ctype and body[:5] != b"%PDF-" else ""
            controlled = own_url(url, company) or url in links
            if controlled:
                found = [urljoin(url, u) for u in re.findall(r'''(?:href|src)\s*=\s*["']([^"']+)["']''', raw, re.I)]
                links.update(u for u in found if web._safe_url(u))
                queue.extend(u for u in found if web._safe_url(u) and u not in seen and
                             re.search(r"investor|/ir(?:/|\.)|events|presentations", u, re.I) and
                             (own_url(u, company) or any(_under(host(u), p) for p in PLATFORMS)))
            # Script-only HTML may still have a perfectly readable feed.
            if controlled and host(url) not in feeds and re.search(r"q4cdn|q4web|q4inc|Event\.svc", raw, re.I):
                feeds.add(host(url))
                try:
                    hits.extend(h for h in q4_feed(url, company) if event_title_kind(h["title"])[0])
                except Exception as exc:
                    errors.append(f"{company.ticker} Q4 feed {url}: {exc}")
            title, text = web.fetch_text(url, get=lambda _: (body, ctype))
            snippet = web.cut_snippet(text, claimed_date)
            hits.append({"ticker": company.ticker, "title": title, "url": url,
                         "snippet": snippet, "score": 1.0, "verified": True,
                         "source_text": title + " " + snippet,
                         "identity_text": title + " " + text})
        except Exception as exc:
            errors.append(f"{company.ticker} page {url}: {exc}")
    if any(u not in seen for u in queue):
        errors.append(f"{company.ticker} company-page crawl capped at {MAX_PAGES} pages")
    for hit in hits:
        hit["company_links"] = sorted(links | set(hit.get("company_links", [])))
    return hits, errors
