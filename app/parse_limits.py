"""Shared limits for run-file parsing.

A run file's byte size does not bound parser memory: a 10 MB FIT can
carry over a million minimal records, and parsing that measured
~574 MB peak RSS for 500k records (Dec 11 security audit) - enough to
OOM the 1 GB production VM from a single upload. The real bound is
the point count, so both parsers enforce MAX_TRACK_POINTS while
parsing and reject anything above it.

The cap is set well above legit ultra use: a 30-hour run recorded
every second is ~108k points, and 300k points is 83 hours at
1-second recording - a 200-miler finished inside that, or any longer
effort on smart recording. A file above the cap is either corrupt or
crafted; the error tells the user how to fix a legit one.
"""

MAX_TRACK_POINTS = 300_000


class TooManyPointsError(ValueError):
    """A run file with more track points than the parser will accept.
    The message is user-facing: show it as-is."""

    def __init__(self, count=None):
        self.count = count
        super().__init__(
            "That file has too many GPS points to process safely "
            f"(over {MAX_TRACK_POINTS:,}). If it is a real run, "
            "re-export it with smart recording or downsample it, "
            "then try again.")
