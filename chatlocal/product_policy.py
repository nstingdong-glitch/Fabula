"""Frozen Fabula product surface; shared evidence/media modules stay intact."""
import json
from .config import DATA
from .product_profile import installed

RETIRED_PREFIXES=('/legacy','/gradio_api','/api/workspaces','/api/watch-cards','/api/watch-jobs',
                  '/api/knowledge','/api/voice','/api/social','/api/stage/interaction')

def retired_route(path):
    return any(path==prefix or path.startswith(prefix+'/') for prefix in RETIRED_PREFIXES)

def require_daily_capability(name):
    if installed() and (name.startswith('workspace_') or name in ('transcribe_voice','run_task','computer_use','start_task')):
        raise ValueError('该通用任务或暂缓能力已退出Fabula产品流程。')

def check_private_target(conversation):
    if not installed():return
    parts=str(conversation).split(':')
    # Permit registry addresses may carry the qq platform prefix.
    if len(parts)==4 and parts[0]=='qq':parts=parts[1:]
    if len(parts)!=3 or parts[1] not in ('direct','private'):return
    try:admin=str(json.loads((DATA/'controller/settings.json').read_text('utf-8')).get('admin_qq',''))
    except (OSError,ValueError,AttributeError):admin=''
    if not admin or parts[2]!=admin:raise ValueError('产品只允许已配置管理员私聊；旧私聊授权不能放行。')
