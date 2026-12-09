// Fiscal.ai web helpers for analyst-days. Run INSIDE a logged-in fiscal.ai tab
// (the page fetches with the user's own session; nothing is requested from outside).
// Keep across page loads:  localStorage.adFx = <this file>;  then  eval(localStorage.adFx)
//
// What the site gives (found 2026-12-09):
//   * every company's Investor Relations page embeds `earningsList`: every event it
//     has, with an exact date, a label, and flags for audio / slides / report / transcript;
//   * opening one event makes the app request .../quartr-events/<id>/detail, which
//     carries the slide, report and audio file links and the full transcript.
// The detail request needs the app's own sign-in header, so we never issue it
// ourselves: `adArm()` records the answer when the APP asks for it.
window.adFx = {
  // The company key is Fiscal.ai's own: NYSE_JNJ, NASDAQ_IDXX, and the exchange's MIC code
  // abroad (XASX_COH, XETR_BAYN, XKRX_207940, XLON_CTEC, XPAR_BIM, XSWX_ROG, XCSE_COLO.B).
  // Never try a US prefix for a foreign listing: CSL is Carlisle on NYSE and CSL Ltd on XASX.
  prefixes: ['NYSE', 'NASDAQ'],
  // Waits run on a Worker timer: Chrome slows setTimeout in a background tab to about one
  // a minute, and on 2026-12-09 the 369-name pull crawled until this replaced setTimeout.
  sleep: (() => {
    let seq = 0, w = null; const waiting = new Map();
    return ms => new Promise(r => {
      if (!w) {
        w = new Worker(URL.createObjectURL(new Blob(['onmessage = e => setTimeout(() => postMessage(e.data.id), e.data.ms)'], {type: 'text/javascript'})));
        w.onmessage = e => { const f = waiting.get(e.data); waiting.delete(e.data); if (f) f(); };
      }
      const id = ++seq; waiting.set(id, r); w.postMessage({id, ms});
    });
  })(),

  // The page's data arrives as many self.__next_f.push([1,"..."]) string pieces,
  // split at arbitrary points. Join them before looking for anything.
  payload(html) {
    const out = [];
    const re = /self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)/g;
    let m;
    while ((m = re.exec(html))) { try { out.push(JSON.parse(m[1])); } catch (e) {} }
    return out.join('');
  },
  bracket(s, from) {            // the JSON array starting at s[from] === '['
    let depth = 0, inStr = false;
    for (let i = from; i < s.length; i++) {
      const c = s[i];
      if (inStr) { if (c === '\\') i++; else if (c === '"') inStr = false; continue; }
      if (c === '"') inStr = true;
      else if (c === '[' || c === '{') depth++;
      else if (c === ']' || c === '}') { if (--depth === 0) return s.slice(from, i + 1); }
    }
    return null;
  },
  async list(key) {             // key like "NYSE_JNJ" -> {status, events|null}
    const r = await fetch(`/company/${key}/investor-relations/`, {credentials: 'same-origin'});
    if (!r.ok) return {status: r.status, events: null};
    const p = this.payload(await r.text());
    const at = p.indexOf('"earningsList":[');
    if (at < 0) return {status: r.status, events: null};
    const raw = this.bracket(p, at + '"earningsList":'.length);
    let rows = null;
    try { rows = JSON.parse(raw); } catch (e) { return {status: r.status, events: null}; }
    const name = (p.match(/"companyName":"([^"]+)"/) || p.match(/"name":"([^"]+)"/) || [])[1] || '';
    return {status: r.status, name, events: rows.map(e => ({
      date: e.reportDate, type: e.type, label: e.label, id: e.quartr ? e.quartr.eventId : null,
      audio: !!(e.quartr && e.quartr.hasAudio), slides: !!(e.quartr && e.quartr.hasSlides),
      report: !!(e.quartr && e.quartr.hasReport), transcript: !!(e.quartr && e.quartr.hasTranscript)}))};
  },
  async resolve(sym, prefixes) { // first prefix whose page carries an event list
    for (const px of prefixes || this.prefixes) {
      const key = `${px}_${sym}`;
      const got = await this.list(key);
      if (got.events) return Object.assign({key}, got);
      await this.sleep(500);
    }
    return {key: null, events: null};
  },
  // Background harvest of many companies; progress in window.adHarvest, so the 45 s
  // script limit never cuts it short. rows: [[ourTicker, fiscalSymbol, [prefixes]], ...]
  // Save the result with  adFx.button('fiscal_harvest_<date>.json', JSON.stringify(adHarvest.out))
  harvest(rows, gapMs = 900) {
    const st = window.adHarvest = {total: rows.length, done: 0, out: {}, missing: [], running: true};
    (async () => {
      for (const [t, sym, prefixes] of rows) {
        try {
          const got = await this.resolve(sym, prefixes);
          if (got.events) st.out[t] = {key: got.key, events: got.events};
          else st.missing.push(t);
        } catch (e) { st.missing.push(t + ' !' + String(e).slice(0, 60)); }
        st.done++;
        await this.sleep(gapMs);
      }
      st.running = false;
    })();
    return st.total;
  },
  // Record the app's own event-detail answers.
  arm() {
    if (window.adCap) return 'armed';
    window.adCap = {};
    const of = window.fetch;
    window.fetch = async function (...a) {
      const res = await of.apply(this, a);
      try {
        const u = typeof a[0] === 'string' ? a[0] : a[0].url;
        const m = /quartr-events\/(\d+)\/detail/.exec(u);
        if (m) res.clone().json().then(j => { window.adCap[m[1]] = j; }).catch(() => {});
      } catch (e) {}
      return res;
    };
    return 'armed';
  },
  // Open event <id> through the sidebar (so the app asks for its detail) and return
  // the file links plus the transcript as plain text.
  async detail(id, waitMs = 25000) {
    this.arm();
    id = String(id);
    if (!window.adCap[id]) {
      const links = [...document.querySelectorAll('a#ph-company__transcripts-sidebar-item')];
      const mine = links.find(a => a.getAttribute('href').replace(/\/$/, '').endsWith('/' + id));
      if (!mine) return {error: 'event not in this page sidebar'};
      if (mine.dataset.active === 'true') { const other = links.find(a => a !== mine); other.click(); await this.sleep(2500); }
      mine.click();
      const t0 = Date.now();
      while (!window.adCap[id] && Date.now() - t0 < waitMs) await this.sleep(500);
    }
    const j = window.adCap[id];
    if (!j) return {error: 'no detail answer within the wait'};
    const q = (j.event && j.event.quartr) || {};
    const urls = x => (x || []).map(o => o && o.url).filter(Boolean);
    const stamp = s => { s = Math.floor(s || 0); return [Math.floor(s / 3600), Math.floor(s % 3600 / 60), s % 60].map(n => String(n).padStart(2, '0')).join(':'); };
    const text = (j.transcript || []).map(b => `[${stamp(b.start)}] ${b.speaker || 'Speaker'}\n${b.text}`).join('\n\n');
    return {id, date: j.event.reportDate, label: j.event.label, source: j.transcriptSource,
            slides: urls(q.allSlides).length ? urls(q.allSlides) : urls([q.slides]),
            reports: urls(q.allReports).length ? urls(q.allReports) : urls([q.report]),
            audio: q.audio && q.audio.url, blocks: (j.transcript || []).length, chars: text.length, text};
  },
  // A file is saved by a real click on this button: Chrome allows one scripted
  // download per site and silently drops the rest.
  button(name, text) {
    document.getElementById('ad-save')?.remove();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], {type: 'text/plain'}));
    a.download = name; a.id = 'ad-save'; a.textContent = 'SAVE ' + name;
    a.style.cssText = 'position:fixed;top:60px;right:30px;z-index:99999;padding:14px 20px;background:#1f7a3f;color:#fff;font:bold 16px sans-serif;border-radius:8px';
    document.body.appendChild(a);
    const r = a.getBoundingClientRect();
    return {x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)};
  },
};
'adFx ready';
