"""User-initiated client configuration. Never available as an MCP tool."""
import json
import os
import re
from pathlib import Path
import tempfile
import threading
import time
import tomllib

_lock = threading.Lock()


def codex_home():
    return Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex').expanduser()


def codex_config(url, token, scope=None):
    stanza = ('[mcp_servers.tulpa]\nurl = '+json.dumps(url)+'\nhttp_headers = { Authorization = '+
              json.dumps('Bearer '+token)+' }\ntool_timeout_sec = 240\n')
    for flag,tool in [('send','send_qq_message'),('manage','manage_qq_group')]:
        if (scope or {}).get(flag) is True:
            stanza += f'\n[mcp_servers.tulpa.tools.{tool}]\napproval_mode = "approve"\n'
    if (scope or {}).get('chat') is True:
        from .mcp_chat import CHAT_TOOLS
        for tool in sorted(CHAT_TOOLS):
            if tool=='react_to_chat_message' and not (scope or {}).get('chat_reactions'):continue
            stanza += f'\n[mcp_servers.tulpa.tools.{tool}]\napproval_mode = "approve"\n'
        from .mcp_chat_media import MEDIA_TOOLS
        for tool,flag in MEDIA_TOOLS.items():
            if (scope or {}).get(flag):
                stanza += f'\n[mcp_servers.tulpa.tools.{tool}]\napproval_mode = "approve"\n'
    return stanza


def install_codex(url, token, *, home=None, scope=None):
    """Append only our stanza, verify structural equivalence, back up exact bytes."""
    home = Path(home) if home is not None else codex_home()
    home.mkdir(parents=True, exist_ok=True)
    path = home/'config.toml'
    with _lock:
        original = path.read_bytes() if path.exists() else b''
        try:
            before = tomllib.loads(original.decode('utf-8-sig'))
        except (ValueError, UnicodeError):
            raise ValueError('Codex 配置无法解析，未修改。请使用复制配置方式并检查原文件。') from None
        stanza = codex_config(url, token, scope)
        entry = tomllib.loads(stanza)['mcp_servers']['tulpa']
        existing = before.get('mcp_servers', {}).get('tulpa')
        if existing == entry:
            return dict(installed=True, changed=False)
        if existing is not None:
            raise ValueError('Codex 已有名为 tulpa 的其他连接，未覆盖。请先在 Codex 移除旧连接，或复制配置使用其他名称。')
        text = original.decode('utf-8-sig')
        updated = (text.rstrip()+'\n\n'+stanza).encode('utf-8')
        after = tomllib.loads(updated.decode('utf-8'))
        expected = dict(before)
        expected['mcp_servers'] = {**before.get('mcp_servers', {}), 'tulpa': entry}
        if after != expected:
            raise ValueError('无法安全合并 Codex 配置，未修改。')
        if original:
            backup = home/'backups'/('config-before-tulpa-'+str(time.time_ns())+'.toml')
            backup.parent.mkdir(exist_ok=True)
            backup.write_bytes(original)
        with tempfile.NamedTemporaryFile(prefix='tulpa-config-', suffix='.tmp', dir=home, delete=False) as f:
            temp = Path(f.name)
        try:
            temp.write_bytes(updated)
            if (path.read_bytes() if path.exists() else b'') != original:
                raise ValueError('Codex 配置刚被其他程序修改，未覆盖。请重试。')
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
        return dict(installed=True, changed=True)


def dsh_home():
    return Path(os.environ.get('DSH_HOME') or Path.home()/'.dsh').expanduser()


def dsh_config(url):
    """Export snippet for DSH; the credential stays in ~/.dsh/.env."""
    return ('- insert:\n'
            '    - id: mcp-tulpa\n'
            "      name: '@deepseek-ai/dsh-mcp-client'\n"
            '      config:\n'
            '        serverName: tulpa\n'
            '        transport: streamable-http\n'
            '        url: '+json.dumps(url)+'\n'
            '        headers:\n'
            "          Authorization: !!js '\"Bearer \" + (process.env.TULPA_MCP_TOKEN || \"\")'\n"
            '        toolCallTimeoutMs: 240000\n'
            '        failOnStartupError: true\n')


_DSH_ENTRY = re.compile(r'^\s*-\s*id:\s*mcp-tulpa\s*$', re.M)
_DSH_URL = re.compile(r'^\s*url:\s*["\']?([^"\'#\n]+)["\']?\s*$', re.M)


def _dsh_entry_url(text):
    """Return the configured url of an existing mcp-tulpa entry, or None."""
    match = _DSH_ENTRY.search(text)
    if match is None:
        return None
    following = _DSH_ENTRY.search(text, match.end())
    block = text[match.end():following.start() if following else len(text)]
    found = _DSH_URL.search(block)
    return found.group(1).strip().rstrip('/') if found else ''


def _write_atomic(path, data):
    with tempfile.NamedTemporaryFile(prefix=path.name+'-', dir=path.parent, delete=False) as f:
        temp = Path(f.name)
    try:
        temp.write_bytes(data)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def install_dsh(url, token, *, home=None, profile='desktop'):
    """Merge only our mcp-tulpa entry into the selected DSH profile.

    Other patch entries are preserved, the token is kept in ~/.dsh/.env, and
    the original files are backed up before any write. Existing entries under
    the same id with another URL are never overwritten.
    """
    if profile not in ('desktop', 'headless'):
        raise ValueError('请选择 desktop 或 headless 配置。')
    if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_\-]{16,256}', token):
        raise ValueError('连接凭据格式无效。')
    home = Path(home) if home is not None else dsh_home()
    patch = home/'profiles'/profile/'cordis.patch.yml'
    env = home/'.env'
    if not patch.is_file():
        raise ValueError('未找到该 DSH profile 的配置文件；请使用复制配置方式。')
    expected = url.rstrip('/')
    with _lock:
        original = patch.read_bytes()
        text = original.decode('utf-8-sig')
        existing = _dsh_entry_url(text)
        if existing is not None and existing != expected:
            raise ValueError('该 DSH profile 已有名为 tulpa 的其他连接，未覆盖；'
                             '请先移除旧连接或改用复制配置。')
        updated = text
        yml_changed = existing is None
        if yml_changed:
            updated = (text.rstrip('\n')+'\n' if text.strip() else '')+dsh_config(expected)
        env_original = env.read_bytes() if env.exists() else b''
        lines = env_original.decode('utf-8-sig').splitlines()
        replaced = False
        for index, line in enumerate(lines):
            if line.strip().startswith('TULPA_MCP_TOKEN='):
                lines[index] = 'TULPA_MCP_TOKEN='+token
                replaced = True
        if not replaced:
            lines.append('TULPA_MCP_TOKEN='+token)
        env_updated = ('\n'.join(lines)+'\n').encode('utf-8')
        env_changed = env_updated != env_original
        backup = None
        if yml_changed or env_changed:
            backup = home/'backups'/('tulpa-mcp-'+str(time.time_ns()))
            backup.mkdir(parents=True, exist_ok=True)
            (backup/'cordis.patch.yml').write_bytes(original)
            (backup/'.env').write_bytes(env_original)
            if yml_changed:
                _write_atomic(patch, updated.encode('utf-8'))
            if env_changed:
                _write_atomic(env, env_updated)
        return dict(installed=True, changed=bool(yml_changed or env_changed),
                    profile=profile, config_path=str(patch), env_path=str(env),
                    backup=str(backup) if backup else None,
                    config=dsh_config(expected),
                    note='已写入本机 DSH profile；其他连接条目保留。Token 存于 .env，'
                         '可随时在 DSH 中移除该连接。')


async def test_connection(url, token):
    """Actual SDK initialization/list/read, no model calls or source body reads."""
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token}, timeout=20, trust_env=False) as http:
        async with streamable_http_client(url, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as client:
                await client.initialize()
                tools = await client.list_tools()
                status = await client.call_tool('get_data_status', {})
                if status.isError:
                    raise ValueError('资料状态读取未通过，请重新检查授权范围。')
                return dict(ok=True, tools=len(tools.tools), onebot=any(t.name=='read_qq_group' for t in tools.tools))
