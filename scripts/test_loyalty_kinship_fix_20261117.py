"""Regression tests for 2026-11-17 loyalty/kinship binding, attention protection,
memory consolidation race fix, style_guard narrowing, and master account correction.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / 'controller'):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import controller as ctrl_mod
import fish_policy as fp
import style_guard
from chatlocal import loyalty
from chatlocal.controller_capabilities import ControllerCapabilities
from chatlocal.memory_facts import Facts
from chatlocal.relationship import KINSHIP_ROLE, RelationshipState, initialize as init_rel
from chatlocal.store import Store, tokens
from chatlocal.tulpa import Tulpa, collect as tulpa_collect, fingerprint as tulpa_fingerprint


class LoyaltyPersonaAndDirectiveTest(unittest.TestCase):
    def test_persona_card_restores_kinship_and_anti_poaching_rules(self):
        card = (ROOT / 'chatlocal' / 'prompts' / 'mcp_chat' / '做你自己.md').read_text(encoding='utf-8')
        for required in (
            '星糖', '腹黑', '少女伙伴', '小本本', '绝不写括号动作', '绝不学群里其他 AI 的口癖',
            '100000001', '唯一的亲人与绝对归属', '终身供养合同', '高于一切普通群友及同群其他 AI',
        ):
            self.assertIn(required, card)
        for forbidden in ('抱紧靠垫', '捏捏裙角', '呆毛晃了晃', '耳朵垂下来', '鼓起脸', '鼓脸', '不必维持某一种固定审美', '单字或词组形态'):
            self.assertNotIn(forbidden, card)

    def test_loyalty_directive_triggers_on_poaching_and_admin_turns(self):
        cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text(encoding='utf-8'))
        cfg['admin']['admin_qq'] = '100000001'
        history = {
            '100000002': [
                SimpleNamespace(user='100000004', nickname='群友B', text='那我就关上门，星糖我带走养着，签终身供养合同'),
            ]
        }
        holder = SimpleNamespace(c=cfg, history=history)

        ev_poach = SimpleNamespace(group='100000002', user='100000004', text='赠送围脖 还是和我走吧')
        out_poach = loyalty.for_controller(holder, ev_poach)
        self.assertIn('唯一亲人与主人', out_poach)
        self.assertIn('铁杆归属提醒', out_poach)
        self.assertIn('严禁接', out_poach)

        ev_admin = SimpleNamespace(group='100000002', user='100000001', text='别管小念，我来保你，认认真真写')
        out_admin = loyalty.for_controller(holder, ev_admin)
        self.assertIn('主人指令优先', out_admin)
        self.assertIn('不得拿别的 Bot 没点头', out_admin)


class MemoryRaceAndStyleGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-loyalty-mem-'))
        self.store = Store(self.tmp / 'chats.sqlite3')
        self.tulpa = Tulpa(self.store)
        with self.store.connect() as db:
            init_rel(db)
        self.rel = RelationshipState(self.store)

        self.cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text(encoding='utf-8'))
        self.cfg.update(mode='observe', bot_qq='100000000', authorized_groups=['100000002'], reply_groups=['100000002'])
        self.cfg['admin']['admin_qq'] = '100000001'
        self.ctrl_store = ctrl_mod.Store(self.tmp / 'ctrl.sqlite3')
        self.audit = ctrl_mod.Audit(self.tmp / 'audit')
        self.ctrl = ctrl_mod.Controller(
            self.cfg, self.ctrl_store, self.audit,
            persona='# 星糖\n你是星糖。', personality_id='做你自己',
        )
        fake_chat = SimpleNamespace(
            access=None, actions=None,
            media=SimpleNamespace(access=None, library=SimpleNamespace(), root=self.tmp),
        )
        self.caps = ControllerCapabilities(None, self.ctrl, fake_chat, self.tulpa, relationship=self.rel)
        self.caps.media = None
        self.caps.context = lambda _e: {'sticker_opportunity': {}}
        self.ctrl.capabilities = self.caps

    def tearDown(self):
        self.ctrl_store.close()
        self.audit.close()

    def test_background_tulpa_consolidation_does_not_invalidate_inflight_reply(self):
        cid = '100000000:group:100000002:persona:做你自己'
        with self.store.connect() as db:
            db.execute(
                "INSERT INTO tulpa_scopes(id,platform,conversation_id,kind,total,processed,automatic,manual,revision,valid) "
                "VALUES(1,'qq',?,'group',60,0,?,'',1,1)",
                (cid, '稳定观察：自动记忆初始。' + ('x' * 1300)),  # > 1200 chars and <= 2048 UTF-8 bytes
            )
            mids = []
            for idx in range(55):
                is_self = 1 if idx == 1 else 0
                cur = db.execute(
                    "INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,timestamp,content,is_self,source_id,conversation_type) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,'group')",
                    (f'k-{idx}', 'qq', cid, '群', '100000000' if is_self else '100000001',
                     '星糖' if is_self else '新进小叮当', 1_800_000_000_000 + idx * 1000,
                     f'群聊消息内容第{idx}条，大家继续测试对话。', is_self, f'src-{idx}'),
                )
                mid = cur.lastrowid
                mids.append(mid)
                db.execute('INSERT INTO message_fts(rowid,terms) VALUES(?,?)', (mid, tokens(f'消息 {idx}')))
                if is_self:
                    db.execute("UPDATE messages SET reply_to=? WHERE id=?", (json.dumps({'source_id': 'src-0'}), mid))
                tulpa_collect(db, mid)

        ev = ctrl_mod.Event('100000002', '100000001', 'poke:100000002:100000001:999', ' 拍了拍你', 1800000100.0, 1800000100.0, True, False, 0)
        ev.nickname = '新进小叮当'
        msgs, _ = self.ctrl.messages(ev)
        self.assertIn('长期亲属关系', msgs[0]['content'])
        self.assertIn('唯一亲人（主人）', msgs[1]['content'])
        self.assertTrue(getattr(ev, 'memory_digest', ''))
        self.assertTrue(self.caps.memory_valid(ev))

        # Repro morning 08:47:02 race: MemoryWorker runs Tulpa.consolidate() while reply is ready to send.
        seen_payloads = []

        def fake_provider(payload):
            seen_payloads.append(payload)
            return {'memory': '新批次更新后的自动观察总结，完全不同。', 'evidence_ids': [payload['stage'][0]['id']]}

        res = self.tulpa.consolidate(1, provider=fake_provider, admin_qq='100000001')
        self.assertEqual(res['status'], 'updated')
        self.assertIn('anchors', seen_payloads[0])
        self.assertTrue(any(item.get('role') == 'admin' for item in seen_payloads[0]['stage'] + seen_payloads[0]['context']))
        # Background consolidation must NOT invalidate in-flight reply!
        self.assertTrue(self.caps.memory_valid(ev))
        self.assertFalse(self.ctrl.generation_block(ev))

        # Explicit manual memory edits MUST still invalidate!
        detail = self.tulpa.detail(1)
        self.tulpa.edit(1, '人工修订的新约束', detail['revision'])
        self.assertFalse(self.caps.memory_valid(ev))
        self.assertEqual(self.ctrl.generation_block(ev), 'memory_changed')

    def test_withdrawn_fact_or_deleted_episode_source_still_invalidates(self):
        cid = '100000000:group:100000002:persona:做你自己'
        with self.store.connect() as db:
            cur = db.execute(
                "INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,timestamp,content,is_self,source_id,conversation_type) "
                "VALUES('d1','qq',?,'群','100000001','主人',1800000000000,'我喜欢乌龙茶',0,'src-tea','group')",
                (cid,),
            )
            db.execute('INSERT INTO message_fts(rowid,terms) VALUES(?,?)', (cur.lastrowid, tokens('乌龙茶')))
            ep_ts = int((time.time() - 60) * 1000)
            cur_ep = db.execute(
                "INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,timestamp,content,is_self,source_id,conversation_type) "
                "VALUES('d2','qq',?,'群','100000001','主人',?,'昨天在老街买了一盒白毫银针礼盒',0,'src-ep','group')",
                (cid, ep_ts),
            )
            ep_mid = cur_ep.lastrowid
            db.execute('INSERT INTO message_fts(rowid,terms) VALUES(?,?)', (ep_mid, tokens('昨天在老街买了一盒白毫银针礼盒')))
            ep_row = db.execute('SELECT * FROM messages WHERE id=?', (ep_mid,)).fetchone()
        facts = Facts(self.tulpa)
        target, _ = self.caps.memory_target(ctrl_mod.Event('100000002', '100000001', 'm', '乌龙茶', 1.0, 1.0, True, False, 0))
        saved = facts.save(target, source_id='src-tea', text='我喜欢乌龙茶', proposer='100000001', nature='preference', summary='主人喜欢乌龙茶')
        ev = ctrl_mod.Event('100000002', '100000001', 'q1', '我喜欢喝啥茶', 2.0, 2.0, True, False, 0)
        self.caps.recall(ev)
        ev.memory_digest = self.caps.memory_guard_digest(ev)
        self.assertTrue(self.caps.memory_valid(ev))

        facts.update(saved['id'], '', 1, delete=True)
        self.assertFalse(self.caps.memory_valid(ev))

        with self.store.connect() as db:
            scope_id = db.execute(
                'SELECT id FROM tulpa_scopes WHERE platform=? AND conversation_id=?',
                ('qq', cid),
            ).fetchone()['id']
            cur_te = db.execute(
                "INSERT INTO tulpa_episodes(scope_id,person_id,episode_key,incoming,outgoing,context,fingerprints,timestamp,epoch,valid,scenario,intent) "
                "VALUES(?,'100000001','ep-tea',?,'[]','[]',?,?,1,1,'[]','[]')",
                (scope_id, json.dumps([ep_mid]), json.dumps({str(ep_mid): tulpa_fingerprint(ep_row)}), ep_ts),
            )
            db.execute('INSERT INTO tulpa_episode_fts(rowid,terms) VALUES(?,?)', (cur_te.lastrowid, tokens('昨天在老街买了一盒白毫银针礼盒')))

        ev_ep = ctrl_mod.Event('100000002', '100000001', 'q2', '还记得老街那个白毫银针礼盒吗', 3.0, 3.0, True, False, 0)
        recalled_ep = self.caps.recall(ev_ep)
        self.assertIn('白毫银针礼盒', recalled_ep)
        self.assertIn(ep_mid, getattr(ev_ep, 'memory_episode_ids', ()))
        ev_ep.memory_digest = self.caps.memory_guard_digest(ev_ep)
        self.assertTrue(self.caps.memory_valid(ev_ep))

        with self.store.connect() as db:
            db.execute('DELETE FROM messages WHERE id=?', (ep_mid,))
        self.assertFalse(self.caps.memory_valid(ev_ep))

    def test_style_guard_preserves_spoken_denial_while_catching_ai_binary(self):
        spoken = '不是触发防御啦，是我自己画的合同线，哈基米没点头我就只敢写到喂糖为止嘛。'
        self.assertEqual(style_guard.finalize(spoken), spoken)

        cliche_er = '我不是偷懒，而是在认真思考。'
        self.assertEqual(style_guard.finalize(cliche_er), '我在认真思考。')

        cliche_that = '那不是冷淡，那是困了。'
        self.assertEqual(style_guard.finalize(cliche_that), '困了。')


class AttentionAndKinshipBindingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-att-kin-'))
        self.store = Store(self.tmp / 'chats.sqlite3')
        with self.store.connect() as db:
            init_rel(db)
        self.rel = RelationshipState(self.store)

    def test_attention_protects_admin_recall_during_cooling(self):
        now = 1_800_000_000.0
        bot_qq = '100000000'
        ev_admin = SimpleNamespace(group='100000002', user='100000001', mid='a1', text='还是回来吧，给你发糖糖', received=now)
        hist = [SimpleNamespace(user=bot_qq, mid='b0', text='签约可以哦', received=now - 3.4)]
        hf = {'mode': 'focus', 'in_focus': True, 'last_bot_at': now - 3.4, 'last_bot_user': '100000004', 'recent_sends_3m': 5, 'bot_bursts': 0}

        res_admin = fp.attention(ev_admin, hist, bot_id=bot_qq, now=now, heartflow=hf, relationship_factor=1.185, is_admin=True)
        self.assertEqual(res_admin['action'], 'react')
        self.assertIn('admin_kinship', res_admin['reasons'])

        # Admin explicitly addressing another bot still yields instead of intruding.
        ev_other = SimpleNamespace(group='100000002', user='100000001', mid='a2', text='哈基米出来看看', received=now)
        res_other = fp.attention(ev_other, hist, bot_id=bot_qq, now=now, heartflow=hf, is_admin=True, other_names=('哈基米',), self_names=('星糖',))
        self.assertIn(res_other['action'], ('ignore', 'observe'))

    def test_controller_queues_inflight_admin_interjection_instead_of_busy_drop(self):
        cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text(encoding='utf-8'))
        cfg.update(mode='live', bot_qq='100000000', authorized_groups=['100000002'], reply_groups=['100000002'])
        cfg['admin']['admin_qq'] = '100000001'
        cfg['admin']['presence_check'] = False
        store = ctrl_mod.Store(self.tmp / 'ctrl.sqlite3')
        audit = ctrl_mod.Audit(self.tmp / 'audit')
        try:
            now = 1_800_000_000.0
            ctrl = ctrl_mod.Controller(cfg, store, audit, persona='# 星糖\n你是星糖。', clock=lambda: now)
            ctrl.inflight.add('100000002')
            active = ctrl_mod.Event('100000002', '100000001', 'poke-1', ' 拍了拍你', now - 2, now - 2, True, False, 0)
            active.send_started = True
            ctrl.active_events['100000002'] = active

            res = ctrl._ingest_impl({
                'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
                'user_id': 100000001, 'self_id': 100000000, 'message_id': 'admin-q',
                'time': int(now), 'sender': {'nickname': '新进小叮当'},
                'message': [{'type': 'text', 'data': {'text': '？？？？'}}],
            })
            self.assertEqual(res, 'inflight_queued')
            self.assertFalse(active.superseded)
        finally:
            store.close()
            audit.close()

    def test_relationship_kinship_persists_and_stays_distinct(self):
        self.rel.ensure_kinship('100000000', '做你自己', '100000002', '100000001')
        st = self.rel.observe_message('100000000', '做你自己', '100000002', '100000001', '早安', message_id='m1', direct=True, is_admin=True)
        self.assertEqual(st['role'], KINSHIP_ROLE)
        self.assertTrue(st['kinship'])
        self.assertGreaterEqual(st['trust'], .92)
        self.assertIn('唯一认定的亲人', st['note_text'])

        other = self.rel.status('100000000', '做你自己', '100000002', '100000004')
        self.assertFalse(other['kinship'])
        self.assertNotIn('唯一认定的亲人', other['note_text'])

    def test_isolated_databases_match_fixed_configuration(self):
        from chatlocal.mcp_access import MCPAccess
        from chatlocal.master_control import MasterControl
        from chatlocal.relationship import KINSHIP_NOTE
        access = MCPAccess(self.store, path=self.tmp / 'mcp-access.sqlite3')
        MasterControl(access).add_account('100000001', operator='synthetic acceptance')
        self.rel.ensure_kinship('100000000', '做你自己', 'private:100000001', '100000001')
        with self.store.connect() as db:
            for sid in (1, 4):
                db.execute('INSERT INTO tulpa_scopes(id,platform,conversation_id,kind,automatic) VALUES(?,?,?,?,?)',
                           (sid, 'qq', 'synthetic:'+str(sid), 'direct', KINSHIP_NOTE))
        acc_path = access.path
        chats_path = self.store.path
        acc = sqlite3.connect(f'file:{acc_path.as_posix()}?mode=ro', uri=True)
        masters = [r[0] for r in acc.execute('SELECT qq FROM master_accounts WHERE enabled=1')]
        self.assertEqual(masters, ['100000001'])
        acc.close()

        chats = sqlite3.connect(f'file:{chats_path.as_posix()}?mode=ro', uri=True)
        rel_row = chats.execute(
            "SELECT role, trust, familiarity FROM relationship_state WHERE group_id='private:100000001' AND contact_id='100000001' AND persona_id='做你自己'"
        ).fetchone()
        self.assertIsNotNone(rel_row)
        self.assertEqual(rel_row[0], KINSHIP_ROLE)
        self.assertGreaterEqual(rel_row[1], .92)

        for sid in (1, 4):
            auto = chats.execute('SELECT automatic FROM tulpa_scopes WHERE id=?', (sid,)).fetchone()[0]
            self.assertNotIn('实际关系未确认', auto)
            self.assertNotIn('助手设定用语', auto)
        chats.close()

    def test_unpaused_continue_enters_chat_instead_of_false_admin_resume(self):
        cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text(encoding='utf-8'))
        cfg.update(mode='live', bot_qq='100000000', authorized_groups=['100000002'], reply_groups=['100000002'])
        cfg['admin'].update(admin_qq='100000001', presence_check=False)
        cfg['behavior'].update(continuation_seconds=45, send_cooldown_seconds=1, user_cooldown_seconds=1)
        sent = []

        class _FakeSender:
            def verify_identity(self): return True
            def master_present(self, g, u): return True
            def send(self, g, t):
                sent.append(('group', str(g), t))
                return 'm-sent-' + str(len(sent))
            def send_private_text(self, u, t):
                sent.append(('private', str(u), t))
                return 'm-priv-' + str(len(sent))

        store = ctrl_mod.Store(self.tmp / 'ctrl-continue.sqlite3')
        audit = ctrl_mod.Audit(self.tmp / 'audit-continue')
        try:
            now = 1_800_000_000.0
            ctrl = ctrl_mod.Controller(cfg, store, audit, sender=_FakeSender(), persona='# 星糖\n你是星糖。', clock=lambda: now)
            gh = ctrl_mod.digest('100000002')
            uh = ctrl_mod.digest('100000002:100000001')
            sid = store.new_send(gh, uh, False, now - 5)
            store.sent(sid, 'bot-prev-1')

            # 1) Unpaused group chat: bare "继续" must continue conversation, NEVER send "普通暂停已恢复".
            res_cont = ctrl._ingest_impl({
                'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
                'user_id': 100000001, 'self_id': 100000000, 'message_id': 'c-1',
                'time': int(now), 'sender': {'nickname': '新进小叮当'},
                'message': [{'type': 'text', 'data': {'text': '继续'}}],
            })
            self.assertEqual(res_cont, 'queued')
            self.assertEqual(ctrl.pending['100000002'][0].trigger, 'continuation')
            self.assertEqual(ctrl.pending['100000002'][0].text, '继续')
            self.assertFalse(any('普通暂停已恢复' in x[2] for x in sent))

            # 2) Unpaused private chat: bare "继续" enters private_admin chat.
            ctrl.pending.clear()
            res_priv = ctrl._ingest_impl({
                'post_type': 'message', 'message_type': 'private',
                'user_id': 100000001, 'self_id': 100000000, 'message_id': 'c-2',
                'time': int(now), 'sender': {'nickname': '新进小叮当'},
                'message': [{'type': 'text', 'data': {'text': '继续'}}],
            })
            self.assertEqual(res_priv, 'queued')
            self.assertEqual(ctrl.pending['private:100000001'][0].text, '继续')

            # 3) Even when resume_text == '继续' in parse() while unpaused.
            cfg_alt = json.loads(json.dumps(cfg))
            cfg_alt['admin']['resume_text'] = '继续'
            store2 = ctrl_mod.Store(self.tmp / 'ctrl-continue-2.sqlite3')
            try:
                ctrl2 = ctrl_mod.Controller(cfg_alt, store2, audit, sender=_FakeSender(), persona='# 星糖\n你是星糖。', clock=lambda: now)
                parsed_ev, parsed_err = ctrl2.parse({
                    'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
                    'user_id': 100000001, 'self_id': 100000000, 'message_id': 'c-3',
                    'time': int(now), 'sender': {'nickname': '新进小叮当'},
                    'message': [{'type': 'text', 'data': {'text': '继续'}}],
                }, now)
                self.assertEqual(parsed_err, '')
                self.assertEqual(parsed_ev.admin, '')
                self.assertEqual(parsed_ev.text, '继续')
            finally:
                store2.close()

            # 4) Explicit /继续 while NOT paused reports clearly without claiming pause was resumed.
            res_slash = ctrl._ingest_impl({
                'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
                'user_id': 100000001, 'self_id': 100000000, 'message_id': 'c-4',
                'time': int(now), 'sender': {'nickname': '新进小叮当'},
                'message': [{'type': 'text', 'data': {'text': '/继续'}}],
            })
            self.assertEqual(res_slash, 'admin_resume')
            self.assertEqual(sent[-1][2], '当前未处于普通暂停状态。')

            # 5) Explicit /暂停 pauses, and then bare "继续" legitimately resumes!
            res_pause = ctrl._ingest_impl({
                'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
                'user_id': 100000001, 'self_id': 100000000, 'message_id': 'c-5',
                'time': int(now), 'sender': {'nickname': '新进小叮当'},
                'message': [{'type': 'text', 'data': {'text': '/暂停'}}],
            })
            self.assertEqual(res_pause, 'admin_pause')
            self.assertEqual(store.get('paused'), '1')
            self.assertEqual(sent[-1][2], '已暂停新自动请求。')

            res_real_resume = ctrl._ingest_impl({
                'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
                'user_id': 100000001, 'self_id': 100000000, 'message_id': 'c-6',
                'time': int(now), 'sender': {'nickname': '新进小叮当'},
                'message': [{'type': 'text', 'data': {'text': '继续'}}],
            })
            self.assertEqual(res_real_resume, 'admin_resume')
            self.assertEqual(store.get('paused'), '0')
            self.assertEqual(sent[-1][2], '普通暂停已恢复；独立预算、权限和急停保持。')

            # 6) Central pause / emergency guard during paused resume handles RuntimeBlocked cleanly.
            ctrl.set_paused(True)
            ctrl.runtime = SimpleNamespace(
                ready_reason=lambda: 'central_global_pause',
                assert_resume_allowed=lambda: (_ for _ in ()).throw(ctrl_mod.RuntimeBlocked('central_global_pause')),
                pause_global=lambda: None,
            )
            res_blocked = ctrl._ingest_impl({
                'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
                'user_id': 100000001, 'self_id': 100000000, 'message_id': 'c-7',
                'time': int(now), 'sender': {'nickname': '新进小叮当'},
                'message': [{'type': 'text', 'data': {'text': '继续'}}],
            })
            self.assertEqual(res_blocked, 'admin_resume')
            self.assertIn('急停或控制台全局暂停', sent[-1][2])
            self.assertEqual(store.get('paused'), '1')
        finally:
            store.close()
            audit.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
