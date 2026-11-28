"""Bounded video keyframes for the managed group chat.

A QQ video is downloaded only from the same allowlisted QQ media hosts as
images, checked for size/duration, and sampled into a small number of JPEG
frames. The frames enter the existing image source table, so the normal vision
and OCR path can read them. No audio is decoded and no arbitrary URL is opened.
"""
import os
import tempfile

from .media_errors import MediaError, diagnostic
from .mcp_chat_media import download

MAX_VIDEO_BYTES = 16 * 1024 * 1024
MAX_VIDEO_SECONDS = 30.0
MAX_VIDEO_EDGE = 1280
MAX_VIDEO_FRAMES = 2
MAX_FRAME_BYTES = 400 * 1024


def video_ref(data):
    """Keep only bounded remote references, never a local path."""
    result = {}
    if isinstance(data.get('url'), str) and len(data['url']) <= 4096:
        result['url'] = data['url']
    file = data.get('file')
    if isinstance(file, str) and 1 <= len(file) <= 180 and '..' not in file:
        result['file'] = file
    return result


def message_video_refs(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get('message'), list):
        return []
    return [video_ref(x.get('data') or {}) for x in raw['message']
            if isinstance(x, dict) and x.get('type') in ('video', 'short_video')][:1]


def _encode_frame(cv2, image):
    height, width = image.shape[:2]
    edge = max(height, width)
    if edge > MAX_VIDEO_EDGE:
        scale = MAX_VIDEO_EDGE / float(edge)
        image = cv2.resize(image, (max(1, int(width * scale)), max(1, int(height * scale))),
                           interpolation=cv2.INTER_AREA)
    for quality in (82, 72, 62):
        ok, buffer = cv2.imencode('.jpg', image, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if not ok:
            continue
        data = buffer.tobytes()
        if len(data) <= MAX_FRAME_BYTES:
            return data
    sample = cv2.resize(image, (max(1, image.shape[1] // 2), max(1, image.shape[0] // 2)),
                        interpolation=cv2.INTER_AREA)
    ok, buffer = cv2.imencode('.jpg', sample, [int(cv2.IMWRITE_JPEG_QUALITY), 72])
    return buffer.tobytes() if ok else b''


def extract_video_frames(raw, cancel):
    """Return bounded JPEG keyframes from one local, already downloaded video."""
    if not raw:
        raise MediaError('video_empty', 'video')
    if len(raw) > MAX_VIDEO_BYTES:
        raise MediaError('video_too_large', 'video')
    try:
        import cv2
    except ImportError:
        raise MediaError('video_decoder_unavailable', 'video') from None
    fd, path = tempfile.mkstemp(prefix='fabula-video-', suffix='.mp4')
    cap = None
    try:
        with os.fdopen(fd, 'wb') as file:
            file.write(raw)
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            raise MediaError('video_decode_failed', 'video')
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        duration = total / fps if fps > 0 and total > 0 else 0
        if duration > MAX_VIDEO_SECONDS:
            raise MediaError('video_too_long', 'video')
        if cancel.is_set():
            raise MediaError('read_cancelled', 'video')
        indices = []
        if total > 1:
            for ratio in ((0.25, 0.75) if MAX_VIDEO_FRAMES == 2 else
                          (0.2, 0.5, 0.8)):
                index = min(total - 1, max(0, int(total * ratio)))
                if index not in indices:
                    indices.append(index)
        frames = []
        for index in indices:
            if cancel.is_set():
                raise MediaError('read_cancelled', 'video')
            cap.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, image = cap.read()
            if not ok or image is None:
                continue
            data = _encode_frame(cv2, image)
            if data:
                frames.append(data)
            if len(frames) >= MAX_VIDEO_FRAMES:
                break
        if not frames:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            for _ in range(120):
                if cancel.is_set():
                    raise MediaError('read_cancelled', 'video')
                ok, image = cap.read()
                if not ok or image is None:
                    break
                data = _encode_frame(cv2, image)
                if data:
                    frames.append(data)
                if len(frames) >= MAX_VIDEO_FRAMES:
                    break
        if not frames:
            raise MediaError('video_decode_failed', 'video')
        return dict(duration=round(duration, 2), width=width, height=height,
                    fps=round(fps, 2), frames=frames)
    finally:
        try:
            if cap is not None:
                cap.release()
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass


def _has_sources(adapter, row, mid):
    with adapter.media.access.connect() as db:
        return bool(db.execute(
            "SELECT 1 FROM controller_image_sources s JOIN chat_media_assets a ON a.id=s.asset_id "
            "WHERE s.session_id=? AND s.message_id=? AND a.origin LIKE 'video-frame:%' LIMIT 1",
            (row['id'], str(mid))).fetchone())


def _get_message(adapter, row, mid):
    return adapter.media.client(row).call('get_msg', {'message_id': mid})


def _quoted_videos(adapter, e, row):
    result = []
    cache = getattr(e, 'quoted_raw_cache', None)
    if cache is None:
        e.quoted_raw_cache = cache = {}
    for mid in list(getattr(e, 'reply_ids', ()))[:2]:
        try:
            raw = cache.get(str(mid))
            if raw is None:
                raw = _get_message(adapter, row, mid)
                cache[str(mid)] = raw
            if e.group.startswith('private:'):
                if raw.get('message_type') != 'private' or str(raw.get('user_id')) != e.user:
                    continue
            elif str(raw.get('group_id')) != e.group:
                continue
            for ref in message_video_refs(raw):
                result.append((str(mid), str(raw.get('user_id') or e.user),
                               float(raw.get('time') or e.at), ref))
        except Exception:
            continue
    return result


def _refresh_ref(adapter, row, mid, ref):
    if ref.get('url'):
        return ref
    try:
        raw = _get_message(adapter, row, mid)
    except (ValueError, OSError):
        return ref
    refreshed = message_video_refs(raw)
    return next((x for x in refreshed if x.get('url')), ref)


def _recent_video(adapter, e, row):
    """Latest video from the same sender in the last 120 seconds, for follow-up text."""
    now = adapter.ctrl.clock()
    try:
        with adapter.ctrl.mutex:
            history = list(adapter.ctrl.history.get(e.group, ()))
    except Exception:
        return []
    for item in reversed(history):
        allowed=getattr(e,'context_message_ids',None)
        if allowed is not None and str(getattr(item,'mid','')) not in allowed:continue
        if str(getattr(item, 'mid', '')) == str(e.mid):
            continue
        if str(getattr(item, 'user', '')) != str(e.user):
            continue
        received = float(getattr(item, 'received', getattr(item, 'at', 0)) or 0)
        if now - received > 120:
            continue
        refs = getattr(item, 'video_refs', None)
        if refs:
            return [(str(item.mid), str(item.user),
                     float(getattr(item, 'at', now)), refs[0])]
    return []


def observe_video(adapter, e, row, grant, vision):
    """Materialize current/quoted video frames as image sources for this turn."""
    attempts = getattr(e, 'video_attempts', None)
    if attempts is None:
        e.video_attempts = attempts = set()
    video_ids = getattr(e, 'video_message_ids', None)
    if video_ids is None:
        e.video_message_ids = video_ids = set()
    current = []
    for ref in list(getattr(e, 'video_refs', []))[:1]:
        current.append((str(e.mid), str(e.user), float(e.at), ref))
    sources = current + _quoted_videos(adapter, e, row)
    if not sources and not getattr(e, 'topic', False):
        sources = _recent_video(adapter, e, row)
    allowed=getattr(e,'context_message_ids',None)
    if allowed is not None:sources=[x for x in sources if x[0] in allowed]
    items = []
    if not sources:
        return dict(status='no_video', items=[])
    if not vision:
        return dict(status='vision_not_enabled', items=[
            dict(message_id=mid, sender=sender, kind='video', status='not_read')
            for mid, sender, _at, _ref in sources])
    for mid, sender, at, ref in sources:
        if mid in attempts:
            items.append(dict(message_id=mid, sender=sender, kind='video',
                              status='already_attempted'))
            continue
        if _has_sources(adapter, row, mid):
            video_ids.add(mid)
            items.append(dict(message_id=mid, sender=sender, kind='video',
                              status='already_available'))
            continue
        attempts.add(mid)
        try:
            ref = _refresh_ref(adapter, row, mid, ref)
            if not ref.get('url'):
                raise MediaError('video_source_unavailable', 'video')
            raw = download(ref['url'], adapter.ctrl.stopping, max_bytes=MAX_VIDEO_BYTES,
                           accept='video/*', label='视频', timeout=20)
            info = extract_video_frames(raw, adapter.ctrl.stopping)
            stored = []
            for index, frame in enumerate(info['frames'][:MAX_VIDEO_FRAMES]):
                digest = adapter.media.store_bytes(frame)
                aid = adapter.media.upsert(
                    row['id'], 'video-frame:%s:%d' % (mid, index), {}, digest=digest)
                stored.append(aid)
            with adapter.media.access.connect() as db:
                for index, aid in enumerate(stored):
                    db.execute(
                        'INSERT OR IGNORE INTO controller_image_sources('
                        'session_id,conversation_id,message_id,sender,position,asset_id,at,valid) '
                        'VALUES(?,?,?,?,?,?,?,1)',
                        (row['id'], row['conversation_id'], mid, sender, index, aid,
                         min(at, adapter.ctrl.clock())))
            video_ids.add(mid)
            items.append(dict(message_id=mid, sender=sender, kind='video',
                              status='pixels_provided', frames=len(stored),
                              duration=info['duration'], width=info['width'],
                              height=info['height'], fps=info['fps']))
        except Exception as exc:
            items.append(dict(message_id=mid, sender=sender, kind='video',
                              status='unavailable', diagnostic=diagnostic(exc, 'video')))
    return dict(status='pixels_provided' if video_ids else 'unavailable',
                frames_per_video=MAX_VIDEO_FRAMES, items=items)
