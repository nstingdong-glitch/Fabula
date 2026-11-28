"""Real-world weather synchronization and caching for the Little World stage.

Uses Open-Meteo (no API key required) with built-in major city coordinates,
local SQLite caching, bounded timeouts, and safe offline fallback.
"""
import math
import threading
import time
from datetime import datetime

import httpx

from .life_schedule import TZ_SHANGHAI

OPEN_METEO_FORECAST_URL = 'https://api.open-meteo.com/v1/forecast'
OPEN_METEO_GEO_URL = 'https://geocoding-api.open-meteo.com/v1/search'

DEFAULT_CITY = '北京'
DEFAULT_LAT = 39.9042
DEFAULT_LON = 116.4074
DEFAULT_REFRESH_MINUTES = 30
FAIL_RETRY_SECONDS = 300
REQUEST_TIMEOUT = 6.0
CONNECT_TIMEOUT = 3.0

BUILTIN_CITIES = {
    '北京': (39.9042, 116.4074, '北京'),
    'beijing': (39.9042, 116.4074, '北京'),
    '上海': (31.2304, 121.4737, '上海'),
    'shanghai': (31.2304, 121.4737, '上海'),
    '广州': (23.1291, 113.2644, '广州'),
    'guangzhou': (23.1291, 113.2644, '广州'),
    '深圳': (22.5431, 114.0579, '深圳'),
    'shenzhen': (22.5431, 114.0579, '深圳'),
    '杭州': (30.2741, 120.1551, '杭州'),
    'hangzhou': (30.2741, 120.1551, '杭州'),
    '成都': (30.5728, 104.0668, '成都'),
    'chengdu': (30.5728, 104.0668, '成都'),
    '重庆': (29.5630, 106.5516, '重庆'),
    'chongqing': (29.5630, 106.5516, '重庆'),
    '武汉': (30.5928, 114.3055, '武汉'),
    '南京': (32.0603, 118.7969, '南京'),
    '西安': (34.3416, 108.9398, '西安'),
    '苏州': (31.2989, 120.5853, '苏州'),
    '天津': (39.3434, 117.3616, '天津'),
    '长沙': (28.2282, 112.9388, '长沙'),
    '青岛': (36.0671, 120.3826, '青岛'),
    '厦门': (24.4798, 118.0894, '厦门'),
    '哈尔滨': (45.8038, 126.5350, '哈尔滨'),
    '沈阳': (41.8057, 123.4315, '沈阳'),
    '香港': (22.3193, 114.1694, '香港'),
    '台北': (25.0330, 121.5654, '台北'),
    '东京': (35.6762, 139.6503, '东京'),
    'tokyo': (35.6762, 139.6503, '东京'),
    '首尔': (37.5665, 126.9780, '首尔'),
    '新加坡': (1.3521, 103.8198, '新加坡'),
    '伦敦': (51.5072, -0.1276, '伦敦'),
    '纽约': (40.7128, -74.0060, '纽约'),
}

_CREATE_SQL = '''
CREATE TABLE IF NOT EXISTS world_weather_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL DEFAULT 1,
    city_name TEXT NOT NULL DEFAULT '北京',
    latitude REAL NOT NULL DEFAULT 39.9042,
    longitude REAL NOT NULL DEFAULT 116.4074,
    refresh_minutes INTEGER NOT NULL DEFAULT 30,
    updated_at REAL NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO world_weather_config(id) VALUES (1);
CREATE TABLE IF NOT EXISTS world_weather_cache (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    city_name TEXT NOT NULL DEFAULT '北京',
    latitude REAL NOT NULL DEFAULT 39.9042,
    longitude REAL NOT NULL DEFAULT 116.4074,
    wmo_code INTEGER NOT NULL DEFAULT 0,
    condition TEXT NOT NULL DEFAULT 'sunny',
    condition_label TEXT NOT NULL DEFAULT '晴朗',
    temperature_c REAL,
    apparent_c REAL,
    humidity INTEGER,
    wind_kmh REAL,
    is_day INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'default',
    fetched_at REAL NOT NULL DEFAULT 0,
    last_attempt_at REAL NOT NULL DEFAULT 0,
    error_note TEXT NOT NULL DEFAULT ''
);
INSERT OR IGNORE INTO world_weather_cache(id) VALUES (1);
'''


class WeatherError(ValueError):
    def __init__(self, code, message, *, status=400):
        super().__init__(message)
        self.code, self.status = code, status


def initialize(db):
    """Create the world weather configuration and cache tables."""
    db.executescript(_CREATE_SQL)


def map_wmo_weather(code):
    """Map WMO weather code to normalized frontend condition and Chinese label."""
    try:
        num = int(code)
    except (TypeError, ValueError):
        return 'sunny', '晴朗'
    if num == 0:
        return 'sunny', '晴朗'
    if num in (1, 2):
        return 'partly_cloudy', '多云'
    if num == 3:
        return 'cloudy', '阴天'
    if num in (45, 48):
        return 'foggy', '有雾'
    if num in (51, 53, 55, 56, 57):
        return 'rainy', '毛毛雨'
    if num in (61, 63, 80, 81):
        return 'rainy', '小到中雨'
    if num in (65, 66, 67, 82):
        return 'rainy', '大雨'
    if num in (71, 73, 75, 77, 85, 86):
        return 'snowy', '降雪'
    if num in (95, 96, 99):
        return 'stormy', '雷雨'
    return 'partly_cloudy', '多云'


GODOT_WEATHER_MAP = {
    'sunny': 'sunny',
    'clear': 'sunny',
    'partly_cloudy': 'partly_cloudy',
    'cloudy': 'cloudy',
    'foggy': 'cloudy',
    'rainy': 'rain',
    'rain': 'rain',
    'snowy': 'snow',
    'snow': 'snow',
    'stormy': 'storm',
    'storm': 'storm',
}


def godot_weather_condition(condition):
    """Map backend weather condition to canonical Godot weather value."""
    key = str(condition or '').strip().lower()
    return GODOT_WEATHER_MAP.get(key, key or 'sunny')


def _clean_city(value):
    text = ''.join(ch for ch in str(value or '').strip() if ch.isprintable() and ch not in '\r\n\t')
    return text[:40]


def _finite(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


class WorldWeather:
    """Real-world weather manager backed by Open-Meteo and SQLite cache."""

    def __init__(self, store, *, clock=time.time, fetcher=None, allow_background=True):
        self.store = store
        self.clock = clock
        self._fetcher = fetcher
        self._allow_background = bool(allow_background)
        self._bg_lock = threading.Lock()
        self._bg_thread = None

    def settings(self):
        with self.store.connect() as db:
            row = db.execute('SELECT * FROM world_weather_config WHERE id=1').fetchone()
        if row is None:
            return dict(enabled=True, city_name=DEFAULT_CITY, latitude=DEFAULT_LAT,
                        longitude=DEFAULT_LON, refresh_minutes=DEFAULT_REFRESH_MINUTES)
        return dict(enabled=bool(row['enabled']),
                    city_name=row['city_name'] or DEFAULT_CITY,
                    latitude=float(row['latitude']),
                    longitude=float(row['longitude']),
                    refresh_minutes=max(10, min(120, int(row['refresh_minutes'] or DEFAULT_REFRESH_MINUTES))))

    def save_settings(self, payload):
        if not isinstance(payload, dict):
            raise WeatherError('invalid_request', '天气配置必须是 JSON 对象。')
        allowed = {'enabled', 'city_name', 'refresh_now'}
        if set(payload) - allowed:
            raise WeatherError('invalid_request', '天气配置包含未知字段。')
        current = self.settings()
        enabled = payload.get('enabled', current['enabled'])
        if type(enabled) is not bool:
            raise WeatherError('invalid_request', '天气同步开关必须是布尔值。')

        city_name = current['city_name']
        lat, lon = current['latitude'], current['longitude']
        city_changed = False
        if 'city_name' in payload:
            requested = _clean_city(payload['city_name'])
            if not requested:
                raise WeatherError('invalid_city', '城市名不能为空。')
            if requested != city_name:
                city_changed = True
                lat, lon, city_name = self._resolve_city(requested)

        now = float(self.clock())
        with self.store.connect() as db:
            db.execute('UPDATE world_weather_config SET enabled=?,city_name=?,latitude=?,'
                       'longitude=?,updated_at=? WHERE id=1',
                       (1 if enabled else 0, city_name, float(lat), float(lon), now))
            if city_changed:
                db.execute("UPDATE world_weather_cache SET city_name=?,latitude=?,longitude=?,"
                           "fetched_at=0,last_attempt_at=0,error_note='' WHERE id=1",
                           (city_name, float(lat), float(lon)))
        refresh_now = payload.get('refresh_now')
        if refresh_now is not None and type(refresh_now) is not bool:
            raise WeatherError('invalid_request', 'refresh_now 必须是布尔值。')
        if (refresh_now is True or city_changed) and enabled:
            return self.refresh(force=True)
        return self.snapshot(trigger_refresh=False)

    def _resolve_city(self, query):
        norm = query.strip().rstrip('市区县')
        for key in (query.lower(), norm.lower()):
            if key in BUILTIN_CITIES:
                lat, lon, canonical = BUILTIN_CITIES[key]
                return lat, lon, canonical
        if self._fetcher is not None:
            data = self._fetcher('geo', dict(name=query))
        else:
            data = self._http_get_json(OPEN_METEO_GEO_URL, dict(
                name=query, count=1, language='zh', format='json'))
        results = (data or {}).get('results') or []
        if not results:
            raise WeatherError('city_not_found', f'暂时没有找到城市“{query}”，请尝试常见城市名。')
        first = results[0]
        lat = _finite(first.get('latitude'))
        lon = _finite(first.get('longitude'))
        if lat is None or lon is None:
            raise WeatherError('city_not_found', f'城市“{query}”坐标无效。')
        return lat, lon, _clean_city(first.get('name') or query) or query

    @staticmethod
    def _http_get_json(url, params):
        client = httpx.Client(timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=CONNECT_TIMEOUT),
                              follow_redirects=False, trust_env=False)
        try:
            response = client.get(url, params=params)
            response.raise_for_status()
            return response.json()
        finally:
            client.close()

    def _fetch_live(self, lat, lon, city_name):
        if self._fetcher is not None:
            body = self._fetcher('forecast', dict(latitude=lat, longitude=lon, city_name=city_name))
        else:
            body = self._http_get_json(OPEN_METEO_FORECAST_URL, dict(
                latitude=f'{float(lat):.4f}',
                longitude=f'{float(lon):.4f}',
                current='temperature_2m,relative_humidity_2m,apparent_temperature,is_day,weather_code,wind_speed_10m',
                timezone='Asia/Shanghai',
            ))
        cur = (body or {}).get('current') if isinstance(body, dict) else None
        if not isinstance(cur, dict):
            raise WeatherError('weather_upstream_invalid', '天气服务返回格式无效。', status=502)
        wmo = int(cur.get('weather_code') or 0)
        condition, label = map_wmo_weather(wmo)
        temp = _finite(cur.get('temperature_2m'))
        apparent = _finite(cur.get('apparent_temperature'))
        hum_val = _finite(cur.get('relative_humidity_2m'))
        humidity = int(round(hum_val)) if hum_val is not None else None
        wind = _finite(cur.get('wind_speed_10m'))
        is_day = bool(int(cur.get('is_day') if cur.get('is_day') is not None else 1))
        return dict(wmo_code=wmo, condition=condition, condition_label=label,
                    temperature_c=round(temp, 1) if temp is not None else None,
                    apparent_c=round(apparent, 1) if apparent is not None else None,
                    humidity=humidity,
                    wind_kmh=round(wind, 1) if wind is not None else None,
                    is_day=is_day, source='open-meteo')

    def refresh(self, *, force=False):
        cfg = self.settings()
        now = float(self.clock())
        if not cfg['enabled']:
            return self.snapshot(trigger_refresh=False)
        with self.store.connect() as db:
            cache = db.execute('SELECT * FROM world_weather_cache WHERE id=1').fetchone()
        stale_sec = cfg['refresh_minutes'] * 60
        if (not force and cache and float(cache['fetched_at'] or 0) > 0
                and now - float(cache['fetched_at']) < stale_sec
                and cache['city_name'] == cfg['city_name']):
            return self._project(cfg, dict(cache), now)
        if not force and cache and now - float(cache['last_attempt_at'] or 0) < FAIL_RETRY_SECONDS:
            return self._project(cfg, dict(cache), now)

        try:
            data = self._fetch_live(cfg['latitude'], cfg['longitude'], cfg['city_name'])
            with self.store.connect() as db:
                db.execute(
                    'UPDATE world_weather_cache SET city_name=?,latitude=?,longitude=?,'
                    'wmo_code=?,condition=?,condition_label=?,temperature_c=?,apparent_c=?,'
                    'humidity=?,wind_kmh=?,is_day=?,source=?,fetched_at=?,last_attempt_at=?,'
                    "error_note='' WHERE id=1",
                    (cfg['city_name'], cfg['latitude'], cfg['longitude'],
                     data['wmo_code'], data['condition'], data['condition_label'],
                     data['temperature_c'], data['apparent_c'], data['humidity'],
                     data['wind_kmh'], 1 if data['is_day'] else 0, data['source'], now, now))
        except (httpx.HTTPError, WeatherError, ValueError, TypeError, OSError) as exc:
            err = str(exc)[:120] or '天气服务暂时不可用'
            with self.store.connect() as db:
                db.execute('UPDATE world_weather_cache SET last_attempt_at=?,error_note=? WHERE id=1',
                           (now, err))
        return self.snapshot(trigger_refresh=False)

    def _maybe_start_background(self, cfg, cache, now):
        if not self._allow_background or not cfg['enabled']:
            return False
        fetched_at = float((cache or {}).get('fetched_at') or 0)
        attempted_at = float((cache or {}).get('last_attempt_at') or 0)
        city_match = (cache or {}).get('city_name') == cfg['city_name']
        fresh = city_match and fetched_at > 0 and (now - fetched_at) < cfg['refresh_minutes'] * 60
        if fresh or (attempted_at > 0 and (now - attempted_at) < FAIL_RETRY_SECONDS):
            return False
        with self._bg_lock:
            if self._bg_thread is not None and self._bg_thread.is_alive():
                return False
            t = threading.Thread(target=self._bg_worker, name='world-weather', daemon=True)
            self._bg_thread = t
            t.start()
        return True

    def _bg_worker(self):
        try:
            self.refresh(force=False)
        except Exception:
            pass

    def _project(self, cfg, cache, now):
        fetched_at = float(cache.get('fetched_at') or 0)
        city_match = cache.get('city_name') == cfg['city_name']
        stale = (not city_match) or fetched_at <= 0 or (now - fetched_at) >= cfg['refresh_minutes'] * 60
        local = datetime.fromtimestamp(now, TZ_SHANGHAI)
        is_day_clock = 6 <= local.hour < 18
        condition = cache.get('condition') or 'sunny'
        label = cache.get('condition_label') or '晴朗'
        if not fetched_at:
            label = '晴朗（离线默认）' if cfg['enabled'] else '已关闭同步'
        return dict(
            enabled=cfg['enabled'],
            city_name=cfg['city_name'],
            latitude=cfg['latitude'],
            longitude=cfg['longitude'],
            refresh_minutes=cfg['refresh_minutes'],
            condition=condition,
            condition_label=label,
            temperature_c=cache.get('temperature_c'),
            apparent_c=cache.get('apparent_c'),
            humidity=cache.get('humidity'),
            wind_kmh=cache.get('wind_kmh'),
            is_day=bool(cache['is_day']) if fetched_at else is_day_clock,
            source=cache.get('source') or 'default',
            fetched_at=fetched_at,
            stale=bool(stale),
            error=str(cache.get('error_note') or '') if cfg['enabled'] else '',
        )

    def snapshot(self, *, trigger_refresh=True):
        now = float(self.clock())
        cfg = self.settings()
        with self.store.connect() as db:
            row = db.execute('SELECT * FROM world_weather_cache WHERE id=1').fetchone()
        cache = dict(row) if row is not None else dict(
            city_name=cfg['city_name'], wmo_code=0, condition='sunny',
            condition_label='晴朗', fetched_at=0.0, last_attempt_at=0.0,
            is_day=1, source='default', error_note='')
        if trigger_refresh:
            self._maybe_start_background(cfg, cache, now)
        return self._project(cfg, cache, now)

    @staticmethod
    def describe_brief(snap):
        if not snap or not snap.get('enabled'):
            return ''
        city = snap.get('city_name') or DEFAULT_CITY
        label = snap.get('condition_label') or '晴朗'
        temp = snap.get('temperature_c')
        if temp is not None:
            return f'外面{city}{label}{round(float(temp)):d}℃'
        if float(snap.get('fetched_at') or 0) > 0:
            return f'外面{city}{label}'
        return ''
