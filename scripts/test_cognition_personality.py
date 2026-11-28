"""Offline cognition regression: source recalls, owner reviews and multi-turn state.

Uses temporary databases and fake model responses. Never starts QQ or a provider.
"""
import contextlib
import collections
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

ROOT=Path(__file__).resolve().parents[1]
CONFIG=ROOT/'controller/config.example.json'
if not CONFIG.exists():CONFIG=ROOT.parent/'controller/config.example.json'
for folder in (ROOT,ROOT/'controller',ROOT.parent/'controller'):
    if folder.is_dir() and str(folder) not in sys.path:sys.path.insert(0,str(folder))
import research
import dialogue_style
from chatlocal.emotion_events import classify, EventLog
from chatlocal.relationship import RelationshipState, initialize as initialize_relationship
from chatlocal.interpersonal import InterpersonalState
from chatlocal.personal_growth import PersonalGrowth, initialize as initialize_growth
from chatlocal.personality_evolution import PersonalityEvolution
from chatlocal.life import Life, initialize as initialize_life
from chatlocal.controller_capabilities import ControllerCapabilities


class Store:
    def __init__(self,path):self.path=path
    @contextlib.contextmanager
    def connect(self):
        db=sqlite3.connect(self.path);db.row_factory=sqlite3.Row
        try:
            with db:yield db
        finally:db.close()


class Clock:
    now=1800000000.0
    def __call__(self):return self.now


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=Path(os.environ['LOCALAPPDATA'])/'Temp')
        self.store=Store(Path(self.tmp.name)/'test.sqlite3');self.clock=Clock()
        self.calls=[];self.permitted=True
        self.growth=PersonalGrowth(self.store,clock=self.clock,allowed=lambda b,g:self.permitted,provider=self.provider,limits=dict(min_exchanges=6))
    def tearDown(self):self.tmp.cleanup()
    def provider(self,payload,guard):
        guard();self.calls.append(payload)
        return dict(insights=[dict(id=None,kind='style',summary='先回应具体感受，再按需要继续交流。',
                                  exchange_ids=[r['id'] for r in payload['exchanges']][:2],feedback_ids=[],review_ids=[])])
    def turn(self,n):
        return self.growth.record_reply('999','123',str(n),'111','今天有点累',
                                       [dict(state='sent',message_id='r'+str(n),text='先歇一小会儿呀。')],persona='做你自己')
    def feed(self):
        for n in range(8):self.turn(n)
    def messages(self):
        with self.store.connect() as db:
            db.execute('CREATE TABLE messages(id INTEGER PRIMARY KEY,platform TEXT,conversation_id TEXT,is_self INTEGER,'
                       'timestamp INTEGER,source_id TEXT,content TEXT,reply_to TEXT,sender_id TEXT)')
            initialize_growth(db)
    def insert(self,source,text,own=False,meta=None,group='123'):
        with self.store.connect() as db:
            db.execute('INSERT INTO messages(platform,conversation_id,is_self,timestamp,source_id,content,reply_to,sender_id) VALUES(?,?,?,?,?,?,?,?)',
                       ('qq','999:group:'+group+':persona:p',int(own),2000 if own else 1000,str(source),text,json.dumps(meta) if meta else None,'999' if own else '111'))


class EvidenceAndReviews(Fixture):
    def test_unrated_observations_do_not_drive_voice(self):
        self.feed();self.assertEqual(self.growth.reflect('999','123')['saved'],1)
        self.assertEqual(self.growth.context('999','123'),[])
        self.assertEqual(len(self.growth.context('999','123',include_tentative=True)),1)
        self.assertFalse(self.growth.view('999','123')['insights'][0]['usable'])
    def test_general_thanks_does_not_validate_style(self):
        self.feed();self.growth.observe_feedback('999','123','111','f','谢谢',reply_ids=['r0'])
        self.growth.provider=lambda p,g:dict(insights=[dict(kind='style',summary='用温柔的语气交流。',exchange_ids=[1],feedback_ids=[p['feedback'][0]['id']])])
        self.assertEqual(self.growth.reflect('999','123')['saved'],1)
        self.assertEqual(self.growth.context('999','123'),[])
    def test_correctness_feedback_does_not_validate_voice(self):
        self.turn(0)
        self.growth.observe_feedback('999','123','111','f','你说得对，答案正确',reply_ids=['r0'])
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT category FROM growth_feedback').fetchone()[0],'general')
    def test_missing_style_feedback_is_collected_but_attributed(self):
        self.turn(0)
        for i,text in enumerate(['你一直在复述我的话','太机械了','一点都不像真人']):
            self.assertIsNotNone(self.growth.observe_feedback('999','123','111','f'+str(i),text,reply_ids=['r0']))
        self.assertIsNone(self.growth.observe_feedback('999','123','222','random','太机械了'))
    def test_owner_counterexample_triggers_learning_and_can_be_revised(self):
        eid=self.turn(0)
        own=self.growth.review('999','123',exchange_id=eid,rating='unhelpful',comment='先关心对方，不要点评。',preferred_reply='今天辛苦啦，先歇会儿。')
        def provider(p,g):
            self.calls.append(p)
            return dict(insights=[dict(kind='interaction',summary='对方说累时先体贴地回应具体感受。',exchange_ids=[eid],feedback_ids=[],review_ids=[own['id']])])
        self.growth.provider=provider
        self.assertEqual(self.growth.reflect('999','123')['saved'],1)
        self.assertEqual(len(self.growth.context('999','123')),1)
        self.assertEqual(self.calls[0]['reviews'][0]['preferred_reply'],'今天辛苦啦，先歇会儿。')
        revised=self.growth.review('999','123',exchange_id=eid,review_id=own['id'],revision=own['revision'],rating='neutral',comment='先观察几次')
        self.assertEqual(revised['revision'],2)
        self.assertEqual(self.growth.context('999','123'),[])
        with self.assertRaises(ValueError):
            self.growth.review('999','123',exchange_id=eid,review_id=own['id'],revision=1,rating='helpful')
    def test_owner_review_is_available_while_generation_is_paused(self):
        eid=self.turn(0);self.permitted=False
        self.assertTrue(self.growth.review('999','123',exchange_id=eid,rating='helpful')['saved'])
        self.assertEqual(self.growth.reflect('999','123')['state'],'blocked');self.assertEqual(self.calls,[])
    def test_owner_review_cannot_target_another_group(self):
        eid=self.turn(0)
        with self.assertRaises(ValueError):self.growth.review('999','124',exchange_id=eid,rating='helpful')
    def test_recall_invalidates_reply_feedback_and_derived_style(self):
        self.feed();self.growth.observe_feedback('999','123','111','f','这句话说得自然',reply_ids=['r0'])
        self.growth.provider=lambda p,g:dict(insights=[dict(kind='style',summary='先关心对方的感受。',exchange_ids=[1],feedback_ids=[p['feedback'][0]['id']])])
        self.growth.reflect('999','123');self.assertTrue(self.growth.context('999','123'))
        self.growth.invalidate_source('999','123','0')
        self.assertEqual(self.growth.context('999','123'),[])
        self.assertIsNone(self.growth.observe_feedback('999','123','111','late','说得自然',reply_ids=['r0']))
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT incoming FROM growth_exchanges WHERE id=1').fetchone()[0],'')
    def test_recall_before_recording_cannot_be_resurrected(self):
        self.growth.invalidate_source('999','123','0');self.assertIsNone(self.turn(0))
    def test_recall_during_reflection_prevents_commit(self):
        self.feed()
        def provider(p,g):
            result=self.provider(p,g);self.growth.invalidate_source('999','123','0');return result
        self.growth.provider=provider
        self.assertEqual(self.growth.reflect('999','123')['state'],'deferred')
        self.assertEqual(self.growth.view('999','123')['insights'],[])
    def test_sql_source_delete_and_edit_invalidate_learning(self):
        self.messages();self.feed();self.insert('0','原始内容');self.insert('1','另一条内容')
        with self.store.connect() as db:db.execute("DELETE FROM messages WHERE source_id='0'")
        with self.store.connect() as db:db.execute("UPDATE messages SET content='修订内容' WHERE source_id='1'")
        with self.store.connect() as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT valid,incoming FROM growth_exchanges WHERE id IN (1,2)')],[(0,''),(0,'')])
    def test_history_requires_model_origin_and_delivery_receipt(self):
        self.messages();self.insert('u','查看网页')
        self.insert('bad','本轮格式不完整',True,dict(source_id='u',origin='local_error',delivery_state='sent'))
        self.insert('unknown','旧回复',True,dict(source_id='u'))
        self.assertEqual(self.growth.seed_history('999','123'),0)
        self.insert('good','看到网页里的那项了。',True,dict(source_id='u',origin='model',delivery_state='sent'))
        self.assertEqual(self.growth.seed_history('999','123'),1)
    def test_review_edit_during_reflection_supersedes_old_result(self):
        eid=self.turn(0);own=self.growth.review('999','123',exchange_id=eid,rating='unhelpful')
        def provider(p,g):
            self.growth.review('999','123',exchange_id=eid,review_id=own['id'],revision=1,rating='helpful')
            return dict(insights=[dict(kind='style',summary='先回应感受。',exchange_ids=[eid],review_ids=[own['id']])])
        self.growth.provider=provider
        self.assertEqual(self.growth.reflect('999','123')['state'],'superseded')
    def test_owner_can_correct_a_self_choice_without_fabricated_exchanges(self):
        item=self.growth.remember('999','123','style','我习惯先点评别人。')
        review=self.growth.review('999','123',insight_id=item['id'],rating='unhelpful',comment='先回应具体内容。')
        self.growth.provider=lambda p,g:dict(insights=[dict(id=item['id'],kind='style',summary='先回应具体内容。',exchange_ids=[],review_ids=[review['id']])])
        self.assertEqual(self.growth.reflect('999','123')['saved'],1)
        self.assertEqual(self.growth.context('999','123')[0]['summary'],'先回应具体内容。')
    def test_withdrawing_a_review_stops_its_use_without_an_extra_model_call(self):
        eid=self.turn(0);own=self.growth.review('999','123',exchange_id=eid,rating='unhelpful')
        self.growth.review('999','123',exchange_id=eid,review_id=own['id'],revision=1,rating='unhelpful',active=False)
        self.assertEqual(self.growth.reflect('999','123')['state'],'collecting')
        self.assertEqual(self.calls,[])
    def test_large_review_queue_is_bounded_and_remaining_reviews_are_retained(self):
        for n in range(12):
            self.growth.record_reply('999','123',str(n),'111','今天有很多事情要说。'*100,
                                     [dict(state='sent',message_id='r'+str(n),text='先认真听对方说完，再具体回应。'*100)])
        for n in range(20):self.growth.remember('999','123','style','自己的具体表达偏好'+chr(0x4e00+n)+'。'*210)
        for n in range(12):self.growth.review('999','123',exchange_id=n+1,rating='unhelpful',comment='请温柔具体地回应。'*30,preferred_reply='今天辛苦啦，可以先歇一会儿。'*30)
        self.growth.provider=lambda p,g:(self.calls.append(p) or dict(insights=[]))
        self.assertEqual(self.growth.reflect('999','123')['state'],'complete')
        self.assertLessEqual(len(json.dumps(self.calls[0],ensure_ascii=False,separators=(',',':'))),12000)
        self.assertEqual(self.growth.view('999','123')['learning']['pending_reviews'],10)


class SocialDialogue(Fixture):
    def setUp(self):
        super().setUp()
        with self.store.connect() as db:initialize_relationship(db)
        self.relationship=RelationshipState(self.store,clock=self.clock)
        self.contacts=InterpersonalState(self.store,clock=self.clock)
        self.events=EventLog(self.store,clock=self.clock,relationship=self.relationship)
    def turn_social(self,text,mid,direct=True):
        event=classify(text,direct=direct)
        self.relationship.observe_message('999','p','123','u',text,message_id=mid,direct=direct,event=event)
        return self.events.observe(bot_id='999',persona_id='p',group_id='123',contact_id='u',text=text,message_id=mid,direct=direct,event=event)
    def test_distress_gets_concern_without_distrust(self):
        self.turn_social('我今天失败了，很难过','a')
        state=self.relationship.status('999','p','123','u')
        self.assertEqual((state['trust'],state['tension']),(.35,0))
        signal=self.contacts.observe_text('u','我今天失败了，很难过',direct=True)
        self.assertEqual(signal['primary'],'关注')
    def test_substrings_and_negations_are_not_attacks_or_praise(self):
        for text in ['滚动条怎么用？','我没有生气','这个一点都不可爱','我不讨厌你','小王真可爱']:
            with self.subTest(text=text):self.assertNotIn((classify(text,direct=True) or {}).get('kind'),('direct_insult','direct_praise'))
    def test_third_party_quotes_do_not_change_our_relationship(self):
        self.turn_social('他刚才说“你很讨厌”','a')
        self.assertEqual(self.events.repair('999','p','123','u')['state'],'calm')
        self.assertEqual(self.relationship.status('999','p','123','u')['trust'],.35)
    def test_multi_turn_conflict_third_party_apology_and_our_repair(self):
        self.turn_social('你真烦','a')
        self.assertEqual(self.turn_social('小张，对不起，刚才说错了','b',False)['repair']['state'],'ruptured')
        self.assertEqual(self.turn_social('对不起，我刚才太急了','c',False)['repair']['state'],'repairing')
        self.assertEqual(self.turn_social('谢谢你，没事啦','d')['repair']['state'],'resolved')
        self.turn_social('你真烦','a')  # replay an old event, not a new conflict
        self.assertEqual(self.events.repair('999','p','123','u')['state'],'resolved')
    def test_new_event_uses_decayed_tension_without_reviving_old_value(self):
        for n in range(10):self.turn_social('滚开',str(n))
        self.clock.now+=72*3600
        self.assertAlmostEqual(self.relationship.status('999','p','123','u')['tension'],.1)
        self.turn_social('滚开','new')
        self.assertAlmostEqual(self.relationship.status('999','p','123','u')['tension'],.12)
    def test_named_apology_uses_own_identity(self):
        self.assertEqual(classify('青禾，对不起',direct=True,self_names=('青禾',))['target'],'self')
    def test_unattributed_apology_does_not_claim_a_mood_change(self):
        value=self.turn_social('对不起，我刚才太急了','a',False)
        self.assertEqual(value['event']['target'],'unknown')
        self.assertEqual(value['event']['delta'],0)
        self.assertEqual(self.events.events('999','p','123')[0]['delta'],0)
    def test_hypothetical_insult_is_not_a_real_conflict(self):
        value=self.turn_social('要是有人叫你闭嘴，你会难过吗？','h')
        self.assertEqual(value['event']['kind'],'hypothetical')
        state=self.relationship.status('999','p','123','u')
        self.assertEqual((state['trust'],state['tension']),(.35,0))
        self.assertEqual(self.events.repair('999','p','123','u')['state'],'calm')
    def test_denial_and_explanation_are_not_attacks(self):
        for index,text in enumerate(('我不是说你笨，我是在问这题','我没有说你烦，我是在问作业')):
            with self.subTest(text=text):
                value=self.turn_social(text,'d'+str(index))
                self.assertEqual(value['event']['kind'],'explanation')
                state=self.relationship.status('999','p','123','u')
                self.assertEqual((state['trust'],state['tension']),(.35,0))
    def test_real_insult_after_a_denial_still_counts(self):
        value=self.turn_social('我不是说你笨，你真烦','m')
        self.assertEqual(value['event']['kind'],'direct_insult')
        self.assertEqual(self.relationship.status('999','p','123','u')['tension'],.02)
    def test_negated_apology_lead_is_not_third_party(self):
        value=self.turn_social('不是故意让你难过的，对不起','ap')
        self.assertEqual(value['event']['kind'],'apology')
        self.assertEqual(value['event']['target'],'self')
    def test_sentence_filler_before_apology_is_not_a_name(self):
        for text in ('好吧，对不起','嗯，抱歉'):
            with self.subTest(text=text):
                self.assertEqual(classify(text,direct=True)['kind'],'apology')
    def test_conditional_third_party_apology_is_hypothetical(self):
        for text in ('要是有人说对不起','如果你难过，可以告诉我'):
            with self.subTest(text=text):
                self.assertEqual(classify(text,direct=True)['kind'],'hypothetical')


class StableCoreAndStyle(Fixture):
    def test_disabled_evolution_does_not_adapt_expression(self):
        admin=SimpleNamespace(snapshot_for=lambda p:dict(dimensions={k:50 for k in ('warmth','exploration','empathy','orderliness')}))
        evo=PersonalityEvolution(self.store,admin,clock=self.clock);evo.set_enabled('999','p',False)
        self.assertFalse(evo.observe_message('999','p','123','好')['updated'])
        self.assertEqual(evo.profile('999','p','123')['expression']['hint'],'')
    def test_card_switch_keeps_prompt_and_call_name_consistent(self):
        with self.store.connect() as db:initialize_life(db)
        life=Life(self.store,clock=self.clock);life.rename('999','old','青禾')
        cap=object.__new__(ControllerCapabilities);cap.life=life
        cap.ctrl=SimpleNamespace(c=dict(bot_qq='999',behavior=dict(style_mode='growth')),personality_id='new',persona='你是Fabula。',clock=self.clock)
        event=SimpleNamespace(group='123',text='你好',user='u')
        self.assertEqual(cap.life_context(event)['name'],cap.character_name(event))
    def test_self_naming_requires_life_and_keeps_tool_boundaries(self):
        with self.store.connect() as db:initialize_life(db)
        cap=object.__new__(ControllerCapabilities);cap.life=Life(self.store,clock=self.clock)
        cap.local=SimpleNamespace();cap.growth=self.growth
        cap.ctrl=SimpleNamespace(c=dict(bot_qq='999',behavior=dict(style_mode='growth')),generation_block=lambda e:'')
        cap.grant=lambda e:(_ for _ in ()).throw(ValueError('no media grant'))
        event=SimpleNamespace(group='123')
        tools={t['function']['name']:t['function'] for t in cap.tools(event)}
        naming=tools['choose_self_name']
        self.assertIn('不要频繁改',naming['description'])
        self.assertEqual(naming['parameters']['required'],['name'])
        self.assertEqual(naming['parameters']['properties']['name'],dict(type='string',maxLength=24))
        self.assertEqual(naming['parameters']['properties']['reason'],dict(type='string',maxLength=160))
        # With no media/action grant, only self-owned growth/life tools exist.
        self.assertEqual(set(tools),{'remember_style','choose_self_name','remember_self',
            'revise_self_memory','forget_self_memory','rest_proactive','set_self_reminder'})
        cap.life=None
        self.assertEqual([t['function']['name'] for t in cap.tools(event)],['remember_style'])
    def test_feedback_description_is_not_verbatim_instruction(self):
        self.assertFalse(dialogue_style.preserve_requested_text('你一直在复述我的话'))
        self.assertTrue(dialogue_style.preserve_requested_text('请复述这句话'))
    def test_intentional_echo_is_allowed(self):
        self.assertEqual(dialogue_style.assess('今晚吃面，今晚吃面！','故意重复这句梗：今晚吃面')['issues'],[])
    def test_failure_copy_is_short_but_preserves_unknown_receipt(self):
        text=research.user_error_text('native_collection_unknown')
        self.assertIn('还没确认成功',text);self.assertNotIn('UNKNOWN',text)
    def test_core_and_growth_rules_reach_model_prompt(self):
        cfg=json.loads(CONFIG.read_text('utf-8'));cfg['behavior']['style_mode']='growth'
        prompt=research.policy(cfg)
        self.assertIn('服从核心',prompt);self.assertIn('可修订的自我认识',prompt)
        self.assertIn('只有工具回执成功才能说已保存',prompt);self.assertNotIn('语言红线',prompt)
        card=(ROOT/'chatlocal/prompts/mcp_chat/做你自己.md').read_text('utf-8')
        self.assertIn('少女伙伴',card);self.assertNotIn('不必维持某一种固定审美',card)
    def test_growth_mode_can_rewrite_echo_once_without_word_bans(self):
        import test_natural_dialogue as natural
        fixture=natural.BoundedRewrite();fixture.setUp()
        fixture.ctrl.c['behavior']['style_mode']='growth';fixture.ctrl.c['behavior']['style_check']='enforce'
        fixture.ctrl._model_call.return_value=fixture.response('谁夸的呀？')
        self.assertEqual(fixture.dialogue.repair_style(fixture.original)['text'],'谁夸的呀？')
        fixture.ctrl._model_call.assert_called_once()
    def test_growth_log_mode_records_without_rewrite(self):
        import test_natural_dialogue as natural
        fixture=natural.BoundedRewrite();fixture.setUp()
        fixture.ctrl.c['behavior']['style_mode']='growth';fixture.ctrl.c['behavior']['style_check']='log'
        self.assertEqual(fixture.dialogue.repair_style(fixture.original)['text'],fixture.original['text'])
        fixture.ctrl._model_call.assert_not_called()
        self.assertTrue(fixture.ctrl.audit.write.called)
    def test_growth_mode_keeps_verbatim_and_intentional_echo_without_a_call(self):
        import test_natural_dialogue as natural
        fixture=natural.BoundedRewrite();fixture.setUp();fixture.ctrl.c['behavior']['style_mode']='growth'
        fixture.event.text='请原样复述：说白了，我认输。'
        draft=dict(fixture.original,text='说白了，我认输。')
        self.assertEqual(fixture.dialogue.repair_style(draft)['text'],draft['text'])
        fixture.ctrl._model_call.assert_not_called()
    def test_failed_echo_rewrite_keeps_original_reply_provenance(self):
        import test_natural_dialogue as natural
        fixture=natural.BoundedRewrite();fixture.setUp();fixture.ctrl.c['behavior']['style_mode']='growth'
        fixture.event.reply_origin='model'
        fixture.ctrl._model_call.return_value=dict(attempt='review',text='invalid json',calls=[])
        self.assertEqual(fixture.dialogue.repair_style(fixture.original)['text'],fixture.original['text'])
        self.assertEqual(fixture.event.reply_origin,'model')
    def test_four_multi_turn_scenes_keep_core_and_do_not_copy_unrated_habits(self):
        import controller
        self.feed()
        self.growth.provider=lambda p,g:dict(insights=[dict(kind='style',summary='我习惯先点评别人，再抬杠证明自己。',exchange_ids=[1,2])])
        self.growth.reflect('999','123')
        scenes=[['今天累坏了','不是身体累，是心累','谢谢，陪我待一会儿就好'],
                ['你又在偷懒呀','你一直在复述我的话','这次直接说自己的想法就好'],
                ['朋友说“你真烦”','小张，对不起，我说错了','刚才说的是小张，不是你'],
                ['帮我看一下网页','没打开就先别猜','把刚才那句话原样复述']]
        for scene_index,scene in enumerate(scenes):
            cfg=json.loads(CONFIG.read_text('utf-8'));cfg['behavior']['style_mode']='growth';cfg['bot_qq']='999';research.configure(cfg)
            ctrl=object.__new__(controller.Controller);ctrl.c=cfg;ctrl.persona=(ROOT/'chatlocal/prompts/mcp_chat/做你自己.md').read_text('utf-8');ctrl.p203=None
            ctrl.admit_driver_action=lambda e:None;ctrl.clock=self.clock;ctrl.mutex=threading.RLock();ctrl.history={'123':collections.deque(maxlen=20)};ctrl.stickers=None
            ctrl.sender=SimpleNamespace();ctrl.fit_context=lambda messages:messages
            ctrl.capabilities=SimpleNamespace(recall=lambda e:'',legacy_memory_allowed=lambda e:False,context=lambda e:{},growth=self.growth)
            for turn_index,text in enumerate(scene):
                event=SimpleNamespace(group='123',text=text,topic=False,mid=f's{scene_index}t{turn_index}',user='111',reply_ids=[],direct=True,quoted_other=False,
                                      received=self.clock(),at=self.clock())
                messages,_=ctrl.messages(event)
                system=messages[0]['content']
                self.assertIn('少女伙伴',system);self.assertIn('服从核心',system)
                self.assertNotIn('我习惯先点评别人，再抬杠证明自己。',system)
                ctrl.history['123'].append(event)


class HttpAndMigration(Fixture):
    def setUp(self):
        super().setUp()
        from unittest.mock import patch
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from chatlocal.store import Store as ProductStore
        from chatlocal.mcp_access import MCPAccess
        from chatlocal.p203_routes import install_p203_routes
        with patch('chatlocal.store.local_path',side_effect=lambda p:Path(p)):
            self.product_store=ProductStore(Path(self.tmp.name)/'full.sqlite3')
        self.app=FastAPI()
        self.app.state.tulpa_controller=SimpleNamespace(configuration=lambda:dict(enabled=False,mode='observe',persona_id='做你自己',style_mode='growth',reply_groups=['123']),
                                                       controller=SimpleNamespace(c=dict(bot_qq='999')))
        install_p203_routes(self.app,access=MCPAccess(self.product_store),root=Path(self.tmp.name))
        self.client=TestClient(self.app)
        self.layer=self.app.state.tulpa_growth
        self.layer.allowed=lambda b,g:True
        self.eid=self.layer.record_reply('999','123','turn','111','今天好累',[dict(state='sent',text='先歇一会儿呀。',message_id='reply')])
    def tearDown(self):
        self.client.close();super().tearDown()
    def test_review_http_scope_origin_and_revision(self):
        path='/api/evolution/reviews'
        body=dict(group='123',exchange_id=self.eid,rating='unhelpful',comment='先关心具体处境。',preferred_reply='今天忙坏啦，先休息一下。')
        self.assertEqual(self.client.post(path,json=body).status_code,403)
        headers={'X-ChatWeave-UI':'1'}
        self.assertEqual(self.client.post(path,json=body,headers={**headers,'Origin':'https://elsewhere.test'}).status_code,403)
        self.assertEqual(self.client.post(path,json={**body,'group':'124'},headers=headers).status_code,400)
        saved=self.client.post(path,json=body,headers=headers)
        self.assertEqual(saved.status_code,200,saved.text)
        data=saved.json()
        self.assertEqual(self.client.post(path,json={**body,'review_id':data['id'],'revision':0},headers=headers).status_code,400)
        view=self.client.get('/api/evolution?group=123')
        self.assertEqual(view.status_code,200,view.text)
        self.assertEqual(len(view.json()['growth']['reviews']),1)
        self.assertEqual(view.json()['growth']['learning']['pending_reviews'],1)
    def test_full_store_source_trigger_and_restart_preserve_rows(self):
        from chatlocal.store import Store as ProductStore
        from unittest.mock import patch
        with self.product_store.connect() as db:
            db.execute('INSERT INTO messages(dedup_key,platform,conversation_id,conversation,sender_id,sender,timestamp,content,is_self,source_id) VALUES(?,?,?,?,?,?,?,?,?,?)',
                       ('test','qq','999:group:123:persona:p','test','111','test',1000,'今天好累',0,'turn'))
            db.execute("DELETE FROM messages WHERE source_id='turn'")
        with patch('chatlocal.store.local_path',side_effect=lambda p:Path(p)):
            reopened=ProductStore(self.product_store.path)
        with reopened.connect() as db:
            self.assertEqual(db.execute('SELECT valid FROM growth_exchanges WHERE id=?',(self.eid,)).fetchone()[0],0)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')


if __name__=='__main__':unittest.main(verbosity=2)
