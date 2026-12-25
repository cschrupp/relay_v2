"""Progress of a running turn: elapsed time, tool calls so far, the last file touched.

On a terminal it is one line rewritten in place; elsewhere (a pipe, a log) a new line
every `LOG_SECONDS`. It is updated by the session's events, and at least every 30 seconds
while the session is silent (the adapter's idle check).
"""

import shutil
import time
from typing import TextIO

LIVE_SECONDS = 1.0
LOG_SECONDS = 60.0
CLEAR_LINE = "\r\x1b[K"


def elapsed(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}m{rest:02d}s"


class Progress:
    def __init__(self, stream: TextIO) -> None:
        self.stream = stream
        self.live = stream.isatty()
        self.started = self.written = time.monotonic()
        self.drawn = False

    def start(self) -> None:
        self.started = self.written = time.monotonic()

    def update(self, calls: int, last_file: str | None) -> None:
        """Show where the turn is, unless it was shown a moment ago."""
        now = time.monotonic()
        if now - self.written < (LIVE_SECONDS if self.live else LOG_SECONDS):
            return
        self.written = now
        text = f"  {elapsed(now - self.started)}, {calls} tool call{'s' if calls != 1 else ''}"
        text += f", last file: {last_file}" if last_file else ""
        if self.live:
            width = shutil.get_terminal_size().columns - 1
            self.stream.write(f"{CLEAR_LINE}{text[:width]}")
        else:
            self.stream.write(f"{text}\n")
        self.stream.flush()
        self.drawn = self.live

    def clear(self) -> None:
        """Remove the live line, so that other output starts on a clean one."""
        if self.drawn:
            self.stream.write(CLEAR_LINE)
            self.stream.flush()
            self.drawn = False
