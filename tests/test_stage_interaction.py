import json
import threading
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from chatlocal import model_provider, stage_interaction
from chatlocal.stage_interaction import StageInteraction

CONNECTION = dict(base_url='http://127.0.0.1:9', model='fake', key='fake')


class FakeLedger:
    def __init__(self):
        self.notes = []

    def annotate(self, reservation_id, values):
        self.notes.append(values)

    def by_call_id(self, request_id):
        return dict(call_id=request_id, state='RESERVED',
                    detail=json.dumps(dict(path='stage.interaction', part='head')))


class FakeGate:
    def __init__(self):
        self.ledger = FakeLedger()
        self.calls = []

    def started(self, reservation_id):
        self.calls.append('started')

    def settle(self, reservation_id, usage):
        self.calls.append('settle')

    def unknown(self, reservation_id):
        self.calls.append('unknown')

    def release(self, reservation_id, **options):
        self.calls.append('release')


class FakeResponse:
    status_code = 200

    def json(self):
        return {}


class FakeClient:
    def __init__(self, *args, **kwargs):
        pass

    def post(self, *args, **kwargs):
        return FakeResponse()

    def close(self):
        pass


@contextmanager
def provider(parsed):
    """A model endpoint that answers without the network."""
    with patch.object(model_provider, 'connection', return_value=CONNECTION), \
            patch.object(model_provider, 'chat_url', side_effect=lambda base: base + 'chat'), \
            patch.object(model_provider, 'parse_completion', return_value=parsed), \
            patch.object(stage_interaction.httpx, 'Client', FakeClient):
        yield


class StageInteractionTest(unittest.TestCase):
    def test_paid_reply_is_recorded_for_the_persona(self):
        stage, gate = StageInteraction(), FakeGate()
        parsed = dict(text='今天也想摸鱼。', reasoning='', usage=None)
        with provider(parsed), patch('chatlocal.thought_traces.record_simple_completion') as record:
            stage._worker(gate, 'res1', 'req1', 'head', {}, {}, 3, {'primary': '开心'},
                          threading.Event(), {}, persona_id='little_whale')
        record.assert_called_once()
        self.assertEqual(record.call_args.kwargs['outcome'], 'replied')
        self.assertIn('little_whale', record.call_args.kwargs['input_preview'])
        self.assertEqual(gate.calls, ['started', 'settle'])
        final = gate.ledger.notes[-1]
        self.assertEqual((final['stage_state'], final['line']), ('completed', '今天也想摸鱼。'))

    def test_unexpected_worker_error_names_its_type(self):
        stage, gate = StageInteraction(), FakeGate()
        parsed = dict(text='你好呀', reasoning='', usage=None)
        with provider(parsed), \
                patch('chatlocal.thought_traces.record_simple_completion', side_effect=RuntimeError('boom')):
            stage._worker(gate, 'res1', 'req1', 'head', {}, {}, 3, {}, threading.Event(), {})
        self.assertIn('unknown', gate.calls)
        self.assertEqual(gate.ledger.notes[-1]['error_type'], 'RuntimeError')

    def test_begin_hands_the_persona_to_the_worker(self):
        stage, gate = StageInteraction(), FakeGate()
        # No earlier request on the first lookup; the reserved row on the second.
        rows = iter([None, dict(call_id='req-12345678', state='RESERVED',
                                detail=json.dumps(dict(path='stage.interaction', part='head')))])
        gate.ledger.by_call_id = lambda request_id: next(rows)
        body = dict(request_id='req-12345678', part='head', confirm=True, settings_revision='r1',
                    persona_id='little_whale', group_id='')
        config = dict(API_BASE='http://127.0.0.1:9', API_KEY='k', MODEL='m')
        with patch.object(stage_interaction, 'default_gate', return_value=gate), \
                patch.object(stage_interaction, 'begin_required_default',
                             return_value=(gate, dict(id='res1', replayed=False))), \
                patch.object(StageInteraction, '_payload', return_value={}), \
                patch.object(stage_interaction.threading, 'Thread') as thread:
            result = stage.begin(body, config, 'r1', persona_version=2)
        self.assertEqual(thread.call_args.kwargs['kwargs'], {'persona_id': 'little_whale'})
        self.assertEqual(result['state'], 'starting')


if __name__ == '__main__':
    unittest.main()
