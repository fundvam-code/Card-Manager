from contextlib import contextmanager
from threading import BoundedSemaphore, Lock
from time import monotonic

from fastapi import HTTPException


class LoginGuard:
    def __init__(self, attempts_per_minute: int = 10):
        self.attempts_per_minute = attempts_per_minute
        self._counts: dict[str, int] = {}
        self._current_minute = -1
        self._lock = Lock()
        self._workers = BoundedSemaphore(2)

    @contextmanager
    def attempt(self, address: str):
        minute = int(monotonic() // 60)
        with self._lock:
            if minute != self._current_minute:
                self._current_minute = minute
                self._counts.clear()
            count = self._counts.get(address, 0)
            if count >= self.attempts_per_minute or (count == 0 and len(self._counts) >= 4096):
                raise self._try_later()
            if not self._workers.acquire(blocking=False):
                raise self._try_later()
            self._counts[address] = count + 1
        try:
            yield
        finally:
            self._workers.release()

    @staticmethod
    def _try_later():
        return HTTPException(
            status_code=429,
            detail="Слишком много попыток входа. Повторите через минуту",
            headers={"Retry-After": "60"},
        )
