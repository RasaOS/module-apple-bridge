# -*- coding: utf-8 -*-
"""watcher — poll chat.db for new messages and hand them to a callback.

WHY POLLING, not fs.watch/FSEvents on chat.db-wal: that is unreliable on macOS.
SQLite checkpoints recreate the WAL file (its inode changes), and file events
under ~/Library/Messages behave inconsistently across machines. The failure is
silent: the watcher starts cleanly, reports itself running, and never fires.
Polling every 1.5s costs one indexed MAX(ROWID) query and feels live.

The last-seen ROWID is persisted (state key `messages.last_rowid`) so a restart
does not re-deliver history.

Failure handling: when chat.db cannot be read (classically Full Disk Access
lost), the loop backs off (1.5s doubling, capped at 60s) instead of retrying
every tick, logs the first failure and then only every 10th, and reports the
state through tick()'s status. One such outage once wrote a 1 GB log at one
line per tick and nothing said the watcher was blind.

Delivery guarantee: the watermark advances and is persisted ONLY after on_batch
returns without raising. If recording a batch fails, the same rows are read
again on the next tick. At-least-once: the consumer must dedupe by guid/rowid.

First run: with no saved watermark the baseline is set to MAX(ROWID) and
nothing is delivered; history is not imported unless the owner asks. To import
history, call backfill(state, 0) before the first tick (note the backlog cap
still applies per tick, so only the newest `backlog_limit` rows arrive; raise
backlog_limit for a bigger import).
"""
import time
from collections import deque

from rasa_apple_bridge import messages_db

STATE_KEY = "messages.last_rowid"
_PAGE = 500


def backfill(state, rowid=0):
    """Pre-set the watermark so the next tick delivers rows after `rowid`."""
    state.set(STATE_KEY, int(rowid))


class Watcher(object):
    def __init__(self, open_fn, state, on_batch, interval=1.5, max_backoff=60,
                 backlog_limit=200, sleep=time.sleep, log=print):
        self.open_fn = open_fn
        self.state = state
        self.on_batch = on_batch
        self.interval = interval
        self.max_backoff = max_backoff
        self.backlog_limit = backlog_limit
        self.sleep = sleep
        self.log = log
        self.consecutive_failures = 0
        self.last_error = None
        self.backlog_skipped = 0
        self.watermark_resets = 0
        self.delivered = 0

    def status(self):
        return {"ok": self.consecutive_failures == 0,
                "consecutive_failures": self.consecutive_failures,
                "last_error": self.last_error,
                "backlog_skipped": self.backlog_skipped,
                "watermark_resets": self.watermark_resets,
                "delivered": self.delivered}

    def next_delay(self, failures):
        """Poll delay after `failures` consecutive failed ticks: 1.5s, 3s, 6s ... capped."""
        if failures <= 0:
            return self.interval
        return min(self.interval * 2 ** min(failures, 10), self.max_backoff)

    def tick(self):
        try:
            con = self.open_fn()
            try:
                self._drain(con)
            finally:
                close = getattr(con, "close", None)
                if close:
                    close()
        except Exception as exc:  # noqa: BLE001 - any failure backs off and retries
            self._failed(exc)
        return self.status()

    def _recovered(self):
        if self.consecutive_failures:
            self.log("[watcher] chat.db readable again after %d failed poll(s)"
                     % self.consecutive_failures)
            self.consecutive_failures = 0
            self.last_error = None

    def _drain(self, con):
        top = messages_db.max_rowid(con)
        saved = self.state.get(STATE_KEY, None)
        if saved is None:
            # First run (or chat.db was unreadable at start): baseline, no history.
            self.state.set(STATE_KEY, top)
            self._recovered()
            return
        saved = int(saved)
        if top < saved:
            # The saved position is AHEAD of this chat.db: the state came from
            # another Mac (each Mac numbers its own messages) or Messages rebuilt
            # its database. Left alone every new message looks old and the
            # watcher sees nothing, silently. Start from here; the gap is not replayed.
            self.log("[watcher] saved position %d is ahead of this chat.db (newest %d): "
                     "starting from %d" % (saved, top, top))
            self.state.set(STATE_KEY, top)
            self.watermark_resets += 1
            self._recovered()
            return
        if top == saved:
            self._recovered()
            return
        keep = deque(maxlen=max(1, self.backlog_limit))
        total = 0
        cur = saved
        while True:
            rows, last = messages_db.read_since(con, cur, _PAGE)
            if last == cur:
                break
            cur = last
            for r in rows:
                total += 1
                keep.append(r)
        skipped = total - len(keep)
        if skipped > 0:
            self.backlog_skipped += skipped
            self.log("[watcher] backlog of %d new messages exceeds %d; only the newest %d "
                     "are delivered, %d older skipped" % (total, self.backlog_limit,
                                                          len(keep), skipped))
        batch = list(keep)
        if batch:
            self.on_batch(batch)  # raising here leaves the watermark where it was
            self.delivered += len(batch)
        # Advance to the highest ROWID SCANNED so filtered rows are not re-read.
        self.state.set(STATE_KEY, cur)
        self._recovered()

    def _failed(self, exc):
        self.consecutive_failures += 1
        self.last_error = "%s: %s" % (type(exc).__name__, exc)
        n = self.consecutive_failures
        if n == 1 or n % 10 == 0:
            self.log("[watcher] tick failed (%d in a row, retry in %ds): %s"
                     % (n, round(self.next_delay(n)), self.last_error))

    def run(self, stop_event=None, once=False):
        while True:
            if stop_event is not None and stop_event.is_set():
                return
            self.tick()
            if once:
                return
            delay = self.next_delay(self.consecutive_failures)
            if stop_event is not None:
                if stop_event.wait(delay):
                    return
            else:
                self.sleep(delay)
