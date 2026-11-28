"""Regression tests for expanded persona forms, per-persona weights, and custom combos."""
from __future__ import annotations

import json
import random
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / 'controller'):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from fastapi import FastAPI
from fastapi.testclient import TestClient

import style_guard
from chatlocal import persona_forms
from chatlocal.closure import Closure
from chatlocal.mcp_access import MCPAccess
from chatlocal.persona_admin import PersonaAdmin
from chatlocal.persona_form_routes import install_persona_form_routes
from chatlocal.store import Store
from smoke_memory_and_delivery import _IsolatedEnv, _model_resp, ctrl_mod


class PersonaFormsCatalogAndSplitTest(unittest.TestCase):
    def test_builtin_catalog_expanded_and_split_pure_love_vs_yandere(self):
        items = {item['id']: item for item in persona_forms.FORMS}
        expected = {
            'sunny', 'considerate', 'sly', 'gentle',
            'pure_love', 'yandere', 'mensao', 'mesugaki',
            'tsundere', 'clingy', 'lazy', 'cool', 'curious', 'chuuni', 'banter',
        }
        self.assertTrue(expected.issubset(items.keys()))
        self.assertEqual(items['mensao']['label'], '闷骚色狼版')
        self.assertEqual(items['mesugaki']['label'], '雌性小鬼版')
        self.assertEqual(items['pure_love']['label'], '纯爱版')
        self.assertEqual(items['yandere']['label'], '病娇版')

        # Admin and others both see yandere as 病娇版 and pure_love as 纯爱版.
        self.assertEqual(persona_forms.form_meta(items['yandere'], 'admin')['label'], '病娇版')
        self.assertEqual(persona_forms.form_meta(items['yandere'], 'others')['label'], '病娇版')
        self.assertEqual(persona_forms.form_meta(items['pure_love'], 'admin')['label'], '纯爱版')
        self.assertNotEqual(items['pure_love']['prompt'], items['yandere']['prompt'])
        self.assertIn('不放威胁狠话', items['pure_love']['admin_prompt'])
        self.assertIn('小本本', items['yandere']['admin_prompt'])

        # All built-in prompts must stay compatible with style_guard and preface rules.
        for item in persona_forms.FORMS:
            for field in ('prompt', 'admin_prompt'):
                text = item.get(field) or ''
                if not text:
                    continue
                checked = style_guard.analyze(text)
                self.assertEqual(checked['hard'], [], (item['id'], field, checked))
                self.assertEqual(checked['local_labels'], [], (item['id'], field, checked))


class PersonaFormsWeightsAndSelectorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-forms-'))
        self.addCleanup(lambda: __import__('shutil').rmtree(self.tmp, ignore_errors=True))
        self.db = self.tmp / 'admin.sqlite3'
        self.cards = self.tmp / 'personas'
        self.cards.mkdir()
        (self.cards / 'card_a.md').write_text('# 星糖\n核心设定。', encoding='utf-8')
        (self.cards / 'card_b.md').write_text('# 小晴\n另一张卡。', encoding='utf-8')

    def test_per_persona_and_per_audience_weights_are_isolated(self):
        persona_forms.set_weights('card_a', 'admin', {'mensao': 80, 'pure_love': 20}, path=self.db)
        persona_forms.set_weights('card_a', 'others', {'banter': 60, 'cool': 40}, path=self.db)
        persona_forms.set_weights('card_b', 'admin', {'yandere': 100}, path=self.db)

        self.assertAlmostEqual(
            persona_forms.normalized_weights('card_a', 'admin', path=self.db)['mensao'], 0.8)
        self.assertAlmostEqual(
            persona_forms.normalized_weights('card_a', 'others', path=self.db)['banter'], 0.6)
        self.assertEqual(
            persona_forms.normalized_weights('card_b', 'admin', path=self.db), {'yandere': 1.0})
        # card_b others defaults to daily_random (3-4 forms, summing to 100%).
        self.assertEqual(persona_forms.profile_config('card_b', 'others', path=self.db)['mode'], 'daily_random')
        pool_b = persona_forms.daily_pool('card_b', 'others', path=self.db)['weights']
        self.assertTrue(3 <= len(pool_b) <= 4, pool_b)
        self.assertEqual(sum(pool_b.values()), 100)
        self.assertTrue(all(v >= 10 for v in pool_b.values()))
        self.assertAlmostEqual(
            sum(persona_forms.normalized_weights('card_b', 'others', path=self.db).values()), 1.0)

    def test_others_daily_random_mode_switches_across_days_and_rerolls(self):
        day1 = 1794952800.0  # 2026-11-18
        day2 = day1 + 86400  # 2026-11-19
        p1 = persona_forms.daily_pool('card_b', 'others', path=self.db, now=day1)['weights']
        p1_again = persona_forms.daily_pool('card_b', 'others', path=self.db, now=day1)['weights']
        p2 = persona_forms.daily_pool('card_b', 'others', path=self.db, now=day2)['weights']
        self.assertEqual(p1, p1_again)
        self.assertTrue(3 <= len(p1) <= 4)
        self.assertTrue(3 <= len(p2) <= 4)
        self.assertNotEqual(p1, p2)

        # FormSelector rolls within today's 3-4 picked forms on every turn.
        selector = persona_forms.FormSelector(path=self.db)
        rng = random.Random(99)
        seen = set()
        for idx in range(200):
            f, text = selector.select('card_b', 'g1', False, rng, day1 + idx, is_admin=False)
            self.assertIn(f, p1)
            self.assertIn('今天的表达形态是', text)
            seen.add(f)
        self.assertEqual(seen, set(p1.keys()))

        # Direct hold works until reroll_daily invalidates it immediately.
        first_f, _ = selector.select('card_b', 'g2', False, rng, day1 + 500, is_admin=False)
        held_f, _ = selector.select('card_b', 'g2', True, rng, day1 + 530, is_admin=False)
        self.assertEqual(first_f, held_f)

        # Force a different pool by excluding previously picked forms or rerolling until distinct.
        persona_forms.set_profile_settings('card_b', 'others', excluded=[first_f], path=self.db, now=day1)
        new_pool = persona_forms.daily_pool('card_b', 'others', path=self.db, now=day1)['weights']
        self.assertNotIn(first_f, new_pool)
        after_f, _ = selector.select('card_b', 'g2', True, rng, day1 + 535, is_admin=False)
        self.assertIn(after_f, new_pool)
        self.assertNotEqual(after_f, first_f)

        # Switching to manual_weights and back preserves manual weights.
        persona_forms.set_weights('card_b', 'others', {'mesugaki': 100}, path=self.db, now=day1)
        self.assertEqual(persona_forms.profile_config('card_b', 'others', path=self.db)['mode'], 'manual_weights')
        self.assertEqual(persona_forms.normalized_weights('card_b', 'others', path=self.db, now=day1), {'mesugaki': 1.0})
        persona_forms.set_profile_settings('card_b', 'others', mode='daily_random', path=self.db, now=day1)
        self.assertEqual(persona_forms.profile_config('card_b', 'others', path=self.db)['mode'], 'daily_random')
        self.assertEqual(persona_forms.raw_weights('card_b', 'others', path=self.db)['weights']['mesugaki'], 100.0)

        # Excluding too many forms (< 3 remaining) raises ValueError.
        all_ids = [item['id'] for item in persona_forms.catalog(path=self.db, include_disabled=False)]
        with self.assertRaises(ValueError):
            persona_forms.set_profile_settings('card_b', 'others', excluded=all_ids[:-2], path=self.db, now=day1)

        # Validation rejects empty/negative/all-zero/unknown.
        with self.assertRaises(ValueError):
            persona_forms.set_weights('card_a', 'admin', {'sunny': 0, 'mensao': 0}, path=self.db)
        with self.assertRaises(ValueError):
            persona_forms.set_weights('card_a', 'admin', {'mensao': -5}, path=self.db)
        with self.assertRaises(ValueError):
            persona_forms.set_weights('card_a', 'admin', {'nonexistent': 10}, path=self.db)

    def test_per_turn_reroll_distribution_and_immediate_hold_invalidation(self):
        persona_forms.set_weights('card_a', 'admin', {'mensao': 80, 'pure_love': 20}, path=self.db)
        selector = persona_forms.FormSelector(path=self.db)
        rng = random.Random(20261118)
        counts = {'mensao': 0, 'pure_love': 0}
        for i in range(500):
            form, text = selector.select('card_a', 'g1', False, rng, 1000.0 + i, is_admin=True)
            self.assertIn(form, counts)
            self.assertIn('今天的表达形态是', text)
            counts[form] += 1
        self.assertGreater(counts['mensao'], 350)
        self.assertGreater(counts['pure_love'], 60)

        # Direct interaction holds within HOLD_SECONDS when weights stay valid.
        persona_forms.set_weights('card_a', 'others', {'sly': 100}, path=self.db)
        f1, _ = selector.select('card_a', 'g2', False, rng, 2000.0, is_admin=False)
        self.assertEqual(f1, 'sly')
        f2, _ = selector.select('card_a', 'g2', True, rng, 2060.0, is_admin=False)
        self.assertEqual(f2, 'sly')

        # As soon as weights drop 'sly' to 0, direct hold must NOT keep returning 'sly'.
        persona_forms.set_weights('card_a', 'others', {'banter': 100}, path=self.db)
        f3, text3 = selector.select('card_a', 'g2', True, rng, 2065.0, is_admin=False)
        self.assertEqual(f3, 'banter')
        self.assertIn('损友互怼版', text3)

        # Non-admin private chat still gets no form; manual daily pin overrides roll.
        self.assertEqual(selector.select('card_a', 'private:123', True, rng, 2070.0, is_admin=False), ('', ''))
        persona_forms.set_form('card_a', 'yandere', path=self.db, now=2075.0, audience='admin')
        f4, text4 = selector.select('card_a', 'g1', False, rng, 2075.0, is_admin=True)
        self.assertEqual(f4, 'yandere')
        self.assertIn('病娇版', text4)
        persona_forms.clear_today('card_a', path=self.db, now=2075.0, audience='admin')

    def test_custom_form_crud_safety_and_persona_admin_lifecycle(self):
        created = persona_forms.save_custom_form({
            'label': '嘴硬猫系版',
            'hint': '嘴硬吐槽但偏心。',
            'prompt': '平时说话利落短句，嘴上爱吐槽但动作还是配合，不写动作旁白。',
            'admin_label': '贴贴猫系版',
            'admin_prompt': '对管理者软乎乎粘人，嘴硬两句就顺毛配合，不写动作旁白。',
            'traits': {'tone': ['tsundere'], 'rhythm': ['crisp'], 'based_on': 'tsundere'},
        }, path=self.db)
        cid = created['id']
        self.assertFalse(created['builtin'])
        self.assertEqual(created['traits']['based_on'], 'tsundere')

        # Cannot collide with built-in IDs.
        with self.assertRaises(ValueError):
            persona_forms.save_custom_form({'id': 'sunny', 'label': '重复', 'prompt': '不允许覆盖内置。'}, path=self.db)

        persona_forms.set_weights('card_a', 'admin', {cid: 100}, path=self.db)
        persona_forms.set_weights('card_a', 'others', {cid: 100}, path=self.db)
        selector = persona_forms.FormSelector(path=self.db)
        rng = random.Random(7)
        f_adm, t_adm = selector.select('card_a', 'g1', False, rng, 1000.0, is_admin=True)
        f_oth, t_oth = selector.select('card_a', 'g1', False, rng, 1001.0, is_admin=False)
        self.assertEqual((f_adm, f_oth), (cid, cid))
        self.assertIn('贴贴猫系版', t_adm)
        self.assertIn('嘴硬猫系版', t_oth)
        self.assertIn('唯一亲人（主人）', t_adm)

        # Duplicate and delete persona via PersonaAdmin keeps weights isolated in self.db.
        admin = PersonaAdmin(self.cards, self.db)
        admin.duplicate('card_a', {'new_id': 'card_a_copy'})
        self.assertEqual(persona_forms.normalized_weights('card_a_copy', 'admin', path=self.db), {cid: 1.0})
        admin.delete('card_a_copy')
        self.assertNotEqual(persona_forms.normalized_weights('card_a', 'admin', path=self.db), {})

        # Deleting custom form strips it from weights and safely falls back to defaults.
        persona_forms.delete_custom_form(cid, path=self.db)
        fallback = persona_forms.normalized_weights('card_a', 'admin', path=self.db)
        self.assertIn('sunny', fallback)
        self.assertNotIn(cid, fallback)


class PersonaFormsHTTPAndControllerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-forms-http-'))
        self.addCleanup(lambda: __import__('shutil').rmtree(self.tmp, ignore_errors=True))
        self.db = self.tmp / 'admin.sqlite3'
        self.cards = self.tmp / 'personas'
        self.cards.mkdir()
        (self.cards / '做你自己.md').write_text('# 星糖\n你是星糖。', encoding='utf-8')
        (self.cards / 'second.md').write_text('# 第二人格\n另一张卡。', encoding='utf-8')

        self.app = FastAPI()
        self.app.state.tulpa_controller = SimpleNamespace(
            configuration=lambda: {'persona_id': '做你自己', 'bot_qq': '999'},
            controller=None,
        )
        install_persona_form_routes(self.app, db_path=self.db, personas_dir=self.cards)
        self.client = TestClient(self.app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000))
        self.addCleanup(self.client.close)
        self.hdr = {'X-Tulpa-UI': '1'}

    def test_http_crud_per_persona_weights_and_custom_forms(self):
        # Write without X-Tulpa-UI must fail 403.
        forbidden = self.client.put('/api/admin/persona-form', json={'enabled': False})
        self.assertEqual(forbidden.status_code, 403)

        snap = self.client.get('/api/admin/persona-form').json()
        self.assertTrue(snap['ok'])
        self.assertEqual(snap['persona_id'], '做你自己')
        self.assertEqual({p['id'] for p in snap['personas']}, {'做你自己', 'second'})
        self.assertGreaterEqual(len(snap['catalog']), 15)
        self.assertEqual(snap['modes']['admin'], 'manual_weights')
        self.assertEqual(snap['modes']['others'], 'daily_random')
        others_pool = snap['daily_pools']['others']['weights']
        self.assertTrue(3 <= len(others_pool) <= 4)
        self.assertEqual(sum(others_pool.values()), 100)
        self.assertTrue(len(snap['combo_dimensions']) >= 4)

        # Reroll daily lineup and exclude a form via HTTP.
        rerolled = self.client.put('/api/admin/persona-form', headers=self.hdr, json={
            'persona_id': '做你自己',
            'audience': 'others',
            'reroll_daily': True,
        })
        self.assertEqual(rerolled.status_code, 200, rerolled.text)
        self.assertEqual(sum(rerolled.json()['daily_pools']['others']['weights'].values()), 100)
        excl_res = self.client.put('/api/admin/persona-form', headers=self.hdr, json={
            'persona_id': '做你自己',
            'audience': 'others',
            'excluded': ['yandere'],
        })
        self.assertEqual(excl_res.status_code, 200, excl_res.text)
        self.assertNotIn('yandere', excl_res.json()['daily_pools']['others']['weights'])

        # Create custom form via HTTP.
        created = self.client.post('/api/admin/persona-form/custom?persona_id=做你自己', headers=self.hdr, json={
            'label': '电波系测试版',
            'prompt': '说话带一点奇思妙想，轻快跳脱，不写动作旁白。',
            'traits': {'tone': ['chuuni'], 'rhythm': ['bouncy']},
        })
        self.assertEqual(created.status_code, 200, created.text)
        cid = created.json()['created']['id']

        # Save distinct weights for '做你自己' and 'second'.
        r1 = self.client.put('/api/admin/persona-form', headers=self.hdr, json={
            'persona_id': '做你自己',
            'audience': 'admin',
            'weights': {'mensao': 50, cid: 50},
        })
        self.assertEqual(r1.status_code, 200, r1.text)
        self.assertEqual(r1.json()['profiles']['admin']['mensao'], 50)
        self.assertEqual(r1.json()['profiles']['admin'][cid], 50)

        r2 = self.client.put('/api/admin/persona-form', headers=self.hdr, json={
            'persona_id': 'second',
            'audience': 'admin',
            'weights': {'yandere': 100},
        })
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(r2.json()['profiles']['admin']['yandere'], 100)

        # Verify '做你自己' still retains its own profile.
        check_first = self.client.get('/api/admin/persona-form?persona_id=做你自己').json()
        self.assertEqual(check_first['profiles']['admin']['mensao'], 50)

        # Edit and delete custom form.
        upd = self.client.put(f'/api/admin/persona-form/custom/{cid}?persona_id=做你自己', headers=self.hdr, json={
            'label': '电波修改版',
        })
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()['updated']['label'], '电波修改版')

        deleted = self.client.delete(f'/api/admin/persona-form/custom/{cid}?persona_id=做你自己', headers=self.hdr)
        self.assertEqual(deleted.status_code, 200)
        self.assertNotIn(cid, deleted.json()['snapshot']['weights_raw']['admin'])

    def test_controller_and_closure_use_dynamic_weights(self):
        env = _IsolatedEnv('forms-controller')
        self.addCleanup(env.close)
        admin_db = env.tmp / 'admin.sqlite3'
        persona_forms.set_weights('做你自己', 'admin', {'mensao': 100}, path=admin_db)

        from chatlocal.budget_ledger import BudgetLedger
        ledger = BudgetLedger(env.access)
        closure = Closure(
            env.access, ledger,
            forms=persona_forms.FormSelector(path=admin_db),
        )
        closure.admin_qq = env.cfg['admin']['admin_qq']
        env.ctrl.closure = closure
        env.ctrl.personality_id = '做你自己'

        captured = []
        def handler(payload):
            captured.append(payload['messages'])
            return _model_resp(payload, {'kind': 'chat', 'text': '我才没乱看呢。', 'sources': [], 'evidence': 'supported', 'playful': True})

        env.attach_model(handler)
        now = env.clock_val[0]
        raw = {
            'post_type': 'message', 'message_type': 'group',
            'self_id': env.cfg['bot_qq'], 'group_id': '100000002',
            'user_id': env.cfg['admin']['admin_qq'], 'message_id': 'm1',
            'time': int(now), 'sender': {'nickname': '主人'},
            'message': [{'type': 'at', 'data': {'qq': env.cfg['bot_qq']}}, {'type': 'text', 'data': {'text': ' 在干嘛'}}],
        }
        rid, _ = closure.begin(raw, admin=env.cfg['admin']['admin_qq'], allowed_groups=env.cfg['authorized_groups'])
        event = ctrl_mod.Event('100000002', env.cfg['admin']['admin_qq'], 'm1', '@星糖 在干嘛', now, now, True, False, 0)
        event.record_id = rid
        event.personality_id = '做你自己'
        self.assertTrue(env.ctrl.participate(event))
        env.ctrl.history[event.group].append(event)
        env.ctrl._reply(event)
        self.assertEqual(event.delivery_state, 'sent')
        self.assertEqual(getattr(event, 'persona_form_id', ''), 'mensao')
        self.assertTrue(captured)
        system_msg = captured[0][0]['content']
        self.assertIn('闷骚色狼版', system_msg)


if __name__ == '__main__':
    unittest.main()
