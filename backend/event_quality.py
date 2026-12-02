"""Local event identity and relevance rules. Raw observations remain append-only."""
import re
import unicodedata
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit

ALIASES = {'BILI': ('bilibili', '哔哩哔哩', 'b站'), '600487.SH': ('亨通光电', 'hengtong optic-electric')}
TRACKING = {'gclid', 'fbclid', 'spm', 'from', 'ref', 'source', 'share_source'}


def plain(value):
    return unicodedata.normalize('NFKC', value).casefold()


def stock_relevance(symbol, company, title, summary):
    text = plain(title + ' ' + summary)
    code = plain(symbol.split('.')[0])
    aliases = {*ALIASES.get(symbol, ()), plain(company)} - {plain(symbol), code, ''}
    if any(name in text for name in aliases if len(name) >= 2):
        return True
    return len(code) >= 3 and bool(re.search(r'(?<![a-z0-9])' + re.escape(code) + r'(?![a-z0-9])', text))


def canonical_url(url):
    parsed = urlsplit(url)
    host = parsed.netloc.casefold().removeprefix('www.')
    query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
             if key.casefold() not in TRACKING and not key.casefold().startswith('utm_')]
    return host + parsed.path.rstrip('/') + '?' + urlencode(sorted(query))


def title_key(title):
    return ''.join(re.findall(r'\w+', plain(title)))


def bigrams(value):
    return {value[index:index+2] for index in range(len(value) - 1)}


def collapse_events(rows):
    """Group visible notices without rewriting old timestamps or event IDs."""
    groups = []
    url_index = {}
    title_index = {}
    for row in rows:
        category = row['category']
        key = title_key(row['title'])
        url = (category, canonical_url(row['url']))
        moment = datetime.fromisoformat(row['published_at'] or row['captured_at'])
        title = (category, key)
        index = url_index.get(url)
        if index is None and len(key) >= 8:
            for earlier in title_index.get(title, []):
                if abs(groups[earlier]['moment'] - moment) <= timedelta(days=3):
                    index = earlier
                    break
        shingles = bigrams(key) if len(key) >= 14 else set()
        if index is None and shingles and category == 'news':
            for earlier, group in enumerate(groups):
                if group['row']['category'] != category or abs(group['moment'] - moment) > timedelta(hours=36):
                    continue
                other = group['bigrams']
                if other and len(shingles & other) / len(shingles | other) >= .86:
                    index = earlier
                    break
        if index is None:
            index = len(groups)
            groups.append({'row': row, 'moment': moment, 'bigrams': shingles, 'items': []})
        url_index[url] = index
        title_index.setdefault(title, []).append(index)
        groups[index]['items'].append(row)

    results = []
    for group in groups:
        items = group['items']
        available = min(max(item['captured_at'], item['published_at'] or item['captured_at']) for item in items)
        source_links = list({(item['source'], item['url']): {'source': item['source'], 'url': item['url'],
                             'observed_at': item['captured_at']} for item in items}.values())
        results.append({**group['row'], 'available_at': available, 'source_links': source_links,
                        'event_ids': [item['id'] for item in items]})
    return results
