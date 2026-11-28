"""Per-database, in-process stop fence; never holds a lock across IO."""
import threading
import weakref
from contextlib import contextmanager
from pathlib import Path

_states = weakref.WeakValueDictionary()
_lock = threading.Lock()


class LocalStop:
    def __init__(self):
        self.lock = threading.RLock()
        self.event = threading.Event()
        self.epoch = 0

    def engage(self):
        with self.lock:
            self.epoch += 1
            self.event.set()
            return self.epoch

    def release(self, epoch):
        with self.lock:
            if epoch != self.epoch:
                return False
            self.event.clear()
            return True

    @contextmanager
    def write_boundary(self):
        # Only a bounded NONBLOCKING socket.send may run in this section.
        with self.lock:
            if self.event.is_set():
                raise RuntimeError('local_emergency_stop')
            yield


def for_database(path):
    key = str(Path(path).resolve()).casefold()
    with _lock:
        state = _states.get(key)
        if state is None:
            state = _states[key] = LocalStop()
        return state
