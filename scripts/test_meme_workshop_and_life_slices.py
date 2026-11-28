"""Isolated workshop/slice acceptance: synthetic media, SQLite and gateway only."""
from __future__ import annotations
import ast
import base64
import copy
from datetime import datetime, timezone, timedelta
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock
import uuid

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT/'controller', ROOT/'scripts'):
    if str(folder) not in sys.path: sys.path.insert(0, str(folder))

from PIL import Image
from fastapi import FastAPI
from fastapi.testclient import TestClient
from chatlocal import meme_workshop as workshop, controller_images, poster_media, web_reader
from chatlocal.life import Life
from chatlocal.life_schedule import TZ_SHANGHAI, safe_text
from chatlocal.life_routes import install_life_routes
from chatlocal.plugin_routes import install_plugin_routes
from chatlocal.sticker_packs import inspect_bytes
from chatlocal.mcp_chat_media import pixels
from chatlocal.controller_managed import ManagedController
from chatlocal.onboarding import Onboarding
from chatlocal.runtime_control import RuntimeControl
from chatlocal.engine_registry import EngineRegistry
from chatlocal.transport_gateway import TransportGateway, SimulatedTransport
from unified_runtime import UnifiedRuntime
from smoke_memory_and_delivery import _IsolatedEnv, _png_bytes, _model_resp, ctrl_mod


def stamp(day='2026-11-19', hour=14, minute=0):
    return datetime.fromisoformat(f'{day}T{hour:02}:{minute:02}:00+08:00').timestamp()


def gif_bytes(count=8):
    images = [Image.new('RGB', (120, 96), (60+i*5, 90+i*4, 180-i*3)) for i in range(count)]
    out = io.BytesIO()
    images[0].save(out, 'GIF', save_all=True, append_images=images[1:], duration=60, loop=0)
    return out.getvalue()


class RendererTests(unittest.TestCase):
    def test_all_templates_and_text_boundaries(self):
        for spec in workshop.TEMPLATES:
            for text in ('今天也要开心！Hello, world?', '字'*spec.get('text_max', 36)):
                with self.subTest(template=spec['id'], text=text):
                    raw, meta = workshop.render_meme(spec['id'], text)
                    info = inspect_bytes(raw)
                    self.assertIn(info['format'], ('GIF', 'PNG'))
                    self.assertLess(len(raw), workshop.MAX_BYTES)
                    self.assertLessEqual(max(info['width'], info['height']), 480)
                    self.assertLessEqual(info['frames'], 16)
                    self.assertTrue(pixels(raw)[1])
                    if spec['animated']: self.assertGreaterEqual(info['frames'], 6)
                    if spec['id']=='petpet': self.assertLess(len(raw), 450*1024)
            if spec['text_required']:
                with self.assertRaises(workshop.WorkshopError): workshop.render_meme(spec['id'], '')
            else:
                self.assertTrue(workshop.render_meme(spec['id'], '')[0])
        with self.assertRaises(workshop.WorkshopError): workshop.render_meme('caption', '字'*37)
        with self.assertRaises(workshop.WorkshopError): workshop.render_meme('unknown', 'hello')
        self.assertNotIn('\x00', workshop.text_value('好\x00呀'))

    def test_caption_preserves_animation_and_bounds_large_images(self):
        raw, meta = workshop.render_meme('caption', '精神状态良好，中英混排 OK!', gif_bytes())
        self.assertEqual(meta['frames'], 8)
        self.assertEqual(meta['format'], 'GIF')
        raw, meta = workshop.render_meme('caption', '超过16帧安全降为静图', gif_bytes(20))
        self.assertEqual(meta['format'], 'PNG')
        source = _png_bytes(size=(2400, 1800))
        raw, meta = workshop.render_meme('caption', '字'*36, source)
        self.assertLessEqual(max(meta['width'], meta['height']), 480)

    def test_ssrf_allowlist_pinned_tls_and_redirect_refusal(self):
        allowed = 'https://q1.qlogo.cn/g?b=qq&nk=123456789&s=640'
        workshop.validate_avatar_url(allowed)
        for bad in ('http://q1.qlogo.cn/g?b=qq&nk=123456789&s=640',
                    'https://127.0.0.1/g?b=qq&nk=123456789&s=640',
                    'https://q1.qlogo.cn.evil.test/g?b=qq&nk=123456789&s=640',
                    'https://q1.qlogo.cn:443/g?b=qq&nk=123456789&s=640',
                    allowed+'&url=http://127.0.0.1', allowed.replace('123456789', 'abcd')):
            with self.assertRaises(ValueError): workshop.validate_avatar_url(bad)
        with patch.object(web_reader.socket, 'getaddrinfo', return_value=[(2, 1, 6, '', ('127.0.0.1', 443))]):
            with self.assertRaisesRegex(ValueError, 'private_destination'): workshop.fetch_avatar('123456789')
        fake = SimpleNamespace(request=Mock(), close=Mock(), getresponse=lambda _self:SimpleNamespace(status=302))
        def offline_init(conn, host, address, timeout):
            # The transport connects explicitly before the first request; stay offline.
            conn.sock = None
            conn.connect = lambda: None
        with patch.object(web_reader, 'public_destination', return_value=(allowed, 'q1.qlogo.cn', ['1.1.1.1'])), \
             patch.object(web_reader.PinnedHTTPS, '__init__', offline_init), \
             patch.object(web_reader.PinnedHTTPS, 'request', fake.request), \
             patch.object(web_reader.PinnedHTTPS, 'getresponse', fake.getresponse), \
             patch.object(web_reader.PinnedHTTPS, 'close', fake.close):
            with self.assertRaises(workshop.WorkshopError): workshop.fetch_avatar('123456789')
        source = (ROOT/'chatlocal/meme_workshop.py').read_text('utf-8')
        self.assertIn('socket.create_connection((self.address, 443)', source)

    def test_avatar_cache_hash_ttl_and_offline_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            fetch = Mock(return_value=_png_bytes())
            raw, fallback = workshop.avatar_bytes(root, '123456789', '小明', fetcher=fetch, now=100000)
            self.assertFalse(fallback)
            again, fallback = workshop.avatar_bytes(root, '123456789', '小明', fetcher=fetch, now=100100)
            self.assertEqual(raw, again); self.assertEqual(fetch.call_count, 1)
            files = list(root.rglob('*.png'))
            self.assertEqual(len(files), 1); self.assertNotIn('123456789', files[0].name)
            self.assertEqual(len(files[0].stem), 64)
            bad = Mock(side_effect=TimeoutError())
            raw, fallback = workshop.avatar_bytes(root, '123456789', '小明', fetcher=bad, now=200000)
            self.assertTrue(fallback); self.assertTrue(inspect_bytes(raw))
            # Foreground rendering must finish even if a DNS/fetch worker is stuck.
            with patch.object(workshop, '_DOWNLOAD_SLOTS', threading.BoundedSemaphore(0)):
                started = time.monotonic()
                raw, fallback = workshop.avatar_bytes(root, '234567890', '群友', fetcher=bad)
                self.assertLess(time.monotonic()-started, .5); self.assertTrue(fallback)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.env = _IsolatedEnv('workshop-slices')
        self.addCleanup(self.env.close)
        self.env.clock_val[0] = stamp()
        self.env.caps.life = Life(self.env.store, clock=self.env.ctrl.clock)
        self.env.ctrl.avatar_fetcher = lambda qq:_png_bytes()
        self.binding = patch('chatlocal.message_sender.sender_config', return_value={'REPLY_ONEBOT_URL':'http://127.0.0.1:1'})
        self.binding.start(); self.addCleanup(self.binding.stop)

    def event(self, mid='workshop-1', text='做个喜报', user='111222333', group='100000002'):
        now = self.env.ctrl.clock()
        event = ctrl_mod.Event(group, user, mid, text, now, now, True, False, 0)
        event.nickname = '测试群友'; event.image_refs=[]
        return event

    def test_speaker_mapping_anonymous_prompt_at_and_duplicates(self):
        ctrl, caps = self.env.ctrl, self.env.caps
        prior = self.event('m-prior', '早上好', '222333444'); prior.nickname = '小明'
        ctrl.history[prior.group].append(prior)
        event = self.event(text='摸摸头'); event.nickname = '小明'
        messages, _ = ctrl.messages(event)
        payload = json.dumps(messages, ensure_ascii=False)
        for qq in ('111222333', '222333444', ctrl.c['bot_qq']): self.assertNotIn(qq, payload)
        for tag, item in event.speaker_directory.items():
            self.assertEqual(workshop.resolve_target(caps, event, tag)[0], item['qq'])
        self.assertEqual(workshop.resolve_target(caps, event, 'self')[0], ctrl.c['bot_qq'])
        with self.assertRaisesRegex(ValueError, '重名'): workshop.resolve_target(caps, event, '小明')
        event.at_users=('222333444',)
        self.assertEqual(workshop.resolve_target(caps, event, 'sender')[0], '222333444')
        event.at_users=()
        self.assertEqual(workshop.resolve_target(caps, event, 'sender')[0], event.user)
        with self.assertRaises(ValueError): workshop.resolve_target(caps, event, event.user)
        raw = dict(post_type='message',message_type='group',group_id=100000002,user_id=111222333,
                   self_id=int(ctrl.c['bot_qq']),message_id=33,time=ctrl.clock(),
                   message=[dict(type='at',data=dict(qq=ctrl.c['bot_qq'])),
                            dict(type='at',data=dict(qq='222333444')),dict(type='at',data=dict(qq='222333444')),
                            dict(type='text',data=dict(text='摸摸头'))])
        parsed, why=ctrl.parse(raw,ctrl.clock())
        self.assertEqual(why,''); self.assertEqual(parsed.at_users,('222333444',))

    def test_zero_tool_chat_intent_and_capability_request(self):
        caps = self.env.caps
        plain = self.event(text='哈哈我也觉得')
        self.assertEqual(caps.tools_for_turn(plain), [])
        names = lambda e:{x['function']['name'] for x in caps.tools_for_turn(e)}
        meme = self.event(text='给这图加字：开心'); meme.media_lookup_required=True
        self.assertIn('make_meme_sticker', names(meme))
        self.assertNotIn('make_meme_sticker', names(self.event(text='这张图片真好看')))
        caps.execute(plain,'request_capability',dict(group='workshop'))
        self.assertIn('make_meme_sticker', names(plain))
        import research
        self.assertTrue(research.action_intent('摸摸张三头'))
        self.assertTrue(research.action_intent('rua 一把'))
        self.assertTrue(research.action_intent('把张三关进小黑屋'))
        self.assertTrue(research.action_intent('做个喜报：今天赢了'))
        self.assertFalse(research.action_intent('听说有人做了个喜报'))

    def test_scoped_cached_image_and_recalled_source(self):
        caps = self.env.caps; e=self.event(text='给这图加字：今天开心')
        e.image_refs=[dict(file='synthetic.png')]
        caps.local.event=e
        controller_images.observe(caps,e)
        grant=caps.grant(e); row=caps.row(e,grant)
        digest=caps.media.store_bytes(gif_bytes())
        with caps.media.access.connect() as db:
            record=dict(db.execute('SELECT * FROM controller_image_sources WHERE session_id=?',(row['id'],)).fetchone())
            db.execute('UPDATE chat_media_assets SET digest=? WHERE id=?',(digest,record['asset_id']))
        e.image_source_candidates=[record]
        raw, meta=workshop.resolve_meme_source(caps,e,dict(template='caption',source_image='recent'))
        self.assertEqual(raw,gif_bytes()); self.assertEqual(meta['source'],'chat_image')
        e.reply_ids=(e.mid,)
        self.assertTrue(workshop.resolve_meme_source(caps,e,dict(template='caption',source_image='quoted'))[0])
        with caps.media.access.connect() as db: db.execute('UPDATE controller_image_sources SET valid=0')
        with self.assertRaises(ValueError): workshop.resolve_meme_source(caps,e,dict(template='caption',source_image='quoted'))
        other=self.event(group='100000003'); other.image_source_candidates=[record]; caps.local.event=other
        with self.assertRaises(ValueError): workshop.resolve_meme_source(caps,other,dict(template='caption',source_image='recent'))

    def test_gateway_send_animation_one_per_turn_and_durable_replay(self):
        caps=self.env.caps
        control=RuntimeControl(self.env.access)
        registry=EngineRegistry(self.env.access, control=control)
        sim=SimulatedTransport(); gateway=TransportGateway(registry,transport=sim,control=control)
        def api(method,path,body=None):
            sub=path.split('/api/admin/',1)[-1]
            if sub=='contract':
                return dict(contract_version='1.2',baseline='B0-20261021-cbef025abc6d',capabilities=dict(
                    engine_registry=True,dispatch_permits=True,dispatch_admission=True,activity_leases=True,
                    simulated_transport=True,transport_gateway=True,real_transport=False))
            if sub=='engines/register':return registry.register(body)
            if sub.endswith('/heartbeat'):return registry.heartbeat(sub.split('/')[1],body)
            if sub=='leases/acquire':return registry.acquire_lease(body)
            if sub=='dispatch/reserve':return registry.reserve(body)
            ident=sub.split('/')[1]
            if sub.endswith('/permit'):return registry.permit(ident,body)
            if sub.endswith('/transmit'):return registry.transmit(ident,body)
            if sub.endswith('/deliver'):return gateway.deliver(ident,body)
            raise AssertionError(sub)
        runtime=UnifiedRuntime(api,name='workshop-test',instance='one',account='100000000')
        runtime.register();runtime.maintain(['qq:group:100000002'])
        class Sender:
            def send_segments(self,target,segments,text='',guard=None):
                if guard:guard()
                result=runtime.deliver_message(target['conversation_id'], key=uuid.uuid4().hex, segments=segments)
                return dict(message_id=result.get('message_id'),simulated=True,permit_id=result.get('permit',{}).get('id'))
        caps.media.actions.sender_factory=lambda:Sender()
        e=self.event(text='摸摸头')
        guards=[]; e.send_guard=lambda:guards.append(True)
        result,_=caps.execute(e,'make_meme_sticker',dict(template='petpet',target_speaker='self'))
        self.assertEqual(result['state'],'SUCCEEDED'); self.assertGreaterEqual(result['frames'],6)
        self.assertTrue(guards);self.assertEqual(len(sim.handoffs),1)
        data=sim.handoffs[0]['message']['segments'][0]['data']
        self.assertEqual(data['sub_type'],1);self.assertTrue(data['file'].startswith('base64://'))
        self.assertEqual(inspect_bytes(base64.b64decode(data['file'][9:]))['format'],'GIF')
        caps.execute(e,'make_meme_sticker',dict(template='shake'))
        self.assertEqual(len(sim.handoffs),1)
        replay=self.event(text='摸摸头')
        caps.execute(replay,'make_meme_sticker',dict(template='petpet',target_speaker='self'))
        self.assertEqual(len(sim.handoffs),1)
        context=caps.life_context(self.event())['daily_slice']
        self.assertIn('梗图',context['current']['dynamic_note'])

    def test_unknown_send_is_never_retried_or_pruned(self):
        from chatlocal.message_sender import SendUncertain
        caps=self.env.caps
        sender=Mock(); sender.send_segments.side_effect=SendUncertain('synthetic lost receipt')
        caps.media.actions.sender_factory=lambda:sender
        e=self.event(); args=dict(template='goodnews',text='今天测试通过')
        result,_=caps.execute(e,'make_meme_sticker',args)
        self.assertEqual(result['state'],'UNKNOWN')
        caps.execute(self.event(),'make_meme_sticker',args)
        self.assertEqual(sender.send_segments.call_count,1)
        caps.media.library.prune_ephemeral('workshop:',keep=0)
        with self.env.access.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sticker_library WHERE last_state='UNKNOWN'").fetchone()[0],1)
        self.assertEqual(caps.life_context(self.event())['daily_slice']['current']['dynamic_note'],'')

    def test_model_tool_loop_reaches_workshop_and_saved_item_catalog(self):
        seen=[]
        def handler(payload):
            seen.append(payload)
            tools=[m for m in payload.get('messages',[]) if m.get('role')=='tool']
            if not tools:
                names={t['function']['name'] for t in payload.get('tools',[])}
                self.assertIn('make_meme_sticker',names)
                return _model_resp(payload,'',tool_calls=[dict(id='meme-call',type='function',
                    function=dict(name='make_meme_sticker',arguments=json.dumps(dict(
                        template='goodnews',text='本轮测试全部通过',keep_in_library=True))))])
            return _model_resp(payload,dict(kind='chat',text='给你整好了。',sources=[],evidence='supported',playful=True))
        self.env.attach_model(handler)
        e=self.event(mid='model-meme',text='给我做个喜报：本轮测试全部通过')
        self.env.ctrl._reply(e)
        self.assertEqual(e.native_media_outcome['state'],'SUCCEEDED')
        self.assertEqual(sum(item['method']=='send_segments' for item in self.env.sender.sent),1)
        self.assertGreaterEqual(len(seen),2)
        caps=self.env.caps;caps.local.event=e
        grant=caps.grant(e);row=caps.row(e,grant)
        self.assertEqual(caps.media.library.catalog(grant,row)['total'],1)

    def test_local_send_rejection_is_not_a_native_success_or_unknown(self):
        from chatlocal.mcp_access import RateLimited
        caps=self.env.caps; e=self.event(mid='rate-limited')
        with patch.object(caps.base.access, 'begin_call', side_effect=RateLimited('synthetic rate limit')):
            with self.assertRaises(ValueError):
                caps.execute(e,'make_meme_sticker',dict(template='goodnews',text='测试本机限流'))
        self.assertIsNone(getattr(e,'native_media_outcome',None))
        self.assertEqual(self.env.sender.sent,[])
        with self.env.access.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM generated_media_turns').fetchone()[0],'FAILED')
            self.assertEqual(db.execute('SELECT count(*) FROM operations').fetchone()[0],0)

    def test_fifty_ephemeral_outputs_preserve_saved_reused_and_receipts(self):
        caps=self.env.caps
        with patch('chatlocal.mcp_access.time.time', lambda:self.env.clock_val[0]):
            for i in range(50):
                self.env.clock_val[0] += 6  # Respect the real 12/minute media guard.
                caps.execute(self.event(mid='bulk-'+str(i)),'make_meme_sticker',
                             dict(template='goodnews',text='第'+str(i)+'张测试梗图'))
        lib=caps.media.library
        with self.env.access.connect() as db:
            rows=[dict(row) for row in db.execute('SELECT * FROM sticker_library')]
            self.assertEqual(len(rows),40)
            protected=rows[:4]
            for index,item in enumerate(protected):
                info=json.loads(item['info'])
                if index==0: info['manual_filename']='手工收藏.png'
                if index==1: info['workshop_saved']=True
                db.execute('UPDATE sticker_library SET info=?,use_count=?,last_state=? WHERE digest=?',
                    (json.dumps(info),2 if index==2 else 1,'EXECUTING' if index==3 else 'SUCCEEDED',item['digest']))
            count_ops=db.execute('SELECT count(*) FROM operations').fetchone()[0]
        self.assertEqual(lib.prune_ephemeral('workshop:',keep=0),36)
        with self.env.access.connect() as db:
            remaining={row[0] for row in db.execute('SELECT digest FROM sticker_library')}
            self.assertEqual(remaining,{row['digest'] for row in protected})
            self.assertEqual(db.execute('SELECT count(*) FROM operations').fetchone()[0],count_ops)
        for item in protected:self.assertTrue(lib.path(item['grant_id'],item['account'],item['digest']).is_file())

    def test_pause_emergency_and_scope_fail_before_writes(self):
        caps=self.env.caps; args=dict(template='goodnews',text='测试不能发送')
        control=RuntimeControl(self.env.access); caps.base.control=control
        scenarios=('unauthorized','paused','emergency')
        for scenario in scenarios:
            e=self.event(mid=scenario,group='999888777' if scenario=='unauthorized' else '100000002')
            if scenario=='paused':self.env.ctrl.store.set('paused','1')
            if scenario=='emergency':
                self.env.ctrl.store.set('paused','0');control.engage_emergency('test')
            with self.assertRaises(ValueError):caps.execute(e,'make_meme_sticker',args)
            with self.env.access.connect() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM sticker_library').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM operations').fetchone()[0],0)
        self.assertEqual(self.env.sender.sent,[])

    def test_daily_idempotence_midnight_persona_and_prefix_stability(self):
        life=self.env.caps.life; account='100000000'; persona='dragon_girl'
        states=[life.ensure_today_slices(account,persona,now=stamp(hour=h),persona_text='爱读书喝红茶') for h in (9,14,19)]
        self.assertEqual([v['active_slot'] for v in states],[0,1,2])
        for value in states[1:]:
            self.assertEqual([(p['title'],p['activity']) for p in states[0]['slices']],
                             [(p['title'],p['activity']) for p in value['slices']])
        night=life.ensure_today_slices(account,persona,now=stamp(hour=23,minute=59))
        after=life.ensure_today_slices(account,persona,now=stamp('2026-11-20',1,30))
        morning=life.ensure_today_slices(account,persona,now=stamp('2026-11-20',7,5))
        self.assertEqual(night['day_key'],after['day_key']);self.assertEqual(after['active_slot'],3)
        self.assertEqual(morning['day_key'],'2026-11-20');self.assertEqual(morning['active_slot'],0)
        self.assertNotIn('晨间',after['prompt']);self.assertIn('凌晨',after['prompt'])
        self.assertLessEqual(len(after['prompt']),140)
        other=life.ensure_today_slices(account,'another-card',now=stamp())
        with self.env.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM life_daily_slices').fetchone()[0],12)
        prefixes=[]
        for h in (9,14):
            self.env.clock_val[0]=stamp(hour=h)
            e=self.event(mid='prefix-'+str(h),text='今天在干嘛')
            messages,_=self.env.ctrl.messages(e)
            system=messages[0]['content']
            prefixes.append(system[:e.static_prefix_chars])
            self.assertGreater(system.index('当下生活数据'),e.static_prefix_chars)
        self.assertEqual(prefixes[0],prefixes[1])

    def test_activity_links_idempotence_safety_and_toggle(self):
        caps=self.env.caps;life=caps.life;e=self.event(mid='note')
        self.assertTrue(caps.note_daily_activity(e,'morning'))
        self.assertFalse(caps.note_daily_activity(e,'morning'))
        self.assertIn('早报',caps.life_context(e)['daily_slice']['current']['dynamic_note'])
        caps.execute(self.event(mid='rest'),'rest_proactive',dict(minutes=10,reason='歇歇'))
        self.assertIn('再主动聊',caps.life_context(e)['daily_slice']['current']['dynamic_note'])
        caps.execute(self.event(mid='reminder'),'set_self_reminder',dict(text='https://private.example 123456789 （伸懒腰）秘密',minutes=10))
        value=caps.life_context(e)['daily_slice']
        self.assertEqual(value['current']['dynamic_note'],'顺手给自己记了一个小提醒')
        for bad in ('https://evil.test','（伸懒腰）','\x00','123456789'):
            self.assertNotIn(bad,json.dumps(value,ensure_ascii=False))
        self.assertNotIn('伸懒腰',safe_text('（伸懒腰）喝茶 https://evil.test 123456789\x00',80))
        self.env.ctrl.c['behavior']['daily_life_slices']=False
        self.assertIsNone(caps.life_context(e)['daily_slice'])
        self.assertFalse(caps.note_daily_activity(e,'workshop'))

    def test_admin_http_preview_security_and_life_projection(self):
        app=FastAPI(); flag=[True]
        def setter(enabled):flag[0]=enabled;return dict(ok=True,enabled=enabled)
        app.state.tulpa_controller=SimpleNamespace(controller=self.env.ctrl,
            configuration=lambda:dict(bot_qq='100000000',persona_id='dragon_girl',style_mode='growth',daily_life_slices=flag[0]),
            set_daily_life_slices=setter)
        install_plugin_routes(app,store=self.env.store,access=self.env.access,library=self.env.caps.media.library)
        install_life_routes(app,store=self.env.store)
        with TestClient(app,base_url='http://127.0.0.1',client=('127.0.0.1',1234)) as client:
            self.assertEqual(len(client.get('/api/admin/daily/meme-workshop').json()['templates']),8)
            route='/api/admin/daily/meme-workshop/preview';body=dict(template='petpet',text='',sample_label='测试')
            self.assertEqual(client.post(route,json=body).status_code,403)
            res=client.post(route,json=body,headers={'x-chatweave-ui':'1'})
            self.assertEqual(res.status_code,200);self.assertTrue(res.json()['data_url'].startswith('data:image/gif;base64,'))
            self.assertGreaterEqual(res.json()['frames'],6)
            self.assertEqual(client.post(route,json=body,headers={'x-chatweave-ui':'1','origin':'https://evil.test'}).status_code,403)
            self.assertEqual(client.post(route,json=dict(template='signboard',text=''),headers={'x-tulpa-ui':'1'}).status_code,400)
            data=client.get('/api/admin/life').json()
            self.assertEqual(len(data['daily_slices']['slices']),4)
            self.assertEqual(sum(bool(p['is_current']) for p in data['daily_slices']['slices']),1)
            settings='/api/admin/daily/life-slices/settings'
            self.assertEqual(client.post(settings,json=dict(enabled=False)).status_code,403)
            self.assertEqual(client.post(settings,json=dict(enabled=False),headers={'x-chatweave-ui':'1'}).status_code,200)
            self.assertFalse(client.get('/api/admin/life').json()['daily_slices']['enabled'])
        self.assertEqual(self.env.sender.sent,[])


class PrerequisiteRepairTests(unittest.TestCase):
    def test_onboarding_unexpected_error_becomes_failure(self):
        onboarding=Onboarding(SimpleNamespace(state=SimpleNamespace(tulpa_controller=object())))
        onboarding._step=Mock(side_effect=TypeError('synthetic'))
        onboarding._fail=Mock()
        onboarding._run({})
        self.assertEqual(onboarding._fail.call_args.args[0].code,'internal_error')

    def test_managed_read_pool_uses_url_and_drops_connection_failure(self):
        import httpx
        tree=ast.parse((ROOT/'chatlocal/controller_managed.py').read_text('utf-8'))
        node=next(n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name=='read_only_action')
        code=compile(ast.Module(body=[node],type_ignores=[]),'<read-only-action>','exec')
        binding=dict(REPLY_ONEBOT_URL='http://127.0.0.1:3000/',REPLY_ONEBOT_TOKEN='test')
        scope=dict(__package__='chatlocal',binding=binding,sender_config=lambda:binding,httpx=httpx)
        exec(code,scope)
        response=Mock(content=b'{}');response.json.return_value=dict(status='ok',retcode=0,data=dict(user_id=1))
        client=Mock();client.post.return_value=response
        with patch('chatlocal.onebot._pooled_client',return_value=client) as pool, \
             patch('chatlocal.onebot._drop_pooled_client') as drop, \
             patch('chatlocal.snowluma_managed.guard'):
            self.assertEqual(scope['read_only_action']('get_login_info',{}),dict(user_id=1))
            pool.assert_called_with('http://127.0.0.1:3000',5.0)
            client.post.side_effect=httpx.ConnectError('synthetic')
            with self.assertRaises(httpx.ConnectError):scope['read_only_action']('get_login_info',{})
            drop.assert_called_once_with('http://127.0.0.1:3000',5.0)

    def test_slice_setting_preserves_manual_stop_and_does_not_start(self):
        with tempfile.TemporaryDirectory() as folder:
            holder=ManagedController.__new__(ManagedController)
            holder.lock=threading.RLock();holder.directory=Path(folder);holder.config_path=Path(folder)/'settings.json'
            holder.controller=SimpleNamespace(c=dict(behavior={}))
            cfg=dict(enabled=False,mode='observe',groups=[],reply_groups=[],admin_qq='',cloud_approved=False,
                     persona_id='custom',stopped=True)
            holder.configuration=lambda:dict(cfg)
            holder.start=Mock(side_effect=AssertionError('must not restart'))
            holder.set_daily_life_slices(False)
            saved=json.loads(holder.config_path.read_text('utf-8'))
            self.assertTrue(saved['stopped']);self.assertFalse(saved['daily_life_slices'])
            self.assertFalse(holder.controller.c['behavior']['daily_life_slices'])
            holder.start.assert_not_called()
            from chatlocal.controller_managed import connection_signature
            self.assertEqual(connection_signature(dict(cfg,daily_life_slices=True),{}),
                             connection_signature(dict(cfg,daily_life_slices=False),{}))
            holder.configuration=lambda:dict(cfg,daily_life_slices=False)
            holder.start=Mock()
            holder.status=Mock(return_value={})
            holder.save(cfg)
            self.assertFalse(json.loads(holder.config_path.read_text('utf-8'))['daily_life_slices'])


if __name__=='__main__':
    unittest.main(verbosity=2)
