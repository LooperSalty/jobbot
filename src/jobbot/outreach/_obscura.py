"""Bing read by Obscura (headless browser, https://github.com/h4ckf0r0day/obscura), used once the monthly Brave budget
is spent. Optional: nothing happens when the ``obscura`` command is not installed.

Polite, never disguised: no stealth mode, one page at a time, ``MIN_INTERVAL_S`` apart, at most
``night.max_browser_queries`` a day (kv ``obscura:queries:<date>``). Bing answers unwelcome robots with unrelated results
instead of an error: ``MAX_DECOYS`` such answers in a row pause it for ``night.search_backoff_hours``
(kv ``obscura:backoff_until``).
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import random
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlencode, urlparse

from jobbot import clock
from jobbot.textutil import strip_accents

if TYPE_CHECKING:
    from jobbot.db import Repository

log = logging.getLogger(__name__)

BING_URL = "https://www.bing.com/search"
RESULTS_JS = "JSON.stringify([...document.querySelectorAll('li.b_algo h2 a')].map(a => [a.href, a.textContent]))"
BUDGET_KEY = "obscura:queries:"
BACKOFF_KEY = "obscura:backoff_until"
MIN_INTERVAL_S = 20.0
PAGE_TIMEOUT_S = 25
MAX_DECOYS = 3
_ENV = ("PATH", "HOME", "LANG", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "USERPROFILE", "LOCALAPPDATA")
_LOCK = threading.Lock()  # one browser at a time, whatever the number of enrichment workers


def _sleep(seconds: float) -> None:  # indirection so tests can disable waiting
    time.sleep(seconds)


@dataclass
class _State:
    last: float = 0.0
    decoys: int = 0


_STATE = _State()


def result_url(href: str) -> str:
    """Target of a Bing redirect (``/ck/a?…&u=a1<base64url>``), any other link unchanged."""
    token = parse_qs(urlparse(href).query).get("u", [""])[0]
    if not token.startswith("a1"):
        return href
    try:
        return base64.urlsafe_b64decode(token[2:] + "=" * (-len(token[2:]) % 4)).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return ""


def parse_results(output: str) -> list[tuple[str, str]]:
    """(url, title) pairs printed by ``RESULTS_JS``; [] when the output is anything else."""
    try:
        data = json.loads(output)
    except ValueError:
        return []
    pairs = [p for p in data if isinstance(p, list) and len(p) == 2] if isinstance(data, list) else []
    return [(url, str(title).strip()) for href, title in pairs if (url := result_url(str(href)))]


def mentions(results: list[tuple[str, str]], name: str) -> bool:
    """Does a result name the company? Its longest word must appear in a title or an address."""
    words = strip_accents(name).lower().replace("-", " ").split()
    text = strip_accents(" ".join(f"{url} {title}" for url, title in results)).lower()
    return bool(words) and max(words, key=len) in text


@dataclass(frozen=True)
class BrowserEngine:
    exe: str
    repo: Repository = field(repr=False, compare=False)
    daily_cap: int
    backoff_hours: float

    def search(self, query: str, name: str) -> list[tuple[str, str]]:
        """Bing results for ``query`` about the company ``name``; [] when paused, over budget, failing or decoys."""
        with _LOCK:
            if self._paused() or not self._take():
                return []
            wait = _STATE.last + MIN_INTERVAL_S + random.uniform(0, 5) - time.monotonic()
            if _STATE.last and wait > 0:
                _sleep(wait)
            results = parse_results(self._run(query))
            _STATE.last = time.monotonic()
            if mentions(results, name):
                _STATE.decoys = 0
                return results
            _STATE.decoys += 1
            if _STATE.decoys >= MAX_DECOYS:
                self._pause()
            return []

    def _paused(self) -> bool:
        try:
            until = clock.parse_dt(self.repo.kv_get(BACKOFF_KEY))
        except ValueError:
            return False
        return until is not None and until > clock.now()

    def _pause(self) -> None:
        _STATE.decoys = 0
        self.repo.kv_set(BACKOFF_KEY, clock.iso(clock.now() + timedelta(hours=self.backoff_hours)) or "")
        log.warning("Bing (Obscura) : %d réponses sans rapport de suite, pause de %g h", MAX_DECOYS, self.backoff_hours)

    def _take(self) -> bool:
        key = f"{BUDGET_KEY}{clock.to_paris(clock.now()).date().isoformat()}"
        used = int(self.repo.kv_get(key, "0") or 0)
        if used >= self.daily_cap:
            return False
        self.repo.kv_set(key, str(used + 1))
        return True

    def _run(self, query: str) -> str:
        url = f"{BING_URL}?{urlencode({'q': query, 'setlang': 'fr', 'cc': 'FR'})}"
        command = [self.exe, "fetch", url, "--timeout", str(PAGE_TIMEOUT_S), "--eval", RESULTS_JS]
        env = {k: v for k in _ENV if (v := os.environ.get(k))}  # third-party program: none of jobbot's secrets
        try:
            done = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace", env=env,
                                  timeout=PAGE_TIMEOUT_S + 15, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("Obscura impossible : %s", type(exc).__name__)
            return ""
        return done.stdout.strip() if done.returncode == 0 else ""
