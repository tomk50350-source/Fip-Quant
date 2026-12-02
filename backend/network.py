"""Route FIP's outbound HTTP requests using the system proxy and local bypasses."""
import ipaddress
import sqlite3
from contextlib import closing
from threading import RLock
from typing import Literal
from urllib import request as system_network
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, SecretStr

from .credentials import VaultError, WindowsVault


DOMESTIC_DOMAINS = ('cn', 'eastmoney.com', 'qq.com', 'gtimg.com', 'sina.com',
                    'deepseek.com', 'aliyuncs.com', 'baidubce.com', 'volces.com')
_settings = None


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
    def __init__(self, proxy, mode='system'):
        self.mode=mode
        self.direct = httpx.HTTPTransport(trust_env=False)
        self.proxied = httpx.HTTPTransport(proxy=proxy, trust_env=False) if proxy else None

    def handle_request(self, request):
        if self.mode=='direct' or outbound_route(request.url.host) == 'direct':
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
    mode,proxy=_settings.connection() if _settings else ('system',system_proxy())
    return httpx.Client(transport=SplitTransport(proxy,mode), timeout=timeout,
                        trust_env=False, follow_redirects=False)


class NetworkInput(BaseModel):
    mode: Literal['system','direct','custom']
    proxy: SecretStr | None = None


def configured_route(host):
    mode=_settings.public()['mode'] if _settings else 'system'
    return 'direct' if mode=='direct' or outbound_route(host)=='direct' else mode+'_proxy'


class NetworkSettings:
    def __init__(self,path,vault=None):
        self.path=path
        self.lock=RLock()
        self.vault=vault or WindowsVault(path)
        with closing(sqlite3.connect(self.path)) as cn, cn:
            cn.execute('CREATE TABLE IF NOT EXISTS network_settings(id INTEGER PRIMARY KEY CHECK(id=1),mode TEXT NOT NULL,configured INTEGER NOT NULL)')

    def public(self):
        with self.lock, closing(sqlite3.connect(self.path)) as cn:
            row=cn.execute('SELECT mode,configured FROM network_settings WHERE id=1').fetchone()
        return {'mode':row[0] if row else 'system','custom_configured':bool(row and row[1])}

    def save(self,request):
        with self.lock:
            configured=self.public()['custom_configured']
            if request.proxy is not None:
                value=request.proxy.get_secret_value()
                address=urlsplit(value)
                if (address.scheme not in ('http','https') or not address.hostname or address.path not in ('','/') or
                        address.query or address.fragment or any(char.isspace() for char in value) or
                        (address.username and address.scheme=='http' and address.hostname not in ('localhost','127.0.0.1','::1'))):
                    raise ValueError('请填写有效的 HTTP 或 HTTPS 代理地址，远程带凭据代理须使用 HTTPS。')
                _=address.port
                self.vault.write('network-proxy',{'proxy':value})
                configured=True
            if request.mode=='custom' and not configured:
                raise ValueError('请先保存专用代理地址。')
            with closing(sqlite3.connect(self.path)) as cn, cn:
                cn.execute('INSERT INTO network_settings VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET mode=excluded.mode,configured=excluded.configured',
                           (request.mode,configured))
            return self.public()

    def connection(self):
        with self.lock:
            mode=self.public()['mode']
            if mode=='system':
                return mode,system_proxy()
            if mode=='custom':
                try:
                    return mode,(self.vault.read('network-proxy') or {}).get('proxy')
                except VaultError:
                    return mode,None
            return mode,None

    def router(self):
        router=APIRouter(prefix='/api/v1/network')
        router.add_api_route('',self.public,methods=['GET'])

        @router.post('')
        def save(request:NetworkInput):
            try:
                return self.save(request)
            except (ValueError,VaultError):
                raise HTTPException(422,'代理地址无效，或本机凭据管理器不可用。') from None

        return router


def configure_network(path):
    global _settings
    _settings=NetworkSettings(path)
    return _settings
