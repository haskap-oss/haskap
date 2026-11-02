"""Native account/chat routes retain the production owner's access boundaries."""
import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('native_routes', ROOT / 'desktop/native-macos/runtime/routes.py')
routes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(routes)


class NativeRouteTests(unittest.TestCase):
    def handler(self, path, *, host=True, locked=False, local=True, origin=''):
        calls = []
        class Base:
            def _host_is_loopback(self): return host
            def _write_is_same_site(self): return origin
            def _locked(self):
                if locked: self._json(401, {'error': 'sign in'})
                return locked
            def _is_local(self): return local
            def _session_header(self): return 'fixture-secret-session'
            def _body(self): return {'text': 'hello'}
            def _json(self, status, body): self.response = (status, body)
            def do_GET(self): calls.append('canonical read')
            def _do_post(self): calls.append('canonical write')
        account = SimpleNamespace(accounts_status=lambda: calls.append('accounts') or {'accounts': []},
                                  connect_account=lambda name: (200, {'ok': True, 'name': name}))
        chat = SimpleNamespace(status=lambda scope, ident: (200, {'scope': scope, 'id': ident}),
                               submit=lambda scope, body: (202, {'scope': scope}))
        server = SimpleNamespace(RequestHandlerClass=Base)
        routes.attach(server, account, chat)
        handler = server.RequestHandlerClass()
        handler.path = path
        return handler, calls

    def test_account_reads_refuse_foreign_host_locked_owner_and_remote_client(self):
        for options, code in [({'host': False}, 403), ({'locked': True}, 401), ({'local': False}, 403)]:
            handler, calls = self.handler('/api/native-macos/accounts', **options)
            handler.do_GET()
            self.assertEqual(handler.response[0], code)
            self.assertNotIn('accounts', calls)

    def test_native_post_requires_same_origin_and_owner_before_starting_work(self):
        for options, code in [({'origin': 'foreign site'}, 403), ({'locked': True}, 401), ({'local': False}, 403)]:
            handler, _ = self.handler('/api/native-macos/chat', **options)
            handler._do_post()
            self.assertEqual(handler.response[0], code)

    def test_valid_chat_scopes_jobs_without_returning_session_token(self):
        handler, _ = self.handler('/api/native-macos/chat')
        handler._do_post()
        self.assertEqual(handler.response[0], 202)
        scope = handler.response[1]['scope']
        self.assertEqual(len(scope), 64)
        self.assertNotIn('fixture-secret-session', scope)

    def test_native_connection_and_canonical_routes_remain_distinct(self):
        handler, calls = self.handler('/api/native-macos/accounts')
        handler.do_GET()
        self.assertEqual(handler.response, (200, {'accounts': []}))
        self.assertEqual(calls, ['accounts'])
        handler, calls = self.handler('/api/providers')
        handler.do_GET()
        self.assertEqual(calls, ['canonical read'])

    def test_meta_advertises_conversation_only_without_altering_other_responses(self):
        handler, _ = self.handler('/api/meta')
        handler._json(200, {'repo_chosen': True})
        self.assertTrue(handler.response[1]['native_macos']['conversation_only'])
        self.assertFalse(handler.response[1]['native_macos']['agent_execution'])
