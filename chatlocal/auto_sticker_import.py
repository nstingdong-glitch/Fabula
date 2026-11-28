"""Import images dropped into the local sticker folder without UI clicks.

Only the folder root is watched. Each file goes through the same validation,
authorization and hashing path as the explicit "本地表情库" buttons; files whose
bytes already exist in the shared group library are skipped by SHA-256. If a
registered original is missing from its content-addressed path, importing the
same folder file restores it instead of duplicating the record.
"""
import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path

from .daily_sticker_import import file_at, folder, import_one, scan
from .mcp_sticker_library import SHARED_ACCOUNT, SHARED_GRANT_ID, local_original_status

INTERVAL = 60
RETRY_SECONDS = 600
BATCH = 20

SUFFIX = {'PNG': '.png', 'JPEG': '.jpg', 'GIF': '.gif', 'WEBP': '.webp'}


def stored(access, digest):
    """Return 'ready', 'missing' or None for a shared original."""
    with access.connect() as db:
        row = db.execute(
            'SELECT * FROM sticker_library WHERE grant_id=? AND account=? AND digest=?',
            (SHARED_GRANT_ID, SHARED_ACCOUNT, digest)).fetchone()
    if not row or not row['local_bytes']:
        return None
    return 'ready' if local_original_status(access,dict(row),verify=True)=='local' else 'missing'


class AutoStickerImport:
    def __init__(self, app, interval=INTERVAL):
        self.app = app
        self.interval = interval
        self.thread = None
        self.stopping = threading.Event()
        self.lock = threading.Lock()
        self.seen = {}
        self.failed = {}
        self.last = dict(state='idle', at=0.0, imported=0, skipped=0, failed=0, names=[], error='')

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stopping.clear()
        self.thread = threading.Thread(target=self.run, name='tulpa-sticker-folder', daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping.set()
        if self.thread:
            self.thread.join(timeout=5)
        self.thread = None

    def status(self):
        with self.lock:
            return dict(self.last)

    def run(self):
        while not self.stopping.is_set():
            try:
                self.sweep()
            except Exception as exc:  # a folder problem must never end the thread
                self.finish('error', error=str(exc)[:200])
            self.stopping.wait(self.interval)

    def sweep(self):
        ctrl = getattr(getattr(self.app.state, 'tulpa_controller', None), 'controller', None)
        adapter = getattr(ctrl, 'capabilities', None) if ctrl else None
        groups = (ctrl.c.get('reply_groups') or []) if ctrl else []
        if not adapter or not getattr(adapter, 'owned', False) or not groups:
            return self.finish('waiting_for_group')
        access = self.app.state.tulpa_mcp.access
        root = folder(access)
        if not root.is_dir():
            return self.finish('waiting_for_folder')
        result = dict(imported=0, skipped=0, failed=0, names=[])
        for item in scan(access)['files']:
            if self.stopping.is_set() or result['imported'] + result['failed'] >= BATCH:
                break
            name = item['name']
            stamp = (item['bytes'], item['mtime'])
            if self.seen.get(name) == stamp:
                continue
            retry = self.failed.get(name)
            if retry and retry[0] == stamp and time.time() - retry[2] < RETRY_SECONDS:
                continue
            digest = hashlib.sha256(file_at(access, name).read_bytes()).hexdigest()
            state = stored(access, digest)
            if state == 'ready':
                self.seen[name] = stamp
                result['skipped'] += 1
                continue
            try:
                outcome = import_one(ctrl, groups[0], name)
            except (ValueError, OSError, sqlite3.Error) as exc:
                self.failed[name] = (stamp, str(exc)[:200], time.time())
                result['failed'] += 1
                result['names'].append(name + '：' + str(exc)[:120])
                continue
            self.failed.pop(name, None)
            self.seen[name] = stamp
            if outcome.get('state') == 'duplicate':
                result['skipped'] += 1
            else:
                result['imported'] += 1
                result['names'].append(name)
        return self.finish('imported' if result['imported'] else 'idle', **result)

    def finish(self, state, *, imported=0, skipped=0, failed=0, names=None, error=''):
        with self.lock:
            self.last = dict(state=state, at=time.time(), imported=imported, skipped=skipped,
                             failed=failed, names=list(names or [])[:20], error=error)
        return dict(self.last)
