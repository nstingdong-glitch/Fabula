"""Stage 2 SimTicker background daemon thread advancing the world every 60s."""
import logging
import threading
import time

LOG = logging.getLogger(__name__)


class SimTicker:
    """Runs world.advance_all(now) periodically without requiring the UI panel to be open."""

    def __init__(self, world, *, autonomy=None, interval_sec: float = 60.0, clock=time.time):
        self.world = world
        self.autonomy = autonomy
        self.interval_sec = max(5.0, float(interval_sec))
        self.clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name='world-sim-ticker', daemon=True
            )
            self._thread.start()
            return True

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

    def _run(self) -> None:
        while not self._stop.wait(self.interval_sec):
            self.tick_once()

    def tick_once(self) -> int:
        now = float(self.clock())
        try:
            scopes = self.world.advance_all(now=now)
        except Exception:
            LOG.debug('SimTicker advance_all failed', exc_info=True)
            return 0
        if self.autonomy is not None:
            for account, persona in scopes:
                if account:
                    try:
                        self.autonomy.maybe_start_background(account, persona, now=now)
                    except Exception:
                        pass
        return len(scopes)
