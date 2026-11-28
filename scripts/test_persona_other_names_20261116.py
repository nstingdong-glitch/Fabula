"""Tests for per-persona "别人的名字" (other_names) storage, API, policy and controller annotation."""
import json
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'controller'))

import controller as ctrl_mod
import fish_policy as fp
from chatlocal import admin_routes
from chatlocal import emotion_events
from chatlocal import persona_admin
from chatlocal import persona_other_names as pon
from fastapi import FastAPI
from fastapi.testclient import TestClient


class TestPersonaOtherNames(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self.tmp.name)
        self.pdir = self.base / 'personas'
        self.pdir.mkdir()
        (self.pdir / '做你自己.md').write_text('# 星糖\n\n核心人设', encoding='utf-8')
        (self.pdir / 'Claude.md').write_text('# Claude\n\n另一个人设', encoding='utf-8')
        (self.pdir / 'custom.md').write_text('# 小晴\n\n测试人设', encoding='utf-8')
        self.db_path = self.base / 'admin.sqlite3'
        pon.invalidate()

    def tearDown(self):
        pon.invalidate()
        self.tmp.cleanup()

    def test_defaults_save_copy_and_delete(self):
        # Unconfigured card returns 14 default names (omitting own name when Claude card)
        d1 = pon.get_other_names('做你自己', path=self.db_path, directory=self.pdir)
        self.assertFalse(d1['customized'])
        self.assertEqual(len(d1['names']), 14)
        self.assertIn('哈基米', d1['names'])
        self.assertIn('Claude', d1['names'])

        d_claude = pon.get_other_names('Claude', path=self.db_path, directory=self.pdir)
        self.assertNotIn('Claude', d_claude['names'])

        # Saving deduplicates case-insensitively and preserves explicit empty list
        saved = pon.save_other_names('做你自己', [' 哈基米 ', 'GROK', 'grok', '“豆包”', '嘎喇嘛'], path=self.db_path)
        self.assertEqual(saved['names'], ['哈基米', 'GROK', '豆包', '嘎喇嘛'])
        self.assertTrue(pon.get_other_names('做你自己', path=self.db_path, directory=self.pdir)['customized'])

        # Explicit empty save stays empty instead of bouncing back to defaults
        empty = pon.save_other_names('做你自己', [], path=self.db_path)
        self.assertEqual(empty['names'], [])
        self.assertEqual(pon.get_other_names('做你自己', path=self.db_path, directory=self.pdir)['names'], [])

        # Copy to other cards copies the passed list cleanly
        res = pon.copy_other_names('做你自己', ['Claude', 'custom'], names=['哈基米', '双子', 'GLM'], path=self.db_path)
        self.assertEqual(res['count'], 2)
        self.assertEqual(pon.get_other_names('Claude', path=self.db_path, directory=self.pdir)['names'], ['哈基米', '双子', 'GLM'])
        self.assertEqual(pon.get_other_names('custom', path=self.db_path, directory=self.pdir)['names'], ['哈基米', '双子', 'GLM'])

        pon.delete_other_names('custom', path=self.db_path)
        reloaded = pon.get_other_names('custom', path=self.db_path, directory=self.pdir)
        self.assertFalse(reloaded['customized'])

    def test_admin_http_routes(self):
        admin = persona_admin.PersonaAdmin(directory=self.pdir, db_path=self.db_path)
        app = FastAPI()
        admin_routes.install_admin_routes(app, personas=admin)
        client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000))

        r_list = client.get('/api/admin/personas')
        self.assertEqual(r_list.status_code, 200)
        cards = {c['id']: c for c in r_list.json()['personas']}
        self.assertIn('哈基米', cards['做你自己']['other_names'])

        r_bad = client.put('/api/admin/personas/做你自己/other-names', json={'names': ['a']})
        self.assertEqual(r_bad.status_code, 403)

        headers = {'x-tulpa-ui': '1'}
        r_put = client.put(
            '/api/admin/personas/做你自己/other-names',
            headers=headers,
            json={'names': ['双子', '大肥鱼', 'glm', 'GLM']},
        )
        self.assertEqual(r_put.status_code, 200)
        self.assertEqual(r_put.json()['names'], ['双子', '大肥鱼', 'glm'])

        r_copy = client.post(
            '/api/admin/personas/做你自己/other-names/copy',
            headers=headers,
            json={'names': ['双子', '嘎喇嘛']},
        )
        self.assertEqual(r_copy.status_code, 200)
        self.assertEqual(r_copy.json()['count'], 2)
        self.assertEqual(client.get('/api/admin/personas/Claude/other-names').json()['names'], ['双子', '嘎喇嘛'])

    def test_fish_policy_matching_and_attention_suppression(self):
        self_names = ('星糖',)
        other_names = ('哈基米', '双子', 'GPT', 'grok', 'GLM', '嘎喇嘛')

        # Matches calling another bot
        self.assertTrue(fp.is_other_addressed('哈基米出来', self_names=self_names, other_names=other_names))
        self.assertTrue(fp.is_other_addressed('问问grok4怎么看', self_names=self_names, other_names=other_names))
        self.assertTrue(fp.is_other_addressed('用glm测试一下', self_names=self_names, other_names=other_names))
        self.assertTrue(fp.is_other_addressed('嘎喇嘛呢', self_names=self_names, other_names=other_names))

        # Self called -> NOT marked as other_addressed even when another name appears
        self.assertFalse(fp.is_other_addressed('星糖你看哈基米又崩了', self_names=self_names, other_names=other_names))
        self.assertFalse(fp.is_other_addressed('哈基米呢', self_names=self_names, other_names=other_names, direct=True))

        # URL tokens must not false-trigger ASCII bot names
        self.assertFalse(fp.is_other_addressed('看看 https://grok.com/chat 吧', self_names=self_names, other_names=other_names))

        # Removed name from custom list no longer triggers
        self.assertFalse(fp.is_other_addressed('哈基米出来', self_names=self_names, other_names=('双子',)))

        # High warmth/focus/meme scores still cannot wake attention when calling another bot
        ev = SimpleNamespace(mid='m1', group='100000002', user='1001', text='哈基米这波怎么看？',
                             interested=True, direct=False, bypass_probability=False, received=1000.0)
        hf = dict(in_focus=True, last_bot_at=995.0, last_bot_user='1001', recent_sends_3m=0, mode='focus', bot_bursts=0)
        res = fp.attention(ev, [], config=dict(attention_enabled=True), relationship_factor=1.2,
                           bot_id='9999', now=1000.0, heartflow=hf, meme_hit=True,
                           self_names=self_names, other_names=other_names)
        self.assertIn(res['action'], ('ignore', 'observe'))
        self.assertIn('other_addressed', res['reasons'])

        # Emotion classifier attributes attack against configured other_name to third_party
        social = emotion_events.classify('哈基米真蠢', direct=False, self_names=self_names, other_names=other_names)
        self.assertIsNotNone(social)
        self.assertEqual(social['target'], 'third_party')

    def test_controller_runtime_annotation_and_suppression(self):
        cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text(encoding='utf-8'))
        cfg['mode'] = 'live'
        cfg['bot_qq'] = '100000000'
        cfg['authorized_groups'] = ['100000002']
        cfg['reply_groups'] = ['100000002']
        cfg['admin']['admin_qq'] = '100000001'
        cfg['behavior']['aliases'] = []
        cfg['behavior']['other_names'] = ['哈基米', '双子', 'GLM', '嘎喇嘛']
        cfg['behavior']['attention_enabled'] = True

        store = ctrl_mod.Store(self.base / 'state.sqlite3')
        audit = ctrl_mod.Audit(self.base)
        try:
            now = 2000.0
            c = ctrl_mod.Controller(cfg, store, audit, clock=lambda: now, persona='# 星糖\n\n核心人设', personality_id='做你自己')
            c.capabilities = SimpleNamespace(
                self_names=lambda: ['星糖'],
                other_names=lambda: pon.get_other_names('做你自己', path=self.db_path, directory=self.pdir)['names'],
                recall=lambda ev: '',
                context=lambda ev: {},
                legacy_memory_allowed=lambda ev: False,
            )
            pon.save_other_names('做你自己', ['哈基米', '双子', '嘎喇嘛'], path=self.db_path)
            self.assertEqual(c.other_address_names(), ['哈基米', '双子', '嘎喇嘛'])

            # Message calling another bot suppresses action_intent ("双子搜一下...") and ingest reply
            note = c.ingest({
                'post_type': 'message', 'message_type': 'group',
                'group_id': '100000002', 'user_id': '100000004', 'self_id': '100000000',
                'message_id': 'msg-other-1', 'time': now - 1,
                'sender': {'nickname': '群友B'},
                'message': [{'type': 'text', 'data': {'text': '哈基米搜一下今天的天气'}}],
            })
            self.assertIn(note, ('attention_ignore', 'attention_observe'))

            # A direct mention to Star Sugar puts the previous message in context as "在叫别人"
            e_self = ctrl_mod.Event('100000002', '100000004', 'msg-self-2', '星糖你看群里', now, now, True, False, 0)
            c.history['100000002'].append(ctrl_mod.Event('100000002', '100000004', 'msg-self-called-other', '星糖你看哈基米又卡了', now - 0.5, now - 0.5, True, False, 0))
            msgs, _ = c.messages(e_self)
            sys_prompt = msgs[0]['content']
            self.assertIn('在叫别人', sys_prompt)
            payload = json.loads(msgs[1]['content'])
            by_id = {row['id']: row for row in payload['recent_messages']}
            self.assertEqual(by_id['msg-other-1'].get('target'), '在叫别人')
            self.assertNotIn('target', by_id['msg-self-called-other'])

            # Hot-update via save_other_names reflects immediately on next message without controller restart
            pon.save_other_names('做你自己', ['哈基米', '新机器人'], path=self.db_path)
            e_new = ctrl_mod.Event('100000002', '100000004', 'msg-other-2', '新机器人出来', now - 0.2, now - 0.2, False, False, 0)
            c.history['100000002'].append(e_new)
            msgs2, _ = c.messages(e_self)
            by_id2 = {row['id']: row for row in json.loads(msgs2[1]['content'])['recent_messages']}
            self.assertEqual(by_id2['msg-other-2'].get('target'), '在叫别人')

            # parse sets mentioned_other when QQ-@ addresses someone else cleanly
            ev_at, _ = c.parse({
                'post_type': 'message', 'message_type': 'group',
                'group_id': '100000002', 'user_id': '100000004', 'self_id': '100000000',
                'message_id': 'msg-at-other', 'time': now,
                'sender': {'nickname': '群友B'},
                'message': [{'type': 'at', 'data': {'qq': '100000006'}}, {'type': 'text', 'data': {'text': ' 怎么不说话'}}],
            }, now)
            self.assertIsNotNone(ev_at)
            self.assertTrue(ev_at.mentioned_other)
        finally:
            audit.close()
            store.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
