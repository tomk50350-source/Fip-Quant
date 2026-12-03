"""Display provenance separately from the channel that found an article."""
from urllib.parse import urlsplit

ENGLISH_CHANNELS = {'google-en', 'yahoo-finance-en'}
OVERSEAS_CHANNELS = {'google-zh', 'gdelt'} | ENGLISH_CHANNELS
DOMESTIC_CHANNELS = {'eastmoney-news', 'sina-news'}
# Match a reported *domain*, not an English headline or a search edition.
# Unlisted and redistributing platforms remain unclassified.
MEDIA_DOMAINS = {
    'reuters.com': '路透社', 'apnews.com': '美联社', 'ft.com': '金融时报',
    'wsj.com': '华尔街日报', 'bloomberg.com': '彭博', 'cnbc.com': 'CNBC',
    'bbc.com': 'BBC', 'bbc.co.uk': 'BBC', 'nikkei.com': '日经',
    'barrons.com': '巴伦周刊', 'marketwatch.com': 'MarketWatch',
    'theguardian.com': '卫报', 'nytimes.com': '纽约时报', 'theverge.com': 'The Verge',
    'seekingalpha.com': 'Seeking Alpha', 'fool.com': 'The Motley Fool',
}
FINANCE_PLATFORMS = ('finance.yahoo.com','moomoo.com','simplywall.st','finance.biggo.com','investing.com')


def provenance(row):
    source = row['source']
    channel_region = ('overseas' if source in OVERSEAS_CHANNELS else
                      'domestic' if source in DOMESTIC_CHANNELS else 'unknown')
    publisher = row.get('publisher')
    publisher_url = row.get('publisher_url')
    direct = source in ('gdelt','yahoo-finance-en')
    evidence_url = row['url'] if direct else publisher_url
    host = (urlsplit(evidence_url).hostname or '').lower().rstrip('.') if evidence_url else ''
    media = next((name for domain, name in MEDIA_DOMAINS.items()
                  if host == domain or host.endswith('.' + domain)), None)
    platform = any(host == domain or host.endswith('.' + domain) for domain in FINANCE_PLATFORMS)
    # Older Google observations did not save <source>. Show the attribution as
    # printed, without guessing the publisher's location from its display name.
    title_credit = None
    if source.startswith('google-') and not publisher and ' - ' in row['title']:
        credit = row['title'].rsplit(' - ', 1)[1].strip()
        if 0 < len(credit) <= 100:
            title_credit = credit
    return {'channel_region': channel_region, 'media': media, 'platform': platform, 'publisher': publisher or title_credit,
            'host': host or None, 'basis': 'link' if direct else 'feed' if publisher or publisher_url
            else 'title' if title_credit else None}
