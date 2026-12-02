"""Route FIP's outbound HTTP requests using the system proxy and local bypasses."""
import ipaddress
from urllib import request as system_network
from urllib.parse import urlsplit

import httpx


DOMESTIC_DOMAINS = ('cn', 'eastmoney.com', 'qq.com', 'gtimg.com', 'sina.com',
                    'deepseek.com', 'aliyuncs.com', 'baidubce.com', 'volces.com')


def outbound_route(host):
    host = host.lower().rstrip('.')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if ('.' not in host or host.endswith(('.local', '.lan')) or
                any(host == suffix or host.endswith('.' + suffix) for suffix in DOMESTIC_DOMAINS)):
            return 'direct'
    else:
        if address.is_private or address.is_loopback or address.is_link_local:
            return 'direct'
    return 'system_proxy'


def system_proxy():
    # Windows UI/registry is the source of truth, including when the user turns it off.
    read_proxies = getattr(system_network, 'getproxies_registry', system_network.getproxies)
    proxies = read_proxies()
    value = proxies.get('https') or proxies.get('http') or proxies.get('all')
    if not value:
        return None
    try:
        address = urlsplit(value)
        if (address.scheme in ('http', 'https') and address.hostname and
                address.path in ('', '/') and not address.query and not address.fragment and
                not any(char.isspace() for char in value)):
            _ = address.port
            return value
    except ValueError:
        pass
    return None


class SystemProxyUnavailable(httpx.ProxyError):
    """An overseas request could not be routed without bypassing the policy."""


class SplitTransport(httpx.BaseTransport):
    def __init__(self, proxy):
        self.direct = httpx.HTTPTransport(trust_env=False)
        self.proxied = httpx.HTTPTransport(proxy=proxy, trust_env=False) if proxy else None

    def handle_request(self, request):
        if outbound_route(request.url.host) == 'direct':
            return self.direct.handle_request(request)
        if self.proxied is None:
            raise SystemProxyUnavailable('System proxy unavailable', request=request)
        return self.proxied.handle_request(request)

    def close(self):
        self.direct.close()
        if self.proxied is not None:
            self.proxied.close()


def outbound_client(timeout, *, proxy_override=None):
    if proxy_override:
        return httpx.Client(proxy=proxy_override, timeout=timeout, trust_env=False, follow_redirects=False)
    return httpx.Client(transport=SplitTransport(system_proxy()), timeout=timeout,
                        trust_env=False, follow_redirects=False)
