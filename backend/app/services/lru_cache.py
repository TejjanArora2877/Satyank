import threading
from collections import OrderedDict


class LRUCache(OrderedDict):
    """
    Dict-compatible cache bounded to `maxsize` entries; the least recently used entry is
    evicted first. Supports `in`, `[]`, `.get()`, `len()` and `.clear()` like a dict, so it
    can replace the plain dict caches without changing their callers.
    """

    def __init__(self, maxsize: int):
        super().__init__()
        self.maxsize = max(1, int(maxsize))
        self._lock = threading.RLock()

    def __getitem__(self, key):
        with self._lock:
            value = super().__getitem__(key)
            self.move_to_end(key)
            return value

    def get(self, key, default=None):
        with self._lock:
            if key in self:
                return self[key]
            return default

    def __setitem__(self, key, value):
        with self._lock:
            super().__setitem__(key, value)
            self.move_to_end(key)
            while len(self) > self.maxsize:
                self.popitem(last=False)
