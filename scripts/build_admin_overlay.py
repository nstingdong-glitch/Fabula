"""Package only the reviewed source/assets. Never deploy, copy DBs or start Tulpa."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import zipfile

ROOT=Path(__file__).resolve().parents[1]
WORKSPACE=ROOT.parent
FILES=(
    'Tulpa/app.py',
    'Tulpa/chatlocal/admin_routes.py','Tulpa/chatlocal/persona_admin.py',
    'Tulpa/chatlocal/usage_view.py','Tulpa/chatlocal/permission_view.py',
    'Tulpa/chatlocal/usage_tracking.py','Tulpa/chatlocal/mcp_chat_prompts.py',
    'Tulpa/chatlocal/mcp_chat.py','Tulpa/chatlocal/agent.py','Tulpa/chatlocal/vision.py',
    'Tulpa/chatlocal/workspace_runner.py','Tulpa/chatlocal/tulpa_model.py','Tulpa/chatlocal/tulpa.py',
    'Tulpa/chatlocal/mcp_access.py','Tulpa/chatlocal/mcp_routes.py','Tulpa/chatlocal/mcp_tools.py',
    'Tulpa/chatlocal/mcp_actions.py','Tulpa/chatlocal/mcp_chat_turns.py',
    'Tulpa/chatlocal/mcp_chat_media.py','Tulpa/chatlocal/mcp_reactions.py',
    'Tulpa/chatlocal/runtime_control.py','Tulpa/chatlocal/runtime_routes.py','Tulpa/chatlocal/emotion.py',
    'Tulpa/chatlocal/master_control.py',
    'Tulpa/chatlocal/desktop_routes.py','Tulpa/desktop/serve.py',
    'Tulpa/web/index.html','Tulpa/web/personas.js','Tulpa/web/personas.css',
    'Tulpa/web/usage.js','Tulpa/web/usage.css','Tulpa/web/permissions.js','Tulpa/web/permissions.css',
    'Tulpa/web/console.js','Tulpa/web/console.css',
    'Tulpa/tests/test_admin_backend.py','Tulpa/tests/test_integration_review.py',
    'Tulpa/tests/offline_asgi.py','Tulpa/tests/admin_fixture_api.py',
    'Tulpa/tests/test_admin_frontend.cjs','Tulpa/tests/test_isolated_app.py',
    'Tulpa/tests/run_review_checks.py',
    'Tulpa/tests/test_connection_permissions.py','Tulpa/tests/test_runtime_control.py',
    'Tulpa/tests/test_runtime_integration.py','Tulpa/tests/test_console_frontend.cjs',
    'Tulpa/tests/test_master_control.py','Tulpa/tests/test_priority_integration.py',
    'Tulpa/tests/preview_runtime_console.py',
    'Tulpa/scripts/build_admin_overlay.py',
    'docs/ui-api-contract.md','docs/integration-2026-10-21.md','docs/integration-diary-2026-10-21.md',
    'docs/connection-permissions-contract.md','docs/connection-permissions-changelog-2026-10-21.md',
    'docs/coordination/tulpa-20261021/deepseek-runtime-contract.md',
    'docs/coordination/tulpa-20261021/deepseek-status.md',
    'docs/coordination/tulpa-20261021/kimi-status.md',
    'docs/coordination/tulpa-20261021/codex-status.md',
    'docs/coordination/tulpa-20261021/codex-integration-report.md',
    'docs/coordination/tulpa-20261021/codex-priority-report.md',
)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',default=str(WORKSPACE/'review'/'dist'/'tulpa-priority-integration-2026-10-21-r3.zip'))
    args=parser.parse_args()
    output=Path(args.output).resolve()
    if not output.is_relative_to(WORKSPACE.resolve()):
        raise SystemExit('Output must stay inside this workspace')
    contents={}
    for name in FILES:
        file=(WORKSPACE/name).resolve()
        if not file.is_relative_to(WORKSPACE.resolve()) or not file.is_file():
            raise SystemExit('Missing allowlisted source: '+name)
        raw=file.read_bytes()
        if re.search(rb'(?:sk-[A-Za-z0-9_-]{24,}|Bearer [A-Za-z0-9_-]{28,})',raw):
            raise SystemExit('Potential credential in source; inspect locally: '+name)
        if name.endswith('.py'):
            compile(raw,name,'exec')
        contents[name]=raw
    manifest=dict(product='Tulpa runtime integration',revision='2026-10-21-r3',date='2026-10-21',base_version='0.5.5',
        artifact='source-overlay',standalone=False,auto_deploy=False,
        excludes=['data/**','.env','runtime/**','*.sqlite3*','prompts/**','credentials','running state'],
        files={name:hashlib.sha256(raw).hexdigest() for name,raw in contents.items()})
    contents['integration-manifest.json']=(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n').encode('utf-8')
    output.parent.mkdir(parents=True,exist_ok=True)
    # Fixed archive timestamps/order make this source build reproducible.
    with zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
        for name,raw in sorted(contents.items()):
            info=zipfile.ZipInfo(name,(2026,10,21,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED
            archive.writestr(info,raw)
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None
        for name,digest in manifest['files'].items():
            assert hashlib.sha256(archive.read(name)).hexdigest()==digest
    digest=hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix('.sha256').write_text(digest+'  '+output.name+'\n',encoding='ascii')
    print(f'PASS source overlay: {len(FILES)} files + manifest, ZIP CRC/SHA-256 verified; no data/config/runtime included')
    print(str(output))
    print('SHA256 '+digest)


if __name__=='__main__':main()
