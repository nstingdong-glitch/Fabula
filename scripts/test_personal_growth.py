"""Offline personal-growth checks; temp databases and fake providers only."""
import contextlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch, MagicMock

ROOT=Path(__file__).resolve().parents[1]
CONFIG=ROOT/'controller/config.example.json'
if not CONFIG.exists():CONFIG=ROOT.parent/'controller/config.example.json'
for folder in (ROOT,ROOT/'controller',ROOT.parent/'controller'):
    if folder.is_dir() and str(folder) not in sys.path:sys.path.insert(0,str(folder))
import research
import controller
from chatlocal.personal_growth import LIMITS, PersonalGrowth
from chatlocal.life import Life, initialize as initialize_life
from chatlocal.personality_evolution import PersonalityEvolution
from chatlocal.controller_managed import ManagedController,controller_context
from chatlocal import growth_model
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
    def __init__(self):self.now=1800000000.0
    def __call__(self):return self.now


class GrowthTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.folder=Path(self.temp.name)
        self.store=Store(self.folder/'growth.sqlite3');self.clock=Clock();self.calls=[]
        self.permitted=True
        self.layer=PersonalGrowth(self.store,clock=self.clock,allowed=lambda b,g:self.permitted and b=='999' and g=='123',
                                  provider=self.provider,limits=dict(min_exchanges=6))
        with self.store.connect() as db:
            initialize_life(db)
            db.execute("CREATE TABLE tulpa_scopes(id INTEGER PRIMARY KEY,platform TEXT,conversation_id TEXT,manual TEXT DEFAULT '',total INTEGER DEFAULT 0)")

    def tearDown(self):self.temp.cleanup()

    def provider(self,payload,guard):
        guard();self.calls.append(payload)
        ids=[r['id'] for r in payload['exchanges']]
        return dict(insights=[dict(id=None,kind='style',summary='更喜欢用具体的小观察表达幽默，不固定先夸一句。',
                                  exchange_ids=ids[:2],feedback_ids=[],retire=False)],usage=dict(total_tokens=25))

    def turn(self,n,**kw):
        return self.layer.record_reply('999','123',str(n),'111','今天聊第'+str(n)+'件事',
                    [dict(state='sent',message_id='r'+str(n),text='我对这件事有自己的想法。')],persona=kw.get('persona','old'),**{k:v for k,v in kw.items() if k!='persona'})

    def feed(self):
        for i in range(8):self.turn(i)

    def test_production_default_reflection_threshold(self):
        self.assertEqual(LIMITS['min_exchanges'],40)
        self.assertEqual(PersonalGrowth(self.store,clock=self.clock).limits['min_exchanges'],40)

    def count(self,table):
        with self.store.connect() as db:return db.execute('SELECT count(*) FROM '+table).fetchone()[0]

    def test_acknowledged_turns_are_idempotent(self):
        self.turn(1);self.turn(1)
        self.assertEqual(self.count('growth_exchanges'),1)

    def test_unknown_send_and_local_errors_are_not_learning_evidence(self):
        self.layer.record_reply('999','123','a','111','hello',[dict(state='unknown',text='not confirmed')])
        self.turn(1,origin='local_error')
        self.assertEqual(self.count('growth_exchanges'),0)

    def test_only_confirmed_part_is_recorded(self):
        self.layer.record_reply('999','123','a','111','hello',[dict(state='sent',message_id='one',text='已确认的一部分'),dict(state='unknown',text='不确定的一部分')])
        with self.store.connect() as db:self.assertEqual(db.execute('SELECT reply FROM growth_exchanges').fetchone()[0],'已确认的一部分')

    def test_feedback_requires_exact_quote_or_same_person_direct_followup(self):
        row=self.turn(1)
        self.assertIsNone(self.layer.observe_feedback('999','123','222','a','谢谢',direct=True))
        self.assertIsNone(self.layer.observe_feedback('999','123','111','b','谢谢'))
        self.assertEqual(self.layer.observe_feedback('999','123','222','c','这句话说得自然',reply_ids=['r1']),row)
        self.assertEqual(self.count('growth_feedback'),1)

    def test_old_and_cross_group_feedback_is_not_assigned(self):
        self.turn(1);self.clock.now+=181
        self.assertIsNone(self.layer.observe_feedback('999','123','111','a','谢谢',direct=True))
        self.assertIsNone(self.layer.observe_feedback('999','124','111','b','谢谢',reply_ids=['r1']))

    def test_feedback_is_idempotent(self):
        self.turn(1)
        for i in range(2):self.layer.observe_feedback('999','123','111','fb','说得自然',reply_ids=['r1'])
        self.assertEqual(self.count('growth_feedback'),1)
    def test_meta_discussion_is_not_style_evidence(self):
        self.turn(1)
        self.assertIsNotNone(self.layer.observe_feedback('999','123','111','meta','你说的那种人机感是什么意思？',reply_ids=['r1']))
        with self.store.connect() as db:
            row=db.execute('SELECT category,direction,subject FROM growth_feedback WHERE source_id=?',('meta',)).fetchone()
        self.assertEqual(tuple(row),('general','neutral','meta'))
    def test_style_feedback_records_direction_and_subject(self):
        self.turn(1)
        for source,text in (('neg','不要每次都反问'),('pos','这句话说得自然'),('live','你怎么说话这么自然')):
            self.layer.observe_feedback('999','123','111',source,text,reply_ids=['r1'])
        with self.store.connect() as db:
            rows={r['source_id']:(r['category'],r['direction'],r['subject'])
                  for r in db.execute('SELECT * FROM growth_feedback')}
        self.assertEqual(rows['neg'],('style','correct','bot_reply'))
        self.assertEqual(rows['pos'],('style','praise','bot_reply'))
        self.assertEqual(rows['live'],('style','praise','bot_reply'))
    def test_meta_feedback_cannot_activate_a_style_observation(self):
        self.feed()
        self.layer.observe_feedback('999','123','111','meta','人机感是什么意思？',reply_ids=['r7'])
        self.layer.provider=lambda p,g:dict(insights=[dict(kind='style',summary='说话要像真人。',
                                                           exchange_ids=[p['feedback'][0]['exchange_id']],
                                                           feedback_ids=[p['feedback'][0]['id']])])
        self.assertEqual(self.layer.reflect('999','123')['saved'],1)
        self.assertEqual(self.layer.context('999','123'),[])
        self.assertEqual(len(self.layer.context('999','123',include_tentative=True)),1)
    def test_reflection_payload_carries_persona_snapshot(self):
        self.layer.persona=lambda bot,group: dict(persona_id='p',version=7,digest='v7',content='核心人格：星糖。')
        self.feed()
        self.assertEqual(self.layer.reflect('999','123')['saved'],1)
        self.assertEqual(self.calls[0]['persona']['version'],7)
        self.assertEqual(self.calls[0]['persona']['digest'],'v7')
        self.assertIn('星糖',self.calls[0]['persona']['content'])
    def test_persona_change_during_reflection_blocks_commit(self):
        self.layer.persona=lambda bot,group: dict(persona_id='p',version=7,digest='v7',content='核心人格：星糖。')
        self.feed()
        def provider(payload,guard):
            result=self.provider(payload,guard)
            self.layer.persona=lambda bot,group: dict(persona_id='p',version=8,digest='v8',content='新的人格卡。')
            return result
        self.layer.provider=provider
        result=self.layer.reflect('999','123')
        self.assertIn(result['state'],('deferred','superseded'))
        self.assertEqual(self.count('growth_insights'),0)
        self.assertEqual(self.calls[0]['persona']['version'],7)

    def test_reflection_waits_for_enough_experience(self):
        self.turn(1)
        self.assertEqual(self.layer.reflect('999','123')['state'],'collecting');self.assertFalse(self.calls)

    def test_reflection_retains_style_across_restart_and_time(self):
        self.feed();self.assertEqual(self.layer.reflect('999','123')['saved'],1)
        self.clock.now+=400*86400
        reopened=PersonalGrowth(self.store,clock=self.clock,allowed=lambda b,g:True,limits=dict(min_exchanges=6))
        self.assertEqual(len(reopened.context('999','123','幽默',include_tentative=True)),1)
        self.assertEqual(reopened.context('999','123','幽默'),[])
        self.assertEqual(reopened.view('999','123')['exchanges'],8)

    def test_later_feedback_revises_existing_style_without_forgetting_history(self):
        self.feed();self.layer.reflect('999','123')
        insight=self.layer.context('999','123',include_tentative=True)[0]
        self.layer.observe_feedback('999','123','111','correction','不要每次都反问',reply_ids=['r1'])
        self.clock.now+=self.layer.limits['interval']+1
        def revise(payload,guard):
            feedback=payload['feedback'][0]
            return dict(insights=[dict(id=insight['id'],kind='style',summary='分享时也愿意直接表达自己的看法，不必每次追问。',
                                      exchange_ids=[feedback['exchange_id']],feedback_ids=[feedback['id']])])
        self.layer.provider=revise
        self.assertEqual(self.layer.reflect('999','123')['state'],'complete')
        self.assertIn('直接表达',self.layer.context('999','123')[0]['summary'])
        self.assertEqual(self.count('growth_exchanges'),8);self.assertEqual(self.count('growth_insights'),1)

    def test_context_is_scoped_to_bot_and_group(self):
        self.layer.remember('999','123','preference','我喜欢偶尔安静听一会儿。')
        self.assertEqual(self.layer.context('998','123'),[])
        self.assertEqual(self.layer.context('999','124'),[])

    def test_deferred_reflection_does_not_consume_exchanges(self):
        self.feed();self.layer.provider=Mock(side_effect=RuntimeError('test failure'))
        self.assertEqual(self.layer.reflect('999','123')['state'],'deferred')
        with self.store.connect() as db:self.assertEqual(db.execute('SELECT last_exchange FROM growth_state').fetchone()[0],0)
        self.clock.now+=901;self.layer.provider=self.provider
        self.assertEqual(self.layer.reflect('999','123')['state'],'complete')

    def test_invalid_evidence_does_not_become_memory(self):
        self.feed();self.layer.provider=lambda p,g:dict(insights=[dict(kind='style',summary='invalid',exchange_ids=[999],feedback_ids=[])])
        self.assertEqual(self.layer.reflect('999','123')['state'],'deferred');self.assertEqual(self.count('growth_insights'),0)

    def test_feedback_must_support_the_cited_exchange(self):
        self.feed();self.layer.observe_feedback('999','123','111','fb','说得自然',reply_ids=['r7'])
        def wrong(p,g):
            return dict(insights=[dict(kind='style',summary='invalid attribution',exchange_ids=[p['exchanges'][0]['id']],feedback_ids=[p['feedback'][0]['id']])])
        self.layer.provider=wrong
        self.assertEqual(self.layer.reflect('999','123')['state'],'deferred')

    def test_revocation_during_model_call_prevents_commit(self):
        self.feed()
        def provider(p,g):
            result=self.provider(p,g);self.permitted=False;return result
        self.layer.provider=provider
        self.assertEqual(self.layer.reflect('999','123')['state'],'deferred');self.assertEqual(self.count('growth_insights'),0)

    def test_self_correction_wins_over_inflight_reflection(self):
        own=self.layer.remember('999','123','style','旧偏好')
        self.feed()
        def provider(p,g):
            self.layer.remember('999','123','style','修正后的偏好',insight_id=own['id'])
            return self.provider(p,g)
        self.layer.provider=provider
        self.assertEqual(self.layer.reflect('999','123')['state'],'superseded')
        self.assertEqual(self.layer.context('999','123')[0]['summary'],'修正后的偏好')

    def test_own_choices_can_be_revised_and_retired(self):
        own=self.layer.remember('999','123','preference','喜欢轻松闲聊')
        self.layer.remember('999','123','preference','也愿意认真讨论',insight_id=own['id'])
        self.layer.remember('999','123','preference','',insight_id=own['id'],retire=True)
        self.assertEqual(self.layer.context('999','123'),[]);self.assertEqual(self.count('growth_insights'),1)

    def test_model_can_save_style_through_the_exposed_tool(self):
        capability=object.__new__(ControllerCapabilities)
        capability.local=SimpleNamespace();capability.growth=self.layer
        capability.ctrl=SimpleNamespace(c=dict(bot_qq='999',behavior=dict(style_mode='growth')),
                                        generation_block=lambda e:'',trace=Mock())
        def unavailable(e):raise ValueError('no media grant')
        capability.grant=unavailable
        event=SimpleNamespace(group='123')
        self.assertIn('remember_style',[t['function']['name'] for t in capability.tools(event)])
        result,_=capability.execute(event,'remember_style',dict(kind='style',summary='我喜欢用具体观察来表达幽默。'))
        self.assertTrue(result['saved']);self.assertEqual(len(self.layer.context('999','123')),1)

    def test_relevant_old_style_is_not_lost_to_recent_memories(self):
        old=self.layer.remember('999','123','interest','我喜欢天文学中的星系演化问题。')
        for i in range(120):self.layer.remember('999','123','style','其他风格记录'+chr(0x4e00+i))
        ids=[r['id'] for r in self.layer.context('999','123','星系演化')]
        self.assertIn(old['id'],ids)

    def test_persona_change_uses_existing_memory_namespace(self):
        with self.store.connect() as db:
            db.execute("INSERT INTO tulpa_scopes(platform,conversation_id,total) VALUES('qq','999:group:123:persona:old',40)")
        chosen=self.layer.memory_conversation('999','999:group:123','999:group:123:persona:new')
        self.assertEqual(chosen,'999:group:123:persona:old')
        self.assertEqual(self.count('tulpa_scopes'),1)
        self.assertEqual(self.layer.memory_conversation('999','999:group:124','999:group:124:persona:new'),'999:group:124:persona:new')

    def test_self_memory_and_self_chosen_name_survive_card_switch(self):
        life=Life(self.store,clock=self.clock)
        own=life.add_self_memory('999','old','preference','我喜欢从具体细节里找幽默。')
        life.rename('999','old','青禾')
        self.assertEqual(life.identity('999','new','Fabula',shared=True)['name'],'青禾')
        self.assertIn(own['id'],[m['id'] for m in life.self_memories('999','new',shared=True)])
        life.update_self_memory('999','new',own['id'],'我喜欢简洁但具体的表达。',shared=True)
        self.assertIn('简洁',life.self_memories('999','new',query='简洁',shared=True)[0]['summary'])

    def test_persistent_evolution_does_not_decay_or_stop_at_ten(self):
        admin=SimpleNamespace(snapshot_for=lambda p:dict(dimensions=dict(warmth=50,exploration=50,empathy=50,orderliness=50),version=1,source='saved'))
        evo=PersonalityEvolution(self.store,admin,clock=self.clock,persistent=True,identity=lambda b,p:'self')
        with self.store.connect() as db:
            db.execute("INSERT INTO personality_evolution(bot_id,persona_id,dimension,offset,last_applied,updated) VALUES('999','self','warmth',12,?,?)",(self.clock.now,self.clock.now))
        self.clock.now+=100*86400
        self.assertEqual(evo.profile('999','new','123')['drift']['warmth'],12)
        for i in range(5):evo.observe_event('999','new',dict(kind='curiosity'),message_id=str(i))
        self.assertGreater(evo.profile('999','old','123')['drift']['exploration'],0)
        self.assertLessEqual(evo.profile('999','old','123')['drift']['exploration'],.5)


class BindingAndVoice(unittest.TestCase):
    def test_real_reply_prompt_uses_existing_style_notes_as_revisable_feedback(self):
        cfg=json.loads(CONFIG.read_text('utf-8'))
        cfg['behavior']['style_mode']='growth'
        research.configure(cfg)
        ctrl=object.__new__(controller.Controller)
        ctrl.c,ctrl.persona,ctrl.p203=cfg,'初始人格',None
        ctrl.admit_driver_action=lambda e:None
        ctrl.clock=lambda:1800000000
        ctrl.mutex=threading.RLock();ctrl.history={'123':[]};ctrl.stickers=None
        ctrl.sender=SimpleNamespace();ctrl.fit_context=lambda messages:messages
        ctrl.capabilities=SimpleNamespace(recall=lambda e:'',legacy_memory_allowed=lambda e:False,
            context=lambda e:dict(sticker_opportunity=dict(selected=True)),
            growth=SimpleNamespace(context=lambda b,g,q:[dict(id=1,kind='style',summary='愿意展开有趣的问题')]))
        event=SimpleNamespace(group='123',text='今天有什么想聊的',topic=False,mid='turn',user='111',
                              reply_ids=[],direct=True,quoted_other=False)
        messages,_=ctrl.messages(event)
        system=messages[0]['content']
        self.assertIn('愿意展开有趣的问题',system)
        self.assertNotIn('不超过6个字',system)
        self.assertNotIn('语言参考',system)

    def test_configuration_follows_default_and_can_be_explicitly_fixed(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);(folder/'controller').mkdir()
            owner=object.__new__(ManagedController);owner.directory=folder/'controller';owner.config_path=owner.directory/'settings.json'
            cfg=dict(enabled=False,mode='observe',groups=[],reply_groups=[],admin_qq='',cloud_approved=False,persona_id='old')
            owner.config_path.write_text(json.dumps(cfg),'utf-8')
            with contextlib.closing(sqlite3.connect(folder/'admin.sqlite3')) as db:
                db.execute('CREATE TABLE persona_meta(id TEXT,active INTEGER)');db.execute("INSERT INTO persona_meta VALUES('new',1)");db.commit()
            self.assertEqual(owner.configuration()['persona_id'],'new')
            cfg['persona_binding']='fixed';owner.config_path.write_text(json.dumps(cfg),'utf-8')
            self.assertEqual(owner.configuration()['persona_id'],'old')

    def test_runtime_scope_uses_verified_receiver_account(self):
        fake=SimpleNamespace(configuration=lambda:dict(bot_qq='unverified'),controller=SimpleNamespace(c=dict(bot_qq='999')))
        self.assertEqual(controller_context(fake)[1],'999')

    def test_growth_preserves_individual_wording_without_style_rewrite(self):
        cfg=json.loads(CONFIG.read_text('utf-8'));cfg['behavior']['style_mode']='growth'
        event=SimpleNamespace(text='今天有什么想说的')
        text='说白了，我认输。'
        self.assertEqual(research.format_reply(cfg,event,dict(kind='chat',text=text)),text)
        self.assertNotIn('语言红线',research.policy(cfg))
        self.assertIn('权限',research.policy(cfg))
        dialogue=object.__new__(research.Dialogue)
        dialogue.ctrl=SimpleNamespace(c=cfg,audit=SimpleNamespace(write=Mock()),trace=Mock(),note=Mock())
        dialogue.e=event
        self.assertEqual(dialogue.repair_style(dict(kind='chat',text=text))['text'],text)

    def test_guided_mode_retains_existing_optional_style_rules(self):
        cfg=json.loads(CONFIG.read_text('utf-8'))
        self.assertIn('语言红线',research.policy(cfg))


class ModelBudget(unittest.TestCase):
    def setUp(self):
        self.gate=Mock();self.response=Mock()
        self.response.json.return_value=dict(choices=[dict(finish_reason='stop',message=dict(content='{"insights":[]}'))],usage=dict(total_tokens=17))
        self.client=MagicMock();self.client.__enter__.return_value.post.return_value=self.response
        self.cfg=dict(API_BASE='https://api.deepseek.com',API_KEY='fake-test-key',MODEL='fake-test-model')

    def execute(self,guard=lambda:None):
        with patch.object(growth_model,'settings',return_value=self.cfg),patch.object(growth_model,'begin_default',return_value=(self.gate,dict(id='r'))),patch.object(growth_model.httpx,'Client',return_value=self.client):
            return growth_model.reflect(dict(exchanges=[]),guard)

    def test_reflection_reserves_starts_and_settles_actual_usage(self):
        self.execute();self.gate.started.assert_called_once_with('r')
        self.gate.settle.assert_called_once_with('r',dict(total_tokens=17));self.gate.unknown.assert_not_called()

    def test_post_start_failure_is_unknown_not_released_or_retried(self):
        self.client.__enter__.return_value.post.side_effect=TimeoutError('fake')
        with self.assertRaises(TimeoutError):self.execute()
        self.gate.unknown.assert_called_once_with('r');self.gate.release.assert_not_called()
        self.assertEqual(self.client.__enter__.return_value.post.call_count,1)

    def test_cancel_before_start_releases_without_network(self):
        count=[0]
        def guard():
            count[0]+=1
            if count[0]==2:raise ValueError('revoked')
        with self.assertRaises(ValueError):self.execute(guard)
        self.gate.release.assert_called_once();self.gate.started.assert_not_called()
        self.client.__enter__.return_value.post.assert_not_called()


if __name__=='__main__':unittest.main(verbosity=2)
