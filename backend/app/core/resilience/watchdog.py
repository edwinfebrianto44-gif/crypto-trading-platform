"""Progress watchdog for long-running loops.

Each critical loop registers itself and calls ``beat`` on every iteration, including iterations that end
in an error and a backoff. A loop counts as stalled only when it stops iterating, for example a hung
await. Dependency outages are reported through health events, not by restarting the process, because a
restart cannot fix a dependency that is down.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.clock import Clock, SystemClock


@dataclass(frozen=True, slots=True)
class StalledLoop:
    name: str
    silence_s: float
    max_silence_s: float


class Watchdog:
    def __init__(self, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self._loops: dict[str, tuple[float, float]] = {}

    def register(self, name: str, max_silence_s: float) -> None:
        if max_silence_s <= 0:
            raise ValueError("max_silence_s must be positive")
        self._loops[name] = (max_silence_s, self._clock.monotonic())

    def unregister(self, name: str) -> None:
        self._loops.pop(name, None)

    def beat(self, name: str) -> None:
        try:
            max_silence_s, _ = self._loops[name]
        except KeyError:
            raise KeyError(f"loop {name!r} is not registered with the watchdog") from None
        self._loops[name] = (max_silence_s, self._clock.monotonic())

    def registered(self) -> list[str]:
        return sorted(self._loops)

    def stalled(self) -> list[StalledLoop]:
        now = self._clock.monotonic()
        return [
            StalledLoop(name, now - last_beat, max_silence_s)
            for name, (max_silence_s, last_beat) in sorted(self._loops.items())
            if now - last_beat > max_silence_s
        ]
