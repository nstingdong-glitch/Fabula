"""Read-only comparison of an upgrade backup with the live installation.

The upgrade tool never merges two data directories. This report applies the
non-regression rules for state that must survive an upgrade or a manual
restore: emergency stop, revoked grants, budget ledger, UNKNOWN dispatch and
notice claims. It only reads both databases and never writes, merges or copies
user data.
"""
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

SCHEMA = 1
RULES = {
    'emergency': '急停取双方锁存状态，任一方为开启时合并结果仍为开启，不自动解除。',
    'grants': '撤权不可撤销；同一授权取较高 revision 且 revoked 取或；备份独有授权不自动加入。',
    'budget': '当前账本为准；备份仅作历史，不清空、不重算、不重复计费。',
    'dispatch': '当前派发为准；UNKNOWN 不自动重试；备份终态只作历史。',
    'notices': '当前通知领取为准；备份中的 pending/unknown 不得重新领取。',
    'user_data': '不自动用旧备份覆盖当前数据；恢复前须人工核对。',
}
MCP_TABLES = ('runtime_control', 'grants', 'budget_policy', 'budget_topups',
              'budget_reservations', 'dispatch_permits')
REQUIRED = {
    'runtime_control': {'id','emergency','revision'},
    'grants': {'id','revision','revoked'},
    'budget_policy': {'id','daily_tokens','revision'},
    'budget_topups': {'idempotency_key','window_start','amount_tokens'},
    'budget_reservations': {'id','source','window_start','state','committed_tokens'},
    'dispatch_permits': {'id','state'},
    'meta': {'key','value'},
    'automatic_notices': {'day','purpose','scope','state'},
}


def digest(path):
    path = Path(path)
    if not path.is_file():
        return ''
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _connect(path):
    path = Path(path)
    if not path.is_file():
        return None
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=1')
    return db


def _rows(db, table, wanted):
    if db is None:
        return []
    try:
        columns = {row['name'] for row in db.execute(f'PRAGMA table_info("{table}")')}
    except sqlite3.Error:
        raise ValueError('安全状态表结构无法读取，不能判定核对通过。') from None
    if not REQUIRED.get(table, set(wanted)).issubset(columns):
        raise ValueError('安全状态表或必要字段缺失，不能判定核对通过。')
    names = [name for name in wanted if name in columns]
    if not names:
        return []
    try:
        return [dict(row) for row in db.execute(
            'SELECT ' + ','.join('"' + name + '"' for name in names) + f' FROM "{table}"')]
    except sqlite3.Error:
        raise ValueError('安全状态记录无法读取，不能判定核对通过。') from None


def _mcp(path):
    db = _connect(path)
    try:
        result = dict(
            runtime_control=_rows(db, 'runtime_control',
                                  ('id', 'emergency', 'emergency_pending', 'emergency_reason',
                                   'emergency_by', 'emergency_since', 'revision', 'updated')),
            grants=_rows(db, 'grants', ('id', 'revision', 'revoked', 'created')),
            budget_policy=_rows(db, 'budget_policy',
                                ('id', 'daily_tokens', 'timezone', 'auto_topup', 'revision', 'updated_at')),
            budget_topups=_rows(db, 'budget_topups',
                                ('idempotency_key', 'window_start', 'amount_tokens', 'created')),
            budget_reservations=_rows(db, 'budget_reservations',
                                      ('id', 'source', 'task_id', 'call_id', 'window_start',
                                       'state', 'committed_tokens', 'updated')),
            dispatch_permits=_rows(db, 'dispatch_permits',
                                   ('id', 'state', 'action', 'cancel_requested', 'receipt_at')),
        )
        control = result['runtime_control']
        if len(control) != 1 or control[0].get('emergency') not in (0, 1):
            raise ValueError('急停状态缺失或无效，不能判定核对通过。')
        if len(result['budget_policy']) != 1:
            raise ValueError('预算策略缺失或不唯一，不能判定核对通过。')
        return result
    finally:
        if db is not None:
            db.close()


def _controller(path):
    db = _connect(path)
    try:
        return dict(
            meta={row['key']: row['value'] for row in _rows(
                db, 'meta', ('key', 'value'))},
            notices=_rows(db, 'automatic_notices',
                          ('day', 'purpose', 'scope', 'state', 'updated')),
        )
    finally:
        if db is not None:
            db.close()


def _int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _state_rows(rows):
    return {str(row.get('id')): row for row in rows if row.get('id') is not None}


def _compare_mcp(current, backup):
    findings = []
    result = {}
    cur = current.get('runtime_control') or [{}]
    bak = backup.get('runtime_control') or [{}]
    current_stop = _int(cur[0].get('emergency')) or _int(cur[0].get('emergency_pending'))
    backup_stop = _int(bak[0].get('emergency')) or _int(bak[0].get('emergency_pending'))
    result['emergency'] = dict(current=bool(current_stop), backup=bool(backup_stop),
                                merged=bool(current_stop or backup_stop),
                                never_clear=True,
                                action='latched_from_backup' if backup_stop and not current_stop
                                else 'keep_current')
    if backup_stop and not current_stop:
        findings.append(dict(id='emergency', kind='backup_latches_stop', action='manual_review',
                             detail='备份处于急停，当前未急停；不得自动解除，合并结果应为开启。'))

    current_grants, backup_grants = _state_rows(current.get('grants')), _state_rows(backup.get('grants'))
    grant_result = {}
    for gid in sorted(set(current_grants) | set(backup_grants)):
        before, after = current_grants.get(gid), backup_grants.get(gid)
        if before is None:
            grant_result[gid] = dict(current=None, backup=dict(after), action='manual_review')
            findings.append(dict(id='grant:' + gid, kind='backup_only_grant',
                                 action='manual_review',
                                 detail='备份含当前不存在的授权；不得自动恢复旧凭据。'))
            continue
        merged_revoked = bool(_int(before.get('revoked'))
                              or (_int(after.get('revoked')) if after else 0))
        merged_revision = max(_int(before.get('revision')),
                              _int(after.get('revision')) if after else 0)
        grant_result[gid] = dict(current=dict(before), backup=dict(after) if after else None,
                                 merged=dict(revision=merged_revision, revoked=merged_revoked),
                                 action='keep_current')
        if _int(before.get('revoked')) == 0 and after and _int(after.get('revoked')):
            findings.append(dict(id='grant:' + gid, kind='revocation_regression',
                                 action='manual_review',
                                 detail='备份已撤权而当前未撤权；恢复时不得复活该授权。'))
        if after and _int(after.get('revision')) > _int(before.get('revision')):
            findings.append(dict(id='grant:' + gid, kind='backup_newer_revision',
                                 action='manual_review', detail='备份授权 revision 更高，需人工核对。'))
    result['grants'] = grant_result

    cur_policy = (current.get('budget_policy') or [{}])[0]
    bak_policy = (backup.get('budget_policy') or [{}])[0]
    result['budget_policy'] = dict(current=dict(cur_policy), backup=dict(bak_policy),
                                   action='keep_current')
    if _int(bak_policy.get('revision')) > _int(cur_policy.get('revision')):
        findings.append(dict(id='budget_policy', kind='backup_newer_policy',
                             action='manual_review', detail='备份预算策略 revision 更高，需人工核对。'))

    cur_res = _state_rows(current.get('budget_reservations'))
    bak_res = _state_rows(backup.get('budget_reservations'))
    reservation_result = {}
    for rid in sorted(set(cur_res) | set(bak_res)):
        before, after = cur_res.get(rid), bak_res.get(rid)
        if before is None:
            reservation_result[rid] = dict(backup=dict(after), historical_only=True)
            findings.append(dict(id='reservation:' + rid, kind='backup_only_reservation',
                                 action='manual_review',
                                 detail='备份预留不在当前账本；不得自动补记或改变已结算金额。'))
            continue
        reservation_result[rid] = dict(current=dict(before), backup=dict(after) if after else None,
                                        action='keep_current')
        if after and (_int(after.get('committed_tokens')) != _int(before.get('committed_tokens'))
                      or str(after.get('state', '')) != str(before.get('state', ''))):
            findings.append(dict(id='reservation:' + rid, kind='ledger_conflict',
                                 action='manual_review',
                                 detail='同一预留状态或已结算 token 不同；不得覆盖当前账本。'))
    result['budget_reservations'] = reservation_result

    cur_top = {str(row.get('idempotency_key')): row for row in current.get('budget_topups', [])
               if row.get('idempotency_key')}
    bak_top = {str(row.get('idempotency_key')): row for row in backup.get('budget_topups', [])
               if row.get('idempotency_key')}
    topup_result = {}
    for key in sorted(set(cur_top) | set(bak_top)):
        before, after = cur_top.get(key), bak_top.get(key)
        if before is None:
            topup_result[key] = dict(backup=dict(after), historical_only=True)
            findings.append(dict(id='topup:' + key, kind='backup_only_topup', action='manual_review',
                                 detail='备份追加不在当前账本；不得自动重复入账。'))
            continue
        topup_result[key] = dict(current=dict(before), backup=dict(after) if after else None,
                                 action='keep_current')
        if after and _int(after.get('amount_tokens')) != _int(before.get('amount_tokens')):
            findings.append(dict(id='topup:' + key, kind='topup_conflict', action='manual_review',
                                 detail='同一幂等键金额不同；不得覆盖当前追加记录。'))
    result['budget_topups'] = topup_result

    cur_permits = _state_rows(current.get('dispatch_permits'))
    bak_permits = _state_rows(backup.get('dispatch_permits'))
    permit_result = {}
    unknown_current = 0
    for pid in sorted(set(cur_permits) | set(bak_permits)):
        before, after = cur_permits.get(pid), bak_permits.get(pid)
        if before is None:
            permit_result[pid] = dict(backup=dict(after), historical_only=True,
                                      retry_allowed=False)
            findings.append(dict(id='permit:' + pid, kind='backup_only_permit',
                                 action='manual_review',
                                 detail='备份派发不在当前状态；不得据此重发或恢复在途。'))
            continue
        if str(before.get('state')) == 'UNKNOWN':
            unknown_current += 1
        permit_result[pid] = dict(current=dict(before), backup=dict(after) if after else None,
                                  action='keep_current', retry_allowed=False)
        if after and str(after.get('state')) != str(before.get('state')):
            findings.append(dict(id='permit:' + pid, kind='permit_state_conflict',
                                 action='manual_review',
                                 detail='同一派发状态不同；当前状态为准，UNKNOWN 不自动重试。'))
    result['dispatch_permits'] = permit_result
    result['unknown_current'] = unknown_current
    return result, findings


def _compare_controller(current, backup):
    findings = []
    current_meta, backup_meta = current.get('meta') or {}, backup.get('meta') or {}
    result = dict(meta={key: dict(current=current_meta.get(key), backup=backup_meta.get(key),
                                  action='keep_current')
                        for key in sorted(set(current_meta) | set(backup_meta))})
    for key in ('emergency_stop', 'circuit', 'notification_epoch', 'token_notice_day'):
        before, after = current_meta.get(key), backup_meta.get(key)
        if before != after and after not in (None, ''):
            findings.append(dict(id='notice_meta:' + key, kind='backup_meta_conflict',
                                 action='manual_review',
                                 detail='当前通知/停止状态与备份不同；不得用旧值覆盖当前值。'))
    current_notices = {(str(row.get('day')), str(row.get('purpose')), str(row.get('scope'))): row
                       for row in current.get('notices', [])}
    backup_notices = {(str(row.get('day')), str(row.get('purpose')), str(row.get('scope'))): row
                      for row in backup.get('notices', [])}
    result['notices'] = {}
    for key in sorted(set(current_notices) | set(backup_notices)):
        before, after = current_notices.get(key), backup_notices.get(key)
        if before is None:
            result['notices']['|'.join(key)] = dict(backup=dict(after), reclaim_allowed=False)
            findings.append(dict(id='notice:' + '|'.join(key), kind='backup_only_notice',
                                 action='manual_review',
                                 detail='备份通知领取不在当前状态；恢复后不得重新领取。'))
            continue
        result['notices']['|'.join(key)] = dict(current=dict(before),
                                                 backup=dict(after) if after else None,
                                                 action='keep_current', reclaim_allowed=False)
        if after and str(after.get('state')) != str(before.get('state')):
            findings.append(dict(id='notice:' + '|'.join(key), kind='notice_state_conflict',
                                 action='manual_review',
                                 detail='同一通知领取状态不同；当前状态为准，不得重新领取。'))
    return result, findings


def compare(current_root, backup_root, *, controller='', backup_controller=''):
    current_path = Path(current_root) / 'data' / 'mcp-access.sqlite3'
    backup_path = Path(backup_root) / 'userdata' / 'data' / 'mcp-access.sqlite3'
    if bool(controller) != bool(backup_controller):
        raise ValueError('控制器核对必须同时提供当前与备份状态库。')
    if not current_path.is_file():
        raise ValueError('当前安装缺少 data/mcp-access.sqlite3，无法核对。')
    if not backup_path.is_file():
        raise ValueError('备份缺少 userdata/data/mcp-access.sqlite3，无法核对。')
    for configured in (controller, backup_controller):
        if configured and not Path(configured).is_file():
            raise ValueError('指定的控制器状态库缺失，无法核对。')
    current_mcp, backup_mcp = _mcp(current_path), _mcp(backup_path)
    mcp_result, findings = _compare_mcp(current_mcp, backup_mcp)

    controller_result, controller_findings = {}, []
    if controller or backup_controller:
        controller_result, controller_findings = _compare_controller(
            _controller(controller), _controller(backup_controller))
        findings.extend(controller_findings)

    return dict(
        schema=SCHEMA, read_only=True,
        current=str(Path(current_root).resolve()),
        backup=str(Path(backup_root).resolve()),
        digests=dict(current=dict(mcp=digest(current_path),
                                  controller=digest(controller) if controller else ''),
                     backup=dict(mcp=digest(backup_path),
                                 controller=digest(backup_controller) if backup_controller else '')),
        rules=RULES,
        safe_automatic_merge=False,
        requires_manual_review=bool(findings),
        findings=findings,
        mcp=mcp_result,
        controller=controller_result,
        note='本报告只读；不合并、不覆盖、不恢复。个人数据以当前安装为准，旧备份仅作人工核对。',
    )


def main():
    parser = argparse.ArgumentParser(description='只读核对升级备份与当前安装的安全/账本状态。')
    parser.add_argument('--current', required=True, help='当前安装目录（含 data/mcp-access.sqlite3）')
    parser.add_argument('--backup', required=True,
                        help='reports/private/upgrades/... 备份目录（含 userdata/data/mcp-access.sqlite3）')
    parser.add_argument('--controller', default='', help='当前 controller state.sqlite3（可选）')
    parser.add_argument('--backup-controller', default='', help='备份中的 controller state.sqlite3（可选）')
    args = parser.parse_args()
    try:
        result = compare(args.current, args.backup, controller=args.controller,
                         backup_controller=args.backup_controller)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(str(exc), file=__import__('sys').stderr)
        return 1
    return 2 if result['requires_manual_review'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
