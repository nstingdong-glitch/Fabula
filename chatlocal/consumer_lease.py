"""One host consumer per installation, shared by the app and the migrator.

The OS byte-range lock in ``.tmp/data-migration/consumer.lock`` is the fence:
a second process cannot claim it, and process death releases it. The adjacent
JSON files are advisory bookkeeping only: ``consumers.json`` records the
old/new handover state and ``consumer-claim.json`` binds one generation to the
current holder. Nothing here sends messages, starts tasks or rewrites ledgers.
"""
import json
import os
import threading
import time
import uuid
from pathlib import Path

DIR = '.tmp/data-migration'
LOCK_NAME = DIR + '/consumer.lock'
STATE_NAME = DIR + '/consumers.json'
CLAIM_NAME = DIR + '/consumer-claim.json'
OLD_STATES = ('stopped', 'running')
NEW_STATES = ('pending', 'ready', 'running', 'started', 'stopped')
_ROLES = ('app', 'migration')


class ConsumerLeaseError(RuntimeError):
    def __init__(self, code, message, *, status=409, **extra):
        super().__init__(message)
        self.code, self.status, self.extra = code, status, extra


def _default_state():
    return dict(old='stopped', new='pending')


def state(root, *, writer=None):
    """Read and validate the handover state; a missing file means "fresh"."""
    path = Path(root).resolve() / STATE_NAME
    try:
        value = json.loads(path.read_text('utf-8'))
    except FileNotFoundError:
        return _default_state()
    except (OSError, ValueError):
        raise ConsumerLeaseError('consumer_state_invalid', '消费者状态损坏或未知，拒绝接管。')
    if (not isinstance(value, dict) or value.get('old') not in OLD_STATES
            or value.get('new') not in NEW_STATES):
        raise ConsumerLeaseError('consumer_state_invalid', '消费者状态损坏或未知，拒绝接管。')
    return dict(old=value['old'], new=value['new'])


def _write_json(path, value):
    """Atomic JSON write; the migrator may inject its own checkpoint writer."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    with temp.open('w', encoding='utf-8') as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def _read_json(path):
    try:
        return json.loads(Path(path).read_text('utf-8'))
    except (OSError, ValueError):
        return None


class ConsumerLease:
    """Lifetime lease; ``acquire`` fails closed when another local holder exists."""

    def __init__(self, root, *, owner='app', role='app', recover=False, writer=None):
        if role not in _ROLES:
            raise ValueError('role must be app or migration')
        self.root = Path(root).resolve()
        self.owner = str(owner)
        self.role = role
        self.recover = bool(recover)
        self.writer = writer or _write_json
        self.stream = None
        self.receipt = None
        self.held = False
        self.reused = False

    # ---- helpers ---------------------------------------------------------
    def _write(self, name, value):
        self.writer(self.root / name, value)

    def _read_state(self):
        return state(self.root, writer=self.writer)

    def _claim(self):
        return _read_json(self.root / CLAIM_NAME)

    def _write_state(self, **changes):
        value = self._read_state()
        value.update(changes)
        self._write(STATE_NAME, value)
        return value

    # ---- lifecycle -------------------------------------------------------
    def acquire(self):
        if self.held:
            return self
        before = self._read_state()
        if before['old'] != 'stopped':
            raise ConsumerLeaseError('consumer_running', '旧消费者尚未停机，不能接管。')
        path = self.root / LOCK_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = path.open('a+b')
        locked = False
        try:
            stream.seek(0, 2)
            if stream.tell() == 0:
                stream.write(b'0')
                stream.flush()
            stream.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError as exc:
                raise ConsumerLeaseError('consumer_lease_held',
                                         '另一个消费者已持有接管栅栏。') from exc
            # The fence is authoritative: re-read only after it is held.
            current = self._read_state()
            if current['old'] != 'stopped':
                raise ConsumerLeaseError('consumer_running', '旧消费者尚未停机，不能接管。')
            recovered = current['new'] in ('running', 'started')
            if recovered and not self.recover:
                raise ConsumerLeaseError('consumer_running', '新消费者已在运行，不能重复接管。')
            receipt = dict(owner=self.owner, role=self.role, pid=os.getpid(),
                           generation=uuid.uuid4().hex, acquired_at=time.time(),
                           released_at=None, recovered=recovered)
            self._write(CLAIM_NAME, receipt)
            if self.role == 'app':
                self._write_state(new='running')
            self.receipt, self.stream, self.held = receipt, stream, True
            return self
        except BaseException:
            if locked:
                stream.seek(0)
                try:
                    if os.name == 'nt':
                        import msvcrt
                        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            stream.close()
            raise

    def status(self):
        return dict(root=str(self.root), role=self.role, owner=self.owner,
                    held=self.held, receipt=dict(self.receipt) if self.receipt else None)

    def release(self):
        """Publish the release receipt while still fenced, then unlock."""
        if not self.held:
            return None
        receipt, stream = self.receipt, self.stream
        generation = receipt.get('generation') if receipt else None
        try:
            # A test stage may already be gone at interpreter shutdown.
            if self.root.is_dir():
                if self.role == 'app':
                    try:
                        if self._read_state()['new'] == 'running':
                            self._write_state(new='ready')
                    except ConsumerLeaseError:
                        pass
                # Never overwrite a newer generation's receipt (BUG-050 shape).
                current = self._claim()
                if receipt and (not isinstance(current, dict)
                                or current.get('generation') == generation):
                    receipt['released_at'] = time.time()
                    self._write(CLAIM_NAME, receipt)
        finally:
            self.held, self.stream = False, None
            try:
                stream.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            finally:
                stream.close()
        return receipt

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
        return False


_active = {}
_active_lock = threading.Lock()
_application_lock = threading.RLock()
_application_holders = {}


class ApplicationLease:
    """One application reference to the shared process fence.

    Factories acquire before assembling services. Lifespan shutdown releases
    only this application's reference; another app sharing ROOT keeps its lock.
    The same ASGI app can start again and obtain a fresh generation afterwards.
    """
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.lease = None
        self.start()

    def start(self):
        with _application_lock:
            if (self.lease is not None and self.lease.held
                    and self in _application_holders.get(self.lease, ())):
                return self.lease
            if self.lease is not None:
                holders = _application_holders.get(self.lease)
                if holders is not None:
                    holders.discard(self)
                    if not holders:
                        _application_holders.pop(self.lease, None)
            self.lease = acquire(self.root, owner='app', recover=True)
            _application_holders.setdefault(self.lease, set()).add(self)
            return self.lease

    def release(self):
        with _application_lock:
            holders = _application_holders.get(self.lease)
            if holders is None or self not in holders:
                return
            holders.remove(self)
            if not holders:
                _application_holders.pop(self.lease, None)
                self.lease.release()


def acquire(root, *, owner='app', role='app', recover=False):
    """Process-wide app lease: a second ``create_app`` shares the same holder."""
    key = (str(Path(root).resolve()), role, owner)
    with _active_lock:
        existing = _active.get(key)
        if existing is not None and existing.held:
            existing.reused = True
            return existing
        lease = ConsumerLease(root, owner=owner, role=role, recover=recover).acquire()
        _active[key] = lease
        return lease


def release(root, *, owner='app', role='app'):
    key = (str(Path(root).resolve()), role, owner)
    with _active_lock:
        lease = _active.pop(key, None)
    return lease.release() if lease else None


def reset():
    """Test-only: release every lease held by this process."""
    with _active_lock:
        leases = list(_active.values())
        _active.clear()
    for lease in leases:
        try:
            lease.release()
        except (ConsumerLeaseError, OSError):
            pass
