"""Regression tests for Google Vertex AI OpenAI-compatible provider support."""
import sys
import unittest
from pathlib import Path
from unittest import mock

FABULA_ROOT = Path(__file__).resolve().parents[1]
if str(FABULA_ROOT) not in sys.path:
    sys.path.insert(0, str(FABULA_ROOT))
CONTROLLER_ROOT = FABULA_ROOT / 'controller'
if str(CONTROLLER_ROOT) not in sys.path:
    sys.path.insert(0, str(CONTROLLER_ROOT))

import provider_profiles
from chatlocal import model_provider, model_trial

VERTEX_BASE = 'https://aiplatform.googleapis.com/v1/projects/example-proj/locations/global/endpoints/openapi'


class VertexProviderTests(unittest.TestCase):
    def test_vertex_preset_and_host_detection(self):
        presets = model_provider.presets()
        vertex = next((item for item in presets if item['id'] == 'vertex'), None)
        self.assertIsNotNone(vertex)
        self.assertIn('google/gemini-3.8-flash', vertex['models'])
        self.assertIn('google/gemini-4-hydrogen', vertex['models'])
        self.assertEqual(provider_profiles.provider_for_base(VERTEX_BASE), 'vertex')
        self.assertEqual(
            provider_profiles.provider_for_base(
                'https://us-central1-aiplatform.googleapis.com/v1/projects/p/locations/us-central1/endpoints/openapi'
            ),
            'vertex',
        )

    def test_vertex_capabilities_and_model_prefix_normalization(self):
        for raw_model, expected_model in (
            ('google/gemini-3.8-flash', 'google/gemini-3.8-flash'),
            ('gemini-3.8-flash', 'google/gemini-3.8-flash'),
            ('google/gemini-4-neon', 'google/gemini-4-neon'),
            ('gemini-4-hydrogen', 'google/gemini-4-hydrogen'),
        ):
            conn = model_provider.connection({
                'API_BASE': VERTEX_BASE,
                'MODEL': raw_model,
                'API_KEY': 'AQ.test-key',
            })
            self.assertEqual(conn['provider'], 'vertex')
            self.assertTrue(conn['capabilities']['vision'])
            self.assertTrue(conn['capabilities']['default_thinking'])
            self.assertEqual(conn['capabilities']['source'], 'exact')
            self.assertEqual(model_provider.output_budget(conn, 256), 2048)
            body, _ = model_provider.build_body(
                conn, [{'role': 'user', 'content': 'hi'}], max_tokens=2048, stream=False
            )
            self.assertEqual(body['model'], expected_model)

    def test_vertex_auth_headers_for_api_key_and_tokens(self):
        conn_key = {
            'provider': 'vertex',
            'base_url': VERTEX_BASE,
            'key': 'AQ.example-vertex-key',
        }
        self.assertEqual(
            model_provider.auth_headers(conn_key),
            {'x-goog-api-key': 'AQ.example-vertex-key'},
        )

        conn_oauth = {
            'provider': 'vertex',
            'base_url': VERTEX_BASE,
            'key': 'ya29.example-oauth-token',
        }
        self.assertEqual(
            model_provider.auth_headers(conn_oauth),
            {'Authorization': 'Bearer ya29.example-oauth-token'},
        )

        conn_gemini = {
            'provider': 'gemini',
            'base_url': 'https://generativelanguage.googleapis.com/v1beta/openai',
            'key': 'AIza-example',
        }
        self.assertEqual(
            model_provider.auth_headers(conn_gemini),
            {'Authorization': 'Bearer AIza-example'},
        )

    def test_vertex_auth_headers_for_service_account_json(self):
        fake_sa = '{"type":"service_account","client_email":"a@b.iam.gserviceaccount.com","private_key":"k"}'
        with mock.patch.object(provider_profiles, '_vertex_access_token', return_value='ya29.minted') as mint:
            headers = model_provider.auth_headers({'provider': 'vertex', 'key': fake_sa})
        self.assertEqual(headers, {'Authorization': 'Bearer ya29.minted'})
        mint.assert_called_once()

    def test_model_trial_headroom_and_ui_preset(self):
        payload = model_trial._payload({
            'API_BASE': VERTEX_BASE,
            'MODEL': 'gemini-3.8-flash',
            'API_KEY': 'AQ.test-key',
        })
        self.assertEqual(payload['model'], 'google/gemini-3.8-flash')
        self.assertEqual(payload['max_tokens'], 512)
        js = (FABULA_ROOT / 'web' / 'model-providers.js').read_text(encoding='utf-8')
        self.assertIn('value=\\"vertex\\"', js)
        self.assertIn('aiplatform.googleapis.com', js)


if __name__ == '__main__':
    unittest.main()
