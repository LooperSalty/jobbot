"""Follow a recruiter's instruction to write to someone else, or flag a careers link.

« Adressez-vous à Mme X (x@acme.fr) » in a reply to one of our e-mails: the application is sent to that address at
once, the follow-ups go there too, and the address comes first for the company's next applications.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

from jobbot import clock
from jobbot.context import AppContext
from jobbot.mail.classify import fold
from jobbot.mail.matching import WEBMAIL_DOMAINS, domain_of
from jobbot.mail.messages import InboundMessage, ReplyCategory
from jobbot.mail.parsing import strip_quoted
from jobbot.models import Application, ApplicationEvent, ApplicationStatus, Company, ContactEmail
from jobbot.textutil import EMAIL_RE, extract_emails, stable_id

_REQUEST = re.compile(r"(?:postul|candidatur|recrut|apply|application).{0,180}(?:adress|envoy|transmet|send|via|site|portail|platform|plateforme)|(?:adress|envoy|transmet|send).{0,100}(?:candidatur|cv|application)", re.I | re.S)
_URL = re.compile(r"https?://[^\s<>\"']+", re.I)
# All read on folded text, in the sentence that holds the address.
_VERB = r"(?:envoy|adress|transmet|contact|ecri|postul|candidat|depos|send|apply|submit|forward|write)"
_SEND = re.compile(r"adresse[rz]|envoye[rz]|transmett(?:re|ez)|dirige[rz]|depose[rz]|faire parvenir|postule[rz]|candidate[rz]|"
                   r"\b(?:send|submit|forward|apply)\b")
_APPLICATION = re.compile(r"candidature|\bcv\b|curriculum|dossier|lettre de motivation|postule|candidate[rz]|"
                          r"\b(?:application|resume|apply)\b")
_CONTACT = re.compile(r"adressez-vous|vous adresser|rapprochez-vous|vous rapprocher|contacte[rz]|(?:prendre|prenez) contact|"
                      r"ecri(?:re|vez)|voi?yez avec|voir avec|joindre|joignez|please contact|"
                      r"you (?:can|may|should) contact|reach out|get in touch")
# A contact for anything but the application (absence, question, complaint, appointment…).
_OTHER_MATTER = re.compile(r"question|reclamation|empechement|absen|renseignement|information|retard|annul|modif|probleme|"
                           r"litige|besoin|away|out of (?:the )?office")
# They forward it themselves, forbid it, or the address is a service unrelated to the application.
_NOT_FOR_US = re.compile(
    r"\b(?:je|nous) (?:transmet|transfer|fais suivre|faisons suivre)|(?:j'ai|avons) (?:transmis|transfere|fait suivre)|"
    r"urgen|support|assistance|factur|newsletter|desinscri|desabonn|unsubscribe|rgpd|gdpr|donnees personnelles|"
    r"confidentialite|privacy|droit d'acces|inutile|pas la peine|pas necessaire|no need|"
    rf"\bne (?:pas|plus) (?:(?:nous|me|vous|lui|l') ?)*{_VERB}|\b(?:ne |n')(?:(?:nous|me|lui|l') ?)*{_VERB}\w*(?:-\w+)? (?:pas|plus)|"
    rf"\b(?:do not|don't|not|never) (?:\w+ )?{_VERB}")
_SENTENCE_END = re.compile(r"(?<!\bM)(?<!\bMr)(?<!\bDr)(?<!\bMme)[.!?;](?=\s)|(?<!:)\n\s*\n")
_WINDOW = 200
CHANNEL = "email"  # the spontaneous quota is spent by the morning campaign


def _sentence_around(body: str, start: int, end: int) -> str:
    before = _SENTENCE_END.split(body[max(0, start - _WINDOW):start])[-1]
    return before + " " + _SENTENCE_END.split(body[end:end + _WINDOW])[0]


def instructed_addresses(body: str, *, application_only: bool = False) -> list[str]:
    """Addresses the recruiter explicitly asks to send the application to or — unless ``application_only`` — to
    contact about it (never a signature, nor a contact for another matter)."""
    found: dict[str, None] = {}
    for match in EMAIL_RE.finditer(body):
        sentence = fold(_sentence_around(body, match.start(), match.end()))
        if _NOT_FOR_US.search(sentence):
            continue
        send = _SEND.search(sentence) and _APPLICATION.search(sentence)
        contact = not application_only and _CONTACT.search(sentence) and not _OTHER_MATTER.search(sentence)
        if send or contact:
            found.setdefault(match.group().strip(".").lower())
    return list(found)


def follow_redirect(ctx: AppContext, app: Application, msg: InboundMessage, *, strong: bool,
                    category: ReplyCategory = "other") -> str:
    """Follow an explicit reply on an existing thread. Unclear requests and sites remain for the user to handle.
    A refusal or an automatic reply must name the application itself; an interview is never answered this way."""
    if not strong or msg.is_bounce or app.id is None:
        return ""
    body = strip_quoted(msg.body_text or "")[:6000].replace("\r\n", "\n")
    known = {msg.from_addr.lower(), (app.email_to or "").lower(), ctx.profile.identity.email.lower()}
    wary = category in ("auto_reply", "rejection")
    targets = [a for a in instructed_addresses(body, application_only=wary) if a not in known]
    if len(targets) == 1 and category != "interview" and _from_the_company(app, msg):
        result = _send_to_address(ctx, app, targets[0], msg)
        if "à vérifier" in result:
            _notify(ctx, f"{app.company_name} : {result}")
        return result
    others = [a for a in extract_emails(body) if a not in known]
    urls = [u.rstrip(".,;)") for u in _URL.findall(body) if urlparse(u).hostname]
    if targets or (_REQUEST.search(body) and (others or urls)):
        target = (targets or others or urls)[0]
        _notify(ctx, f"{app.company_name} demande de postuler ici : {target}")
        return f"Redirection à vérifier : {target}"
    return ""


def _from_the_company(app: Application, msg: InboundMessage) -> bool:
    """A proven sender at the address or domain we wrote to: a forged reply must not get the CV sent elsewhere."""
    sender, contacted = msg.from_addr.lower(), (app.email_to or "").lower()
    domain = domain_of(sender)
    return msg.authenticated and bool(domain) and (
        sender == contacted or (domain == domain_of(contacted) and domain not in WEBMAIL_DOMAINS))


def _notify(ctx: AppContext, text: str) -> None:
    from jobbot.notify import notify

    notify(ctx, "Candidature à poursuivre", text, level="important")


def _done_key(app_id: int | None, address: str) -> str:
    return "inbox:redirect:" + stable_id(str(app_id), address)


def _send_to_address(ctx: AppContext, app: Application, address: str, msg: InboundMessage) -> str:
    from jobbot.mail.mailer import build_mailer, is_valid_address
    from jobbot.outreach._extract import ROLE_EXCLUDE
    from jobbot.pacing import Pacer
    from jobbot.preferences import effective_mode

    if ctx.repo.kv_get(_done_key(app.id, address)) or ctx.repo.find_applications_by_email(address):
        return f"Contact déjà sollicité : {address}"
    domain = domain_of(address)
    if (not is_valid_address(address) or ROLE_EXCLUDE.match(address.split("@", 1)[0]) or domain in WEBMAIL_DOMAINS
            or ctx.repo.is_blacklisted(address, domain) or effective_mode(ctx.settings) != "auto"):
        return f"Redirection à vérifier : {address}"
    pacer = Pacer(ctx.repo, ctx.settings.limits)
    if pacer.remaining(CHANNEL) <= 0:
        return f"Redirection à vérifier (quota du jour atteint) : {address}"
    mailer = build_mailer(ctx)
    if mailer is None:
        return f"Redirection à vérifier (envoi d'e-mails non configuré) : {address}"
    contact = ContactEmail(email=address, source="manual", kind="recruitment", confidence=1.0)
    email = _build_email(ctx, app, contact, mailer, msg)
    if email is None:
        return f"Redirection à vérifier (CV) : {address}"
    sent = mailer.send(email)
    if ctx.dry_run:
        return f"Candidature simulée à {address}"
    for used in (address, (app.email_to or "").lower()):  # never sent back and forth between two contacts
        ctx.repo.kv_set(_done_key(app.id, used), clock.iso(clock.now()) or "1")
    pacer.record(CHANNEL, True, f"redirection {app.company_name}")
    _move_application(ctx, app, address, sent.message_id)
    if app.company_id:
        ctx.repo.update_company(app.company_id, lambda company: _with_first_contact(company, contact))
    return f"Candidature renvoyée à {address}"


def _build_email(ctx: AppContext, app: Application, contact: ContactEmail, mailer, msg: InboundMessage):
    """The offer's or the spontaneous application's e-mail for ``contact``; None when its documents need a check."""
    from jobbot.apply.email_apply import EmailApplier
    from jobbot.documents.service import prepare_documents
    from jobbot.outreach._compose import GENERIC_GREETING, build_email, documents_match_target, with_greeting

    job = ctx.repo.get_job(app.job_id) if app.job_id else None
    company = ctx.repo.get_company(app.company_id) if app.company_id else None
    if job is not None:
        docs = ctx.repo.latest_documents(job_id=job.id) or prepare_documents(ctx, job=job)
    elif company is not None:
        docs = prepare_documents(ctx, company=company)
    else:
        return None
    if not Path(docs.cv_pdf or "").is_file() or docs.truth_warnings or (job is None and not documents_match_target(ctx, docs)):
        return None
    if job is not None:
        email = EmailApplier(ctx, mailer).build_email(job.model_copy(update={"contact_email": contact.email}), docs)
    else:
        email = build_email(ctx, company, contact, docs)
    who = " ".join((msg.from_name or msg.from_addr).split())[:80]
    greeting = f"{GENERIC_GREETING}\n\nJe vous écris sur l'indication de {who}."
    return email.model_copy(update={"body": with_greeting(email.body, greeting), "application_id": app.id})


def _move_application(ctx: AppContext, app: Application, address: str, message_id: str) -> None:
    """The conversation goes on with the new contact: replies are matched to it and follow-ups are sent there."""
    from jobbot.followup import compute_next_followup

    now = clock.now()
    current = ctx.repo.get_application(app.id) or app
    keep = current.status in (ApplicationStatus.INTERVIEW, ApplicationStatus.OFFER)
    moved = current.model_copy(update={
        "email_to": address, "email_message_id": message_id,
        "email_thread_ids": [*current.email_thread_ids, message_id], "last_contact_at": now,
        **({} if keep else {"applied_at": now, "status": ApplicationStatus.APPLIED, "last_response_at": None, "followup_count": 0}),
    })
    ctx.repo.update_application(
        moved.model_copy(update={"next_followup_at": compute_next_followup(moved, ctx.settings.followup)}))
    ctx.repo.add_event(ApplicationEvent(application_id=app.id, at=now, kind="note",
                                        detail=f"Candidature renvoyée à {address} à la demande du recruteur"))


def _with_first_contact(company: Company, contact: ContactEmail) -> Company:
    others = [c for c in company.contacts if c.email.lower() != contact.email]
    return company.model_copy(update={"contacts": [contact, *others]})
