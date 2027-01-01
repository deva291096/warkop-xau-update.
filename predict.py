#!/usr/bin/env python3
"""Warkop XAU Signal - server prediksi High News (XAU/USD). Dijalankan GitHub Actions tiap ~5 menit.

Alur: pindai kalender (hanya USD High) -> kumpulkan judul berita -> hitung rumus -> (bila kunci AI ada) minta AI
menimbang ulang dengan permintaan SINGKAT -> gabungkan -> tulis prediksi.json yang dibaca semua HP.
Jadwal: tiap 3 jam; H-1 tiap 2 jam; <=10 menit sebelum rilis = penentuan akhir (sekali).
Kunci AI HANYA dari environment GEMINI_API_KEY (GitHub Secret), tidak pernah ditulis ke file / log."""
import json, math, os, re, sys, time, html, urllib.parse, urllib.request, xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

OUT = os.environ.get('PRED_OUT', 'prediksi.json')
UA = 'Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36'
H = 3600
FINAL_SEC = 600          # jendela penentuan akhir (cron GitHub bisa telat beberapa menit)
AI_HORIZON = 72 * H
KEEP_AFTER = 1800

def clamp(x, a, b): return a if x < a else b if x > b else x

# ───────────── jaringan (diganti saat tes) ─────────────
def http(url, headers=None, data=None, timeout=20):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method='POST' if data is not None else 'GET')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        try: return e.code, e.read().decode('utf-8', 'replace')
        except Exception: return e.code, ''
    except Exception:
        return 0, ''

# ───────────── kalender ─────────────
def parse_calendar(js):
    out = []
    for e in js if isinstance(js, list) else []:
        try:
            t = int(parsedate_iso(e['date']))
        except Exception:
            continue
        out.append({'title': str(e.get('title') or '?'), 'country': str(e.get('country') or '?').upper(), 'impact': e.get('impact') or 'Low',
                    't': t, 'forecast': str(e.get('forecast') or ''), 'previous': str(e.get('previous') or '')})
    return out

def parsedate_iso(s):
    from datetime import datetime
    return datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp()

def calendar():
    ev, ok = [], False
    for name in ('thisweek', 'nextweek'):
        for host in ('nfs.faireconomy.media', 'cdn-nfs.faireconomy.media'):
            st, tx = http('https://%s/ff_calendar_%s.json' % (host, name), {'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'}, None, 15)
            if st == 200:
                try: ev += parse_calendar(json.loads(tx)); ok = ok or name == 'thisweek'; break
                except Exception: pass
            if st == 429: break
    seen, out = set(), []
    for e in ev:
        if e['country'] != 'USD' or e['impact'] != 'High': continue
        k = (e['t'], e['title'])
        if k in seen: continue
        seen.add(k); out.append(e)
    out.sort(key=lambda e: e['t'])
    return out, ok

def groups_of(ev, now):
    gs = []
    for e in ev:
        if not (now - KEEP_AFTER < e['t'] < now + 7 * 86400): continue
        if gs and e['t'] - gs[-1]['t'] <= 1800: gs[-1]['ev'].append(e)
        else: gs.append({'key': str(e['t']), 't': e['t'], 'ev': [e]})
    return gs

title_of = lambda g: ' + '.join(e['title'] for e in g['ev'])

# ───────────── judul berita ─────────────
def clean(s): return re.sub(r'<[^>]+>', '', html.unescape(s or '')).strip()

def parse_rss(xml_text):
    out = []
    try: root = ET.fromstring(xml_text)
    except Exception: return out
    for it in root.iter('item'):
        t = it.findtext('title') or ''
        if not t: continue
        txt, src = clean(t), ''
        i = txt.rfind(' - ')
        if i > 20: src, txt = txt[i + 3:], txt[:i]
        try: ts = int(parsedate_to_ts(it.findtext('pubDate') or ''))
        except Exception: ts = 0
        out.append({'t': ts, 'txt': txt, 'src': src})
        if len(out) >= 20: break
    return out

def parsedate_to_ts(s): return parsedate_to_datetime(s).timestamp()

def short_name(title):
    t = title.lower()
    for rx, nm in ((r'non-?farm|payroll', 'Non-Farm Payrolls'), (r'\bcpi\b', 'US CPI inflation'), (r'\bppi\b', 'US PPI'), (r'\bpce\b', 'PCE inflation'),
                   (r'fomc|federal funds|interest rate', 'Fed interest rate decision'), (r'gdp', 'US GDP'), (r'unemployment|jobless', 'US jobless claims'),
                   (r'retail', 'US retail sales'), (r'powell|speak', 'Powell speech')):
        if re.search(rx, t): return nm
    return re.sub(r'[^\w\s.-]', ' ', title).strip()

_cache = {}
def cached(key, ttl, fn):
    c = _cache.get(key)
    if c and time.time() - c[0] < ttl: return c[1]
    try: v = fn()
    except Exception: v = (c[1] if c else [])
    _cache[key] = (time.time(), v); return v

def rss_q(q):
    def f():
        st, tx = http('https://news.google.com/rss/search?q=' + urllib.parse.quote(q) + '&hl=en-US&gl=US&ceid=US:en', {'User-Agent': UA}, None, 15)
        return parse_rss(tx) if st == 200 else []
    return cached('rss|' + q, 1200, f)

def reddit_q(sub):
    def f():
        st, tx = http('https://www.reddit.com/r/%s/new.json?limit=20&raw_json=1' % sub, {'User-Agent': UA}, None, 12)
        if st != 200: return []
        ch = ((json.loads(tx).get('data') or {}).get('children')) or []
        return [{'t': int(d.get('created_utc') or 0), 'txt': str(d['title']), 'src': 'r/' + sub} for d in (c.get('data') or {} for c in ch)
                if d.get('title') and re.search(r'gold|xau|fed|dollar|usd|nfp|payroll|cpi|inflation|rate|jobs|powell', d['title'], re.I)]
    return cached('rd|' + sub, 1200, f)

def headlines(g):
    items = rss_q('gold price XAUUSD when:1d') + rss_q('"%s" gold when:2d' % short_name(g['ev'][0]['title'])) + reddit_q('Gold') + reddit_q('Forex')
    seen, out = set(), []
    for h in items:
        k = re.sub(r'[^a-z0-9]', '', h['txt'].lower())[:40]
        if not k or k in seen: continue
        seen.add(k); out.append(h)
    out.sort(key=lambda h: -h['t'])
    return out[:14]

# ───────────── rumus ─────────────
BULL = ['rate cut', 'rate cuts', 'dovish', 'weaker dollar', 'weak dollar', 'dollar falls', 'dollar slips', 'dollar drops', 'dollar slides', 'dollar weakens', 'safe-haven', 'safe haven',
        'haven demand', 'gold rises', 'gold climbs', 'gold jumps', 'gold surges', 'gold rallies', 'gold gains', 'gold higher', 'gold advances', 'gold extends gains', 'record high', 'geopolitical',
        'escalat', 'central bank buying', 'weak jobs', 'jobs miss', 'unemployment rises', 'inflation cools', 'cooling inflation', 'yields fall', 'yields drop', 'yields slip', 'recession fear', 'rate-cut bets', 'rate cut bets']
BEAR = ['rate hike', 'hawkish', 'stronger dollar', 'strong dollar', 'dollar rises', 'dollar gains', 'dollar jumps', 'dollar surges', 'dollar strengthens', 'gold falls', 'gold drops', 'gold slips',
        'gold slides', 'gold lower', 'gold retreats', 'gold tumbles', 'gold declines', 'gold eases', 'yields rise', 'yields jump', 'yields climb', 'strong jobs', 'jobs beat', 'hot inflation', 'inflation rises',
        'inflation hotter', 'higher for longer', 'ceasefire', 'profit-taking', 'profit taking', 'bets fade']
BIGSPIKE = re.compile(r'payroll|non-?farm|nfp|cpi|ppi|pce|fomc|interest rate|federal funds|powell|gdp|retail|unemployment|jobless', re.I)

def sentiment(hl, now):
    s = n = 0
    for h in hl:
        txt = h['txt'].lower()
        sc = clamp(sum(k in txt for k in BULL) - sum(k in txt for k in BEAR), -2, 2)
        if not sc: continue
        age = max(0, now - h['t']) / H if h['t'] else 12
        s += sc / (1 + age / 12); n += 1
    return math.tanh(s / 3), n

def num(x):
    m = re.search(r'-?\d+(\.\d+)?', str(x or '').replace(',', ''))
    if not m: return float('nan')
    v = float(m.group(0)); sx = str(x)
    if re.search('k', sx, re.I): v *= 1e3
    elif re.search('m', sx, re.I): v *= 1e6
    elif re.search('b', sx, re.I): v *= 1e9
    return v

def expectation(e):
    f, p = num(e.get('forecast')), num(e.get('previous'))
    if math.isnan(f) or math.isnan(p): return 0.0
    rel = (f - p) / max(abs(p), abs(f), 1e-9)
    if abs(rel) < 0.005: return 0.0
    mag = min(1, abs(rel) * 4 + 0.25) * 0.6; t = e['title'].lower()
    if re.search(r'unemployment|jobless|claims', t): d = 1 if f > p else -1
    elif re.search(r'interest rate|fed funds|federal funds', t): d = 1 if f < p else -1
    else: d = -1 if f > p else 1
    return d * mag

def formula(g, hl, now):
    sh, n = sentiment(hl, now); ex = sum(expectation(e) for e in g['ev']) / len(g['ev'])
    score = 0.6 * sh + 0.4 * ex if n > 0 else ex
    arah = 'BUY' if score >= 0 else 'SELL'; conf = round(clamp(30 + abs(score) * 60, 30, 72)); spike = 'TIDAK'
    if abs(score) < 0.25: spike = 'DUA_ARAH'
    elif BIGSPIKE.search(title_of(g)): spike = 'TURUN' if arah == 'BUY' else 'NAIK'
    parts = []
    if n: parts.append('%d judul berita bersentimen %s' % (n, 'mendukung emas naik' if sh > 0.1 else 'menekan emas' if sh < -0.1 else 'campur'))
    else: parts.append('berita terbaru belum cukup jelas')
    if abs(ex) > 0.01: parts.append('ekspektasi data ' + ('condong melemahkan dolar' if ex > 0 else 'condong menguatkan dolar'))
    return {'arah': arah, 'conf': conf, 'spike': spike, 'score': score, 'reason': 'Hitungan berita: ' + '; '.join(parts) + '.'}

# ───────────── AI (permintaan singkat) ─────────────
ROUTES = [('g', 'gemini-3.5-flash-lite'), ('g', 'gemini-3.1-flash-lite'), ('g', 'gemini-3.5-flash')]   # model lama (2.5) sudah ditutup untuk kunci baru
def route_url(r):
    return ('https://generativelanguage.googleapis.com/v1beta/models/' if r[0] == 'g' else 'https://aiplatform.googleapis.com/v1/publishers/google/models/') + r[1] + ':generateContent'

def wib(t):
    t = time.gmtime(t + 7 * H); return '%02d:%02d' % (t.tm_hour, t.tm_min)

def make_prompt(g, f, hl, rec, final):
    ev = '; '.join(e['title'] + (' (fc %s, prev %s)' % (e['forecast'] or '-', e['previous'] or '-') if e['forecast'] or e['previous'] else '') for e in g['ev'][:3])
    lines = '\n'.join('%d. %s' % (i + 1, h['txt'][:90]) for i, h in enumerate(hl[:8]))
    prev = (' Prediksi sebelumnya: %s.' % rec['res']['arah']) if rec and rec.get('res') else ''
    return ('Analis emas XAU/USD. Berita USD high-impact rilis %s WIB: %s.\nRumus awal: %s (%d%%).%s%s\n%s'
            'Prediksi arah XAU/USD setelah rilis. Jawab HANYA JSON: {"arah":"BUY|SELL","yakin":0-100,"spike":"NAIK|TURUN|DUA_ARAH|TIDAK","alasan":"maks 25 kata, Indonesia santai"}'
            % (wib(g['t']), ev, f['arah'], f['conf'], prev, ' Ini penentuan AKHIR sebelum rilis.' if final else '',
               ('Judul terbaru:\n' + lines + '\n') if lines else 'Judul terbaru: (tidak ada)\n'))

def parse_ai(text):
    s = re.sub(r'^```(?:json)?', '', str(text or '').strip(), flags=re.I); s = re.sub(r'```$', '', s).strip()
    a, b = s.find('{'), s.rfind('}')
    if a < 0 or b <= a: return None
    try: j = json.loads(s[a:b + 1])
    except Exception: return None
    arah = str(j.get('arah', '')).upper()
    if arah not in ('BUY', 'SELL'): return None
    try: y = clamp(round(float(j.get('yakin'))), 0, 100)
    except Exception: return None
    sp = re.sub(r'[\s-]', '_', str(j.get('spike') or 'TIDAK').upper())
    if sp not in ('NAIK', 'TURUN', 'DUA_ARAH', 'TIDAK'): sp = 'TIDAK'
    return {'arah': arah, 'yakin': int(y), 'spike': sp, 'alasan': re.sub(r'\s+', ' ', str(j.get('alasan') or '')).strip()[:240]}

class AI:
    down_until = 0; route = 0; status = ''

def ask_ai(text, now):
    key = os.environ.get('GEMINI_API_KEY', '').strip()
    if not key: AI.status = 'tanpa kunci'; return None
    body = json.dumps({'contents': [{'role': 'user', 'parts': [{'text': text}]}], 'generationConfig': {'temperature': 0.2, 'maxOutputTokens': 1024, 'responseMimeType': 'application/json'}}).encode()
    hdr = {'Content-Type': 'application/json', 'x-goog-api-key': key}
    for i in [AI.route] + [x for x in range(len(ROUTES)) if x != AI.route]:
        st, tx = http(route_url(ROUTES[i]), hdr, body, 30)
        if st == 429: AI.down_until = now + 30 * 60; AI.status = '429'; return None
        if st != 200: AI.status = 'HTTP %s' % st; continue
        try:
            parts = json.loads(tx)['candidates'][0]['content']['parts']
            out = parse_ai(''.join(p.get('text', '') for p in parts))
        except Exception: out = None
        if out: AI.route = i; AI.status = 'ok'; return out
    return None

def blend(f, ai):
    fs = (1 if f['arah'] == 'BUY' else -1) * f['conf'] / 100; a = (1 if ai['arah'] == 'BUY' else -1) * ai['yakin'] / 100
    c = 0.65 * a + 0.35 * fs; arah = 'BUY' if c >= 0 else 'SELL'
    conf = round(clamp(min(1, abs(c)) ** 0.75 * 100, 35, 92)); reason = ai['alasan'] or f['reason']; spike = ai['spike'] if ai['spike'] != 'TIDAK' else f['spike']
    if ai['arah'] != f['arah']:
        conf = max(35, conf - 10); reason += ' (Catatan: hitungan berita berbeda arah, jadi keyakinan diturunkan.)'
        if spike == 'TIDAK': spike = 'DUA_ARAH'
    return {'arah': arah, 'conf': conf, 'spike': spike, 'reason': reason, 'mode': 'ai'}

# ───────────── satu putaran ─────────────
def run_group(g, now, final, state):
    hl = headlines(g); f = formula(g, hl, now); rec = state.get(g['key']); res = None
    if os.environ.get('GEMINI_API_KEY') and g['t'] - now <= AI_HORIZON and (final or now >= AI.down_until):
        ai = ask_ai(make_prompt(g, f, hl, rec, final), now)
        if ai: res = blend(f, ai)
        elif not final: AI.down_until = max(AI.down_until, now + 20 * 60)
    if not res: res = {'arah': f['arah'], 'conf': f['conf'], 'spike': f['spike'], 'reason': f['reason'], 'mode': 'rumus'}
    res['ts'] = now; res['final'] = bool(final)
    if final and rec and rec.get('res') and rec['res']['arah'] != res['arah']: res['changed'] = rec['res']['arah']
    state[g['key']] = {'t': g['t'], 'final': bool(final), 'res': res}

def cot_gold():
    """CFTC Commitment of Traders emas (COMEX, kode 088691), posisi Managed Money. Data mingguan, gratis, tanpa kunci.
    Gagal / format berubah -> None (berkas lama dipertahankan). Ditampilkan sebagai konteks saja, tidak mengubah hitungan prediksi."""
    url = 'https://publicreporting.cftc.gov/resource/72hh-3qpy.json?cftc_contract_market_code=088691&$order=report_date_as_yyyy_mm_dd%20DESC&$limit=2'
    try:
        st, tx = http(url, {'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'}, None, 15)
        if st != 200: return None
        rows = json.loads(tx)
        net = lambda r: int(float(r['m_money_positions_long_all'])) - int(float(r['m_money_positions_short_all']))
        a = rows[0]; n0 = net(a); n1 = net(rows[1]) if len(rows) > 1 else None
        chg = (n0 - n1) if n1 is not None else None
        bias = 'Netral' if not chg else ('Bullish' if chg > 0 else 'Bearish')
        return {'date': str(a['report_date_as_yyyy_mm_dd'])[:10], 'long': int(float(a['m_money_positions_long_all'])), 'short': int(float(a['m_money_positions_short_all'])),
                'net': n0, 'chg': chg, 'bias': bias}
    except Exception:
        return None

def due(g, rec, now):
    dt = g['t'] - now
    if dt <= 0: return None
    if dt <= FINAL_SEC: return None if rec and rec.get('final') else 'final'
    if not rec or not rec.get('res'): return 'norm'
    return 'norm' if now - rec['res']['ts'] >= (2 * H if dt <= 86400 else 3 * H) else None

def build_output(gs, state):
    outg = []
    for g in gs:
        rec = state.get(g['key'])
        outg.append({'key': g['key'], 't': g['t'], 'titles': title_of(g),
                     'events': [{'title': e['title'], 'forecast': e['forecast'], 'previous': e['previous']} for e in g['ev']],
                     'res': rec['res'] if rec else None})
    return outg

def cek_ai():
    """Uji kunci AI (manual lewat workflow 'cek-ai'): permintaan sangat kecil, hanya status yang dicetak (kunci tidak pernah dicetak)."""
    key = os.environ.get('GEMINI_API_KEY', '').strip()
    if not key: print('HASIL: GEMINI_API_KEY belum diisi di Secrets'); return 1
    print('panjang kunci: %d, awalan: %s...' % (len(key), key[:3]))
    body = json.dumps({'contents': [{'role': 'user', 'parts': [{'text': 'Jawab HANYA JSON: {"arah":"BUY","yakin":50,"spike":"TIDAK","alasan":"tes"}'}]}], 'generationConfig': {'maxOutputTokens': 256, 'responseMimeType': 'application/json'}}).encode()
    st0, tx0 = http('https://generativelanguage.googleapis.com/v1beta/models?pageSize=100', {'x-goog-api-key': key}, None, 20)
    try: print('model tersedia (HTTP %s): %s' % (st0, ', '.join(m['name'].split('/')[-1] for m in json.loads(tx0).get('models', []) if 'generateContent' in (m.get('supportedGenerationMethods') or []))[:900]))
    except Exception: print('daftar model: HTTP', st0, tx0[:160].replace(key, '***'))
    for r in ROUTES:
        st, tx = http(route_url(r), {'Content-Type': 'application/json', 'x-goog-api-key': key}, body, 30)
        msg = ''
        if st != 200:
            try: msg = (json.loads(tx).get('error') or {}).get('message', '')[:300].replace(key, '***')
            except Exception: msg = tx[:100].replace(key, '***')
        ok_ = False
        if st == 200:
            try: ok_ = parse_ai(''.join(p.get('text', '') for p in json.loads(tx)['candidates'][0]['content']['parts'])) is not None
            except Exception: ok_ = False
        print('rute %s/%s -> HTTP %s %s %s' % (r[0], r[1], st, 'JAWABAN OK' if ok_ else '', msg))
        if ok_: print('HASIL: AI BERFUNGSI lewat rute %s/%s' % r); return 0
    print('HASIL: semua rute gagal (lihat pesan di atas)'); return 2

def main():
    if '--cek-ai' in sys.argv: return cek_ai()
    now = int(time.time())
    try: old = json.load(open(OUT, encoding='utf-8'))
    except Exception: old = {}
    state = {g['key']: {'t': g['t'], 'final': bool(g.get('res') and g['res'].get('final')), 'res': g['res']} for g in old.get('groups', []) if g.get('res')}
    ev, ok = calendar()
    if not ok and not ev:
        print('kalender tidak terbaca; berkas lama dipertahankan'); return 0
    gs = groups_of(ev, now); n = 0
    print('kalender: %d berita USD High (7 hari) -> %d slot; terjauh: %s' % (len(ev), len(gs), time.strftime('%d/%m %H:%M', time.gmtime(ev[-1]['t'])) + ' UTC' if ev else '-'))
    for g in gs:
        if n >= 4: break
        d = due(g, state.get(g['key']), now)
        if d: n += 1; run_group(g, now, d == 'final', state)
    keep = {g['key'] for g in gs}
    state = {k: v for k, v in state.items() if k in keep}
    new = {'v': 1, 'groups': build_output(gs, state)}
    cot = cot_gold() or old.get('cot')                         # COT mingguan; gagal ambil -> pakai yang lama
    if cot: new['cot'] = cot
    if new['groups'] != old.get('groups') or old.get('v') != 1 or new.get('cot') != old.get('cot'):
        new['updated'] = now
        with open(OUT, 'w', encoding='utf-8') as fh: json.dump(new, fh, ensure_ascii=False, indent=1)
        print('prediksi.json diperbarui: %d grup, %d dihitung, AI: %s' % (len(gs), n, AI.status or '-'))
    else:
        print('tidak ada perubahan (%d grup)' % len(gs))
    return 0

if __name__ == '__main__':
    sys.exit(main())
