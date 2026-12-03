"""Local event identity and relevance rules. Raw observations remain append-only."""
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit

ALIASES = {'BILI': ('bilibili', '哔哩哔哩', 'b站'), '600487.SH': ('亨通光电',)}
# English publishers use several spellings of the same listed company's name.
# A mention of its parent group alone does not identify the listed company.
HENGTONG_NAME = re.compile(r'(?<![a-z0-9])hengtong\s+optic(?:\s*[-‐‑‒–—]\s*|\s+)electric(?![a-z0-9])')
BILI_ATTRIBUTION = re.compile(r'#(?:bilibili|哔哩哔哩|b站)#|\|bilibili(?=\|)|(?:哔哩哔哩|bilibili)客户端下载')
BILI_IDENTIFIER = re.compile(r'哔哩哔哩|b站|(?<![a-z0-9])(?:bili|bilibili)(?![a-z0-9])')
TRACKING = {'gclid', 'fbclid', 'spm', 'from', 'ref', 'source', 'share_source'}


def plain(value):
    return unicodedata.normalize('NFKC', value).casefold()


def platform_credit_only(symbol, title, summary):
    if symbol != 'BILI':
        return False
    text = plain(title + ' ' + summary)
    article, credits = BILI_ATTRIBUTION.subn(' ', text)
    return bool(credits and not BILI_IDENTIFIER.search(article))


def stock_relevance(symbol, company, title, summary):
    if platform_credit_only(symbol, title, summary):
        return False
    text = plain(title + ' ' + summary)
    if symbol == '600487.SH' and HENGTONG_NAME.search(text):
        return True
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
    news_days = {}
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
            day = moment.astimezone(timezone.utc).date().toordinal()
            neighbors = sorted(index for delta in range(-2, 3) for index in news_days.get(day+delta, ()))
            for earlier in neighbors:
                group = groups[earlier]
                if abs(group['moment'] - moment) > timedelta(hours=36):
                    continue
                other = group['bigrams']
                if other and len(shingles & other) / len(shingles | other) >= .86:
                    index = earlier
                    break
        if index is None:
            index = len(groups)
            groups.append({'row': row, 'moment': moment, 'bigrams': shingles, 'items': []})
            if category == 'news' and shingles:
                news_days.setdefault(moment.astimezone(timezone.utc).date().toordinal(), []).append(index)
        url_index[url] = index
        title_index.setdefault(title, []).append(index)
        groups[index]['items'].append(row)

    results = []
    for group in groups:
        items = group['items']
        available = min(max(item['captured_at'], item['published_at'] or item['captured_at']) for item in items)
        source_links = {}
        for item in items:
            source_links.setdefault((item['source'], item['url']), {'source': item['source'], 'url': item['url'],
                'observed_at': item['captured_at'], 'available_at': max(item['captured_at'],item['published_at'] or item['captured_at'])})
        results.append({**group['row'], 'available_at': available, 'source_links': list(source_links.values()),
                        'event_ids': [item['id'] for item in items]})
    return results
