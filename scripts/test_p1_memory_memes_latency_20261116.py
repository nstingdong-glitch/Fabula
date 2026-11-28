"""P1 regression tests: memory consolidation & facts, curated bot-isolated memes,
ingest/sticker latency optimizations, and settings persistence resilience.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / 'controller') not in sys.path:
    sys.path.insert(0, str(ROOT / 'controller'))

import controller as ctrl_mod
from chatlocal import controller_capabilities, group_memes, hippocampus, memory_facts
from chatlocal.controller_managed import ManagedController
from chatlocal.mcp_access import MCPAccess
from chatlocal.mcp_sticker_library import SHARED_GRANT_ID, StickerLibrary
from chatlocal.store import Store, tokens
from chatlocal.tulpa import Tulpa


class _DummyMedia:
    def __init__(self, access: MCPAccess, root: Path):
        self.access = access
        self.root = root
        self.chat = None

    def guard(self, *_args, **_kwargs):
        return True


def _base_cfg(bot_qq='100000000', group='100000002', admin_qq='100000001'):
    cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text('utf-8'))
    cfg['mode'] = 'live'
    cfg['cloud_processing_approved'] = True
    cfg['authorized_groups'] = [group]
    cfg['reply_groups'] = [group]
    cfg['bot_qq'] = bot_qq
    cfg['known_bot_ids'] = ['100000005']
    cfg['admin']['admin_qq'] = admin_qq
    cfg['admin']['presence_check'] = True
    cfg['admin']['tasks']['enabled'] = False
    cfg['stickers']['enabled'] = True
    cfg['disable_link_network'] = True
    cfg['behavior']['send_cooldown_seconds'] = 0.001
    cfg['behavior']['user_cooldown_seconds'] = 0.001
    cfg['behavior']['request_gap_seconds'] = 0.001
    return cfg


class LatencyAndPromptSlimmingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-p1-lat-'))
        self.store = ctrl_mod.Store(self.tmp / 'ctrl.sqlite3')
        self.audit = ctrl_mod.Audit(self.tmp / 'audit')

    def tearDown(self):
        try:
            self.store.db.close()
        except Exception:
            pass
        self.audit.close()

    def test_presence_refresh_is_non_blocking_when_already_present(self):
        cfg = _base_cfg()
        calls = []
        done = threading.Event()
        present_flag = [True]

        class _SlowSender:
            def master_present(self, group, qq):
                calls.append((group, qq, time.monotonic()))
                time.sleep(0.25)
                done.set()
                return present_flag[0]

        now = [1_800_000_000.0]
        ctrl = ctrl_mod.Controller(cfg, self.store, self.audit, sender=_SlowSender(),
                                   persona='# 角色\n你是星糖。', clock=lambda: now[0])
        ctrl.social.observe_group_master('100000002', True, note='startup')
        # Expire cache past PRESENCE_REFRESH_SECONDS (60s)
        now[0] += 120.0
        t0 = time.perf_counter()
        blocked = ctrl._group_presence_block('100000002', now[0])
        elapsed_ms = (time.perf_counter() - t0) * 1000
        self.assertIsNone(blocked)
        self.assertLess(elapsed_ms, 50.0)
        self.assertTrue(done.wait(timeout=1.5))
        self.assertEqual(len(calls), 1)

        # Next refresh returning False must pause the group fail-closed on subsequent turn.
        done.clear()
        present_flag[0] = False
        now[0] += 120.0
        self.assertIsNone(ctrl._group_presence_block('100000002', now[0]))
        self.assertTrue(done.wait(timeout=1.5))
        time.sleep(0.05)
        self.assertEqual(ctrl._group_presence_block('100000002', now[0] + 1.0), 'master_left_group')

    def test_ingest_enqueues_slow_observe_without_blocking_and_flushes_on_reply(self):
        cfg = _base_cfg()
        observed = []

        class _SlowCaps:
            def observe(self, ev):
                time.sleep(0.12)
                observed.append(ev.mid)

        now = 1_800_000_000.0
        ctrl = ctrl_mod.Controller(cfg, self.store, self.audit, persona='# 角色\n你是星糖。', clock=lambda: now)
        ctrl.social.observe_group_master('100000002', True, note='startup')
        ctrl.capabilities = _SlowCaps()

        raw = {
            'post_type': 'message', 'message_type': 'group', 'group_id': 100000002,
            'user_id': 11111, 'self_id': 100000000, 'message_id': 'm-fast-1',
            'time': int(now), 'sender': {'nickname': '群友甲'},
            'message': [{'type': 'at', 'data': {'qq': '100000000'}}, {'type': 'text', 'data': {'text': ' 大家好呀'}}],
        }
        t0 = time.perf_counter()
        res = ctrl._ingest_impl(raw)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        self.assertIn(res, ('queued', 'batch_coalesced', 'ignored'))
        self.assertLess(elapsed_ms, 60.0)
        ctrl._flush_observe(timeout=1.0)
        self.assertEqual(observed, ['m-fast-1'])

    def test_smart_catalog_skips_sync_when_warm_and_context_compresses_descriptions(self):
        st = Store(self.tmp / 'mem.sqlite3')
        acc = MCPAccess(st, path=self.tmp / 'mcp-access.sqlite3')
        root = self.tmp / 'mcp-chat-library'
        root.mkdir(parents=True, exist_ok=True)
        lib = StickerLibrary(_DummyMedia(acc, root))
        lib.root = root
        grant = {'id': SHARED_GRANT_ID}
        row = {'conversation_id': '100000000:group:100000002'}

        from PIL import Image
        import io
        buf = io.BytesIO()
        Image.new('RGB', (96, 96), (255, 180, 190)).save(buf, format='PNG')
        raw_png = buf.getvalue()
        import hashlib
        sha = hashlib.sha256(raw_png).hexdigest()
        lib.remember(grant, row, {'ref': 't:1', 'origin': 'test'}, raw_png,
                     {'format': 'PNG', 'width': 96, 'height': 96, 'frames': 1, 'bytes': len(raw_png),
                      'manual_filename': '星糖表情/32_我都记着呢.png'})
        lib.pin(grant, row, lib.find(grant, row, sha), raw_png)
        long_desc = ('我都记着呢。一只Q版狗耳萝莉角色，浅棕色卷发上别着装有星星糖果的玻璃瓶发饰，'
                     '穿米色针织毛衣和棕色背带裙，脸部带有俏皮暗影，嘴角带着略带腹黑的笑意。')
        with acc.connect() as db:
            db.execute('UPDATE sticker_library SET semantic=?, ready=1 WHERE grant_id=? AND digest=?',
                       (json.dumps({'description': long_desc, 'emotion': '腹黑', 'tags': ['记仇', '日常'], 'uncertainty': False},
                                   ensure_ascii=False), SHARED_GRANT_ID, sha))

        # Cold call populates visual index once; follow-up calls must not run sync synchronously.
        sync_calls = []
        orig_sync = lib.sync_visual_index

        def _counting_sync(*a, **kw):
            sync_calls.append(kw)
            return orig_sync(*a, **kw)

        lib.sync_visual_index = _counting_sync
        lib.smart_catalog(grant, row, '记着呢', limit=8)
        lib.smart_catalog(grant, row, '记着呢', limit=8)
        self.assertEqual(len(sync_calls), 1)

        cfg = _base_cfg()
        ctrl = ctrl_mod.Controller(cfg, self.store, self.audit, persona='# 角色\n你是星糖。')
        owner = SimpleNamespace(receiver=SimpleNamespace(status=lambda: {'state': 'connected', 'account': '100000000'}))
        chat = SimpleNamespace(
            access=acc, actions=None,
            media=SimpleNamespace(access=acc, root=root, library=lib,
                                  sticker_policy=SimpleNamespace(group_enabled=lambda *_: True),
                                  chat=None, guard=lambda *a, **k: True),
        )
        caps = controller_capabilities.ControllerCapabilities(owner, ctrl, chat, Tulpa(st), vision=lambda: True, owned=True)
        ev = ctrl_mod.Event('100000002', '11111', 'e-1', '星糖 都记着呢吗', time.time(), time.time(), True, False, 0)
        ctx = caps.context(ev)
        self.assertEqual(ctx['sticker_status'], 'ready')
        self.assertTrue(ctx['catalog'])
        line = ctx['catalog'][0]
        self.assertIn('我都记着呢', line)
        self.assertNotIn('浅棕色卷发', line)
        self.assertLess(len(ctx['note']), 140)


class GroupMemesAndBotIsolationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-p1-meme-'))
        self.store = Store(self.tmp / 'chats.sqlite3')

    def test_curation_matching_cooldown_and_human_only_learning(self):
        with self.store.connect() as db:
            group_memes.initialize(db)
            samples = [
                ('（听着）', '表示正在听对方讲话。', '连续说明时', '', '["倾听"]', 85),
                ('本小姐', '傲娇系群友的自称，只是普通第一人称替换。', '斗嘴时', '', '["自称","傲娇"]', 18),
                ('尾巴一甩就跑出来', '猫娘设定话术，尾巴甩成风车。', '冒头时', '', '["尾巴","猫娘"]', 3),
                ('config.json', '排查模型加载路径的配置文件。', '查看配置时', '', '["排查","配置"]', 23),
                ('哈基米', '本群对大肥鱼与gemini的戏称，也指哈气的猫。', '喊大肥鱼或聊猫时', '分辨真猫和群昵称', '["哈基米","大肥鱼","gemini"]', 29),
                ('按token发工资', '把模型吞的 token 当成工资或加班费调侃。', '吐槽上下文和 token 消耗时', '纯玩梗别当真', '["token","工资","上下文"]', 6),
                ('金枪鱼吐司', '双子偷吃两个金枪鱼吐司触发证据链审判的梗。', '翻旧账或调侃双子时', '仅限玩笑', '["金枪鱼吐司","双子","证据链"]', 3),
            ]
            for idx, (surf, mean, sc, cau, kws, cnt) in enumerate(samples):
                db.execute(
                    '''INSERT INTO gl_items(group_id, surface, folded, keywords, meaning, scene, caution, samples, enabled, manual)
                       VALUES('100000002',?,?,?,?,?,?,?,1,0)''',
                    (surf, group_memes.fold_surface(surf), kws, mean, sc, cau, cnt),
                )

        curated = group_memes.curate_gl_items(self.store)
        self.assertEqual(curated['disabled'], 4)
        self.assertEqual(curated['kept'], 3)

        # Relevant turn gets compact meme hints; casual unrelated message gets [].
        hits = group_memes.relevant_memes(self.store, '100000002', '双子是不是又偷吃东西要扣token当工资了')
        surfaces = [m['surface'] for m in hits]
        self.assertIn('按token发工资', surfaces)
        self.assertNotIn('本小姐', surfaces)
        self.assertEqual(group_memes.relevant_memes(self.store, '100000002', '大家早上好呀'), [])

        # Cooldown skips memes already echoed in recent bot replies.
        cooled = group_memes.relevant_memes(
            self.store, '100000002', '双子是不是又偷吃东西要扣token当工资了',
            recent_bot_texts=['好家伙 按token发工资 是吧'],
        )
        self.assertNotIn('按token发工资', [m['surface'] for m in cooled])

        # Human-only learning: bots NEVER promote phrases; 3 distinct humans promote once.
        for i in range(4):
            self.assertEqual(
                group_memes.observe_human_phrase(
                    self.store, '100000002', f'900{i}', f'AI助手{i}', '本喵最棒棒啦',
                    bot_qqs={'9000'}, is_bot=False, now=1000.0 + i,
                ),
                [],
            )
        self.assertEqual(
            group_memes.observe_human_phrase(
                self.store, '100000002', '1001', '小明', '电子榨菜', bot_qqs={'9000'}, is_bot=False, now=1001.0,
            ),
            [],
        )
        self.assertEqual(
            group_memes.observe_human_phrase(
                self.store, '100000002', '1002', '小红', '电子榨菜', bot_qqs={'9000'}, is_bot=False, now=1002.0,
            ),
            [],
        )
        promoted = group_memes.observe_human_phrase(
            self.store, '100000002', '1003', '老王', '电子榨菜', bot_qqs={'9000'}, is_bot=False, now=1003.0,
        )
        self.assertEqual(promoted, ['电子榨菜'])

    def test_controller_messages_injects_memes_and_self_memory_cue(self):
        with self.store.connect() as db:
            group_memes.initialize(db)
        group_memes.add_meme(
            self.store, '100000002', '按token发工资',
            meaning='把模型吃的 token 当工资算', scene='聊上下文或费用时', caution='纯玩梗',
        )
        cfg = _base_cfg()
        store_c = ctrl_mod.Store(self.tmp / 'ctrl-msg.sqlite3')
        audit_c = ctrl_mod.Audit(self.tmp / 'audit-msg')
        try:
            ctrl = ctrl_mod.Controller(cfg, store_c, audit_c, persona='# 角色\n你是星糖。')
            acc = MCPAccess(self.store, path=self.tmp / 'mcp-a.sqlite3')
            root_m = self.tmp / 'lib-m'
            root_m.mkdir(exist_ok=True)
            lib = StickerLibrary(_DummyMedia(acc, root_m))
            lib.root = root_m
            owner = SimpleNamespace(receiver=SimpleNamespace(status=lambda: {'state': 'connected', 'account': '100000000'}))
            chat = SimpleNamespace(
                access=acc, actions=None,
                media=SimpleNamespace(access=acc, root=root_m, library=lib,
                                      sticker_policy=SimpleNamespace(group_enabled=lambda *_: True),
                                      chat=None, guard=lambda *a, **k: True),
            )
            tulpa = Tulpa(self.store)
            caps = controller_capabilities.ControllerCapabilities(owner, ctrl, chat, tulpa, vision=lambda: True, owned=True)
            ctrl.capabilities = caps

            now = time.time()
            ev_hit = ctrl_mod.Event('100000002', '11111', 'm1', '算算按token发工资我能拿多少', now, now, True, False, 0)
            ev_hit.context_events = [ev_hit]
            ev_hit.unresolved_reply_ids = []
            msgs_hit, _ = ctrl.messages(ev_hit)
            self.assertIn('本群玩梗百科', msgs_hit[0]['content'])
            self.assertIn('按token发工资', msgs_hit[0]['content'])

            ev_miss = ctrl_mod.Event('100000002', '11111', 'm2', '晚饭吃什么好呢', now + 1, now + 1, True, False, 0)
            ev_miss.context_events = [ev_miss]
            ev_miss.unresolved_reply_ids = []
            msgs_miss, _ = ctrl.messages(ev_miss)
            self.assertNotIn('本群玩梗百科', msgs_miss[0]['content'])

            # SELF_MEMORY_CUE exposes memory tool group on direct turns without needing literal "记住".
            self.assertIn('memory', caps._intent_groups(ev_hit, '星糖你平时最喜欢吃什么甜点别忘了呀'))
        finally:
            try:
                store_c.db.close()
            except Exception:
                pass
            audit_c.close()


class MemoryHippocampusAndSettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-p1-mem-'))
        self.store = Store(self.tmp / 'chats.sqlite3')

    def test_hippocampus_isolates_bots_dedups_episodes_and_enriches_style(self):
        cid = '100000000:group:100000002'
        now = 1_800_000_000.0
        with self.store.connect() as db:
            rows = [
                ('2001', 'AI小念', '【💗小念】（托着腮，齐刘海抖了抖）本小姐觉得账本清白极了呢~♡', now - 120),
                ('2002', '【🐳 肥肥】', '（尾巴一甩）肥肥也来凑个热闹喵', now - 110),
                ('1001', '阿明', '（推了推眼镜）Python 插件内存占用昨晚降了一半？怎么查的', now - 100),
                ('1001', '阿明', 'Python 接口报错日志贴一下吧，我也看看配置怎么改？', now - 90),
                ('1001', '阿明', 'Python 和 SQLite FTS5 优化之后延迟稳得很？', now - 80),
                ('1002', '小红', '对呀对呀，昨天测了好几轮插件响应快很多了哈哈', now - 70),
            ]
            for i, (uid, nick, text, ts) in enumerate(rows):
                db.execute(
                    '''INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,timestamp,content,is_self,source_id)
                       VALUES(?,?,?,?,?,?,?,?,0,?)''',
                    (f'k-{i}', 'qq', cid, '测试群', uid, nick, int(ts * 1000), text, f's-{i}'),
                )
        hippo = hippocampus.Hippocampus(self.store, clock=lambda: now, bot_qqs={'2001'})
        # Run consolidation twice with additional msg added inside 300s -> must NOT create duplicate topic row.
        hippo.consolidate(cid, lookback_hours=24, min_messages=3)
        with self.store.connect() as db:
            db.execute(
                '''INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,timestamp,content,is_self,source_id)
                   VALUES('k-extra','qq',?,'测试群','1002','小红',?,'插件优化终于搞定了',0,'s-extra')''',
                (cid, int((now - 60) * 1000)),
            )
        hippo.consolidate(cid, lookback_hours=24, min_messages=3)
        with self.store.connect() as db:
            topics = db.execute('SELECT * FROM hippocampus_topics WHERE conversation_id=?', (cid,)).fetchall()
            imps = {r['user_id']: dict(r) for r in db.execute('SELECT * FROM hippocampus_impressions WHERE conversation_id=?', (cid,)).fetchall()}
        self.assertEqual(len(topics), 1)
        self.assertNotIn('小念', topics[0]['summary'])
        self.assertNotIn('推了推眼镜', topics[0]['summary'])
        self.assertEqual(topics[0]['source_count'], 5)
        self.assertNotIn('2001', imps)
        self.assertNotIn('2002', imps)
        self.assertIn('常聊技术', imps['1001']['style_note'])
        self.assertIn('爱追问', imps['1001']['style_note'])

    def test_stable_facts_and_tulpa_lower_threshold(self):
        self.assertIsNotNone(memory_facts.stable('我平时喜欢喝美式咖啡'))
        self.assertIsNotNone(memory_facts.stable('我叫阿明，在杭州做后端'))
        self.assertEqual(memory_facts.stable('以后周五晚上九点一起打游戏')['nature'], 'agreement')
        self.assertIsNotNone(memory_facts.stable('其实我养了一只橘猫叫团子'))
        self.assertIsNone(memory_facts.stable('你平时喜欢喝咖啡吗？'))
        self.assertIsNone(memory_facts.stable('改成 我喜欢喝茶 其余内容和标点先别动'))

        layer = Tulpa(self.store)
        cid = '100000000:group:100000003:persona:做你自己'
        with self.store.connect() as db:
            db.execute(
                "INSERT INTO tulpa_scopes(id,platform,conversation_id,kind,total,processed,automatic,manual,valid) VALUES(1,'qq',?,'group',35,0,'','',1)",
                (cid,),
            )
            for i in range(35):
                cur = db.execute(
                    "INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,timestamp,content,is_self,source_id) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (f'tm-{i}', 'qq', cid, '群', '1001', '用户', 1700000000000 + i * 1000, f'聊一下新插件功能{i}', 1 if i % 5 == 0 else 0, f'ts-{i}'),
                )
                db.execute(
                    "INSERT INTO tulpa_events(message_id,scope_id,epoch,counted,ordinal,created_at) VALUES(?,1,1,1,?,?)",
                    (cur.lastrowid, i + 1, 1700000000 + i),
                )
        res = layer.consolidate(1, provider=lambda p: {'memory': '群友经常讨论新插件功能。', 'evidence_ids': [p['stage'][0]['id']]})
        self.assertEqual(res['status'], 'updated')
        self.assertEqual(res['processed'], 35)

    def test_managed_settings_preserve_enforce_and_full_defaults(self):
        validated = ManagedController.validate({
            'enabled': True, 'mode': 'live', 'groups': ['100000002'], 'reply_groups': ['100000002'],
            'admin_qq': '100000001', 'cloud_approved': True, 'persona_id': '做你自己',
        })
        self.assertEqual(validated['style_check'], 'enforce')
        self.assertEqual(validated['persona_core'], 'full')

        from chatlocal.snowluma_secure import atomic_json
        path = self.tmp / 'controller-settings.json'
        atomic_json(path, validated)
        settings = json.loads(path.read_text('utf-8'))
        self.assertEqual(settings.get('style_check'), 'enforce')
        self.assertEqual(settings.get('persona_core'), 'full')


if __name__ == '__main__':
    unittest.main(verbosity=2)
