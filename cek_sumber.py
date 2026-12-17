#!/usr/bin/env python3
"""Diagnostik: sumber 'tekanan beli/jual' XAUUSD mana yang bisa dibaca dari server GitHub. Hanya mencetak status + cuplikan."""
import json, re, urllib.request
UA = 'Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36'
def get(name, url, data=None, headers=None):
    h = {'User-Agent': UA, 'Accept': '*/*'}; h.update(headers or {})
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h, method='POST' if data else 'GET'), timeout=20)
        body = r.read().decode('utf-8', 'replace'); st = r.status
    except urllib.error.HTTPError as e:
        st = e.code; body = e.read().decode('utf-8', 'replace') if hasattr(e, 'read') else ''
    except Exception as e:
        print('== %s -> ERROR %s' % (name, type(e).__name__)); return
    snip = re.sub(r'\s+', ' ', re.sub(r'<script[\s\S]*?</script>|<style[\s\S]*?</style>', ' ', body))[:260]
    print('== %s -> HTTP %s, %d byte\n   %s' % (name, st, len(body), snip)); return body
tv = json.dumps({'symbols': {'tickers': ['OANDA:XAUUSD']}, 'columns': ['Recommend.All', 'Recommend.All|5', 'Recommend.All|15', 'Recommend.All|60', 'Recommend.MA', 'Recommend.Other', 'RSI', 'close']}).encode()
get('TradingView scanner (rating teknikal)', 'https://scanner.tradingview.com/forex/scan', tv, {'Content-Type': 'application/json'})
b = get('Myfxbook outlook XAUUSD', 'https://www.myfxbook.com/community/outlook/XAUUSD')
if b:
    m = re.findall(r'(\d{1,3})\s*%', b)[:12]; print('   persen yang ditemukan:', m)
get('FXSSI current ratio (API)', 'https://c.fxssi.com/api/current-ratio?filter=XAUUSD&rand=1', None, {'Referer': 'https://fxssi.com/tools/current-ratio'})
get('FXSSI halaman', 'https://fxssi.com/tools/current-ratio?filter=XAUUSD')
get('Investing.com teknikal', 'https://www.investing.com/currencies/xau-usd-technical')
get('Dukascopy sentimen', 'https://www.dukascopy.com/swiss/english/marketwatch/sentiment/')
get('Finviz forex', 'https://finviz.com/forex.ashx')
import sys
if '--fxssi' in sys.argv:
    b = get('FXSSI penuh', 'https://c.fxssi.com/api/current-ratio?filter=XAUUSD&rand=1', None, {'Referer': 'https://fxssi.com/tools/current-ratio'})
    try:
        print('FULL', json.dumps(json.loads(b))[:3500])
    except Exception as e:
        print('parse gagal', e)
