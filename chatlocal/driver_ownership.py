"""One driver per group, one stop generation, one action identity.

A group that was never claimed keeps today's behaviour: both existing drivers
are free to act.  Only an explicit claim switches a group to a single owner and
bumps a generation; results from the previous generation or from the previous
control revision are rejected as late.  No second send lock is created here.
"""
import time
from .mcp_access import _runtime_sequence

DRIVERS = ('controller', 'mcp')
STATES = ('pending', 'sent', 'rejected', 'unknown')

class DriverError(ValueError):
    def __init__(self, message, *, status=400, code='invalid_request', **extra):
        super().__init__(message)
        self.status, self.code, self.extra = status, code, extra


class DriverOwners:
    def __init__(self, access, *, clock=time.time):
        self.access, self.clock = access, clock
        with access.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS driver_owners(
                    group_id TEXT PRIMARY KEY, driver TEXT NOT NULL, generation INTEGER NOT NULL,
                    control_revision INTEGER NOT NULL, updated REAL NOT NULL,
                    updated_by TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS driver_actions(
                    action_id TEXT PRIMARY KEY, group_id TEXT NOT NULL, driver TEXT NOT NULL,
                    generation INTEGER NOT NULL, status TEXT NOT NULL,
                    control_revision INTEGER NOT NULL DEFAULT 0, permit TEXT NOT NULL DEFAULT '',
                    receipt TEXT NOT NULL DEFAULT '',
                    message_key TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
                    created REAL NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS driver_actions_group ON driver_actions(group_id,generation);
            ''')
            columns = {row[1] for row in db.execute('PRAGMA table_info(driver_actions)')}
            for name, definition in (('control_revision', 'INTEGER NOT NULL DEFAULT 0'),
                                     ('permit', "TEXT NOT NULL DEFAULT ''"),
                                     ('receipt', "TEXT NOT NULL DEFAULT ''")):
                if name not in columns:
                    db.execute(f'ALTER TABLE driver_actions ADD COLUMN {name} {definition}')

    # ---- helpers -------------------------------------------------------
    @staticmethod
    def _group(group_id):
        group_id = str(group_id or '').strip()
        if not group_id or len(group_id) > 64 or any(c in group_id for c in '/\\ '):
            raise DriverError('请提供有效的群标识。')
        return group_id

    @staticmethod
    def _revision(control):
        if control is None:
            return None
        value = control.get('revision', 0) if isinstance(control, dict) else getattr(control, 'revision', 0)
        if callable(value):
            value = value()
        return int(value or 0)

    @staticmethod
    def _emergency(control):
        if control is None:
            return False
        value = control.get('emergency') if isinstance(control, dict) else getattr(control, 'emergency', False)
        if callable(value):
            value = value()
        return bool(value)

    def owner(self, group_id):
        group_id = self._group(group_id)
        with self.access.connect() as db:
            row = db.execute('SELECT * FROM driver_owners WHERE group_id=?', (group_id,)).fetchone()
        return dict(row) if row else None

    def groups(self):
        with self.access.connect() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM driver_owners ORDER BY updated DESC')]
        return dict(groups=[dict(group_id=row['group_id'], driver=row['driver'],
                                 generation=row['generation'],
                                 control_revision=row['control_revision'],
                                 updated=row['updated']) for row in rows], total=len(rows),
                    legacy_unmanaged=True,
                    note='未登记的群沿用现状，两个既有驱动不受本模块限制。')

    @_runtime_sequence()
    def claim(self, group_id, body, *, control=None):
        group_id = self._group(group_id)
        if not isinstance(body, dict) or body.get('confirm') is not True:
            raise DriverError('切换驱动需要 confirm=true。')
        driver = body.get('driver')
        if driver not in DRIVERS:
            raise DriverError('driver 只能是 controller 或 mcp。')
        if body.get('stop_old') is not True:
            raise DriverError('必须同时停止旧驱动，避免同群双发。', status=409, code='stop_old_required')
        now = self.clock()
        revision = self._revision(control) or 0
        with self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM driver_owners WHERE group_id=?', (group_id,)).fetchone()
            generation = (int(row['generation']) + 1) if row else 1
            db.execute('''INSERT INTO driver_owners(group_id,driver,generation,control_revision,updated,updated_by)
                          VALUES(?,?,?,?,?,?) ON CONFLICT(group_id) DO UPDATE SET driver=excluded.driver,
                          generation=excluded.generation,control_revision=excluded.control_revision,
                          updated=excluded.updated,updated_by=excluded.updated_by''',
                       (group_id, driver, generation, revision, now, str(body.get('operator') or '')[:64]))
            stopped = db.execute("UPDATE driver_actions SET status='rejected',reason='driver_switched',updated=? "
                                 "WHERE group_id=? AND status='pending' AND generation<?",
                                 (now, group_id, generation)).rowcount
        return dict(group_id=group_id, driver=driver, generation=generation,
                    control_revision=revision, stopped_actions=stopped,
                    note='旧代次的在途动作已拒绝；新的发送需带此代次。')

    def check(self, group_id, driver, generation, control=None):
        group_id = self._group(group_id)
        with self.access.connect() as db:
            row = db.execute('SELECT * FROM driver_owners WHERE group_id=?', (group_id,)).fetchone()
        if not row:
            return dict(allowed=True, reason='unmanaged', generation=None)
        if driver not in DRIVERS or driver != row['driver']:
            return dict(allowed=False, reason='driver_switched', generation=row['generation'])
        if type(generation) is not int or generation != row['generation']:
            return dict(allowed=False, reason='stale_generation', generation=row['generation'])
        if self._emergency(control):
            return dict(allowed=False, reason='emergency_stop', generation=row['generation'])
        revision = self._revision(control)
        if revision is not None and revision != row['control_revision']:
            return dict(allowed=False, reason='stop_changed', generation=row['generation'])
        return dict(allowed=True, reason='ok', generation=row['generation'])

    def begin_action(self, body):
        if not isinstance(body, dict):
            raise DriverError('请求体必须是 JSON 对象。')
        action_id = str(body.get('action_id') or '').strip()
        if not action_id or len(action_id) > 80:
            raise DriverError('action_id 无效。')
        group_id = self._group(body.get('group_id'))
        driver = body.get('driver')
        generation = body.get('generation')
        message_key = str(body.get('message_key') or '')[:120]
        permit = str(body.get('permit') or '')[:120]
        control = body.get('control')
        revision = self._revision(control) or 0
        now = self.clock()
        with self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM driver_actions WHERE action_id=?', (action_id,)).fetchone()
            if old:
                if old['status'] == 'pending':
                    return dict(action_id=action_id, replayed=True, status='pending', allowed=True,
                                send_allowed=False, reason=old['reason'] or 'replayed',
                                note='同一动作编号只处理一次；重放不再发送，须先用 check_action 复查。')
                return dict(action_id=action_id, replayed=True, status=old['status'], allowed=False,
                            send_allowed=False, reason=old['status'],
                            note='动作已结束；重放不再发送。')
            verdict = self.check(group_id, driver, generation, control)
            status = 'pending' if verdict['allowed'] else 'rejected'
            db.execute('''INSERT INTO driver_actions(action_id,group_id,driver,generation,status,
                          control_revision,permit,receipt,message_key,reason,created,updated)
                          VALUES(?,?,?,?,?,?,?,'',?,?,?,?)''',
                       (action_id, group_id, str(driver)[:32],
                        int(generation) if type(generation) is int else 0,
                        status, revision, permit, message_key,
                        '' if verdict['allowed'] else verdict['reason'], now, now))
        return dict(action_id=action_id, replayed=False, status=status,
                    allowed=verdict['allowed'], send_allowed=verdict['allowed'],
                    reason=verdict['reason'], control_revision=revision,
                    note='已登记动作身份；发送前仍需 check_action、网关复查与停止检查。')

    def check_action(self, action_id, control=None):
        """Last check before the physical handoff; replay never sends again."""
        action_id = str(action_id or '').strip()
        with self.access.connect() as db:
            row = db.execute('SELECT * FROM driver_actions WHERE action_id=?', (action_id,)).fetchone()
        if not row:
            return dict(allowed=False, reason='not_found', action_id=action_id,
                        status=None, send_allowed=False)
        if row['status'] != 'pending':
            return dict(allowed=False, reason=row['status'], action_id=action_id,
                        status=row['status'], send_allowed=False)
        if self._emergency(control):
            return dict(allowed=False, reason='emergency_stop', action_id=action_id,
                        status='pending', send_allowed=False)
        revision = self._revision(control)
        if revision is not None and int(row['control_revision']) and revision != int(row['control_revision']):
            return dict(allowed=False, reason='stop_changed', action_id=action_id,
                        status='pending', send_allowed=False)
        verdict = self.check(row['group_id'], row['driver'], int(row['generation']), control)
        if not verdict['allowed']:
            return dict(allowed=False, reason=verdict['reason'], action_id=action_id,
                        status='pending', send_allowed=False)
        return dict(allowed=True, reason='ok', action_id=action_id, status='pending',
                    generation=verdict['generation'], send_allowed=True,
                    note='仍在本代次和控制修订内；可以交给传输一次。')

    def complete_action(self, action_id, body):
        status = (body or {}).get('status')
        if status not in ('sent', 'rejected', 'unknown'):
            raise DriverError('status 只能是 sent、rejected 或 unknown。')
        action_id = str(action_id or '').strip()
        receipt = (body or {}).get('receipt')
        if isinstance(receipt, dict):
            receipt = str(receipt.get('message_id') or '')[:120]
        else:
            receipt = str(receipt or '')[:120]
        now = self.clock()
        with self.access.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM driver_actions WHERE action_id=?', (action_id,)).fetchone()
            if not row:
                raise DriverError('动作不存在。', status=404, code='not_found')
            if row['status'] in ('sent', 'rejected', 'unknown'):
                return dict(action_id=action_id, status=row['status'], replayed=True,
                            send_allowed=False, retry_allowed=False,
                            note='已结束的动作不重复改变状态。')
            db.execute('UPDATE driver_actions SET status=?,receipt=?,updated=? WHERE action_id=?',
                       (status, receipt, now, action_id))
        return dict(action_id=action_id, status=status, replayed=False, send_allowed=False,
                    retry_allowed=False,
                    note='已记录最终状态；sent/unknown 都不再经同一动作编号发送。')
