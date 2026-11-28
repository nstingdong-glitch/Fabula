"""Comprehensive offline test suite for the 2026-11-15 Fabula plugin upgrades.

Covers:
1. Embedded vector search (sqlite-vec detection + NumPy fallback) & hybrid Facts recall
2. Perceptual hash (pHash/dHash) dedup, Chinese-CLIP engine fallback & prompt slimming
3. Starter meme pack, ChineseBQB path parsing, ZIP/folder import, >200 pagination & auto-steal
4. SillyTavern Character Card v2/v3 PNG + JSON + Lorebook compatibility
5. Link "Instant Understand" (Bilibili/GitHub/Web/QQ JSON cards + SSRF guard) & 60s morning briefing
6. Group chat daily digest & 60s morning newspaper Pillow PNG poster rendering
7. NapCat OneBot merged-forward parsing, group_knowledge hints & MaiBot hippocampus consolidation
8. Local FastAPI plugin routes & Persona import-card API contract

Zero live QQ sends, zero paid model calls, isolated temp directories only.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import time
import unittest
import zipfile
import zlib
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / 'controller'):
    if folder.is_dir() and str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from chatlocal import (
    admin_routes,
    controller_capabilities,
    daily_poster,
    daily_sticker_import,
    group_knowledge,
    hippocampus,
    link_parser,
    morning_briefing,
    onebot,
    persona_admin,
    plugin_routes,
    sillytavern_import,
    sticker_packs,
    sticker_vision_index,
    vector_store,
    web_reader,
)
from chatlocal.mcp_access import MCPAccess
from chatlocal.mcp_sticker_library import SHARED_GRANT_ID, StickerLibrary
from chatlocal.memory_facts import Facts
from chatlocal.store import Store, tokens
from chatlocal.tulpa import Tulpa
import controller as ctrl_mod


def _make_png_bytes(color=(220, 90, 60), *, size=(128, 128), stripe=False, shift_x=0) -> bytes:
    img = Image.new('RGB', size, (250, 246, 240))
    draw = ImageDraw.Draw(img)
    draw.rectangle((16 + shift_x, 16, size[0] - 16 + shift_x, size[1] - 16), fill=color)
    if stripe:
        draw.line((0, 0, size[0], size[1]), fill=(20, 20, 20), width=10)
        draw.ellipse((32, 32, size[0] - 32, size[1] - 32), fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _embed_png_chunk(png_bytes: bytes, chunk_type: bytes, key: str, value: str, *, compressed: bool = False) -> bytes:
    assert png_bytes.startswith(sillytavern_import.PNG_SIGNATURE)
    # Insert right after IHDR (byte 33 for standard RGB Pillow PNG: 8 sig + 25 IHDR chunk)
    pos = 8
    ihdr_len = struct.unpack('>I', png_bytes[pos:pos + 4])[0]
    split_at = pos + 12 + ihdr_len
    if chunk_type == b'tEXt':
        data = key.encode('latin-1') + b'\x00' + value.encode('latin-1')
    elif chunk_type == b'zTXt':
        data = key.encode('latin-1') + b'\x00\x00' + zlib.compress(value.encode('utf-8'))
    else:
        raise ValueError(chunk_type)
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    chunk = struct.pack('>I', len(data)) + chunk_type + data + struct.pack('>I', crc)
    return png_bytes[:split_at] + chunk + png_bytes[split_at:]


class _DummyMedia:
    def __init__(self, access: MCPAccess, root: Path):
        self.access = access
        self.root = root
        self.chat = None

    def guard(self, *_args, **_kwargs):
        return True


def _make_library(tmp: Path) -> StickerLibrary:
    st = Store(tmp / 'tulpa-lib.sqlite3')
    acc = MCPAccess(st, path=tmp / 'mcp-access.sqlite3')
    root = tmp / 'mcp-chat-library'
    root.mkdir(parents=True, exist_ok=True)
    lib = StickerLibrary(_DummyMedia(acc, root))
    lib.root = root
    return lib


class VectorStoreAndFactsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-vec-'))
        self.store = Store(self.tmp / 'tulpa.sqlite3')
        self.tulpa = Tulpa(self.store)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_vector_index_and_hybrid_facts_recall_with_provenance(self):
        vi = vector_store.VectorIndex(self.store, 'demo')
        vi.upsert('1', '我长期喜欢吃草莓蛋糕和甜点')
        vi.upsert('2', '周末去打羽毛球和跑步')
        hits = vi.search('爱吃什么甜食草莓', top_k=2, min_score=0.05)
        self.assertTrue(hits)
        self.assertEqual(hits[0]['item_id'], '1')
        status = vi.backend_status()
        self.assertIn(status['mode'], ('sqlite-vec', 'sqlite-blob-numpy'))
        self.assertEqual(status['count'], 2)

        # Save real provenance message + fact inside Store and recall via semantic paraphrase
        target = dict(id=0, platform='qq', kind='group', conversation_id='100:group:200:persona:p1', sender_id='300', content='我一直喜欢草莓蛋糕甜品')
        with self.store.connect() as db:
            db.execute(
                '''INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,timestamp,content,is_self,source_id)
                   VALUES(?,?,?,?,?,?,?,?,0,?)''',
                ('dk-1', 'qq', target['conversation_id'], '测试群', '300', '群友A', int(time.time() * 1000), target['content'], 'm1'),
            )
        saved = Facts(self.tulpa).save(target, source_id='m1', text=target['content'], proposer='300', nature='preference', summary=target['content'])
        self.assertTrue(saved['saved'])

        # Paraphrased query without exact FTS word '蛋糕' hits via vector + concept bucket while keeping provenance
        query_target = dict(target, content='群友A对甜食有什么偏好')
        recalled = Facts(self.tulpa).retrieve(query_target, limit=4)
        self.assertEqual(len(recalled), 1)
        self.assertIn('草莓蛋糕', recalled[0]['summary'])
        self.assertEqual(recalled[0]['sources'][0]['message_id'], 'm1')

        # Deleting the fact also deletes its vector entry and stops recall
        Facts(self.tulpa).update(recalled[0]['id'], '', recalled[0]['revision'], delete=True, source_id='m1', target=target, operator='300')
        self.assertEqual(Facts(self.tulpa).retrieve(query_target), [])


class StickerVisionAndSlimmingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-stk-'))
        self.lib = _make_library(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_phash_distance_smart_catalog_slimming_and_dedup(self):
        base = _make_png_bytes((220, 80, 60), size=(160, 160), stripe=True)
        # Near duplicate: slightly resized JPEG/PNG variant (distinct sha256, near-identical pHash)
        im = Image.open(io.BytesIO(base)).resize((120, 120))
        buf = io.BytesIO()
        im.save(buf, format='PNG')
        near = buf.getvalue()
        diff = _make_png_bytes((30, 120, 210), size=(128, 128), stripe=False, shift_x=24)

        h_base = sticker_vision_index.compute_hashes(base)
        h_near = sticker_vision_index.compute_hashes(near)
        h_diff = sticker_vision_index.compute_hashes(diff)
        self.assertLessEqual(sticker_vision_index.hamming_distance(h_base['phash'], h_near['phash']), 4)
        self.assertGreater(sticker_vision_index.hamming_distance(h_base['phash'], h_diff['phash']), 8)

        # Seed 16 ready stickers + 1 perceptual duplicate into StickerLibrary
        grant = {'id': SHARED_GRANT_ID}
        row = {'conversation_id': '100:group:200'}
        for i in range(16):
            raw_i = _make_png_bytes((20 + i * 12, 100, 220 - i * 10), size=(120 + (i % 4) * 8, 120), stripe=(i % 2 == 0), shift_x=(i % 5) * 6)
            sha_i = hashlib.sha256(raw_i).hexdigest()
            is_target = (i == 7)
            item_i = {
                'digest': sha_i,
                'origin': 'test',
                'seen_at': time.time(),
                'info': {'format': 'PNG', 'width': 128, 'height': 128, 'frames': 1, 'bytes': len(raw_i),
                         'manual_filename': f'meme_{i}.png'},
                'semantic': {
                    'description': '开心撒花的庆祝猫猫' if is_target else f'第{i}张测试情绪图',
                    'emotion': '开心' if is_target else '平静',
                    'tags': ['庆祝', '开心', '撒花'] if is_target else [f'标签{i}'],
                    'usage': '群里高兴的时候发',
                    'avoid': '',
                    'uncertainty': False,
                },
            }
            self.lib.remember(grant, row, {'ref': f'test:{i}', 'origin': 'test'}, raw_i, item_i['info'])
            db_item_i = self.lib.find(grant, row, sha_i)
            self.lib.pin(grant, row, db_item_i, raw_i)
            with self.lib.access.connect() as db:
                db.execute('UPDATE sticker_library SET semantic=?, ready=1 WHERE grant_id=? AND digest=?',
                           (json.dumps(item_i['semantic'], ensure_ascii=False), SHARED_GRANT_ID, sha_i))

        # Pin a near-duplicate of #0 directly to test deduplicate_stickers
        raw_dup0 = _make_png_bytes((20, 100, 220), size=(120, 120), stripe=True, shift_x=0)
        im_d = Image.open(io.BytesIO(raw_dup0)).resize((96, 96))
        b_d = io.BytesIO(); im_d.save(b_d, format='PNG'); raw_dup0_resized = b_d.getvalue()
        sha_d = hashlib.sha256(raw_dup0_resized).hexdigest()
        item_d = {
            'digest': sha_d, 'origin': 'test', 'seen_at': time.time(),
            'info': {'format': 'PNG', 'width': 96, 'height': 96, 'frames': 1, 'bytes': len(raw_dup0_resized), 'manual_filename': 'meme_0_copy.png'},
            'semantic': {'description': '第0张重复表情', 'emotion': '平静', 'tags': ['标签0'], 'uncertainty': False},
        }
        self.lib.remember(grant, row, {'ref': 'test:dup', 'origin': 'test'}, raw_dup0_resized, item_d['info'])
        self.lib.pin(grant, row, self.lib.find(grant, row, sha_d), raw_dup0_resized)
        with self.lib.access.connect() as db:
            db.execute('UPDATE sticker_library SET semantic=?, ready=1 WHERE grant_id=? AND digest=?',
                       (json.dumps(item_d['semantic'], ensure_ascii=False), SHARED_GRANT_ID, sha_d))

        # Prompt slimming: returns <= 8 items out of 17 ready stickers, with target #7 ranked top
        slim = self.lib.smart_catalog(grant, row, '好耶庆祝撒花太开心了', limit=8, deduplicate_phash=True)
        self.assertEqual(len(slim['items']), 8)
        self.assertTrue(slim['slimmed'])
        self.assertEqual(slim['total_ready'], 17)
        self.assertEqual(slim['items'][0]['filename'], 'meme_7.png')

        # Duplicate detection & cleanup
        scan = self.lib.deduplicate_stickers(apply=False, max_distance=5)
        self.assertGreaterEqual(scan['duplicate_groups'], 1)
        cleaned = self.lib.deduplicate_stickers(apply=True, max_distance=5)
        self.assertGreaterEqual(cleaned['removed_count'], 1)
        self.assertEqual(sticker_vision_index.get_clip_engine().status()['active_backend'], 'hybrid-local-semantic')


class StarterPackImportAndAutoStealTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-pack-'))
        self.lib = _make_library(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_starter_pack_zip_folder_pagination_and_auto_steal(self):
        res = sticker_packs.install_starter_pack(self.lib)
        self.assertTrue(res['ok'])
        self.assertEqual(res['imported'], 8)
        self.assertEqual(sticker_packs.install_starter_pack(self.lib)['imported'], 0)

        # ChineseBQB filename convention
        parsed = sticker_packs.parse_chinesebqb_filename('0014小蓝和他的朋友/0012可爱猫猫_开心.gif')
        self.assertEqual(parsed['emotion'], '开心')
        self.assertTrue(parsed['meaningful'])
        self.assertIn('可爱猫猫', parsed['description'])

        # Zip import + zip-slip skip + pHash dedup
        zip_path = self.tmp / 'memes.zip'
        img_a = _make_png_bytes((240, 200, 40), size=(150, 150), stripe=True)
        with zipfile.ZipFile(zip_path, 'w') as zf:
            zf.writestr('001猫猫/0001震惊猫.png', img_a)
            zf.writestr('../evil.png', img_a)
        zres = sticker_packs.import_zip(self.lib, zip_path)
        self.assertEqual(zres['imported'], 1)

        # >200 pagination in daily_sticker_import.scan_page
        for idx in range(230):
            (self.lib.root / f's_{idx:03d}.png').write_bytes(b'PNG')
        p1 = daily_sticker_import.scan_page(self.lib, offset=0, limit=200)
        p2 = daily_sticker_import.scan_page(self.lib, offset=p1['next_offset'], limit=200)
        self.assertEqual(len(p1['items']), 200)
        self.assertTrue(p1['has_more'])
        self.assertEqual(len(p2['items']), 30)
        self.assertFalse(p2['has_more'])

        # Auto-steal filters screenshots & duplicates, accepts unique compact meme
        screenshot = _make_png_bytes((50, 50, 50), size=(1440, 1920), stripe=True)
        self.assertFalse(sticker_packs.evaluate_auto_steal(self.lib, screenshot)['collect'])
        self.assertFalse(sticker_packs.evaluate_auto_steal(self.lib, img_a)['collect'])  # duplicate_phash
        unique_meme = _make_png_bytes((15, 190, 120), size=(180, 180), stripe=False, shift_x=12)
        steal_ok = sticker_packs.evaluate_auto_steal(self.lib, unique_meme, context_text='哈哈哈笑死了')
        self.assertTrue(steal_ok['collect'])
        self.assertEqual(steal_ok['suggested_emotion'], '开心')


class SillyTavernCardImportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-st-'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_v2_v3_png_and_json_cards(self):
        base_png = _make_png_bytes((200, 140, 180), size=(64, 64))
        v3_card = {
            'spec': 'chara_card_v3',
            'spec_version': '3.0',
            'data': {
                'name': '星见凛',
                'description': '住在老街咖啡馆的占星师少女，{{char}} 对热可可毫无抵抗力。',
                'personality': '毒舌但心软、观察力敏锐',
                'scenario': '深夜群聊刚结束加班',
                'first_mes': '别看了，可可粉我都藏在柜顶第二格。',
                'tags': ['占星', '毒舌温柔'],
                'character_book': {
                    'entries': [
                        {'name': '星象台', 'keys': ['天文台', '星星'], 'content': '每天零点会把观测记录放进玻璃瓶。', 'enabled': True},
                        {'name': '禁用条目', 'keys': ['无'], 'content': '不该被导入', 'enabled': False},
                    ]
                },
            },
        }
        v3_b64 = base64.b64encode(json.dumps(v3_card, ensure_ascii=False).encode('utf-8')).decode('ascii')
        v3_png = _embed_png_chunk(base_png, b'zTXt', 'ccv3', v3_b64)
        parsed = sillytavern_import.parse_character_card(v3_png, filename='hoshi.png')
        self.assertEqual(parsed['spec_version'], 'v3')
        self.assertEqual(parsed['source_kind'], 'png')
        self.assertEqual(parsed['name'], '星见凛')
        self.assertEqual(parsed['lorebook_count'], 1)
        self.assertIn('# 星见凛', parsed['content'])
        self.assertIn('星象台', parsed['content'])
        self.assertNotIn('不该被导入', parsed['content'])

        # Save into PersonaAdmin and test disambiguation
        pa = persona_admin.PersonaAdmin(self.tmp / 'personas', self.tmp / 'admin.sqlite3')
        c1 = pa.import_sillytavern({'filename': 'hoshi.png', 'data_base64': base64.b64encode(v3_png).decode('ascii')})
        c2 = pa.import_sillytavern({'filename': 'hoshi.png', 'data_base64': base64.b64encode(v3_png).decode('ascii')})
        self.assertEqual(c1['id'], 'hoshi')
        self.assertEqual(c2['id'], 'hoshi_2')
        self.assertEqual(c1['import_info']['spec_version'], 'v3')


class LinkParserAndMorningBriefingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-link-'))
        self.store = Store(self.tmp / 'tulpa.sqlite3')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ssrf_block_and_bilibili_github_qq_card_and_60s(self):
        # SSRF guard must block private/local URLs even with an offline fetcher
        self.assertFalse(link_parser.parse_link('http://127.0.0.1/secret', fetcher=lambda u: ('{}', u, 200))['ok'])
        self.assertFalse(link_parser.parse_link('https://192.168.1.10/status', fetcher=lambda u: ('{}', u, 200))['ok'])

        def fake_fetcher(url: str):
            if 'api.bilibili.com/x/web-interface/view' in url:
                return json.dumps({
                    'code': 0,
                    'data': {
                        'bvid': 'BV1xx411c7mD',
                        'title': '开源桌面伙伴架构实录',
                        'owner': {'name': '测试UP'},
                        'duration': 185,
                        'stat': {'view': 12345, 'like': 888, 'coin': 333, 'danmaku': 66},
                        'desc': '用 Python + SQLite 打造轻量本地伙伴。',
                        'tname': '科技',
                    },
                }), url, 200
            if 'api.github.com/repos/Mai-with-u/MaiBot' in url:
                return json.dumps({
                    'full_name': 'Mai-with-u/MaiBot',
                    'html_url': 'https://github.com/Mai-with-u/MaiBot',
                    'stargazers_count': 4200,
                    'forks_count': 510,
                    'language': 'Python',
                    'topics': ['qq', 'chatbot'],
                    'description': 'Native QQ autonomous community agent',
                }), url, 200
            if '60s' in url:
                return json.dumps({
                    'data': {
                        'date': '2026-11-15',
                        'day_of_week': '星期日',
                        'lunar_date': '丙午年十月初六',
                        'news': ['开源社区本地向量检索迎来 SQLite 嵌入式热潮', 'AI 桌面伴侣支持多模态表情去重'],
                        'tip': '保持好奇，也保持边界感。',
                    }
                }), url, 200
            return '<html><head><title>公开测试文章</title></head><body>文章正文摘要</body></html>', url, 200

        bili = link_parser.parse_link('https://www.bilibili.com/video/BV1xx411c7mD', fetcher=fake_fetcher)
        self.assertTrue(bili['ok'])
        self.assertEqual(bili['platform'], 'bilibili')
        self.assertEqual(bili['duration'], '3:05')
        self.assertIn('开源桌面伙伴架构实录', bili['title'])

        gh = link_parser.parse_link('https://github.com/Mai-with-u/MaiBot', fetcher=fake_fetcher)
        self.assertTrue(gh['ok'])
        self.assertEqual(gh['platform'], 'github')
        self.assertEqual(gh['stars'], 4200)

        card_seg = [{'type': 'json', 'data': {'data': json.dumps({
            'app': 'com.tencent.miniapp_01',
            'meta': {'detail_1': {'title': '哔哩哔哩', 'desc': '开源桌面伙伴架构实录', 'qqdocurl': 'https://www.bilibili.com/video/BV1xx411c7mD'}},
        })}}]
        ext = link_parser.extract_qq_cards_and_urls(card_seg)
        self.assertEqual(len(ext['cards']), 1)
        self.assertIn('https://www.bilibili.com/video/BV1xx411c7mD', ext['urls'])

        briefing = morning_briefing.get_morning_briefing(self.store, day_key='2026-11-15', fetcher=fake_fetcher)
        self.assertTrue(briefing['ok'])
        self.assertFalse(briefing['cached'])
        self.assertEqual(len(briefing['items']), 2)
        # Second read hits SQLite cache without hitting fetcher
        cached = morning_briefing.get_morning_briefing(self.store, day_key='2026-11-15', fetcher=None)
        self.assertTrue(cached['cached'])
        self.assertIn('每日 60 秒早报', morning_briefing.format_briefing_text(cached))


class DailyPosterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-poster-'))
        self.store = Store(self.tmp / 'tulpa.sqlite3')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_group_and_morning_poster_png(self):
        tz = morning_briefing.datetime.timezone(morning_briefing.datetime.timedelta(hours=8))
        today = morning_briefing.datetime.datetime.now(tz).strftime('%Y-%m-%d')
        now_ms = int(time.time() * 1000)
        cid = '1000:group:2000'
        with self.store.connect() as db:
            for idx, (uid, nick, txt) in enumerate([
                ('u1', '阿茶', '今天终于把本地向量检索和 pHash 去重调通啦，丝滑起飞！'),
                ('u2', '小橘', '我也来试试 SillyTavern 角色卡 PNG 导入功能。'),
                ('u1', '阿茶', '周末去吃火锅还是烤肉，有人组局吗？'),
                ('1000', '星糖', '火锅一票，记得早点占座呀！'),
            ]):
                db.execute(
                    '''INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,timestamp,content,is_self,source_id)
                       VALUES(?,?,?,?,?,?,?,?,?,?)''',
                    (f'p-{idx}', 'qq', cid, '开发测试群', uid, nick, now_ms + idx * 5000, txt, 1 if uid == '1000' else 0, f'm-{idx}'),
                )
        stats = daily_poster.build_group_digest_stats(self.store, '2000', '1000', date_str=today)
        self.assertEqual(stats['total_messages'], 4)
        self.assertEqual(stats['participants'], 3)
        png, meta = daily_poster.render_group_daily_poster(stats, theme='claude', bot_name='星糖')
        self.assertTrue(png.startswith(b'\x89PNG'))
        self.assertEqual(meta['width'], 1080)
        self.assertGreater(len(png), 10_000)

        m_png, m_meta = daily_poster.render_morning_briefing_poster({
            'day_key': today, 'date': today, 'weekday': '星期日',
            'items': ['第一条测试早报新闻，展示中文自动换行效果。', '第二条测试早报新闻。'],
            'tip': '每天进步一点点。',
        }, group_stats=stats)
        self.assertTrue(m_png.startswith(b'\x89PNG'))
        self.assertEqual(m_meta['width'], 1080)


class NapCatHippocampusAndRoutesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-hippo-'))
        self.store = Store(self.tmp / 'tulpa.sqlite3')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_forward_notice_hippocampus_and_http_routes(self):
        # 1. NapCat merged-forward parsing
        class _FakeClient:
            def call(self, action, payload):
                self.last = (action, payload)
                if payload.get('id') == 'fwd1':
                    return {'messages': [
                        {'sender': {'nickname': '甲'}, 'content': [{'type': 'text', 'data': {'text': '今晚八点开黑'}}]},
                        {'sender': {'nickname': '乙'}, 'content': [{'type': 'forward', 'data': {'id': 'fwd2'}}, {'type': 'text', 'data': {'text': '带上截图'}}]},
                    ]}
                return {'messages': [{'sender': {'nickname': '丙'}, 'content': [{'type': 'text', 'data': {'text': '嵌套转发内容'}}]}]}

        msgs = onebot.read_forward_messages(_FakeClient(), 'fwd1')
        self.assertEqual(len(msgs), 3)
        self.assertEqual(msgs[1]['text'], '嵌套转发内容')

        # 2. Group knowledge hints (NapCat notice/essence)
        cid = '1000:group:2000'
        with self.store.connect() as db:
            db.execute(
                '''INSERT INTO qq_knowledge(conversation_id,conversation,kind,native_id,publisher_id,publisher,
                   timestamp,content,metadata_json,canonical_message_id,fetched_at,source_api,link_basis)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,'_get_group_notice','native')''',
                (cid, '测试群', 'notice', 'n1', '1', '群主', int(time.time() * 1000), '本群周日晚九点定期清理闲置潜水记录。', '{}', None, time.time()),
            )
        hints = group_knowledge.relevant_hints(self.store, '1000', '2000', '群公告什么时候清人')
        self.assertEqual(len(hints), 1)
        self.assertIn('群公告', hints[0]['kind'])

        # 3. MaiBot Hippocampus consolidation + recall + air_reading
        now = time.time()
        with self.store.connect() as db:
            for i in range(4):
                db.execute(
                    '''INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,timestamp,content,is_self,source_id)
                       VALUES(?,?,?,?,?,?,?,?,0,?)''',
                    (f'h-{i}', 'qq', cid, '测试群', 'u9', '小白', int((now - 100 + i * 10) * 1000),
                     f'正在调试 Rust 和 Python 插件内存优化方案第{i}版', f'hm-{i}'),
                )
        hippo = hippocampus.Hippocampus(self.store, clock=lambda: now)
        cons = hippo.consolidate(cid, lookback_hours=24, min_messages=3)
        self.assertGreaterEqual(cons['topics_consolidated'], 1)
        self.assertGreaterEqual(cons['impressions_updated'], 1)
        recalled = hippo.recall(cid, 'Rust 插件内存', user_id='u9')
        self.assertTrue(recalled['topics'])
        self.assertIsNotNone(recalled['impression'])
        self.assertEqual(recalled['impression']['nickname'], '小白')

        fake_events = [type('E', (), {'user': '1000', 'at': now - 2}), type('E', (), {'user': '1000', 'at': now - 1})]
        air = hippo.air_reading_hint(fake_events, bot_qq='1000', now=now)
        self.assertEqual(air['state'], 'overtalked')

        # 4. FastAPI TestClient for admin persona import & daily plugin routes
        app = FastAPI()
        pa = persona_admin.PersonaAdmin(self.tmp / 'personas', self.tmp / 'admin.sqlite3')
        lib = _make_library(self.tmp)
        admin_routes.install_admin_routes(app, personas=pa)
        plugin_routes.install_plugin_routes(app, store=self.store, access=lib.access, library=lib)
        orig_posters = daily_poster.POSTERS_DIR
        daily_poster.POSTERS_DIR = self.tmp / 'daily-posters'
        try:
            with TestClient(app, base_url='http://127.0.0.1:7860', client=('127.0.0.1', 50000)) as client:
                hdr = {'x-tulpa-ui': '1'}

                # Persona SillyTavern import without x-tulpa-ui fails 403
                v2_json = json.dumps({'spec': 'chara_card_v2', 'data': {'name': '测试旅人', 'description': '喜欢逛开源仓库的旅行者'}})
                self.assertEqual(client.post('/api/admin/personas/import-card', json={'filename': 'traveler.json', 'data_base64': base64.b64encode(v2_json.encode()).decode()}).status_code, 403)
                r_imp = client.post('/api/admin/personas/import-card', headers=hdr, json={'filename': 'traveler.json', 'data_base64': base64.b64encode(v2_json.encode()).decode()})
                self.assertEqual(r_imp.status_code, 200)
                self.assertEqual(r_imp.json()['name'], '测试旅人')

                # Plugin routes
                r_ins = client.get('/api/admin/daily/insights')
                self.assertEqual(r_ins.status_code, 200)
                self.assertTrue(r_ins.json()['ok'])

                r_pack = client.post('/api/admin/daily/sticker-starter-pack', headers=hdr)
                self.assertEqual(r_pack.status_code, 200)
                self.assertEqual(r_pack.json()['imported'], 8)

                r_pos = client.post('/api/admin/daily/poster', headers=hdr, json={'kind': 'group', 'group_id': '2000', 'theme': 'deepseek'})
                self.assertEqual(r_pos.status_code, 200)
                img_url = r_pos.json()['url']
                self.assertEqual(client.get(img_url).status_code, 200)
                self.assertEqual(client.get('/api/admin/daily/poster-image/..%2Fevil.png').status_code, 404)

                r_ssrf = client.post('/api/admin/daily/link-preview', headers=hdr, json={'url': 'http://127.0.0.1:8080/internal'})
                self.assertEqual(r_ssrf.status_code, 200)
                self.assertFalse(r_ssrf.json()['ok'])
        finally:
            daily_poster.POSTERS_DIR = orig_posters


class ControllerIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-ctrl-'))
        self.cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text('utf-8'))
        self.cfg['mode'] = 'observe'
        self.cfg['authorized_groups'] = ['2000']
        self.cfg['reply_groups'] = ['2000']
        self.cfg['bot_qq'] = '1000'
        self.cfg['known_bot_ids'] = []
        self.cfg['admin']['admin_qq'] = '9000'
        self.cfg['admin']['tasks']['enabled'] = False
        self.cfg['stickers']['enabled'] = False
        self.cfg['disable_link_network'] = True
        self.store = ctrl_mod.Store(self.tmp / 'ctrl.sqlite3')
        self.audit = ctrl_mod.Audit(self.tmp / 'audit')

    def tearDown(self):
        try:
            self.store.db.close()
        except Exception:
            pass
        self.audit.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_parse_rich_segments_and_messages_prompt_injection(self):
        ctrl = ctrl_mod.Controller(self.cfg, self.store, self.audit, persona='# 角色\n测试对话角色。')
        now = time.time()
        card_payload = json.dumps({
            'prompt': '[分享] Chinese-CLIP 仓库',
            'meta': {'news': {'title': 'OFA-Sys/Chinese-CLIP', 'desc': '中文跨模态图文检索', 'jumpUrl': 'https://github.com/OFA-Sys/Chinese-CLIP'}},
        }, ensure_ascii=False)
        raw_msg = {
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 2000,
            'user_id': 30001,
            'self_id': 1000,
            'message_id': 'msg-rich-1',
            'time': now,
            'sender': {'nickname': '群友甲'},
            'message': [
                {'type': 'text', 'data': {'text': '看看这个视频 https://www.bilibili.com/video/BV1xx411c7mD '}},
                {'type': 'json', 'data': {'data': card_payload}},
                {'type': 'forward', 'data': {'id': 'fwd-88'}},
            ],
        }
        event, reason = ctrl.parse(raw_msg, now)
        self.assertEqual(reason, '')
        self.assertIsNotNone(event)
        self.assertTrue(event.card_items)
        self.assertEqual(event.card_items[0]['title'], 'OFA-Sys/Chinese-CLIP')
        self.assertIn('https://www.bilibili.com/video/BV1xx411c7mD', event.link_urls)
        self.assertIn('https://github.com/OFA-Sys/Chinese-CLIP', event.link_urls)
        self.assertEqual(event.forward_ids, ['fwd-88'])

        class _StubCaps:
            def recall(self, _e):
                return ''
            def context(self, _e):
                return {'stickers': ['开心撒花.png'], 'sticker_opportunity': {'selected': False}}
            def link_previews(self, _e):
                return {'cards': event.card_items, 'previews': [{'kind': 'bilibili', 'title': '测试视频BV'}]}
            def forward_previews(self, _e):
                return [{'forward_id': 'fwd-88', 'messages': [{'sender': '乙', 'text': '转发里的小总结'}]}]
            def group_knowledge_hints(self, _e):
                return [{'kind': '群公告', 'content': '禁止刷屏'}]
            def hippocampus_context(self, _e):
                return {'topics': [{'topic': '开源插件', 'summary': '群友昨晚讨论过 Chinese-CLIP'}], 'air_reading': '群友刚分享内容'}

        ctrl.capabilities = _StubCaps()
        event.context_events = [event]
        event.unresolved_reply_ids = []
        msgs, _bound = ctrl.messages(event)
        sys_prompt = msgs[0]['content']
        self.assertIn('分享链接与卡片解析', sys_prompt)
        self.assertIn('OFA-Sys/Chinese-CLIP', sys_prompt)
        self.assertIn('合并转发消息节选', sys_prompt)
        self.assertIn('本群公告/精华记录参考', sys_prompt)
        self.assertIn('近期群话题印象与读空气参考', sys_prompt)

    def test_real_controller_capabilities_smart_catalog_context_and_messages(self):
        from types import SimpleNamespace

        lib = _make_library(self.tmp)
        grant = {'id': SHARED_GRANT_ID}
        row = {'conversation_id': '1000:group:2000'}

        empty_res = lib.smart_catalog(grant, row, '早安')
        self.assertEqual(empty_res['total'], 0)
        self.assertFalse(empty_res['truncated'])

        raw = _make_png_bytes((220, 80, 60), size=(128, 128), stripe=True)
        sha = hashlib.sha256(raw).hexdigest()
        lib.remember(grant, row, {'ref': 'test:real', 'origin': 'test'}, raw,
                     {'format': 'PNG', 'width': 128, 'height': 128, 'frames': 1, 'bytes': len(raw), 'manual_filename': 'smile.png'})
        db_item = lib.find(grant, row, sha)
        lib.pin(grant, row, db_item, raw)
        with lib.access.connect() as db:
            db.execute(
                'UPDATE sticker_library SET semantic=?, ready=1 WHERE grant_id=? AND digest=?',
                (json.dumps({'description': '开心笑脸', 'emotion': '开心', 'tags': ['开心'], 'usage': '问候', 'avoid': '', 'uncertainty': False}, ensure_ascii=False), SHARED_GRANT_ID, sha),
            )

        pop_res = lib.smart_catalog(grant, row, '开心')
        self.assertEqual(pop_res['total'], 1)
        self.assertFalse(pop_res['truncated'])

        # Auto-collected stickers lack manual_filename and use digest[:12].ext in smart_catalog;
        # find_by_name must resolve those short names for JSON `"sticker": "..."` replies.
        raw_auto = _make_png_bytes((40, 140, 220), size=(128, 128), stripe=False, shift_x=18)
        sha_auto = hashlib.sha256(raw_auto).hexdigest()
        lib.remember(grant, row, {'ref': 'test:auto', 'origin': 'test'}, raw_auto,
                     {'format': 'PNG', 'width': 128, 'height': 128, 'frames': 1, 'bytes': len(raw_auto)})
        db_auto = lib.find(grant, row, sha_auto)
        lib.pin(grant, row, db_auto, raw_auto)
        with lib.access.connect() as db:
            db.execute(
                'UPDATE sticker_library SET semantic=?, ready=1 WHERE grant_id=? AND digest=?',
                (json.dumps({'description': '呆萌小蓝块', 'emotion': '可爱', 'tags': ['可爱'], 'usage': '卖萌', 'avoid': '', 'uncertainty': False}, ensure_ascii=False), SHARED_GRANT_ID, sha_auto),
            )
        auto_cat = lib.smart_catalog(grant, row, '呆萌小蓝块')
        auto_entry = next(x for x in auto_cat['items'] if x['digest'] == sha_auto)
        self.assertEqual(auto_entry['filename'], sha_auto[:12] + '.png')
        self.assertEqual(lib.find_by_name(grant, row, auto_entry['filename'])['digest'], sha_auto)

        cfg = json.loads(json.dumps(self.cfg))
        cfg['stickers']['enabled'] = True
        cfg['persona_name'] = '小雪'
        ctrl = ctrl_mod.Controller(cfg, self.store, self.audit, persona='# 角色\n你是小雪。')
        owner = SimpleNamespace(receiver=SimpleNamespace(status=lambda: {'state': 'connected', 'account': '1000'}))
        chat = SimpleNamespace(
            access=lib.access,
            actions=None,
            media=SimpleNamespace(
                access=lib.access,
                root=lib.root,
                library=lib,
                sticker_policy=SimpleNamespace(group_enabled=lambda *_: True),
                chat=None,
                guard=lambda *a, **k: True,
            ),
        )
        tulpa_mem = Tulpa(Store(self.tmp / 'tulpa-mem.sqlite3'))
        ctrl.capabilities = controller_capabilities.ControllerCapabilities(owner, ctrl, chat, tulpa_mem, vision=lambda: True, owned=True)

        now = int(time.time())
        raw_msg = {
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 2000,
            'user_id': 30001,
            'self_id': 1000,
            'message_id': 'msg-caps-1',
            'time': now,
            'sender': {'nickname': '群友'},
            'message': [{'type': 'at', 'data': {'qq': '1000'}}, {'type': 'text', 'data': {'text': ' 开心一下'}}],
        }
        event, reason = ctrl.parse(raw_msg, now)
        self.assertEqual(reason, '')
        self.assertIsNotNone(event)
        ctx = ctrl.capabilities.context(event)
        self.assertEqual(ctx['sticker_status'], 'ready')
        self.assertEqual(ctx['catalog_total'], 2)
        self.assertFalse(ctx['catalog_truncated'])
        self.assertTrue(ctx['catalog'])

        event.context_events = [event]
        event.unresolved_reply_ids = []
        msgs, _bound = ctrl.messages(event)
        self.assertTrue(msgs and msgs[0]['role'] == 'system')
        self.assertIn('表情能力', msgs[0]['content'])

    def test_parse_three_triggers_at_poke_and_called(self):
        from types import SimpleNamespace
        from chatlocal.life import Life

        cfg = json.loads(json.dumps(self.cfg))
        cfg['persona_name'] = '小雪'
        ctrl = ctrl_mod.Controller(cfg, self.store, self.audit, persona='# 小雪\n你是小雪。')
        lib = _make_library(self.tmp)
        tulpa_mem = Tulpa(Store(self.tmp / 'tulpa-triggers.sqlite3'))
        owner = SimpleNamespace(receiver=SimpleNamespace(status=lambda: {'state': 'connected', 'account': '1000'}))
        chat = SimpleNamespace(
            access=lib.access,
            actions=None,
            media=SimpleNamespace(access=lib.access, root=lib.root, library=lib, chat=None, guard=lambda *a, **k: True),
        )
        ctrl.capabilities = controller_capabilities.ControllerCapabilities(
            owner, ctrl, chat, tulpa_mem, vision=lambda: True, owned=True, life=Life(tulpa_mem.store)
        )
        now = int(time.time())

        # 1. Native @
        ev_at, r_at = ctrl.parse({
            'post_type': 'message', 'message_type': 'group', 'group_id': 2000, 'user_id': 30001,
            'self_id': 1000, 'message_id': 'trig-at', 'time': now, 'sender': {'nickname': '甲'},
            'message': [{'type': 'at', 'data': {'qq': '1000'}}, {'type': 'text', 'data': {'text': ' 你好'}}],
        }, now)
        self.assertEqual(r_at, '')
        self.assertEqual(ev_at.trigger, 'native_at')
        self.assertTrue(ev_at.direct)

        # 2. Poke notices go through ManagedController._ingest -> synthetic @bot message -> ctrl.parse/ingest
        from chatlocal.controller_managed import ManagedController

        cfg_live = json.loads(json.dumps(cfg))
        cfg_live['mode'] = 'live'
        cfg_live['cloud_processing_approved'] = True
        cfg_live['behavior']['send_cooldown_seconds'] = 0.001
        cfg_live['behavior']['user_cooldown_seconds'] = 0.001
        cfg_live['behavior']['request_gap_seconds'] = 0.001
        store_live = ctrl_mod.Store(self.tmp / 'ctrl-live.sqlite3')
        audit_live = ctrl_mod.Audit(self.tmp / 'audit-live')
        clock_val = [now + 10.0]
        ctrl_live = ctrl_mod.Controller(cfg_live, store_live, audit_live, persona='# 角色\n你是小雪。', clock=lambda: clock_val[0])
        store_live.set('paused', '0')
        store_live.set('circuit', '')
        store_live.set('accept_after', str(now))
        mc_stub = type('MCStub', (), {'record': lambda *a, **kw: None})()

        try:
            for notice in (
                {'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'poke', 'group_id': 2000, 'user_id': 30002, 'target_id': 1000, 'self_id': 1000, 'time': now + 10},
                {'post_type': 'notice', 'notice_type': 'poke', 'group_id': 2000, 'user_id': 30003, 'target_id': 1000, 'self_id': 1000, 'time': now + 20},
            ):
                clock_val[0] = float(notice['time'])
                reason = ManagedController._ingest(mc_stub, ctrl_live, notice)
                self.assertIn(reason, ('queued', 'batch_coalesced', 'inflight_queued', 'cooldown_wait'))
                ev_p = ctrl_live.history['2000'][-1]
                self.assertEqual(ev_p.trigger, 'native_at')
                self.assertTrue(ev_p.direct)
                self.assertIn('拍了拍你', ev_p.text)

            before_hist = len(ctrl_live.history.get('2000', []))
            r_other = ManagedController._ingest(mc_stub, ctrl_live, {
                'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'poke',
                'group_id': 2000, 'user_id': 30005, 'target_id': 9999, 'self_id': 1000, 'time': now + 30,
            })
            self.assertEqual(r_other, 'non_group_or_self')
            self.assertEqual(len(ctrl_live.history.get('2000', [])), before_hist)
        finally:
            try:
                store_live.db.close()
            except Exception:
                pass
            audit_live.close()

        # 3. Calling by name
        for idx, (text, want_trigger, want_direct) in enumerate([
            ('小雪在？', 'called', True),
            ('小雪，帮个忙', 'called', True),
            ('小雪', 'called', True),
            ('早安小雪', 'ordinary_batch', False),
            ('请问小雪知道吗', 'ordinary_batch', False),
        ]):
            ev_n, r_n = ctrl.parse({
                'post_type': 'message', 'message_type': 'group', 'group_id': 2000, 'user_id': 30010 + idx,
                'self_id': 1000, 'message_id': f'trig-name-{idx}', 'time': now + 10 + idx, 'sender': {'nickname': f'N{idx}'},
                'message': [{'type': 'text', 'data': {'text': text}}],
            }, now + 10 + idx)
            self.assertEqual(r_n, '')
            self.assertEqual(ev_n.trigger, want_trigger, text)
            self.assertEqual(ev_n.direct, want_direct, text)

    def test_worker_internal_error_audit_records_exception_metadata(self):
        ctrl = ctrl_mod.Controller(self.cfg, self.store, self.audit, persona='# 角色\n测试角色。')

        def boom():
            ctrl.stopping.set()
            raise RuntimeError('secret_token=should_never_appear')

        ctrl.process_one = boom
        ctrl.worker()
        self.assertEqual(self.store.get('circuit'), 'worker_internal_error')
        audit_text = (self.tmp / 'audit' / 'audit.jsonl').read_text('utf-8')
        records = [json.loads(line) for line in audit_text.splitlines() if line.strip()]
        failures = [r for r in records if r.get('kind') == 'worker_internal_error']
        self.assertTrue(failures)
        last = failures[-1]
        self.assertEqual(last.get('exception_type'), 'RuntimeError')
        self.assertRegex(last.get('location', ''), r'^test_plugins_ecosystem_20261115\.py:\d+$')
        self.assertNotIn('secret_token', audit_text)


class WebReaderPlanATest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fabula-webreader-'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _build_pdf_bytes(text: str = 'Hello Fabula PDF Reader') -> bytes:
        escaped = text.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
        stream = f'BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET'.encode('ascii')
        objs = [
            b'1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n',
            b'2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n',
            b'3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n',
            b'4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n',
            f'5 0 obj << /Length {len(stream)} >>\nstream\n'.encode('ascii') + stream + b'\nendstream\nendobj\n',
        ]
        buf = bytearray(b'%PDF-1.4\n')
        offs = [0]
        for obj in objs:
            offs.append(len(buf))
            buf.extend(obj)
        xref_pos = len(buf)
        buf.extend(f'xref\n0 {len(offs)}\n0000000000 65535 f \n'.encode('ascii'))
        for off in offs[1:]:
            buf.extend(f'{off:010d} 00000 n \n'.encode('ascii'))
        buf.extend(f'trailer << /Size {len(offs)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n'.encode('ascii'))
        return bytes(buf)

    @staticmethod
    def _mock_transport(responder):
        from unittest.mock import patch

        class FakeHeaders(dict):
            def get_content_charset(self):
                ct = self.get('Content-Type', '')
                for part in ct.split(';'):
                    part = part.strip()
                    if part.lower().startswith('charset='):
                        return part.split('=', 1)[1].strip()
                return None

        class FakeResp:
            def __init__(self, status=200, headers=None, body=b''):
                self.status = status
                self.headers = FakeHeaders(headers or {})
                self._buf = io.BytesIO(body)

            def getheader(self, name, default=None):
                for k, v in self.headers.items():
                    if k.lower() == name.lower():
                        return v
                return default

            def read(self, n=-1):
                return self._buf.read(n)

        class FakeConn:
            def __init__(self, host, addr, timeout):
                self.host = host
                self.sock = None
                self.path = '/'

            def connect(self):
                self.sock = None

            def request(self, method, path, headers=None):
                self.path = path

            def getresponse(self):
                status, hdrs, body = responder(self.host, self.path)
                return FakeResp(status, hdrs, body)

            def close(self):
                pass

        return (
            patch.object(
                web_reader,
                'public_destination',
                side_effect=lambda u, t=10: (u, __import__('urllib.parse').parse.urlsplit(u).hostname, ['93.184.216.34'])
                if u.startswith('https://')
                else (_ for _ in ()).throw(ValueError('public_https_required')),
            ),
            patch.object(web_reader, 'PinnedHTTPS', FakeConn),
        )

    def test_decompression_zip_bomb_charset_and_pdf(self):
        import gzip
        import brotli
        import zstandard

        article_html = (
            '<html><head><title>架构实战</title></head><body>'
            '<header>首页 登录 注册 广告栏</header>'
            '<article class="author-card">作者：张三</article>'
            '<aside>热门排行榜 1.xx 2.yy 3.zz</aside>'
            '<div class="post-content"><h1>核心架构</h1>'
            '<p>这是文章真正的长篇正文内容，详细介绍本地桌面助手的内存与检索权衡，包含完整实验分析与数据记录。</p>'
            '<p>第二段实测数据表明，嵌入式压缩与解码管线让吞吐提升300%，显著减少误判。</p>'
            '</div><footer>版权所有 2026 ICP备000001</footer></body></html>'
        )
        big_html = ('<html><head><title>超256KB页面</title>' + ('<!-- pad -->' * 25000)
                    + '</head><body><main><p>' + ('这是超过256KB的现代网页正文样本，用于验证默认下载上限已经放宽。' * 6)
                    + '</p></main></body></html>').encode('utf-8')
        gbk_mislabeled = '<html><body><article><p>中文标题与正文内容应当正确解码，不出现西欧乱码。</p></article></body></html>'.encode('gb18030')
        pdf_bytes = self._build_pdf_bytes('Hello Fabula PDF Reader 2026')
        bomb_gz = gzip.compress(b'A' * (32 * 1024))
        bomb_br = brotli.compress(b'B' * (32 * 1024))
        bomb_zstd = zstandard.ZstdCompressor().compress(b'C' * (32 * 1024))

        def responder(host, path):
            if path == '/gzip':
                return 200, {'Content-Type': 'text/html; charset=utf-8', 'Content-Encoding': 'gzip'}, gzip.compress(article_html.encode('utf-8'))
            if path == '/deflate':
                return 200, {'Content-Type': 'text/html; charset=utf-8', 'Content-Encoding': 'deflate'}, zlib.compress(article_html.encode('utf-8'))
            if path == '/br':
                return 200, {'Content-Type': 'text/html; charset=utf-8', 'Content-Encoding': 'br'}, brotli.compress(article_html.encode('utf-8'))
            if path == '/zstd':
                return 200, {'Content-Type': 'text/html; charset=utf-8', 'Content-Encoding': 'zstd'}, zstandard.ZstdCompressor().compress(article_html.encode('utf-8'))
            if path == '/bomb-gz':
                return 200, {'Content-Type': 'text/html; charset=utf-8', 'Content-Encoding': 'gzip'}, bomb_gz
            if path == '/bomb-br':
                return 200, {'Content-Type': 'text/html; charset=utf-8', 'Content-Encoding': 'br'}, bomb_br
            if path == '/bomb-zstd':
                return 200, {'Content-Type': 'text/html; charset=utf-8', 'Content-Encoding': 'zstd'}, bomb_zstd
            if path == '/gbk-iso':
                return 200, {'Content-Type': 'text/html; charset=ISO-8859-1'}, gbk_mislabeled
            if path == '/paper.pdf':
                return 200, {'Content-Type': 'application/pdf'}, pdf_bytes
            if path == '/big.html':
                return 200, {'Content-Type': 'text/html; charset=utf-8', 'Content-Length': str(len(big_html))}, big_html
            if path == '/redir-local':
                return 302, {'Location': 'http://127.0.0.1/secret'}, b''
            return 404, {}, b''

        p1, p2 = self._mock_transport(responder)
        with p1, p2:
            for path in ('/gzip', '/deflate', '/br', '/zstd'):
                res = web_reader.read_public_page(f'https://example.com{path}', {})
                self.assertTrue(res['ok'], path)
                self.assertIn('吞吐提升300%', res['content'])
                self.assertNotIn('作者：张三', res['content'])
                self.assertNotIn('热门排行榜', res['content'])
                self.assertNotIn('版权所有', res['content'])

            for bomb_path in ('/bomb-gz', '/bomb-br', '/bomb-zstd'):
                bomb_res = web_reader.read_public_page(f'https://example.com{bomb_path}', {'max_response_bytes': 4096})
                self.assertFalse(bomb_res['ok'], bomb_path)
                self.assertEqual(bomb_res['error'], 'response_too_large', bomb_path)

            iso_res = web_reader.read_public_page('https://example.com/gbk-iso', {})
            self.assertTrue(iso_res['ok'])
            self.assertIn('中文标题与正文内容应当正确解码', iso_res['content'])

            pdf_res = web_reader.read_public_page('https://example.com/paper.pdf', {})
            self.assertTrue(pdf_res['ok'])
            self.assertEqual(pdf_res['evidence_type'], 'pdf_text')
            self.assertIn('Hello Fabula PDF Reader 2026', pdf_res['content'])

            big_res = link_parser.parse_link('https://example.com/big.html', use_cache=False)
            self.assertTrue(big_res['ok'], big_res)
            self.assertIn('现代网页正文样本', big_res['summary'])

            redir_res = web_reader.read_public_page('https://example.com/redir-local', {})
            self.assertFalse(redir_res['ok'])
            self.assertEqual(redir_res['error'], 'public_https_required')

    def test_jsonld_spa_shell_bilibili_column_and_https_upgrade(self):
        spa_html = (
            '<html><head><title>知乎 - 有问题，就会有答案</title>'
            '<meta property="og:description" content="知乎问题讨论">'
            '</head><body><div id="app"></div><noscript>Please enable JavaScript.</noscript>'
            '<script>window.__INITIAL_STATE__={"x":1}</script></body></html>'
        )
        jsonld_html = (
            '<html><head><title>JSONLD测试新闻</title>'
            '<script type="application/ld+json">{"@type":"NewsArticle","headline":"实测报道",'
            '"datePublished":"2026-11-15","articleBody":"' + ('这是一段通过JSON-LD携带的完整新闻正文内容，包含客观事实与现场统计数据。' * 4) + '"}</script>'
            '</head><body><div id="mount"></div></body></html>'
        )
        res_jsonld = web_reader.extract_html_article(jsonld_html)
        self.assertEqual(res_jsonld['extractor'], 'jsonld')
        self.assertIn('完整新闻正文内容', res_jsonld['text'])
        self.assertEqual(res_jsonld['published'], '2026-11-15')

        res_spa = web_reader.extract_html_article(spa_html)
        self.assertTrue(res_spa['js_rendered_empty'])
        self.assertEqual(res_spa['text'], '')
        self.assertEqual(res_spa['meta_description'], '知乎问题讨论')

        # Known Chinese domains upgrade http -> https cleanly while unknown http remains blocked
        self.assertEqual(
            link_parser._upgrade_known_https('http://zhuanlan.zhihu.com/p/12345'),
            'https://zhuanlan.zhihu.com/p/12345',
        )
        self.assertFalse(link_parser.parse_link('http://unknown-plain-site.example/post', use_cache=False, fetcher=lambda u: ('ok', u, 200))['ok'])

        spa_card = link_parser.parse_link('https://example.com/spa', use_cache=False, fetcher=lambda u: (spa_html, u, 200))
        self.assertTrue(spa_card['ok'])
        self.assertTrue(spa_card.get('partial_meta_only'))
        self.assertEqual(spa_card['summary'], '知乎问题讨论')

        def bili_col_fetcher(url):
            if 'x/article/viewinfo?id=987654' in url:
                return json.dumps({
                    'code': 0,
                    'data': {
                        'title': 'B站专栏测试文章',
                        'author_name': '专栏作者',
                        'words': 2400,
                        'stats': {'view': 5000, 'like': 300, 'coin': 120, 'reply': 45},
                        'summary': '专栏摘要：拆解开源社区的工程演进。',
                    },
                }), url, 200
            return '', url, 404

        bili_col = link_parser.parse_link('https://www.bilibili.com/read/cv987654', use_cache=False, fetcher=bili_col_fetcher)
        self.assertTrue(bili_col['ok'])
        self.assertEqual(bili_col['platform'], 'bilibili')
        self.assertEqual(bili_col['kind'], 'article')
        self.assertEqual(bili_col['words'], 2400)
        self.assertIn('专栏摘要', bili_col['summary'])

    def test_dialogue_direct_fetch_without_search_key_and_natural_triggers(self):
        import controller as ctrl_mod
        import research
        from chatlocal import controller_search

        cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text('utf-8'))
        cfg['mode'] = 'observe'
        cfg['authorized_groups'] = ['2000']
        cfg['reply_groups'] = ['2000']
        cfg['bot_qq'] = '1000'
        cfg['admin']['admin_qq'] = '9000'
        cfg['search']['enabled'] = True
        cfg['search']['max_model_rounds'] = 4
        cfg['search']['max_tool_calls'] = 4
        cfg['search']['max_fetch_calls'] = 2
        cfg['search']['max_response_bytes'] = 2 * 1024 * 1024

        class FakeRuntime:
            def __init__(self, blocked=''):
                self.blocked = blocked

            def control_check(self, conversation=None, categories=()):
                if self.blocked in categories:
                    return f'{self.blocked}_disabled'
                return ''

        store = ctrl_mod.Store(self.tmp / 'ctrl.sqlite3')
        audit = ctrl_mod.Audit(self.tmp / 'audit')
        try:
            ctrl = ctrl_mod.Controller(cfg, store, audit, persona='# 星糖\n测试角色。')
            # Search key absent -> snapshot() is None, yet fetch_snapshot() still works
            rt = FakeRuntime(blocked='web_search')
            binding = controller_search.SearchBinding(
                ctrl_mod, cfg['search'], rt, lambda: {'SEARCH_BASE': '', 'SEARCH_API_KEY': ''}
            )
            self.assertIsNone(binding.snapshot())
            f_snap = binding.fetch_snapshot()
            self.assertIsNotNone(f_snap)
            self.assertEqual(f_snap.blocked_reason('qq:group:2000'), '')
            ctrl.searcher = binding

            # Simulate recent group link followed by "看看刚才那个链接"
            now = int(time.time())
            prev_ev = ctrl_mod.Event('2000', '30001', 'prev-1', '分享一下', now - 5, now - 5, False, False, 0)
            prev_ev.link_urls = ['https://example.com/recent-article']
            ctrl.history['2000'].append(prev_ev)

            ev_recent = ctrl_mod.Event('2000', '30001', 'cur-1', '星糖，帮我看看刚才那个链接讲了啥', now, now, True, False, 0)
            ev_recent.link_urls = []
            msgs_recent, _ = ctrl.messages(ev_recent)
            dlg_recent = research.Dialogue(ctrl, ev_recent, msgs_recent)
            self.assertTrue(dlg_recent.explicit_fetch)
            self.assertFalse(dlg_recent.explicit_search)
            self.assertTrue(dlg_recent.direct_read)
            self.assertEqual(dlg_recent.sources['U1']['url'], 'https://example.com/recent-article')
            self.assertIn('必须先实际调用 web_fetch', dlg_recent.base[0]['content'])
            self.assertNotIn('必须实际调用 web_search', dlg_recent.base[0]['content'])

            # End-to-end Dialogue.run with search disabled/keyless & DirectWebReader active
            ev_url = ctrl_mod.Event('2000', '30001', 'cur-2', '帮我看看这篇文章讲了什么 https://example.com/direct-post', now + 1, now + 1, True, False, 0)
            ev_url.link_urls = []
            ev_url.searcher_snapshot = binding.snapshot()
            ev_url.search_available = False
            ev_url.fetcher_snapshot = binding.fetch_snapshot()
            ev_url.fetch_available = True
            ev_url.fetch_block = ''
            self.assertTrue(research.action_intent(ev_url.text))
            msgs_url, _ = ctrl.messages(ev_url)

            model_calls = []

            def fake_model_call(event, messages, toolspec, stage):
                model_calls.append(([t['function']['name'] for t in (toolspec or [])], stage))
                if len(model_calls) == 1:
                    return {
                        'attempt': 'a1',
                        'calls': [{'id': 'c1', 'function': {'name': 'web_fetch', 'arguments': '{"source_id":"U1"}'}}],
                        'visible_evidence': [{'id': 'U1', 'title': '', 'url': 'https://example.com/direct-post', 'summary': '', 'date': ''}],
                        'metrics': {},
                    }
                return {
                    'attempt': 'a2',
                    'text': json.dumps({
                        'kind': 'discussion',
                        'text': '查阅了这篇文章：核心观点在于嵌入式工具架构简化了运维。',
                        'sources': ['U1'],
                        'evidence': 'supported',
                        'playful': False,
                    }, ensure_ascii=False),
                    'visible_evidence': [{'id': 'U1', 'title': '直连测试文', 'url': 'https://example.com/direct-post', 'content': '嵌入式工具架构简化了运维。', 'date': ''}],
                    'metrics': {},
                }

            from unittest.mock import patch
            with patch.object(ctrl, '_model_call', side_effect=fake_model_call), \
                 patch.object(web_reader, 'read_public_page', return_value={
                     'ok': True, 'title': '直连测试文', 'url': 'https://example.com/direct-post',
                     'content': '嵌入式工具架构简化了运维。', 'truncated': False, 'evidence_type': 'page_text', 'error': '',
                 }):
                dlg_url = research.Dialogue(ctrl, ev_url, msgs_url)
                out = dlg_url.run()

            self.assertEqual(model_calls[0][0], ['web_fetch'])
            self.assertEqual(out['kind'], 'discussion')
            self.assertTrue(out['searched'])
            self.assertIn('嵌入', out['text'])

            # Blocking external_tools must block direct fetch as well
            rt_block = FakeRuntime(blocked='external_tools')
            binding_blocked = controller_search.SearchBinding(
                ctrl_mod, cfg['search'], rt_block, lambda: {'SEARCH_BASE': '', 'SEARCH_API_KEY': ''}
            )
            self.assertEqual(binding_blocked.fetch_snapshot().blocked_reason('qq:group:2000'), 'external_tools_disabled')
        finally:
            try:
                store.db.close()
            except Exception:
                pass
            audit.close()

    def test_web_search_and_fetch_regressions_20261116(self):
        import io
        import urllib.request
        from types import SimpleNamespace
        from unittest.mock import patch
        import controller as ctrl_mod
        import research
        from chatlocal import controller_search

        # 1. Natural search intent vs casual chat guards
        self.assertTrue(research.search_request('星糖，今天有什么关于Ai的新闻？', ['星糖']))
        self.assertTrue(research.search_request('星糖，帮我查下今天金价多少', ['星糖']))
        self.assertTrue(research.search_request('北京今天天气怎么样？', ['星糖']))
        self.assertFalse(research.search_request('今天有什么想聊的', ['星糖']))
        self.assertFalse(research.search_request('今天有什么想说的', ['星糖']))
        self.assertFalse(research.search_request('今天看了一个新闻好搞笑', ['星糖']))
        self.assertFalse(research.search_request('如果今天有什么AI新闻你会看吗', ['星糖']))
        self.assertFalse(research.search_request('星糖，我的聊天记录里今天有什么新闻', ['星糖']))
        self.assertFalse(research.search_request('星糖，不要搜今天新闻', ['星糖']))

        # 2. ModelClient drops json_object when tools are offered on auto_only providers (GLM-5.3-Flash)
        #    and never discards tool_calls accompanied by reasoning_content and empty content
        cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text('utf-8'))
        cfg['mode'] = 'observe'
        cfg['authorized_groups'] = ['2000']
        cfg['reply_groups'] = ['2000']
        cfg['bot_qq'] = '1000'
        cfg['admin']['admin_qq'] = '9000'
        cfg['search']['enabled'] = True
        cfg['model']['base_url'] = 'https://open.bigmodel.cn/api/paas/v4'
        cfg['model']['name'] = 'glm-5.3-flash'
        cfg['model']['response_format'] = {'type': 'json_object'}
        cfg['model']['timeout_seconds'] = 30

        sent_bodies = []

        class _FakeResp:
            status = 200
            def __init__(self, data: bytes):
                self._buf = io.BytesIO(data)
            def read(self, n=-1):
                return self._buf.read(n)
            def readline(self, n=-1):
                return self._buf.readline(n)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        class _FakeHTTP:
            def __init__(self, handler):
                self._handler = handler
            def open(self, req, timeout=None):
                payload = json.loads(req.data.decode('utf-8'))
                sent_bodies.append(payload)
                return self._handler(payload)

        def zhipu_handler(payload):
            if payload.get('tools'):
                return _FakeResp(json.dumps({
                    'model': 'glm-5.3-flash',
                    'choices': [{
                        'finish_reason': 'tool_calls',
                        'message': {
                            'role': 'assistant',
                            'content': '',
                            'reasoning_content': '需要联网检索今天AI新闻',
                            'tool_calls': [{'id': 'call_ws_1', 'type': 'function', 'function': {'name': 'web_search', 'arguments': '{"query":"今天 AI 新闻"}'}}],
                        },
                    }],
                    'usage': {'prompt_tokens': 50, 'completion_tokens': 25, 'total_tokens': 75},
                }).encode('utf-8'))
            sse = (
                b'data: ' + json.dumps({
                    'choices': [{'delta': {'content': '{"kind":"chat","text":"你好","sources":[],"evidence":"insufficient","playful":false}'}, 'finish_reason': None}]
                }).encode('utf-8') + b'\n'
                b'data: ' + json.dumps({
                    'choices': [{'delta': {}, 'finish_reason': 'stop'}],
                    'usage': {'prompt_tokens': 20, 'completion_tokens': 10, 'total_tokens': 30},
                }).encode('utf-8') + b'\n'
                b'data: [DONE]\n'
            )
            return _FakeResp(sse)

        mc = ctrl_mod.DeepSeek(cfg)
        mc.http = _FakeHTTP(zhipu_handler)
        msgs = [{'role': 'system', 'content': 'sys'}, {'role': 'user', 'content': '今天有什么AI新闻'}]
        content, usage, metrics, calls = mc._complete_tools(msgs, research.tools(True, search=True), max_output_tokens=4096)
        self.assertNotIn('response_format', sent_bodies[0])
        self.assertEqual(metrics['response_format'], 'off')
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['function']['name'], 'web_search')

        text_plain, _, _, _ = mc.complete(msgs, tools=None, max_output_tokens=2048)
        self.assertEqual(sent_bodies[1].get('response_format'), {'type': 'json_object'})
        self.assertIn('你好', text_plain)

        # 3. Standalone QQ JSON share card is NOT dropped as empty, supports follow-up web_fetch & action_intent,
        #    bare URL triggers explicit_fetch, and kind="task" deferral never leaks into group_task_missing_project
        store = ctrl_mod.Store(self.tmp / 'ctrl_reg.sqlite3')
        audit = ctrl_mod.Audit(self.tmp / 'audit_reg')
        try:
            ctrl = ctrl_mod.Controller(cfg, store, audit, persona='# 星糖\n测试角色。')
            card_payload = json.dumps({
                'app': 'com.tencent.structmsg',
                'meta': {'news': {'title': 'Chinese-CLIP发布说明', 'desc': '开源说明', 'jumpUrl': 'https://github.com/OFA-Sys/Chinese-CLIP'}},
            }, ensure_ascii=False)
            now = int(time.time())
            raw_card_only = {
                'post_type': 'message', 'message_type': 'group',
                'group_id': 2000, 'user_id': 30001, 'self_id': 1000,
                'message_id': 'msg-card-only-1', 'time': now,
                'sender': {'nickname': '群友甲'},
                'message': [{'type': 'json', 'data': {'data': card_payload}}],
            }
            ev_card, card_reason = ctrl.parse(raw_card_only, now)
            self.assertEqual(card_reason, '')
            self.assertIsNotNone(ev_card)
            self.assertTrue(ev_card.text.startswith('[分享链接]'))
            self.assertIn('https://github.com/OFA-Sys/Chinese-CLIP', ev_card.link_urls)
            ctrl.history['2000'].append(ev_card)

            ev_followup = ctrl_mod.Event('2000', '30001', 'msg-card-follow', '星糖，介绍一下刚才那个网页', now + 1, now + 1, True, False, 0)
            msgs_fu, _ = ctrl.messages(ev_followup)
            dlg_fu = research.Dialogue(ctrl, ev_followup, msgs_fu)
            self.assertTrue(dlg_fu.explicit_fetch)
            self.assertTrue(dlg_fu.direct_read)
            self.assertEqual(dlg_fu.sources['U1']['url'], 'https://github.com/OFA-Sys/Chinese-CLIP')

            ev_bare = ctrl_mod.Event('2000', '30001', 'msg-bare-url', '星糖 https://example.com/bare-guide', now + 2, now + 2, True, False, 0)
            msgs_bare, _ = ctrl.messages(ev_bare)
            dlg_bare = research.Dialogue(ctrl, ev_bare, msgs_bare)
            self.assertTrue(dlg_bare.explicit_fetch)
            self.assertTrue(dlg_bare.direct_read)
            self.assertTrue(ev_bare.web_workflow_active)

            # action_intent with card link_urls (no URL typed in message text)
            self.assertTrue(research.action_intent('介绍一下这个网页', ['星糖'], link_urls=['https://github.com/OFA-Sys/Chinese-CLIP']))

            # E2E search turn: "星糖，今天有什么关于Ai的新闻？" runs Zhipu web_search -> returns verified knowledge
            class _SearchRuntime:
                def control_check(self, conversation=None, categories=()):
                    return ''

            binding = controller_search.SearchBinding(
                ctrl_mod, cfg['search'], _SearchRuntime(),
                lambda: {'SEARCH_BASE': 'https://open.bigmodel.cn/api/paas/v4/web_search', 'SEARCH_API_KEY': 'sk-test'},
            )
            ev_news = ctrl_mod.Event('2000', '9000', 'msg-ai-news', '星糖，今天有什么关于Ai的新闻？', now + 3, now + 3, True, False, 0)
            ev_news.searcher_snapshot = binding.snapshot()
            ev_news.search_available = True
            ev_news.fetcher_snapshot = binding.fetch_snapshot()
            ev_news.fetch_available = True
            ev_news.fetch_block = ''
            ctrl.searcher = binding
            msgs_news, _ = ctrl.messages(ev_news)

            ctrl.model = ctrl_mod.DeepSeek(cfg)
            ctrl.model.http = _FakeHTTP(zhipu_handler)
            call_outputs = []
            real_model_call = ctrl._model_call

            def spy_model_call(e, m, t=None, stage='chat', reply_kind=None):
                out = real_model_call(e, m, t, stage=stage, reply_kind=reply_kind)
                if stage == 'search_answer':
                    return {
                        'attempt': 'a_final',
                        'text': json.dumps({
                            'kind': 'knowledge',
                            'text': '今天有一项新的开源AI基准发布。',
                            'sources': ['S1'],
                            'evidence': 'supported',
                            'playful': False,
                        }, ensure_ascii=False),
                        'visible_evidence': json.loads(m[-1]['content']).get('web_evidence', []),
                        'metrics': {},
                    }
                call_outputs.append((e.required_media_tool, out))
                return out

            with patch.object(ctrl, '_model_call', side_effect=spy_model_call), \
                 patch.object(controller_search.Zhipu, 'search', return_value={
                     'ok': True,
                     'results': [{'url': 'https://example.com/ai-news-1', 'title': '今日AI快讯', 'summary': '新开源基准今日发布。', 'date': '2026-11-16'}],
                     'error': '',
                 }):
                dlg_news = research.Dialogue(ctrl, ev_news, msgs_news)
                self.assertTrue(dlg_news.explicit_search)
                self.assertTrue(ev_news.web_workflow_active)
                news_res = dlg_news.run()

            self.assertEqual(call_outputs[0][0], 'web_search')
            self.assertEqual(news_res['kind'], 'knowledge')
            self.assertTrue(news_res['searched'])
            self.assertEqual(news_res['links'], ['https://example.com/ai-news-1'])

            # Guard against legacy kind="task" / web_search_pending / empty task silent drop
            ev_guard = ctrl_mod.Event('2000', '9000', 'msg-task-guard', '星糖，今天有什么关于Ai的新闻？', now + 4, now + 4, True, False, 0)
            dlg_guard = research.Dialogue(ctrl, ev_guard, msgs_news)
            pending_res = dlg_guard.finish({
                'attempt': 'a_p',
                'text': json.dumps({'kind': 'task', 'text': '我来搜一下今天AI方面的新闻，等我一下~', 'web_search_pending': True}),
            })
            self.assertEqual(pending_res['reply_origin'], 'local_error')
            self.assertEqual(pending_res['text'], '这次没有完成查询，我还不能说已经核实。')

            empty_task_res = dlg_guard.finish({'attempt': 'a_e', 'text': json.dumps({'kind': 'task', 'text': ''})})
            self.assertEqual(empty_task_res['reply_origin'], 'local_error')
            self.assertNotEqual(empty_task_res['kind'], 'silent')

            # _model_blank_repair(reasoning_only) respects web_fetch vs web_search
            sent_repair = []
            def repair_handler(payload):
                sent_repair.append(payload['messages'][-1]['content'])
                return zhipu_handler(payload)
            ctrl.model = ctrl_mod.DeepSeek(cfg)
            ctrl.model.http = _FakeHTTP(repair_handler)
            ev_bare.required_media_tool = 'web_fetch'
            ctrl._model_blank_repair(ev_bare, msgs_bare, research.tools(True, search=False), 'chat', 'clarify', 8192, 1000, repair_reason='reasoning_only')
            self.assertIn('web_fetch', sent_repair[0])
            self.assertNotIn('web_search', sent_repair[0])
        finally:
            try:
                store.db.close()
            except Exception:
                pass
            audit.close()

    def test_qq_bilibili_card_followup_above_16k_20261116(self):
        import io
        from unittest.mock import patch
        import controller as ctrl_mod
        import research
        from chatlocal import controller_search, web_reader

        persona = '# 星糖\n' + ('你是QQ群聊助手，回答自然准确。\n' * 380)
        cfg = json.loads((ROOT / 'controller' / 'config.example.json').read_text('utf-8'))
        cfg['mode'] = 'observe'
        cfg['authorized_groups'] = ['2000']
        cfg['reply_groups'] = ['2000']
        cfg['bot_qq'] = '1000'
        cfg['admin']['admin_qq'] = '9000'
        cfg['search']['enabled'] = True
        cfg['model']['base_url'] = 'https://open.bigmodel.cn/api/paas/v4'
        cfg['model']['name'] = 'glm-5.3-flash'
        cfg['model']['response_format'] = {'type': 'json_object'}
        cfg['model']['timeout_seconds'] = 30
        cfg['model']['max_input_tokens'] = 16384
        cfg['model']['max_payload_bytes'] = 65536 + len(persona.encode('utf-8'))

        bili_url = 'https://b23.tv/BGggomY?share_medium=android&share_source=qq'
        bili_desc = '⚡️这三句话已被人类拉黑⚡️大肥鱼小课堂  DSH'
        bili_card = json.dumps({
            'app': 'com.tencent.miniapp_01',
            'prompt': f'[QQ小程序]{bili_desc}',
            'meta': {
                'detail_1': {
                    'title': '哔哩哔哩',
                    'desc': bili_desc,
                    'qqdocurl': bili_url,
                }
            },
        }, ensure_ascii=False)

        sent_payloads = []
        trace_events = []

        class _FakeResp:
            status = 200
            def __init__(self, data: bytes):
                self._buf = io.BytesIO(data)
            def read(self, n=-1):
                return self._buf.read(n)
            def readline(self, n=-1):
                return self._buf.readline(n)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        class _FakeHTTP:
            def __init__(self, handler):
                self._handler = handler
            def open(self, req, timeout=None):
                payload = json.loads(req.data.decode('utf-8'))
                sent_payloads.append(payload)
                return self._handler(payload)

        def bili_handler(payload):
            tools = [t['function']['name'] for t in (payload.get('tools') or [])]
            self.assertIn('web_fetch', tools, f'web_fetch dropped prematurely! payload_bytes={len(json.dumps(payload, ensure_ascii=False).encode())}')
            if len(sent_payloads) == 1:
                return _FakeResp(json.dumps({
                    'model': 'glm-5.3-flash',
                    'choices': [{
                        'finish_reason': 'tool_calls',
                        'message': {
                            'role': 'assistant',
                            'content': '',
                            'reasoning_content': '先用 web_fetch 读取 B站分享卡片链接正文',
                            'tool_calls': [{'id': 'call_bili_1', 'type': 'function', 'function': {'name': 'web_fetch', 'arguments': '{"source_id":"U1"}'}}],
                        },
                    }],
                    'usage': {'prompt_tokens': 100, 'completion_tokens': 25, 'total_tokens': 125},
                }).encode('utf-8'))
            return _FakeResp(json.dumps({
                'model': 'glm-5.3-flash',
                'choices': [{
                    'finish_reason': 'stop',
                    'message': {
                        'role': 'assistant',
                        'content': json.dumps({
                            'kind': 'knowledge',
                            'text': '这个B站视频讲了沟通中容易踩雷的三句话，提醒大家注意表达方式。',
                            'sources': ['U1'],
                            'evidence': 'supported',
                            'playful': False,
                        }, ensure_ascii=False),
                    },
                }],
                'usage': {'prompt_tokens': 120, 'completion_tokens': 30, 'total_tokens': 150},
            }).encode('utf-8'))

        class _SearchRuntime:
            def control_check(self, conversation=None, categories=()):
                return ''

        store = ctrl_mod.Store(self.tmp / 'ctrl_bili.sqlite3')
        audit = ctrl_mod.Audit(self.tmp / 'audit_bili')
        try:
            ctrl = ctrl_mod.Controller(cfg, store, audit, persona=persona)
            now = int(time.time())
            for i in range(20):
                ctrl.history['2000'].append(
                    ctrl_mod.Event('2000', str(31000 + i), f'msg-ctx-{i}', f'日常讨论第{i}条 ' + ('聊聊天看看进度 ' * 6), now - 100 + i, now - 100 + i, False, False, 0)
                )

            raw_bili = {
                'post_type': 'message', 'message_type': 'group',
                'group_id': 2000, 'user_id': 30001, 'self_id': 1000,
                'message_id': 'msg-bili-card-8429', 'time': now,
                'sender': {'nickname': '群管理员'},
                'message': [{'type': 'json', 'data': {'data': bili_card}}],
            }
            ev_card, reason = ctrl.parse(raw_bili, now)
            self.assertEqual(reason, '')
            self.assertIsNotNone(ev_card)
            self.assertEqual(ev_card.link_urls, [bili_url])
            self.assertIn('哔哩哔哩 - ⚡️这三句话已被人类拉黑⚡️', ev_card.text)
            ctrl.history['2000'].append(ev_card)

            binding = controller_search.SearchBinding(
                ctrl_mod, cfg['search'], _SearchRuntime(),
                lambda: {'SEARCH_BASE': 'https://open.bigmodel.cn/api/paas/v4/web_search', 'SEARCH_API_KEY': 'sk-test'},
            )
            ctrl.searcher = binding

            raw_followup = {
                'post_type': 'message', 'message_type': 'group',
                'group_id': 2000, 'user_id': 30001, 'self_id': 1000,
                'message_id': 'msg-bili-ask-8430', 'time': now + 13,
                'sender': {'nickname': '群管理员'},
                'message': [
                    {'type': 'at', 'data': {'qq': '1000'}},
                    {'type': 'text', 'data': {'text': ' 里面说了什么？'}},
                ],
            }
            ev_q, q_reason = ctrl.parse(raw_followup, now + 13)
            self.assertEqual(q_reason, '')
            self.assertEqual(ev_q.trigger, 'native_at')
            self.assertTrue(ev_q.direct)
            ev_q.searcher_snapshot = binding.snapshot()
            ev_q.search_available = True
            ev_q.fetcher_snapshot = binding.fetch_snapshot()
            ev_q.fetch_available = True
            ev_q.fetch_block = ''
            ctrl.history['2000'].append(ev_q)

            self.assertTrue(research.action_intent('介绍一下这个视频', ['星糖'], link_urls=[bili_url]))
            msgs_q, _ = ctrl.messages(ev_q)
            self.assertGreater(len(json.dumps(msgs_q, ensure_ascii=False).encode('utf-8')), 16384)

            real_trace = ctrl.trace
            def spy_trace(ev, kind, **kw):
                trace_events.append((kind, kw))
                return real_trace(ev, kind, **kw)

            ctrl.model = ctrl_mod.DeepSeek(cfg)
            ctrl.model.http = _FakeHTTP(bili_handler)

            with patch.object(ctrl, 'trace', side_effect=spy_trace), \
                 patch.object(web_reader, 'read_public_page', return_value={
                     'ok': True,
                     'url': 'https://www.bilibili.com/video/BV1qbn16kEFh/',
                     'title': '⚡️这三句话已被人类拉黑⚡️大肥鱼小课堂 DSH_哔哩哔哩_bilibili',
                     'content': '视频正文中老师分享了沟通里千万别说的三句话以及替代说法。',
                     'error': '',
                     'truncated': False,
                 }) as mocked_reader:
                dlg = research.Dialogue(ctrl, ev_q, msgs_q)
                self.assertTrue(dlg.explicit_fetch)
                self.assertTrue(dlg.direct_read)
                self.assertEqual(dlg.sources['U1']['url'], bili_url)
                res = dlg.run()

            self.assertEqual(mocked_reader.call_count, 1)
            self.assertEqual(mocked_reader.call_args.args[0], bili_url)
            self.assertFalse(any(k == 'tool_descriptions_omitted' for k, _ in trace_events))
            self.assertEqual(res['kind'], 'knowledge')
            self.assertEqual(res['reply_origin'], 'model')
            self.assertEqual(dlg.counts['fetch'], 1)
            self.assertTrue(res['searched'])
            self.assertEqual(res['links'], [bili_url])

            # Variant wording without repeating URL
            ev_var = ctrl_mod.Event('2000', '30001', 'msg-bili-var', '@1000 刚才那个视频讲的啥？', now + 20, now + 20, True, False, 0)
            msgs_var, _ = ctrl.messages(ev_var)
            dlg_var = research.Dialogue(ctrl, ev_var, msgs_var)
            self.assertTrue(dlg_var.explicit_fetch)
            self.assertEqual(dlg_var.sources['U1']['url'], bili_url)

            # Quote-reply to older share card even beyond last 6 messages
            for j in range(8):
                ctrl.history['2000'].append(
                    ctrl_mod.Event('2000', str(32000 + j), f'msg-chatter-{j}', f'插话水群消息{j}', now + 30 + j, now + 30 + j, False, False, 0)
                )
            ev_reply = ctrl_mod.Event('2000', '30001', 'msg-bili-quote', '@1000 这是啥', now + 50, now + 50, True, False, 0, reply_ids=['msg-bili-card-8429'])
            msgs_reply, _ = ctrl.messages(ev_reply)
            dlg_reply = research.Dialogue(ctrl, ev_reply, msgs_reply)
            self.assertTrue(dlg_reply.explicit_fetch)
            self.assertEqual(dlg_reply.sources['U1']['url'], bili_url)
        finally:
            try:
                store.db.close()
            except Exception:
                pass
            audit.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
