"""Regression tests for Google Gemini provider preset and thinking-token usage accounting."""
import sys
import tempfile
import unittest
from pathlib import Path

FABULA_ROOT = Path(__file__).resolve().parents[1]
if str(FABULA_ROOT) not in sys.path:
    sys.path.insert(0, str(FABULA_ROOT))
CONTROLLER_ROOT = FABULA_ROOT / 'controller'
if str(CONTROLLER_ROOT) not in sys.path:
    sys.path.insert(0, str(CONTROLLER_ROOT))

import controller as ctrl
import httpx
import provider_profiles
import research
from chatlocal import llm, model_provider, model_trial


class GeminiProviderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fabula-gemini-test-')
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / 'state.sqlite3'
        self.store = ctrl.Store(str(self.db_path))
        self.addCleanup(self.store.close)
        self.cfg = {
            'model': {
                'max_input_tokens': 32000,
                'max_output_tokens': 4096,
                'max_payload_bytes': 65536,
            },
            'budget': {
                'requests_per_hour': 100,
                'tokens_per_hour': 500000,
                'requests_per_day': 1000,
                'tokens_per_day': 5000000,
                'daily_usd': 50.0,
                'input_usd_per_million_ceiling': 1.0,
                'output_usd_per_million_ceiling': 2.0,
                'price_safety_factor': 1.0,
            },
            'behavior': {'request_gap_seconds': 0},
            'search': {'per_hour': 10, 'per_day': 50, 'price_usd_per_request': 0.01},
        }

    def test_gemini_preset_and_capabilities(self):
        presets = model_provider.presets()
        gemini = next((item for item in presets if item['id'] == 'gemini'), None)
        self.assertIsNotNone(gemini)
        self.assertEqual(gemini['base_url'], 'https://generativelanguage.googleapis.com/v1beta/openai')
        self.assertIn('gemini-2.5-flash', gemini['models'])
        self.assertIn('gemini-3.8-flash', gemini['models'])

        for model_name in ('gemini-2.5-flash', 'gemini-3.8-flash', 'gemini-custom-preview'):
            conn = model_provider.connection({
                'API_BASE': 'https://generativelanguage.googleapis.com/v1beta/openai',
                'MODEL': model_name,
                'API_KEY': 'test-key',
            })
            self.assertEqual(conn['provider'], 'gemini')
            self.assertTrue(conn['capabilities']['vision'])
            self.assertTrue(conn['capabilities']['default_thinking'])
            self.assertEqual(conn['capabilities']['thinking'], 'none')
            self.assertEqual(model_provider.output_budget(conn, 256), 2048)
            body, _ = model_provider.build_body(
                conn, [{'role': 'user', 'content': 'hi'}], max_tokens=2048, stream=False
            )
            self.assertNotIn('thinking', body)
            self.assertNotIn('reasoning_effort', body)

    def test_model_trial_uses_thinking_headroom_for_gemini(self):
        payload = model_trial._payload({
            'API_BASE': 'https://generativelanguage.googleapis.com/v1beta/openai',
            'MODEL': 'gemini-3.8-flash',
            'API_KEY': 'test-key',
        })
        self.assertEqual(payload['max_tokens'], 512)

    def test_finish_accepts_total_tokens_including_hidden_thinking_tokens(self):
        attempt, reason, _ = self.store.reserve(
            self.cfg, 10000, 1000.0, allow_immediate=True, output_bound=2048, input_token_bound=10000
        )
        self.assertIsNotNone(attempt, reason)
        ok = self.store.finish(
            self.cfg,
            attempt,
            {'prompt_tokens': 8252, 'completion_tokens': 53, 'total_tokens': 9075},
            'complete',
        )
        self.assertTrue(ok)
        self.assertEqual(self.store.get('circuit'), '')
        row = self.store.db.execute(
            'SELECT status, tokens, actual_input, actual_output FROM attempts WHERE id=?', (attempt,)
        ).fetchone()
        self.assertEqual(row, ('complete', 9075, 8252, 823))

    def test_finish_rejects_underreported_total_tokens(self):
        attempt, reason, _ = self.store.reserve(
            self.cfg, 10000, 1000.0, allow_immediate=True, output_bound=2048, input_token_bound=10000
        )
        self.assertIsNotNone(attempt, reason)
        ok = self.store.finish(
            self.cfg,
            attempt,
            {'prompt_tokens': 8252, 'completion_tokens': 53, 'total_tokens': 8200},
            'complete',
        )
        self.assertFalse(ok)
        self.assertEqual(self.store.get('circuit'), 'usage_invalid')

    def test_provider_profiles_js_contains_gemini_models(self):
        js = (FABULA_ROOT / 'web' / 'model-providers.js').read_text(encoding='utf-8')
        self.assertIn('value=\\"gemini\\"', js)
        self.assertIn('https://generativelanguage.googleapis.com/v1beta/openai', js)
        self.assertIn('gemini-3.8-flash', js)

    def test_probe_matches_gemini_models_prefix(self):
        transport = httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={'object': 'list', 'data': [{'id': 'models/gemini-3.8-flash', 'object': 'model'}]},
            )
        )
        with httpx.Client(transport=transport) as client:
            result = llm.probe(
                {
                    'API_BASE': 'https://generativelanguage.googleapis.com/v1beta/openai',
                    'MODEL': 'gemini-3.8-flash',
                    'API_KEY': 'test-key',
                },
                client=client,
            )
        self.assertTrue(result['ok'])
        self.assertEqual(result['stage'], 'ready')

    def test_retain_media_exchange_preserves_thought_signature_extra_content(self):
        class StubEvent:
            text = 'hi'
            direct = True
            action_intent = False

        class StubCtrl:
            c = {'search': {'max_model_rounds': 3}}

            def generation_block(self, event):
                return ''

        dlg = research.Dialogue(StubCtrl(), StubEvent(), [])
        extra = {'google': {'thought_signature': 'sig-abc'}}
        calls = [{'id': 'call_1', 'type': 'function', 'extra_content': extra,
                  'function': {'name': 'read_chat_sticker', 'arguments': '{"id":1}'}}]
        dlg.retain_media_exchange(calls, [(calls[0], '')])
        self.assertEqual(dlg.media_messages[0]['tool_calls'][0]['extra_content'], extra)


if __name__ == '__main__':
    unittest.main()
