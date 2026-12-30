"""outreach._obscura: Bing through a headless browser once the Brave budget is spent (no browser, no network)."""

from __future__ import annotations

import base64
import dataclasses
import json
import subprocess

import httpx
import pytest

from jobbot.outreach import _brave, _obscura, domains, people


def _href(url: str) -> str:
    return "https://www.bing.com/ck/a?p=x&u=a1" + base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")


GOOD = json.dumps([[_href("https://www.acme-logiciels.fr/contact"), "Acme Logiciels"],
                   ["https://www.societe.com/acme", "ACME"]])
DECOY = json.dumps([[_href("https://www.poker.example/"), "Poker en ligne"]])


@pytest.fixture
def browser(monkeypatch):
    """(queue of outputs, commands run)."""
    outputs, calls = [], []

    def run(command, **options):
        calls.append((command, options))
        return subprocess.CompletedProcess(command, 0, stdout=outputs.pop(0), stderr="")

    monkeypatch.setattr(_obscura.subprocess, "run", run)
    monkeypatch.setattr(_obscura, "_sleep", lambda s: None)
    monkeypatch.setattr(_obscura, "_STATE", _obscura._State())
    return outputs, calls


def _engine(repo, cap=10):
    return _obscura.BrowserEngine(exe="obscura", repo=repo, daily_cap=cap, backoff_hours=6)


def test_results_are_decoded_and_secrets_never_reach_the_browser(repo, browser, monkeypatch):
    monkeypatch.setenv("SMTP_PASSWORD", "secret")
    outputs, calls = browser
    outputs.append(GOOD)
    results = _engine(repo).search("Acme Logiciels Metz", "Acme Logiciels")
    assert results[0] == ("https://www.acme-logiciels.fr/contact", "Acme Logiciels") and len(results) == 2
    command, options = calls[0]
    assert "q=Acme+Logiciels+Metz" in command[2] and "--stealth" not in command
    assert "SMTP_PASSWORD" not in options["env"]


def test_daily_cap(repo, browser):
    browser[0].extend([GOOD, GOOD])
    engine = _engine(repo, cap=1)
    assert engine.search("Acme", "Acme") and engine.search("Acme", "Acme") == []
    assert len(browser[1]) == 1


def test_three_decoys_in_a_row_pause_the_engine(repo, browser):
    browser[0].extend([DECOY, "", GOOD, DECOY, DECOY, "pas du json"])
    engine = _engine(repo)
    assert [bool(engine.search("Acme", "Acme")) for _ in range(6)] == [False, False, True, False, False, False]
    assert engine.search("Acme", "Acme") == [] and len(browser[1]) == 6  # paused: nothing is run


def test_only_used_once_the_brave_budget_is_spent(repo, browser, make_company, monkeypatch):
    browser[0].extend([GOOD, GOOD])
    monkeypatch.setattr(people, "searxng_search", lambda *a: [])
    spent = _brave.BraveEngine(api_key="k", repo=repo, monthly_cap=0, browser=_engine(repo))
    with httpx.Client() as client:
        assert domains._brave(client, "Acme Logiciels Metz", spent, "Acme Logiciels") == ["acme-logiciels.fr"]
        assert people._search_titles(client, make_company(name="Acme Logiciels"), spent) == ["Acme Logiciels", "ACME"]


def test_brave_for_attaches_the_browser_when_installed(ctx, monkeypatch):
    keyed = dataclasses.replace(ctx, secrets=ctx.secrets.model_copy(update={"brave_api_key": "k"}))
    monkeypatch.setattr(_brave, "find_cli", lambda name: None)
    assert _brave.brave_for(keyed).browser is None
    monkeypatch.setattr(_brave, "find_cli", lambda name: f"/bin/{name}")
    engine = _brave.brave_for(keyed).browser
    assert (engine.exe, engine.daily_cap) == ("/bin/obscura", ctx.settings.night.max_browser_queries)
