"""Full packaged HTTP/UI in temporary data, disabled background services.

This harness never starts the live controller, OneBot receiver or cloud workers.
The real routes, same-origin policy, CSP, assets and page modules are exercised.
"""
from pathlib import Path
import ipaddress
import json
import os
import socket
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
for path in (ROOT,ROOT/'controller',ROOT/'scripts'):
    sys.path.insert(0,str(path))
os.environ['HF_HUB_OFFLINE']='1'
os.environ['TULPA_GATEWAY_TRANSPORT']='simulated'
for key in ('TULPA_GATEWAY_REAL','TULPA_GATEWAY_ONEBOT_URL','TULPA_GATEWAY_ONEBOT_TOKEN'):
    os.environ.pop(key,None)
original_connect=socket.socket.connect
original_resolve=socket.getaddrinfo
def is_local(host):
    if host=='localhost':return True
    try:return ipaddress.ip_address(str(host)).is_loopback
    except ValueError:return False
def connect(sock,address):
    if isinstance(address,tuple) and not is_local(address[0]):
        raise OSError('external network disabled in UI acceptance')
    return original_connect(sock,address)
def resolve(host,*args,**kwargs):
    if not is_local(host):raise OSError('external DNS disabled in UI acceptance')
    return original_resolve(host,*args,**kwargs)
socket.socket.connect=connect
socket.getaddrinfo=resolve

import chatlocal.config as config
scratch=Path(tempfile.mkdtemp(prefix='workshop-http-',dir=ROOT/'.tmp'))
config.DATA=scratch
config.DB=scratch/'chats.sqlite3'
from smoke_memory_and_delivery import _IsolatedEnv
env=_IsolatedEnv('http-ui')
from chatlocal.life import Life
from chatlocal.meme_workshop import render_meme, TEMPLATES
import app as app_module
# Keep the handover lease isolated along with the SQLite files.
from unittest.mock import patch
from chatlocal import consumer_lease
make_lease = consumer_lease.ApplicationLease
with patch.object(consumer_lease, 'ApplicationLease', lambda _root: make_lease(scratch)):
    application=app_module.create_app()
holder=application.state.tulpa_controller
holder.directory.mkdir(parents=True,exist_ok=True)
cfg=dict(enabled=False,mode='observe',groups=['100000002'],reply_groups=['100000002'],
         admin_qq='100000001',cloud_approved=False,persona_id='synthetic-card',
         persona_binding='fixed',style_mode='growth',stopped=True,daily_life_slices=True)
holder.config_path.write_text(json.dumps(cfg,ensure_ascii=False),encoding='utf-8')
holder.controller=env.ctrl
holder.receiver=env.owner.receiver
holder.phase='isolated_smoke'
holder.note='合成数据隔离验收，未启动聊天服务。'
layer=application.state.tulpa_life
layer.ensure_today_slices('100000000','synthetic-card',persona_text=env.ctrl.persona)
layer.note_daily_slice_activity('100000000','synthetic-card','workshop',event_key='smoke-workshop')

if __name__=='__main__':
    import uvicorn
    port=int(sys.argv[1]) if len(sys.argv)>1 else 18769
    print(json.dumps(dict(ready=True,port=port,isolated_data=str(scratch),
                         background_services=False,real_qq=False,paid_calls=False)),flush=True)
    # Desktop startup side effects are intentionally excluded from route/UI QA.
    uvicorn.run(application,host='127.0.0.1',port=port,lifespan='off',access_log=False)
