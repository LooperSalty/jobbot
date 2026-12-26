"""Jooble offers found again on HelloWork (no network: scripted source)."""

from datetime import timedelta

import pytest

from jobbot import clock
from jobbot.apply.service import EXTERNAL_DETAIL, set_job_status
from jobbot.models import ApplyMethod, ContractType, JobStatus
from jobbot.sources import origin, registry
from jobbot.sources.base import SourceUnavailable
from jobbot.textutil import stable_id


class HelloWork:
    def __init__(self, cards=(), error=None, readable=True):
        self.cards, self.error, self.readable, self.queries = list(cards), error, readable, []

    def search(self, query):
        self.queries.append(query)
        if self.error:
            raise self.error
        yield from self.cards

    def fetch_details(self, job):
        if not self.readable:
            raise SourceUnavailable("403")
        return job.model_copy(update={"description": "Développement React et Node.js, débutants acceptés. " * 12})


@pytest.fixture
def make(make_job):
    def _make(source, n, **kw):
        base = {"title": "Développeur React / Node.js H/F", "company": "STORK Groupe", "location": "Nancy",
                "url": f"https://x.example/{source}/{n}", "apply_method": ApplyMethod.EXTERNAL, "description": "court",
                "contract_type": ContractType.CDI,
                "raw": {"board": "hellowork.com"}, "contact_email": None}
        return make_job(id=stable_id(source, str(n)), source=source, external_id=str(n), **{**base, **kw})
    return _make


def _waiting(ctx, job, status=JobStatus.SHORTLISTED):
    ctx.repo.save_job(job.model_copy(update={"status": status, "match_score": 80.0}))
    return job


def _use(monkeypatch, source):
    monkeypatch.setattr(registry, "_detail_source", lambda _ctx, _name: source)
    return source


def test_original_replaces_the_jooble_copy_and_is_scored(ctx, make, monkeypatch):
    job = _waiting(ctx, make("jooble", 1))
    twin = make("hellowork", 2, title="Développeur React/Node.js H/F", location="Nancy - 54", apply_method=ApplyMethod.HELLOWORK)
    source = _use(monkeypatch, HelloWork([make("hellowork", 3, company="Autre"), twin]))
    assert origin.find_original_offers(ctx) == 1
    assert (source.queries[0].keywords, source.queries[0].location.city) == ("Développeur React / Node.js", "Nancy")
    assert ctx.repo.get_job(job.id).status == JobStatus.SKIPPED
    stored = ctx.repo.get_job(twin.id)
    assert stored.match_score is not None and stored.status != JobStatus.NEW and "débutants" in stored.description


def test_known_original_needs_no_search_and_is_judged_again(ctx, make, monkeypatch):
    _known_original(ctx, make, monkeypatch, "Développement React. " * 40, rejected=False)

def test_known_original_still_unsuitable_stays_rejected(ctx, make, monkeypatch):
    _known_original(ctx, make, monkeypatch, "Expérience de 10 ans exigée en développement React. " * 12, rejected=True)


def _known_original(ctx, make, monkeypatch, description, *, rejected):
    _waiting(ctx, make("jooble", 1))
    known = _waiting(ctx, make("hellowork", 2, location="54000 Nancy", description=description),
                     JobStatus.FILTERED_OUT)
    source = _use(monkeypatch, HelloWork())
    assert origin.find_original_offers(ctx) == 1 and not source.queries
    assert (ctx.repo.get_job(known.id).status == JobStatus.FILTERED_OUT) is rejected


@pytest.mark.parametrize("other", [
    {"company": "Viveris"}, {"title": "Développeur PHP H/F"}, {"company": ""}, {"title": "Développeur Senior React / Node.js"},
    {"title": "Développeur React / Node.js / Angular"}, {"title": "Alternance Développeur React / Node.js"},
    {"contract_type": ContractType.ALTERNANCE}, {"location": "Lyon - 69"}, {"location": ""},
])
def test_another_offer_is_never_taken_for_the_original(ctx, make, monkeypatch, other):
    job = _waiting(ctx, make("jooble", 1))
    source = _use(monkeypatch, HelloWork([make("hellowork", 2, **other)]))
    assert origin.find_original_offers(ctx) == 0 and ctx.repo.get_job(job.id).status == JobStatus.SHORTLISTED
    origin.find_original_offers(ctx)
    assert len(source.queries) == 1  # not searched again before RETRY_DAYS


@pytest.mark.parametrize(("status", "readable"), [(JobStatus.NEW, False), (JobStatus.EXPIRED, True)])
def test_jooble_copy_stays_until_the_original_is_open_and_read(ctx, make, monkeypatch, status, readable):
    job = _waiting(ctx, make("jooble", 1))
    _waiting(ctx, make("hellowork", 2), status)
    _use(monkeypatch, HelloWork(readable=readable))
    assert origin.find_original_offers(ctx) == 0 and ctx.repo.get_job(job.id).status == JobStatus.SHORTLISTED


def test_one_broken_offer_does_not_stop_the_others(ctx, make, monkeypatch):
    _waiting(ctx, make("jooble", 1, title="Développeur Cassé"))
    _waiting(ctx, make("jooble", 2))
    source = _use(monkeypatch, HelloWork([make("hellowork", 3)]))
    search = source.search
    source.search = lambda q: (_ for _ in ()).throw(ValueError("carte")) if "Cassé" in q.keywords else search(q)
    assert origin.find_original_offers(ctx) == 1


def test_same_title_in_another_known_town_is_another_offer(ctx, make, monkeypatch):
    _waiting(ctx, make("jooble", 1))
    _waiting(ctx, make("hellowork", 2, location="Metz - 57"), JobStatus.SHORTLISTED)
    _use(monkeypatch, HelloWork())
    assert origin.find_original_offers(ctx) == 0


def test_searches_are_capped_and_stop_when_blocked(ctx, make, monkeypatch):
    for n in range(origin.MAX_SEARCHES + 3):
        _waiting(ctx, make("jooble", n, title=f"Développeur React {n}{n}"))
    source = _use(monkeypatch, HelloWork())
    origin.find_original_offers(ctx)
    assert len(source.queries) == origin.MAX_SEARCHES
    blocked = _use(monkeypatch, HelloWork(error=SourceUnavailable("bloqué")))
    assert origin.find_original_offers(ctx) == 0 and len(blocked.queries) == 1


def test_attempted_old_or_other_offers_are_left_alone(ctx, make, monkeypatch):
    tried = _waiting(ctx, make("jooble", 1), JobStatus.NEEDS_MANUAL)
    set_job_status(ctx, tried, JobStatus.NEEDS_MANUAL, "Envoi tenté mais confirmation absente")
    _waiting(ctx, make("jooble", 2, found_at=clock.now() - timedelta(days=90)))
    _waiting(ctx, make("adzuna", 3))
    source = _use(monkeypatch, HelloWork())
    assert origin.find_original_offers(ctx) == 0 and not source.queries
    handed = _waiting(ctx, make("jooble", 4), JobStatus.NEEDS_MANUAL)
    set_job_status(ctx, handed, JobStatus.NEEDS_MANUAL, EXTERNAL_DETAIL)
    origin.find_original_offers(ctx)
    assert len(source.queries) == 1
