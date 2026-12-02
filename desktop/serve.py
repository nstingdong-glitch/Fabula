"""Owned localhost service for Fabula.exe; never starts an external sender."""
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import threading
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));os.chdir(ROOT)


def main():
    if os.environ.get('TULPA_DELIVERY_CHECK')=='1':
        from chatlocal.delivery_check import install
        install()
    import uvicorn
    from fastapi import Request,HTTPException
    if (ROOT/'mcp-edition.json').is_file():
        from app_mcp import create_app
    else:
        from app import create_app
    token=os.environ.get('CHATWEAVE_SESSION_TOKEN','')
    if len(token)<32:raise SystemExit('Desktop session token missing')
    if len(sys.argv)<2 or not sys.argv[1].strip():raise SystemExit('Missing ready filename')
    ready=(ROOT/'.tmp'/sys.argv[1]).resolve()
    if ready.parent!=(ROOT/'.tmp').resolve():raise SystemExit('Invalid ready path')
    ready.parent.mkdir(parents=True,exist_ok=True)
    staged=ready.with_name(ready.name+'.part')
    listener=socket.socket()
    try:
        listener.bind(('127.0.0.1',0))
        port=listener.getsockname()[1]
        application=create_app()
        # Source links must work before anyone opens the MCP settings dialog.
        application.state.tulpa_mcp.source_base=f'http://127.0.0.1:{port}'
        server=uvicorn.Server(uvicorn.Config(application,host='127.0.0.1',port=port,access_log=False,log_level='warning',timeout_graceful_shutdown=5))
        @application.post('/api/desktop/quit')
        def quit(request:Request):
            if not secrets.compare_digest(request.headers.get('authorization',''),'Bearer '+token):raise HTTPException(403)
            server.should_exit=True
            return dict(stopping=True)
        def notify():
            while not server.started:
                if server.should_exit:return
                time.sleep(.1)
            application.state.tulpa_desktop_ready=True
            try:
                staged.write_text(json.dumps(dict(url=f'http://127.0.0.1:{port}',pid=os.getpid(),storage=str(ROOT))),encoding='utf-8')
                os.replace(staged,ready)
            except OSError as exc:
                # The shell waits for this file; a silent failure would look like a hang.
                print(f'desktop ready file write failed: {exc}',file=sys.stderr)
                try:staged.unlink(missing_ok=True)
                except OSError:pass
                server.should_exit=True
        threading.Thread(target=notify,daemon=True).start()
        server.run(sockets=[listener])
    finally:
        staged.unlink(missing_ok=True)
        ready.unlink(missing_ok=True)
        listener.close()


if __name__=='__main__':main()
