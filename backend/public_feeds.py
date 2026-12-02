"""Free official PRC policy indexes and a Chinese-language news fallback."""
import re
from datetime import date
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

GOV = 'https://www.gov.cn/zhengce/'
NPPA = 'https://www.nppa.gov.cn/bsfw/jggs/yxspjg/gcwlyxspxx/'
SINA = 'https://feed.mix.sina.com.cn/api/roll/get?pageid=153&lid=2516&num=20&page=1'


def policy_links(content, source_url):
    html = BeautifulSoup(content, 'html.parser')
    host = urlsplit(source_url).hostname
    rows = []
    seen = set()
    for tag in html.find_all('a', href=True):
        url = urljoin(source_url, tag['href'])
        target = urlsplit(url)
        if target.scheme != 'https' or target.hostname != host or url in seen:
            continue
        if host == 'www.gov.cn' and not re.search(r'/zhengce/.*content_\d+\.htm$',target.path):
            continue
        if host == 'www.nppa.gov.cn' and not re.search(r'/t\d{8}_\d+\.html?$',target.path):
            continue
        title = tag.get('title') or tag.get_text(' ', strip=True)
        if len(title.strip()) < 6:
            continue
        context = tag.find_parent('li') or tag.parent
        match = re.search(r'(?<!\d)(20\d\d)[-/年](\d{1,2})[-/月](\d{1,2})(?!\d)', context.get_text(' ', strip=True))
        if not match:
            match = re.search(r'/t(20\d\d)(\d{2})(\d{2})_', target.path)
        reported = None
        if match:
            try:
                reported = date(*map(int, match.groups()))
            except ValueError:
                pass
        seen.add(url)
        rows.append((title, url, reported))
        if len(rows) == 40:
            break
    if not rows:
        raise ValueError('Official policy listing not recognized')
    return rows
