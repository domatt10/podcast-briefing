"""Load configuration (config.toml) and local secrets (.env).

Secrets are only ever read from environment variables so the same code works
locally (.env file, gitignored) and in GitHub Actions (encrypted Secrets).
"""

import os
import socket
import tomllib
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


def load_config() -> dict:
    load_dotenv(ROOT / ".env")  # no-op if the file doesn't exist (e.g. in CI)
    with open(ROOT / "config.toml", "rb") as f:
        return tomllib.load(f)


def data_dir(cfg: dict) -> Path:
    """Scratch space: downloaded audio. Never archived, never committed."""
    d = ROOT / cfg["storage"]["data_dir"]
    d.mkdir(parents=True, exist_ok=True)
    return d


def archive_dir(cfg: dict) -> Path:
    """Durable home of transcripts + processed-episode state.

    In CI, ARCHIVE_DIR points at the checked-out PRIVATE repo; locally it's
    unset and falls back to data/ (same gitignored folder as the audio).
    """
    d = Path(os.environ.get("ARCHIVE_DIR") or data_dir(cfg))
    d.mkdir(parents=True, exist_ok=True)
    return d

# Feed readers are expected to identify themselves, and feedparser's stock
# user-agent is widely blocked by WAFs. This names the client honestly - it is
# NOT a browser string, and must never become one: a site that answers a
# browser but refuses an identified reader is telling us something, and the
# answer to that is to stop fetching it, not to pretend to be Chrome.
FEED_USER_AGENT = "podcast-briefing/1.0 (+https://github.com/domatt10/podcast-briefing)"

# NETWORK WAITS MUST BE BOUNDED.
#
# feedparser (6.0.12) passes no timeout when it fetches a feed, and Python's
# default socket timeout is None - so a server that accepts the connection and
# then goes silent blocks the run FOREVER. On 2026-12-18 that is exactly what
# happened: the 03:47 run printed nothing for five hours and GitHub killed it at
# the 300-minute job timeout. A killed run banks nothing (state is only saved
# after a successful send), so the morning briefing never went out; the delayed
# backup cron rescued the day at 16:39Z.
#
# Setting the process-wide default bounds every socket that does NOT set its
# own, which in practice means feedparser's urllib fetch. requests (download,
# news), smtplib (60s) and google-genai's httpx client all pass explicit
# timeouts, so they are unaffected - verified before shipping this.
#
# 30s is generous for an RSS document of a few tens of KB. The point is not to
# pick the perfect number; it is that a stuck feed now costs one feed (skipped,
# and flagged in the footer like any other feed failure) instead of the morning.
FEED_TIMEOUT_SECONDS = 30


def bound_network_waits(seconds: int = FEED_TIMEOUT_SECONDS) -> None:
    """Cap any socket that does not set its own timeout.

    Called explicitly at the top of every entry point rather than run as an
    import side effect, so that reading main() tells you the waits are bounded.
    """
    socket.setdefaulttimeout(seconds)

