"""Bounded process-local read cache; values never escape by reference."""
from collections import OrderedDict
from concurrent.futures import Future
from copy import deepcopy
from threading import Lock
from time import monotonic


class QueryCache:
    def __init__(self, ttl=60, max_entries=128, clock=monotonic):
        self.ttl, self.max_entries, self.clock = ttl, max_entries, clock
        self._values = OrderedDict()
        self._pending = {}
        self._lock = Lock()

    def get(self, key, loader):
        with self._lock:
            now = self.clock()
            for expired in [k for k, (until, _) in self._values.items() if until <= now]:
                del self._values[expired]
            hit = self._values.get(key)
            if hit is not None:
                self._values.move_to_end(key)
            else:
                future = self._pending.get(key)
                owner = future is None
                if owner:
                    future = self._pending[key] = Future()
        # The cache never mutates stored values. Copy large pages outside the
        # global lock so independent filters and in-flight requests can proceed.
        if hit is not None:
            return deepcopy(hit[1])
        if not owner:
            return deepcopy(future.result())
        try:
            value = loader()
            stored = deepcopy(value)
            with self._lock:
                self._values[key] = (self.clock() + self.ttl, stored)
                while len(self._values) > self.max_entries:
                    self._values.popitem(last=False)
            future.set_result(stored)
            return value
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self._lock:
                del self._pending[key]
