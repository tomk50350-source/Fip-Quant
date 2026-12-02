"""Free official PRC policy indexes and a Chinese-language news fallback."""
import re
from datetime import date
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

GOV = 'https://www.gov.cn/zhengce/'
GOV_ARCHIVE = GOV + 'zuixin/ZUIXINZHENGCE.json'
NPPA = 'https://www.nppa.gov.cn/bsfw/jggs/yxspjg/gcwlyxspxx/'
SINA = 'https://feed.mix.sina.com.cn/api/roll/get?pageid=153&lid=2516&num=20&page=1'

POLICY_TOPICS = {
    'BILI': r'网络游戏|互联网平台|网络直播|平台经济|网络视听|数字内容|著作权|网络数据|未成年人.{0,8}网络',
    '600487.SH': r'光通信|光纤|光缆|海缆|算力|数据中心|海上风电|宽带|光网络|信息通信|通信基础设施|数字中国|数字经济发展规划|海洋经济发展规划',
}


def gov_archive_links(payload,symbol):
    if not isinstance(payload,list) or not payload:
        raise ValueError('Official State Council archive listing not recognized')
    terms=POLICY_TOPICS[symbol]
    rows=[]
    for item in payload:
        title=item['TITLE']
        target=urlsplit(item['URL'])
        if target.scheme!='https' or target.netloc!='www.gov.cn' or not target.path.startswith('/zhengce/'):
            continue
        if re.search(terms,title):
            rows.append((title,target.geturl(),date.fromisoformat(item['DOCRELPUBTIME'])))
    return rows


def fed_policy_links(content):
    html = BeautifulSoup(content, 'html.parser')
    rows = []
    for link in html.find_all('a', href=True):
        match = re.fullmatch(r'/newsevents/pressreleases/monetary(20\d\d)(\d{2})(\d{2})[a-z]\.htm', link['href'])
        title = link.get_text(' ', strip=True)
        if match and title:
            rows.append((title, 'https://www.federalreserve.gov' + link['href'], date(*map(int, match.groups()))))
    if not rows:
        raise ValueError('Federal Reserve archive listing not recognized')
    return rows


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
