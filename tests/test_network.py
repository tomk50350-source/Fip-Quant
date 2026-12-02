"""Isolated transport tests for the system routing policy."""
import os
import unittest
from unittest.mock import patch

import httpx

from backend.network import SystemProxyUnavailable, outbound_client, outbound_route, system_proxy


class NetworkRoutes(unittest.TestCase):
    def test_selects_route_by_destination(self):
        for host in ('www.cninfo.com.cn','www.gov.cn','search-api-web.eastmoney.com','gu.qq.com',
                     'api.deepseek.com','localhost','127.0.0.1','::1','192.168.1.5'):
            with self.subTest(host=host):
                self.assertEqual(outbound_route(host),'direct')
        for host in ('news.google.com','api.gdeltproject.org','www.federalreserve.gov','data.sec.gov',
                     'ir.bilibili.com','query2.finance.yahoo.com','api.openai.com','fakeeastmoney.com'):
            with self.subTest(host=host):
                self.assertEqual(outbound_route(host),'system_proxy')

    def test_registry_beats_environment_and_disabled_windows_has_no_fallback(self):
        with patch.dict(os.environ,{'HTTPS_PROXY':'http://env.example:1080'}), \
             patch('backend.network.system_network.getproxies_registry',create=True) as registry:
            registry.return_value={'https':'http://localhost:10808'}
            self.assertEqual(system_proxy(),'http://localhost:10808')
            registry.return_value={}
            self.assertIsNone(system_proxy())

    def test_client_routes_without_leaking_failed_proxy_requests_to_direct(self):
        direct_requests=[]
        proxy_requests=[]

        def direct(request):
            direct_requests.append(request.url.host)
            return httpx.Response(200)

        def proxied(request):
            proxy_requests.append(request.url.host)
            raise httpx.ProxyError('simulated proxy failure')

        with patch('backend.network.system_proxy',return_value='http://localhost:10808'), \
             patch('backend.network.httpx.HTTPTransport',side_effect=[httpx.MockTransport(direct),httpx.MockTransport(proxied)]):
            with outbound_client(3) as client:
                self.assertEqual(client.get('https://www.gov.cn/').status_code,200)
                with self.assertRaises(httpx.ProxyError):
                    client.get('https://news.google.com/')
        self.assertEqual(direct_requests,['www.gov.cn'])
        self.assertEqual(proxy_requests,['news.google.com'])

        with patch('backend.network.system_proxy',return_value=None), \
             patch('backend.network.httpx.HTTPTransport',return_value=httpx.MockTransport(direct)):
            with outbound_client(3) as client:
                self.assertEqual(client.get('https://www.cninfo.com.cn/').status_code,200)
                with self.assertRaises(SystemProxyUnavailable):
                    client.get('https://news.google.com/')
        self.assertEqual(direct_requests,['www.gov.cn','www.cninfo.com.cn'])
