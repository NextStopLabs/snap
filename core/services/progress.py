"""Real-time parsing of Java import stdout to derive stage + progress."""

import re

# Ordered stage detection rules. Each entry: (regex, stage label, weight start, weight end)
# progress_percent within a stage is parsed from "NN%" patterns in the log lines;
# when no percentage is printed we creep slowly so the UI never looks stuck.
STAGE_RULES = [
    (re.compile(r"reading osm file|reading data|osm reader|downloading", re.I),
     "Reading OSM file", 0.0, 5.0),
    (re.compile(r"pass\s*1\b|pass1|nodes and ways|reading ways", re.I),
     "Pass 1: Nodes & Ways", 5.0, 40.0),
    (re.compile(r"pass\s*2\b|pass2|relations|storing ways", re.I),
     "Pass 2: Ways & Relations", 40.0, 70.0),
    (re.compile(r"subnetwork|clean.?up|marking|removing unreachable|optimiz", re.I),
     "Subnetwork cleanup", 70.0, 82.0),
    (re.compile(r"location.?index|creating location|spatial index", re.I),
     "Building location index", 82.0, 92.0),
    (re.compile(r"flush|writing|storing|finish|done|ready|finished in", re.I),
     "Finalizing graph cache", 92.0, 100.0),
]

_PERCENT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")
# seconds per percent used for the within-stage creep fallback
CREEP_SECONDS_PER_PERCENT = 15.0


class ImportProgressParser:
    """Feed stdout lines; get back (stage_label, overall_percent 0-100)."""

    def __init__(self):
        self.stage = "Starting import"
        self.stage_index = -1
        self.stage_start = 0.0
        self.stage_end = 100.0
        self.stage_percent = 0.0
        self.stage_entered_at = None  # set lazily to a monotonic timestamp
        self._last_percent_seen = None

    def feed(self, line: str, now: float = None):
        """Process one log line. Returns (stage, overall_percent)."""
        import time

        now = now if now is not None else time.monotonic()
        if self.stage_entered_at is None:
            self.stage_entered_at = now

        for idx, (pattern, label, start, end) in enumerate(STAGE_RULES):
            if pattern.search(line):
                if idx != self.stage_index:
                    self._enter_stage(idx, label, start, end, now)
                break

        m = _PERCENT_RE.search(line)
        if m:
            pct = float(m.group(1))
            if 0.0 <= pct <= 100.0:
                self.stage_percent = pct
                self._last_percent_seen = now

        return self.stage, self.overall_percent(now)

    def _enter_stage(self, idx, label, start, end, now):
        self.stage_index = idx
        self.stage = label
        self.stage_start = start
        self.stage_end = end
        self.stage_percent = 0.0
        self.stage_entered_at = now
        self._last_percent_seen = now

    def overall_percent(self, now: float = None) -> float:
        """Map within-stage percent into the global 0-100 import range."""
        import time

        now = now if now is not None else time.monotonic()
        within = self.stage_percent
        # If no percentage has been seen recently, creep forward slowly
        # (~15s per percent) so the UI never looks stuck.
        if self._last_percent_seen is None or now - self._last_percent_seen > 30:
            elapsed = now - (self.stage_entered_at or now)
            within = min(99.0, self.stage_percent + elapsed / CREEP_SECONDS_PER_PERCENT)
        span = max(0.001, self.stage_end - self.stage_start)
        overall = self.stage_start + (max(0.0, min(100.0, within)) / 100.0) * span
        return round(min(overall, self.stage_end), 1)
