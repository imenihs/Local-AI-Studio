# -*- coding: utf-8 -*-
"""通信の番号（自律作業設計 §7.4・§106、設計ID AD-02）。

待ちきれなかった要求の番号から、始まった作業を探せることを、本物の候補・
MCP・中継で確かめる。
"""
import json
import re
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

import mcp_gateway
from studio import request_trace
from studio.user_auth import sign_gateway_header
from tests.test_candidate_check import CandidateBase

ID = re.compile(r'[0-9a-f]{16}')
HEADER = request_trace.HEADER


class TraceTest(CandidateBase):
    def relayed(self, trace_id):
        """中継が付ける見出し。"""
        import time
        stamp = str(int(time.time()))
        return {HEADER: trace_id, 'x-localai-gateway-ts': stamp,
                'x-localai-gateway-sig': sign_gateway_header(
                    self.m.API_KEY, stamp)}

    def service(self):
        for route in self.m.app.routes:
            for cell in getattr(getattr(route, 'endpoint', None),
                                '__closure__', None) or ():
                found = getattr(cell.cell_contents, '__self__', None)
                if type(found).__name__ == 'DelegateService':
                    return found
        self.fail('DelegateService が見つからない')

    def submit(self, headers=None):
        reply = self.c.post('/api/v1/dev/jobs', json=self.patch_request(),
                            headers=headers or {})
        self.assertLess(reply.status_code, 300, reply.text)
        row = self.wait('jobs/' + reply.json()['id'])
        return reply.headers[HEADER], row

    def test_the_job_keeps_the_number_of_the_request_and_can_be_found(self):
        trace_id, row = self.submit()
        self.assertRegex(trace_id, ID)
        self.assertEqual(row['request']['http_request_id'], trace_id)
        self.submit()
        found = self.get('jobs?q=' + trace_id)
        self.assertEqual([j['id'] for j in found],
                         [row['id']])
        failed, text = self.mcp('list_development_jobs', q=trace_id)
        self.assertFalse(failed, text)
        self.assertIn(row['id'], json.dumps(text))

    def test_only_a_number_from_the_relay_is_taken_over(self):
        known = 'a' * 16
        self.assertEqual(self.submit(self.relayed(known))[0], known)
        for headers in ({HEADER: known}, self.relayed('../x'),
                        self.relayed('A' * 16)):
            self.assertNotEqual(
                self.c.get('/api/v1/dev/jobs', headers=headers)
                .headers[HEADER], headers[HEADER])

    def test_refused_requests_also_answer_with_a_number(self):
        reply = self.c.get('/api/v1/dev/jobs',
                           headers={'Authorization': 'Bearer x'})
        self.assertEqual(reply.status_code, 401)
        self.assertRegex(reply.headers[HEADER], ID)

    def test_a_retry_gets_its_own_number(self):
        async def broken(role, prompt):
            return '{}'
        self.jobs.ask = broken
        reply = self.c.post('/api/v1/dev/jobs', json=self.direct())
        first = self.wait('jobs/' + reply.json()['id'])
        self.assertEqual(first['status'], 'failed', first)
        again = self.c.post('/api/v1/dev/jobs/%s/retry' % first['id'], json={})
        self.assertLess(again.status_code, 300, again.text)
        second = self.wait('jobs/' + again.json()['id'])
        self.assertEqual(second['request']['http_request_id'],
                         again.headers[HEADER])
        self.assertNotEqual(second['request']['http_request_id'],
                            first['request']['http_request_id'])

    def test_a_delegation_and_its_work_keep_the_number(self):
        async def answer(role, prompt, model=None, thinking=None,
                         partial_sink=None):
            return '回答'
        with patch.object(self.service(), 'ask', answer):
            reply = self.c.post('/api/v1/delegate', json={
                'role': 'review', 'prompt': '見て'})
        self.assertEqual(reply.status_code, 200, reply.text)
        trace_id = reply.headers[HEADER]
        row = self.get('delegations/' + reply.json()['session_id'])
        self.assertEqual(row['http_request_id'], trace_id)
        failed, listed = self.mcp('list_delegation_sessions')
        self.assertFalse(failed, listed)
        self.assertEqual(listed['sessions'][0]['http_request_id'], trace_id)


class RelayTest(unittest.TestCase):
    """中継。待ちきれないときに、番号と次にすることを返す。"""

    def ask(self, handler, **headers):
        app = mcp_gateway.create_gateway(
            b'r' * 32, 's' * 32, 'testclient', b'w' * 32, 'k' * 32)
        with TestClient(app) as client:
            app.state.upstream = httpx.AsyncClient(
                transport=httpx.MockTransport(handler))
            return client.post(mcp_gateway.PREFIX + '/mcp', json={}, headers={
                'Authorization': 'Bearer ' + 'r' * 32, **headers})

    def test_the_relay_decides_the_number_and_passes_it_on(self):
        seen = []

        def handler(request):
            seen.append(request.headers[HEADER])
            return httpx.Response(200, headers={HEADER: seen[-1]},
                                  stream=httpx.ByteStream(b'{}'))
        reply = self.ask(handler, **{HEADER: 'b' * 16})
        self.assertRegex(seen[0], ID)
        self.assertNotEqual(seen[0], 'b' * 16)
        self.assertEqual(reply.headers[HEADER], seen[0])

    def test_a_timeout_says_the_work_may_go_on_and_how_to_find_it(self):
        seen = []

        def handler(request):
            seen.append(request.headers[HEADER])
            raise httpx.ReadTimeout('slow', request=request)
        reply = self.ask(handler)
        self.assertEqual(reply.status_code, 504)
        self.assertEqual(reply.json()['http_request_id'], seen[0])
        self.assertIn('続いている可能性', reply.json()['detail'])
        self.assertIn(seen[0], reply.json()['detail'])

    def test_an_unreachable_studio_is_not_reported_as_maybe_running(self):
        def handler(request):
            raise httpx.ConnectError('down', request=request)
        reply = self.ask(handler)
        self.assertEqual(reply.status_code, 502)
        self.assertIn('届いていません', reply.json()['detail'])
        self.assertNotIn('可能性', reply.json()['detail'])


# 土台の試験を、ここでもう一度動かさない。
del CandidateBase

if __name__ == '__main__':
    unittest.main()
