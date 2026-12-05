"""One pending game status snapshot, handed from the worker to the UI thread."""
import threading


class GameStatusMailbox:
    def __init__(self):
        self._lock = threading.Lock()
        self._pending = None

    def publish(self, games):
        snapshot = [dict(game) for game in games[:64]]
        with self._lock:
            self._pending = snapshot

    def take(self):
        with self._lock:
            snapshot, self._pending = self._pending, None
        return snapshot
