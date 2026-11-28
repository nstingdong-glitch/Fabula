"""Review pre-fix growth observations without deleting history.

The default is a dry run. ``--apply`` deactivates only the listed observations,
increments their revision and records an unhelpful review with the reason.
Exchanges, feedback, chats and other memories are never deleted.
"""
import argparse
import sqlite3
import time

REVIEWS = {
    1: '来源失效：引用的交流已不可用，不能继续作为观察依据。',
    2: '与核心人格冲突：把习惯性自嘲当作可继续的表达习惯。',
    3: '与核心人格冲突：把抬杠式的自我说明当作可继续的表达习惯。',
    4: '来源失效：引用的交流已不可用，不能继续作为观察依据。',
    5: '与核心人格冲突：用旁观者口吻点评别人。',
    20: '与核心人格冲突：继续添加动作细节，和“不表演动作”冲突。',
    34: '与核心人格冲突：用自嘲接住角色扮演，和“不习惯性自嘲”冲突。',
    35: '误学：把“让你说话没有人机感的机制”当成对原有自嘲的认可，且与“不习惯性自嘲”冲突。',
}


def main():
    parser = argparse.ArgumentParser(description='复核并停用旧的成长观察')
    parser.add_argument('--db', required=True, help='chats.sqlite3 路径')
    parser.add_argument('--apply', action='store_true', help='实际停用；默认只预览')
    args = parser.parse_args()

    db = sqlite3.connect(args.db, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        rows = {row['id']: dict(row) for row in db.execute(
            'SELECT id,bot,group_id,kind,summary,active,revision FROM growth_insights')}
        for insight_id, reason in REVIEWS.items():
            row = rows.get(insight_id)
            if row is None:
                print(f'#{insight_id} 不存在，跳过')
                continue
            print(f"#{insight_id} active={row['active']} revision={row['revision']} "
                  f"{row['summary'][:60]}")
            print(f'  原因：{reason}')
            if not args.apply or not row['active']:
                continue
            now = time.time()
            db.execute('BEGIN IMMEDIATE')
            changed = db.execute('UPDATE growth_insights SET active=0, revision=revision+1, updated=? '
                                 'WHERE id=? AND active=1', (now, insight_id))
            if changed.rowcount:
                db.execute('INSERT INTO growth_reviews(bot,group_id,exchange_id,insight_id,rating,'
                           'comment,preferred_reply,active,revision,created,updated) '
                           'VALUES(?,?,NULL,?,?,?,?,1,1,?,?)',
                           (row['bot'], row['group_id'], insight_id, 'unhelpful', reason, '', now, now))
            db.commit()
        if not args.apply:
            print('\n预览完成；加 --apply 才会停用并写入复核记录。')
    finally:
        db.close()


if __name__ == '__main__':
    main()
