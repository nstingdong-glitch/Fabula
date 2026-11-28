"""Persisted calendar boundaries; a timezone transition never issues a second day."""
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

def zone(name):
    if not isinstance(name,str) or not name:raise ValueError('请输入有效的 IANA 时区，例如 Asia/Tokyo。')
    if name.startswith('UTC') and len(name)==9 and name[3] in '+-' and name[6]==':':
        if not name[4:6].isdigit() or not name[7:9].isdigit() or int(name[7:9])>59:raise ValueError('无效的时区偏移。')
        minutes=int(name[4:6])*60+int(name[7:9])
        if minutes>14*60:raise ValueError('时区偏移超出范围。')
        return timezone(timedelta(minutes=minutes if name[3]=='+' else -minutes))
    try:return ZoneInfo(name)
    except (ZoneInfoNotFoundError,ValueError,TypeError):raise ValueError('请输入有效的 IANA 时区，例如 Asia/Tokyo。') from None

def system_timezone():
    name=os.environ.get('TZ','')
    if name:
        try:zone(name);return name
        except ValueError:pass
    if os.name=='nt':
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,r'SYSTEM\CurrentControlSet\Control\TimeZoneInformation') as key:
                name=winreg.QueryValueEx(key,'TimeZoneKeyName')[0]
            mapped={'Tokyo Standard Time':'Asia/Tokyo','China Standard Time':'Asia/Shanghai','UTC':'UTC',
                    'Pacific Standard Time':'America/Los_Angeles','Eastern Standard Time':'America/New_York',
                    'GMT Standard Time':'Europe/London','W. Europe Standard Time':'Europe/Berlin'}
            if name in mapped:return mapped[name]
        except OSError:pass
    offset=datetime.now().astimezone().strftime('%z')
    return 'UTC'+offset[:3]+':'+offset[3:]

def natural_window(now,name):
    value=datetime.fromtimestamp(float(now),zone(name))
    start=value.replace(hour=0,minute=0,second=0,microsecond=0)
    return start.timestamp(),(start+timedelta(days=1)).timestamp()

def ensure(db,now,old_timezone,existed):
    db.execute('CREATE TABLE IF NOT EXISTS budget_calendar(id INTEGER PRIMARY KEY CHECK(id=1),timezone TEXT NOT NULL,old_start REAL NOT NULL,transition_end REAL NOT NULL)')
    if db.execute('SELECT 1 FROM budget_calendar WHERE id=1').fetchone():return
    name=system_timezone();zone(name)
    start,end=natural_window(now,old_timezone) if existed else (0,0)
    # Finish the already issued legacy day first. The first new day is shortened
    # to start at transition_end, so neither usage nor topups get a free reset.
    if old_timezone==name:start=end=0
    db.execute('INSERT INTO budget_calendar VALUES(1,?,?,?)',(name,start,end))
    db.execute('UPDATE budget_policy SET timezone=? WHERE id=1',(name,))

def window(db,now):
    row=db.execute('SELECT timezone,old_start,transition_end FROM budget_calendar WHERE id=1').fetchone()
    if row[2] and now<row[2]:return row[1],row[2]
    start,end=natural_window(now,row[0])
    return max(start,row[2]) if row[2] and start<row[2]<end else start,end

def change(db,now,name):
    zone(name)
    current=db.execute('SELECT timezone FROM budget_calendar WHERE id=1').fetchone()[0]
    if current==name:return
    start,end=window(db,now)
    db.execute('UPDATE budget_calendar SET timezone=?,old_start=?,transition_end=? WHERE id=1',(name,start,end))
