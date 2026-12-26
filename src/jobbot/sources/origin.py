"""Offers only known through Jooble, found again on HelloWork where jobbot can apply.

Jooble's links sit behind a robot check, but many of its ads come from HelloWork (``raw["board"]``) or are published
there too. The same offer (company, town and title all equal) is looked up among the HelloWork offers already stored,
then through a few HelloWork searches per run. Once the original has been read in full, the Jooble copy leaves the
queue and the original is scored like any other offer: its full text decides, not Jooble's snippet.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import TYPE_CHECKING

from jobbot import clock
from jobbot.config import LocationPref
from jobbot.models import ContractType, JobOffer, JobStatus
from jobbot.sources.base import SearchQuery, SourceUnavailable
from jobbot.textutil import normalize, normalize_company

if TYPE_CHECKING:
    from jobbot.context import AppContext

log = logging.getLogger(__name__)

MAX_SEARCHES = 10  # per run: HelloWork keeps 5 s between two requests
RETRY_DAYS = 7
RADIUS_KM = 20
SEARCH_AGE_DAYS = 60
SEARCHED_PREFIX = "origin:hellowork:"  # + job id → date of the last fruitless search
_GENDER = re.compile(r"\(?\b[hfmx]\s*/\s*[hfmx](?:\s*/\s*[a-z]+)?\b\)?", re.I)
_NOISE = frozenset({"h", "f", "m", "x", "hf", "fh", "nb", "cdi", "cdd", "de", "du", "des", "d", "en", "et", "a", "la", "le", "les"})


def find_original_offers(ctx: AppContext) -> int:
    """Replace the waiting Jooble offers by their HelloWork original; returns how many were found."""
    from jobbot.sources.registry import _detail_source

    waiting = _waiting(ctx)
    source = _detail_source(ctx, "hellowork") if waiting else None
    if source is None:
        return 0
    known = [job for job in ctx.repo.list_jobs() if job.source == "hellowork"]
    found = searches = 0
    for job in waiting:
        try:
            twin = next((k for k in known if _same_offer(job, k)), None)
            if twin is None and searches < MAX_SEARCHES and _may_search(ctx, job):
                searches += 1
                twin = next((card for card in source.search(_query(job)) if _same_offer(job, card)), None)
                if twin is None:
                    ctx.repo.kv_set(SEARCHED_PREFIX + job.id, clock.iso(clock.now()) or "")
            found += int(twin is not None and _replace(ctx, job, twin))
        except SourceUnavailable as exc:
            log.warning("Offres d'origine : recherche HelloWork arrêtée (%s)", exc)
            searches = MAX_SEARCHES
        except Exception:  # one unreadable offer never stops the others, nor comes back first at every run
            log.exception("Offre d'origine de %s introuvable", job.id)
            ctx.repo.kv_set(SEARCHED_PREFIX + job.id, clock.iso(clock.now()) or "")
    if waiting:
        log.info("Offres Jooble retrouvées sur HelloWork : %d sur %d (%d recherche(s))", found, len(waiting), searches)
    return found


def _waiting(ctx: AppContext) -> list[JobOffer]:
    """Recent Jooble offers kept but never attempted: those published by HelloWork first, then the best scores."""
    from jobbot.apply.service import EXTERNAL_DETAIL

    oldest = clock.now() - timedelta(days=ctx.settings.search.max_age_days)
    jobs = [job for job in ctx.repo.list_jobs((JobStatus.SHORTLISTED, JobStatus.DOCS_READY, JobStatus.NEEDS_MANUAL))
            if job.source == "jooble" and job.found_at >= oldest and normalize_company(job.company)
            and (job.status != JobStatus.NEEDS_MANUAL or job.raw.get("apply_detail") == EXTERNAL_DETAIL)]
    return sorted(jobs, key=lambda job: (job.raw.get("board") != "hellowork.com", -(job.match_score or 0)))


def _may_search(ctx: AppContext, job: JobOffer) -> bool:
    last = clock.parse_dt(ctx.repo.kv_get(SEARCHED_PREFIX + job.id))
    return last is None or clock.now() - last >= timedelta(days=RETRY_DAYS)


def _query(job: JobOffer) -> SearchQuery:
    town = re.split(r"\s*[,(]|\s+-\s+", job.location)[0].strip()
    return SearchQuery(keywords=" ".join(_GENDER.sub(" ", job.title).split()).strip(" -"), max_age_days=SEARCH_AGE_DAYS,
                       location=LocationPref(city=town, radius_km=RADIUS_KM) if town else None)


def _town(location: str) -> str:
    """« Nancy », « Nancy - 54 », « 54000 Nancy » → « nancy »."""
    return re.sub(r"\d+", " ", normalize(re.split(r"\s*[,(]|\s+-\s+", location or "")[0])).strip()


def _words(title: str) -> frozenset[str]:
    text = normalize(title).replace("/", " ").replace("full stack", "fullstack").replace("full-stack", "fullstack")
    return frozenset(w for w in text.split() if w.strip("-")) - _NOISE


def _same_offer(job: JobOffer, other: JobOffer) -> bool:
    """Strict on purpose: one more word (« Senior », « Alternance », « Angular ») is another position."""
    mine, theirs = normalize_company(job.company), normalize_company(other.company)
    if not theirs or not (mine == theirs or min(len(mine), len(theirs)) >= 4
                          and (f" {mine} " in f" {theirs} " or f" {theirs} " in f" {mine} ")):
        return False
    if not _town(job.location) or _town(job.location) != _town(other.location):
        return False
    contracts = {job.contract_type, other.contract_type} - {ContractType.OTHER}
    return len(contracts) < 2 and bool(_words(job.title)) and _words(job.title) == _words(other.title)


def _replace(ctx: AppContext, job: JobOffer, twin: JobOffer) -> bool:
    """False (the Jooble offer stays) unless the original is open and was read in full."""
    from jobbot.apply.service import set_job_status
    from jobbot.matching.match import score_one
    from jobbot.sources.registry import DETAILS_MIN_CHARS, ensure_details

    ctx.repo.upsert_job(twin)
    stored = ctx.repo.get_job(twin.id) or twin
    full = ensure_details(ctx, stored)
    if len(full.description or "") < DETAILS_MIN_CHARS or full.status in (JobStatus.EXPIRED, JobStatus.FAILED):
        return False
    set_job_status(ctx, job, JobStatus.SKIPPED, f"Offre d'origine trouvée sur HelloWork : {twin.url}")
    # Never scored, set aside as a copy of the Jooble offer, or rejected on its short card: judged on its own text.
    copy = full.status == JobStatus.SKIPPED and any("Doublon" in reason for reason in full.match_reasons)
    on_card = full.status == JobStatus.FILTERED_OUT and len(stored.description or "") < DETAILS_MIN_CHARS
    if full.status == JobStatus.NEW or copy or on_card:
        ctx.repo.update_job_status(full.id, JobStatus.NEW)
        score_one(ctx, ctx.repo.get_job(full.id) or full)
    return True
