"""Automatic applications on employers' own sites and ATS forms.

Any public https page is tried, except boards behind a login or a robot check. Only the form holding both a CV upload
and an e-mail field is filled, and it is submitted only when every required field has a sure answer; captcha, login,
unknown required box or missing confirmation → left to the user.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Error as PlaywrightError

from jobbot.apply.assisted import ACCOUNT_REQUIRED, CLOSED_RE, _fill_known_ats, _open_apply_form, detect_ats
from jobbot.apply.base import ApplyResult
from jobbot.apply.browser import body_text, detect_blocker, dismiss_cookie_banner, screenshot
from jobbot.apply.formfill import _check, fill_fields, make_resolver, upload_documents
from jobbot.apply.formscan import locate, scan_fields
from jobbot.models import ApplyMethod, JobOffer, JobStatus, TailoredDocuments
from jobbot.sources.public_page import is_safe_url, resolves_public
from jobbot.textutil import normalize

log = logging.getLogger(__name__)
# Boards behind a login or a robot check (or whose links must not be followed by a robot): never automated.
_BOARDS = re.compile(r"(?:^|\.)(?:jooble\.org|indeed\.(?:com|fr)|adzuna\.fr|linkedin\.com|hellowork\.com|"
                     r"francetravail\.fr)$")
_SUCCESS = re.compile(r"application (?:has been |was |successfully )?(?:submitted|received)|"
                      r"thank you for (?:your application|applying)|"
                      r"candidature (?:a bien été |a été |est |bien )?"
                      r"(?:envoyée|reçue|transmise|enregistrée|déposée|prise en compte)|"
                      r"merci (?:pour votre candidature|d.avoir postulé)|bien reçu votre candidature", re.I)
_EMAIL_SEL = "input[type=email], input[name*=email i], input[autocomplete=email]"
_SUBMIT = re.compile(r"postul|candidat|envoy|soumet|submit|apply|\bsend\b|valider", re.I)
_THIRD_PARTY = re.compile(r"\b(?:avec|with|via)\b", re.I)  # « Postuler avec LinkedIn »
_PRIVACY = re.compile(r"donnees (?:a caractere )?personnelles|rgpd|gdpr|confidentialite|privacy|personal data")
_OTHER_CONSENT = re.compile(r"newsletter|certif|attest|partenaire|partner|commercial|marketing|conditions generales|terms")
# Hosts whose form questions may reach the model together with the profile (the whole host is the platform's own).
_TRUSTED_ATS = re.compile(r"(?:^|\.)(?:greenhouse\.io|lever\.co|teamtailor\.com|flatchr\.io|smartrecruiters\.com|"
                          r"workable\.com|recruitee\.com|taleez\.com|digitalrecruiters\.com|jobaffinity\.fr)$")
_TITLE_NOISE = frozenset({"alternance", "alternant", "alternante", "apprentissage", "apprenti", "stage", "stagiaire",
                          "junior", "confirme", "avec", "pour", "dans"})
CONFIRM_POLLS = 8  # seconds


def supported_url(url: str | None) -> bool:
    if not is_safe_url(url):
        return False
    parsed = urlparse(url)
    return (parsed.scheme == "https" and not parsed.username and not parsed.password
            and not _BOARDS.search(parsed.hostname or "") and detect_ats(url) not in ACCOUNT_REQUIRED)


def _trusted_ats(*urls: str) -> bool:
    return all(_TRUSTED_ATS.search(urlparse(u).hostname or "") for u in urls)


def _reachable(url: str) -> bool:
    """Checked again after each redirection: the page (and the form's frame) may have led to another host."""
    return supported_url(url) and resolves_public(urlparse(url).hostname or "")


def _all_text(page) -> str:
    return "\n".join(body_text(frame.locator("body"), limit=12000) for frame in page.frames)


def _shows_the_job(title: str, text: str) -> bool:
    """At least half of the title's words are on the page: not a general form reached after the offer was removed."""
    words = {w for w in re.findall(r"[a-z0-9+#.]{4,}", normalize(title))} - _TITLE_NOISE
    seen = normalize(text)
    return bool(words) and 2 * sum(w in seen for w in words) >= len(words)


def _application_form(page):
    """(frame, form) of the only form with a CV upload and an e-mail field, else None."""
    found = []
    for frame in page.frames:
        if frame != page.main_frame and not supported_url(frame.url):
            continue
        forms = frame.locator("form").filter(has=frame.locator("input[type=file]")).filter(has=frame.locator(_EMAIL_SEL))
        found.extend((frame, forms.nth(i)) for i in range(forms.count()))
    return found[0] if len(found) == 1 else None


def _submit_buttons(form) -> list:
    buttons = form.locator("button, input[type=submit]")
    visible = [b for b in (buttons.nth(i) for i in range(buttons.count())) if b.is_visible()]
    labels = [(b, b.evaluate("e => e.innerText || e.value || ''")) for b in visible]
    return [b for b, label in labels if _SUBMIT.search(label) and not _THIRD_PARTY.search(label)]


def _manual(detail: str, *, attempted: bool = False) -> ApplyResult:
    return ApplyResult(ok=False, status=JobStatus.NEEDS_MANUAL, method=ApplyMethod.EXTERNAL, detail=detail,
                       attempted=attempted)


class ExternalApplier:
    channel = "external"

    def __init__(self, ctx, browser, answerer_factory):
        self.ctx, self.browser, self.answerer_factory = ctx, browser, answerer_factory

    def can_apply(self, job: JobOffer) -> bool:
        return supported_url(job.apply_url or job.url)

    def apply(self, job: JobOffer, docs: TailoredDocuments) -> ApplyResult:
        before, self._submitted = set(self.browser.pages), False
        try:
            return self._apply(self.browser.new_page(), job, docs)
        except Exception as exc:
            log.warning("Formulaire externe non terminé : %s", exc)
            return _manual("Formulaire externe interrompu : vérifie son état avant de réessayer.",
                           attempted=self._submitted)
        finally:
            for page in set(self.browser.pages) - before:  # the form may have opened its own tab
                try:
                    page.close()
                except PlaywrightError:
                    pass

    def _apply(self, page, job: JobOffer, docs: TailoredDocuments) -> ApplyResult:
        url = job.apply_url or job.url
        if not _reachable(url):
            return _manual("Site introuvable ou non public.")
        response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1500)
        if not _reachable(page.url):
            return _manual("Redirection vers un site externe non pris en charge.")
        if (response and response.status in (404, 410)) or CLOSED_RE.search(body_text(page, limit=6000)):
            return ApplyResult(ok=False, status=JobStatus.EXPIRED, method=ApplyMethod.EXTERNAL,
                               detail="Offre fermée ou introuvable.")
        if response and response.status in (401, 403, 429, 503):
            return _manual(f"Site fermé aux robots (HTTP {response.status}).")
        dismiss_cookie_banner(page)
        offer_text = f"{page.title()} {_all_text(page)}"
        page = _open_apply_form(self.browser, page)
        if not _reachable(page.url):
            return _manual("Formulaire ouvert sur un site externe non pris en charge.")
        blocker = detect_blocker(page)
        if blocker:
            return _manual(f"Formulaire bloqué : {blocker[1]}")
        found = _application_form(page)
        if found is None:
            return _manual("Formulaire de candidature non reconnu.")
        frame, form = found
        if frame != page.main_frame and not _reachable(frame.url):
            return _manual("Formulaire ouvert sur un site externe non pris en charge.")
        ats = detect_ats(frame.url)
        answerer = self.answerer_factory(job)
        form_host = urlparse(frame.url).hostname
        if not _trusted_ats(page.url, frame.url):  # an unknown site's questions never reach the model together with the profile
            answerer.llm = None
        if not _shows_the_job(job.title, f"{offer_text} {page.title()} {_all_text(page)}"):
            return _manual("Le poste n'apparaît pas sur la page du formulaire : offre peut-être retirée.")
        if not self._required_boxes(form):
            return _manual("Une case obligatoire nécessite ton intervention.")
        _fill_known_ats(frame, ats, self.ctx.profile)
        upload = upload_documents(form, docs)
        # Other checkboxes are never ticked automatically: their choice stays with the user.
        report = fill_fields(form, [f for f in scan_fields(form) if f.kind != "checkbox"],
                             make_resolver(self.ctx.profile, docs, answerer))
        missing = [f.label or f.hints or "champ obligatoire" for f in scan_fields(form)
                   if f.required and not f.disabled and not f.is_filled]
        if upload.problems or report.missing or missing:
            problems = dict.fromkeys([*upload.problems, *report.missing, *missing])
            return _manual("Champs ou documents à vérifier : " + "; ".join(list(problems)[:5]))
        names = [Path(p).name for p in (docs.cv_pdf, docs.cv_docx) if p]
        has_cv = form.locator("input[type=file]").evaluate_all(
            "(els, names) => els.some(e => Array.from(e.files || []).some(f => names.includes(f.name)))", names)
        if not has_cv:
            return _manual("CV non joint au formulaire : candidature à terminer manuellement.")
        if urlparse(frame.url).hostname != form_host or not _reachable(page.url) or detect_blocker(page):
            return _manual("Formulaire bloqué ou redirigé : candidature à terminer manuellement.")
        buttons = _submit_buttons(form)
        if len(buttons) != 1 or not buttons[0].is_enabled():
            return _manual("Bouton d'envoi impossible à identifier de façon unique.")
        if self.ctx.dry_run:
            return ApplyResult(ok=True, status=JobStatus.SKIPPED, method=ApplyMethod.EXTERNAL,
                               detail="Simulation : formulaire préparé sans envoi.")
        if _SUCCESS.search(_all_text(page)):
            return _manual("Confirmation déjà présente avant l'envoi : état à vérifier.")
        self._submitted = True
        buttons[0].click(timeout=5000)
        for _ in range(CONFIRM_POLLS):
            page.wait_for_timeout(1000)
            if _SUCCESS.search(_all_text(page)):
                return ApplyResult(ok=True, status=JobStatus.APPLIED, method=ApplyMethod.EXTERNAL,
                                   detail=f"Candidature confirmée sur {urlparse(url).hostname}.")
        shot = screenshot(self.ctx, page, f"externe-{job.external_id}")
        return _manual("Envoi tenté mais confirmation absente : vérifie avant toute nouvelle tentative."
                       + (f" Capture : {shot}" if shot else ""), attempted=True)

    def _required_boxes(self, form) -> bool:
        """False when a required box is left to the user. Only the consent to process the application's data is
        ticked, and only when ``external_accept_privacy`` says so."""
        for field in scan_fields(form):
            if field.kind != "checkbox" or not field.required or field.is_filled:
                continue
            label = normalize(field.label)
            if (not self.ctx.settings.external_accept_privacy or len(field.keys) != 1
                    or not _PRIVACY.search(label) or _OTHER_CONSENT.search(label)):
                return False
            if not _check(locate(form, field.keys[0])):
                return False
        return True
