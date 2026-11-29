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

Run from the repo root:  python3 scripts/photo_check.py   (takes about 15-20 minutes; it goes gently)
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


def check(p):
    u = ('https://en.wikipedia.org/w/api.php?action=query&format=json&generator=geosearch'
         f'&ggscoord={p["lat"]}|{p["lng"]}&ggsradius=250&ggslimit=15'
         '&prop=pageimages|coordinates&piprop=thumbnail|name&pithumbsize=900&pilicense=free')
    r = get(u)
    pages = (r.get('query') or {}).get('pages') or {}
    # the app walks the pages in the order JavaScript gives them: page ids, smallest first
    pages = [pages[k] for k in sorted(pages, key=int)]
    pages = [x for x in pages if x.get('thumbnail') and x.get('pageimage')]
    pw = words(p['name'])
    biz = all(c in BIZ for c in p['cats'])
    best, score = None, 0
    for x in pages:
        tw = words(x['title'])
        hit = len([w for w in pw if w in tw])
        s = 1 if pw and hit == len(pw) and len(tw) <= len(pw) + 1 else 0
        if biz and norm(x['title']) != norm(p['name']):
            s = 0
        if s > score:
            score, best = s, x
    if not best:
        return None
    m = get('https://commons.wikimedia.org/w/api.php?action=query&format=json&prop=imageinfo'
            '&iiprop=extmetadata|url&iiurlwidth=400&titles=File:' + urllib.parse.quote(best['pageimage']))
    ii = (list(m['query']['pages'].values())[0].get('imageinfo') or [{}])[0]
    md = ii.get('extmetadata') or {}
    co = (best.get('coordinates') or [{}])[0]
    d = round(dist(p['lat'], p['lng'], co['lat'], co['lon'])) if co.get('lat') is not None else None
    return {
        'id': p['id'],
        'title': best['title'],
        'url': 'https://en.wikipedia.org/wiki/' + urllib.parse.quote(best['title'].replace(' ', '_')),
        'dist': d,
        'thumb': ii.get('thumburl') or best['thumbnail']['source'],
        'src': best['thumbnail']['source'],
        'by': strip((md.get('Artist') or {}).get('value'))[:60] or 'Unknown',
        'lic': strip((md.get('LicenseShortName') or {}).get('value')) or 'free licence',
        'page': ii.get('descriptionurl') or '',
    }


def main():
    places = json.load(open('places.json', encoding='utf-8'))
    block = photo_block()
    todo = [p for p in places if p.get('lat') is not None and 'Blue Plaques' not in p['cats'] and p['id'] not in block]
    print(f'{len(places)} places, {len(todo)} to search (blue plaques, no-pin and blocked ones skipped)')
    out, failed = [], []
    for i, p in enumerate(todo, 1):
        try:
            r = check(p)
            if r:
                out.append(r)
        except Exception as e:  # noqa: BLE001
            failed.append(p['id'])
            print(f'  failed {p["id"]} {p["name"]}: {e}', file=sys.stderr)
        if i % 50 == 0:
            print(f'  {i}/{len(todo)} searched, {len(out)} photos so far', flush=True)
    out.sort(key=lambda x: x['id'])
    meta = {'made': time.strftime('%Y-%m-%d'), 'searched': len(todo), 'photos': len(out), 'failed': failed}
    with open('photo-check.json', 'w', encoding='utf-8') as f:
        json.dump({'meta': meta, 'photos': out}, f, ensure_ascii=False, indent=0)
    print(f'done: {len(out)} places have a photo; {len(failed)} searches failed {failed}')


if __name__ == '__main__':
    main()
