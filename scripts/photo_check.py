#!/usr/bin/env python3
"""Photo check: run the app's own Wikipedia photo search for every place, and save what it finds.

It follows exactly the same rules as loadPhoto() in index.html, so the check sheet (photo-check.html)
shows the same photo the app shows:
  - Wikipedia geosearch, 250 m radius, 15 results, free-licence lead images only
  - every word of the place's name must be in the article title, and not much else
  - restaurants, pubs, bars, shops etc. (BIZ) need the article title to be the place's own name
  - blue plaques, places with no pin, and PHOTO_BLOCK are skipped
For each match it records the article, the distance from the pin, a 400 px thumbnail for the sheet,
the 900 px photo the app uses, and the photographer and licence from Wikimedia Commons.

To be gentle on Wikipedia it doesn't search once per place like the app does. It searches the map square by
square, then applies the app's rules here (the 15 nearest articles within 250 m, the name rules, BIZ), and
fetches photos and credits 50 at a time. Same answers, a few hundred requests instead of thousands.

Run from the repo root:  python3 scripts/photo_check.py   (it pauses between requests, so allow 15-30 minutes)
Writes photo-check.json.
"""
import json, math, re, sys, time, urllib.parse, urllib.request

UA = 'ExploreLondonPhotoCheck/1.0 (https://explorelondon.allblacktaxis.co.uk; photo check script)'
PAUSE = 0.4   # seconds between requests
BIZ = ['Restaurants', 'Pubs', 'Bars & Nightlife', 'Food Shops', 'Shopping', 'Games & Activities', 'Spas & Wellness', 'Markets & Food Halls', 'Theatre & Shows', 'Sport', 'Car hire']
STOPWORDS = {'the', 'and', 'london', 'ye', 'olde', 'pub', 'bar', 'restaurant', 'museum'}


def photo_block():
    """read PHOTO_BLOCK straight out of index.html, so the two never drift apart"""
    m = re.search(r'const PHOTO_BLOCK = new Set\(\[([^\]]*)\]\)', open('index.html', encoding='utf-8').read())
    return {int(x) for x in re.findall(r'\d+', m.group(1))} if m else set()


def get(url, tries=8):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception as e:  # noqa: BLE001
            if i == tries - 1:
                raise
            # "too many requests": wait as long as Wikipedia asks, then a bit more each time
            wait = int(getattr(e, 'headers', {}).get('retry-after') or 0) if getattr(e, 'headers', None) else 0
            time.sleep(max(wait, 5 * (i + 1)))
        finally:
            time.sleep(PAUSE)


def words(s):
    s = re.sub(r'[^a-z0-9 ]', ' ', s.lower())
    return [w for w in re.split(r'\s+', s) if len(w) > 2 and w not in STOPWORDS]


def norm(t):
    t = re.sub(r'\s*\([^)]*\)\s*', ' ', t.lower())
    t = re.sub(r'^the ', '', t)
    return re.sub(r'[^a-z0-9]+', ' ', t).strip()


def dist(a, b, c, d):
    R = math.radians
    x, y = R(c - a), R(d - b)
    h = math.sin(x / 2) ** 2 + math.cos(R(a)) * math.cos(R(c)) * math.sin(y / 2) ** 2
    return 6371000 * 2 * math.asin(math.sqrt(h))


def strip(h):
    return re.sub(r'<[^>]+>', '', h or '').strip()


def nearby_pages(places):
    """Every geotagged Wikipedia article within 250 m of every place, with as few requests as possible:
    one geosearch per map square (up to 500 articles each), and squares that come back full are split into four."""
    pages = {}
    def cover(lat0, lat1, lng0, lng1, ps, depth=0):
        if not ps:
            return
        clat, clng = (lat0 + lat1) / 2, (lng0 + lng1) / 2
        r = max(dist(clat, clng, p['lat'], p['lng']) for p in ps) + 260
        if len(ps) == 1 or r <= 300:
            r = max(r, 260)
        r = min(int(r) + 1, 10000)
        res = get('https://en.wikipedia.org/w/api.php?action=query&format=json&list=geosearch'
                  f'&gscoord={clat}|{clng}&gsradius={r}&gslimit=500')
        found = (res.get('query') or {}).get('geosearch') or []
        if len(found) >= 500 and len(ps) > 1 and depth < 12:
            mlat, mlng = clat, clng
            for a, b, c, d in ((lat0, mlat, lng0, mlng), (lat0, mlat, mlng, lng1), (mlat, lat1, lng0, mlng), (mlat, lat1, mlng, lng1)):
                cover(a, b, c, d, [p for p in ps if a <= p['lat'] <= b and c <= p['lng'] <= d and not any(p is q for q in done)], depth + 1)
                done.extend(p for p in ps if a <= p['lat'] <= b and c <= p['lng'] <= d)
            return
        if len(found) >= 500:
            print(f'  warning: still 500+ articles around {clat:.5f},{clng:.5f}', file=sys.stderr)
        for g in found:
            pages[g['pageid']] = g
    done = []
    # 0.01 degree squares (about 1.1 km by 0.7 km)
    cells = {}
    for p in places:
        cells.setdefault((math.floor(p['lat'] * 100), math.floor(p['lng'] * 100)), []).append(p)
    print(f'  {len(cells)} map squares to search', flush=True)
    for i, ((a, b), ps) in enumerate(sorted(cells.items()), 1):
        done.clear()
        cover(a / 100, (a + 1) / 100, b / 100, (b + 1) / 100, ps)
        if i % 25 == 0:
            print(f'  {i}/{len(cells)} squares searched, {len(pages)} articles', flush=True)
    return list(pages.values())


def candidates(p, pages):
    """the same choice loadPhoto() makes, apart from needing the photo: the 15 nearest articles within 250 m,
    taken in page-id order, keeping those whose title passes the name rules"""
    near = sorted(((dist(p['lat'], p['lng'], g['lat'], g['lon']), g) for g in pages), key=lambda x: x[0])
    near = [x for x in near if x[0] <= 250][:15]
    pw = words(p['name'])
    biz = all(c in BIZ for c in p['cats'])
    out = []
    for d, g in sorted(near, key=lambda x: x[1]['pageid']):
        tw = words(g['title'])
        hit = len([w for w in pw if w in tw])
        ok = bool(pw) and hit == len(pw) and len(tw) <= len(pw) + 1
        if biz and norm(g['title']) != norm(p['name']):
            ok = False
        if ok:
            out.append((round(d), g))
    return out


def batched(xs, n=50):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def main():
    places = json.load(open('places.json', encoding='utf-8'))
    block = photo_block()
    todo = [p for p in places if p.get('lat') is not None and 'Blue Plaques' not in p['cats'] and p['id'] not in block]
    print(f'{len(places)} places, {len(todo)} to check (blue plaques, no-pin and blocked ones skipped)', flush=True)
    pages = nearby_pages(todo)
    cand = {p['id']: candidates(p, pages) for p in todo}
    # the lead photo (free licence only, 900 px), for every article that could be a match
    ids = sorted({g['pageid'] for c in cand.values() for _, g in c})
    thumbs = {}
    for chunk in batched(ids):
        r = get('https://en.wikipedia.org/w/api.php?action=query&format=json&prop=pageimages&piprop=thumbnail|name'
                '&pithumbsize=900&pilicense=free&pilimit=50&pageids=' + '|'.join(map(str, chunk)))
        for pg in ((r.get('query') or {}).get('pages') or {}).values():
            if pg.get('thumbnail') and pg.get('pageimage'):
                thumbs[pg['pageid']] = pg
    picks = {}
    for p in todo:
        for d, g in cand[p['id']]:          # already in page-id order, like the app
            if g['pageid'] in thumbs:
                picks[p['id']] = (d, thumbs[g['pageid']])
                break
    # photographer, licence and the 400 px thumbnail, from Wikimedia Commons
    files = sorted({pg['pageimage'] for _, pg in picks.values()})
    info = {}
    for chunk in batched(files):
        r = get('https://commons.wikimedia.org/w/api.php?action=query&format=json&prop=imageinfo&iiprop=extmetadata|url'
                '&iiurlwidth=400&titles=' + urllib.parse.quote('|'.join('File:' + f for f in chunk)))
        q = r.get('query') or {}
        back = {x['to']: x['from'] for x in q.get('normalized', [])}
        for pg in (q.get('pages') or {}).values():
            name = back.get(pg['title'], pg['title'])[5:]
            info[name] = (pg.get('imageinfo') or [{}])[0]
        # local files (on Wikipedia, not Commons) are looked up there instead
    missing = [f for f in files if not info.get(f)]
    for chunk in batched(missing):
        r = get('https://en.wikipedia.org/w/api.php?action=query&format=json&prop=imageinfo&iiprop=extmetadata|url'
                '&iiurlwidth=400&titles=' + urllib.parse.quote('|'.join('File:' + f for f in chunk)))
        q = r.get('query') or {}
        back = {x['to']: x['from'] for x in q.get('normalized', [])}
        for pg in (q.get('pages') or {}).values():
            info[back.get(pg['title'], pg['title'])[5:]] = (pg.get('imageinfo') or [{}])[0]
    out = []
    for pid, (d, pg) in sorted(picks.items()):
        ii = info.get(pg['pageimage']) or {}
        md = ii.get('extmetadata') or {}
        out.append({
            'id': pid, 'title': pg['title'],
            'url': 'https://en.wikipedia.org/wiki/' + urllib.parse.quote(pg['title'].replace(' ', '_')),
            'dist': d,
            'thumb': ii.get('thumburl') or pg['thumbnail']['source'],
            'src': pg['thumbnail']['source'],
            'by': strip((md.get('Artist') or {}).get('value'))[:60] or 'Unknown',
            'lic': strip((md.get('LicenseShortName') or {}).get('value')) or 'free licence',
            'page': ii.get('descriptionurl') or '',
        })
    meta = {'made': time.strftime('%Y-%m-%d'), 'checked': len(todo), 'photos': len(out)}
    with open('photo-check.json', 'w', encoding='utf-8') as f:
        json.dump({'meta': meta, 'photos': out}, f, ensure_ascii=False, indent=0)
    print(f'done: {len(out)} places have a photo to check')


if __name__ == '__main__':
    main()
