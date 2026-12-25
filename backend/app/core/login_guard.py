"""Limits wrong passwords: 5 in 15 minutes for each address, and 30 an hour altogether.

Addresses can be faked, so the total is what really stops guessing. Its price is that a stranger can
use it up, and then nobody can log in for up to an hour. Sessions that are open go on working, and
`python -m app.cli reset-login-limit` ends the wait.

Counted in Redis, or in memory while Redis is down. Never in Postgres: strangers who guess
passwords must not keep it awake.
"""

import hashlib
import time
from collections.abc import Callable

from app.core.redis import RedisDownError, RedisLink

PREFIX = "login:"
_LIMITS = ((5, 15 * 60), (30, 60 * 60))  # (attempts, seconds): for the address, and altogether

# Counts the attempt before the password is checked. Otherwise many at the same time would all see
# that there is still one left.
_TAKE = """
for i = 1, 2 do
  if tonumber(redis.call('GET', KEYS[i]) or 0) >= tonumber(ARGV[2 * i - 1]) then
    return math.max(redis.call('TTL', KEYS[i]), 1)
  end
end
for i = 1, 2 do
  if redis.call('INCR', KEYS[i]) == 1 then
    redis.call('EXPIRE', KEYS[i], ARGV[2 * i])
  end
end
return 0
"""
_FORGIVE = """
redis.call('DEL', KEYS[1])
if tonumber(redis.call('GET', KEYS[2]) or 0) > 0 then
  redis.call('DECR', KEYS[2])
end
"""


class LoginGuard:
    def __init__(
        self,
        link: RedisLink,
        *,
        clock: Callable[[], float] = time.monotonic,
        prefix: str = PREFIX,
    ) -> None:
        self._link = link
        self._take = link.redis.register_script(_TAKE)
        self._forgive = link.redis.register_script(_FORGIVE)
        self._clock = clock
        self._prefix = prefix
        self._memory: dict[str, tuple[int, float]] = {}  # (attempts, until when they count)

    async def take(self, address: str) -> int:
        """Count an attempt. Returns 0 if it may go ahead, or the seconds to wait."""
        keys = self._keys(address)
        try:
            limits = [number for limit in _LIMITS for number in limit]
            return int(await self._link.run(lambda: self._take(keys=keys, args=limits)))
        except RedisDownError:
            return self._take_from_memory(keys)

    async def forgive(self, address: str) -> None:
        """The password was right, so this one does not count."""
        keys = self._keys(address)
        try:
            await self._link.run(lambda: self._forgive(keys=keys))
        except RedisDownError:
            self._memory.pop(keys[0], None)
            if (total := self._memory.get(keys[1])) is not None:
                self._memory[keys[1]] = (max(0, total[0] - 1), total[1])

    def _take_from_memory(self, keys: list[str]) -> int:
        """The same as the script."""
        now = self._clock()
        self._memory = {key: found for key, found in self._memory.items() if found[1] > now}
        for key, (limit, _) in zip(keys, _LIMITS, strict=True):
            count, until = self._memory.get(key, (0, now))
            if count >= limit:
                return max(1, round(until - now))
        for key, (_, seconds) in zip(keys, _LIMITS, strict=True):
            count, until = self._memory.get(key, (0, now + seconds))
            self._memory[key] = (count + 1, until)
        return 0

    def _keys(self, address: str) -> list[str]:
        # A hash, because the address is personal data and could be any text.
        name = hashlib.sha256(address.encode()).hexdigest()[:32]
        return [f"{self._prefix}{name}", f"{self._prefix}total"]
