import dataclasses
from datetime import timedelta

import pytest

from jobbot import clock
from jobbot.followup import _thread_chain
from jobbot.mail.mailer import SentEmail
from jobbot.mail.messages import InboundMessage
from jobbot.mail.parsing import parse_message
from jobbot.mail.redirect import follow_redirect, instructed_addresses
from jobbot.models import Application, ApplicationStatus, ApplyMethod, TailoredDocuments


@pytest.mark.parametrize(("body", "expected"), [
    ("Bonjour,\nMerci d'adresser votre candidature à recrutement@acme.fr.\nCordialement", ["recrutement@acme.fr"]),
    ("Adressez-vous à M. Dupont (marc.dupont@acme.fr), notre directeur technique.", ["marc.dupont@acme.fr"]),
    ("Je vous invite à contacter Mme Martin :\n\nj.martin@groupe-acme.com", ["j.martin@groupe-acme.com"]),
    ("Je vous transmets les coordonnées de la RH, contactez-la : rh@acme.fr", ["rh@acme.fr"]),
    ("Please send your application to jobs@acme.com.", ["jobs@acme.com"]),
    ("Merci de votre envoi. Bonne journée.\n\nJulie Martin\nj.martin@acme.fr", []),
    ("Je transmets votre candidature à j.martin@acme.fr.", []),
    ("Pour toute demande urgente, contactez accueil@acme.fr.", []),
    ("Pour exercer votre droit d'accès, écrivez à dpo@acme.fr.", []),
    ("Merci de ne pas envoyer de CV à contact@acme.fr.", []),
    ("Je ne gère pas le recrutement, n'hésitez pas à envoyer votre CV à rh@acme.fr", ["rh@acme.fr"]),
    ("En mon absence, veuillez contacter paul@acme.fr", []),
    ("Nous ne donnons pas suite à votre candidature. Pour toute question, contactez marie@acme.fr", []),
    ("Votre entretien est confirmé. En cas d'empêchement, contactez lea@acme.fr", []),
    ("Marie Martin\nContact : marie.m@acme.fr", []),
    ("Il est inutile d'envoyer votre CV à rh@acme.fr", []),
    ("N'envoyez plus votre candidature à rh@acme.fr", []),
    ("Pour toute réclamation, écrivez à qualite@acme.fr", []),
    ("Please do not send your application to jobs@acme.com", []),
])
def test_only_explicit_instructions_are_read(body, expected):
    assert instructed_addresses(body) == expected


class Mailer:
    sender = "moi@example.com"

    def __init__(self):
        self.sent = []

    def send(self, email):
        self.sent.append(email)
        return SentEmail(to=email.to, subject=email.subject, message_id=f"<new{len(self.sent)}@x>", kind=email.kind,
                         sent_at=clock.now(), dry_run=False)


@pytest.fixture
def world(ctx, make_company, monkeypatch, tmp_path):
    live = dataclasses.replace(ctx, dry_run=False, settings=ctx.settings.model_copy(update={"warmup_days": 0}))
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4")
    docs = TailoredDocuments(cv_pdf=str(cv), email_subject="Candidature", email_body="Bonjour,\n\nVoici mon CV.",
                             created_at=clock.now())
    mailer, notices = Mailer(), []
    monkeypatch.setattr("jobbot.mail.mailer.build_mailer", lambda _ctx: mailer)
    monkeypatch.setattr("jobbot.documents.service.prepare_documents", lambda _ctx, **_kw: docs)
    monkeypatch.setattr("jobbot.notify.notify", lambda *a, **_k: notices.append(a))
    company = make_company()
    live.repo.upsert_company(company)
    app = live.repo.create_application(Application(
        company_id=company.id, company_name=company.name, method=ApplyMethod.EMAIL, applied_at=clock.now(),
        email_to="contact@acme-logiciels.fr", email_message_id="<old@x>", email_thread_ids=["<old@x>"],
        status=ApplicationStatus.RESPONSE, last_response_at=clock.now()))
    return live, app, mailer, notices


def _reply(body, sender="contact@acme-logiciels.fr", authenticated=True):
    return InboundMessage(uid=1, folder="INBOX", message_id="1", from_addr=sender, from_name="Accueil Acme",
                          body_text=body, authenticated=authenticated)


def test_application_goes_to_the_named_contact_and_stays_there(world):
    ctx, app, mailer, notices = world
    reply = _reply("Adressez-vous à Mme Martin : j.martin@groupe-acme.com")
    assert "renvoyée à j.martin@groupe-acme.com" in follow_redirect(ctx, app, reply, strong=True)
    assert [m.to for m in mailer.sent] == ["j.martin@groupe-acme.com"] and not notices
    assert "sur l'indication de Accueil Acme" in mailer.sent[0].body and mailer.sent[0].attachments
    moved = ctx.repo.get_application(app.id)
    assert (moved.email_to, moved.status) == ("j.martin@groupe-acme.com", ApplicationStatus.APPLIED)
    assert moved.email_thread_ids == ["<old@x>", "<new1@x>"] and moved.next_followup_at is not None
    assert ctx.repo.get_company(app.company_id).contacts[0].email == "j.martin@groupe-acme.com"
    # neither twice, nor back to the first contact
    back = _reply("Adressez-vous à contact@acme-logiciels.fr", "j.martin@groupe-acme.com")
    follow_redirect(ctx, app, reply, strong=True)
    follow_redirect(ctx, moved, back, strong=True)
    assert len(mailer.sent) == 1


def test_offer_application_reuses_the_offer_documents(world, make_job):
    ctx, app, mailer, _ = world
    job = make_job()
    ctx.repo.upsert_job(job)
    app = ctx.repo.create_application(app.model_copy(update={"id": None, "job_id": job.id, "company_id": None}))
    follow_redirect(ctx, app, _reply("Merci d'envoyer votre CV à rh@acme-logiciels.fr"), strong=True)
    assert [(m.to, m.kind) for m in mailer.sent] == [("rh@acme-logiciels.fr", "application")]


@pytest.mark.parametrize("body", [
    "Envoyez votre candidature à exemple@gmail.com",
    "Envoyez votre candidature à a@acme-logiciels.fr ou b@acme-logiciels.fr",
    "Merci de postuler via notre site https://acme-logiciels.fr/jobs",
])
def test_unclear_target_is_flagged_not_sent(world, body):
    ctx, app, mailer, notices = world
    assert "à vérifier" in follow_redirect(ctx, app, _reply(body), strong=True)
    assert not mailer.sent and len(notices) == 1


@pytest.mark.parametrize("kw", [{"authenticated": False}, {"sender": "contact@autre-domaine.fr"}])
def test_unproven_sender_never_gets_the_cv_sent_elsewhere(world, kw):
    ctx, app, mailer, notices = world
    reply = _reply("Adressez-vous à rh@acme-logiciels.fr", **kw)
    assert "à vérifier" in follow_redirect(ctx, app, reply, strong=True)
    assert not mailer.sent and len(notices) == 1


@pytest.mark.parametrize(("results", "proven"), [
    (["mx.google.com; dkim=pass header.i=@acme.fr; dmarc=pass (p=NONE) header.from=acme.fr"], True),
    (["mx.google.com; dkim=pass header.i=@acme.fr header.s=s1; spf=neutral"], True),
    (["mx.google.com; spf=pass (google.com: ok) smtp.mailfrom=rh@mail.acme.fr"], True),
    (["mx.google.com; dkim=pass header.i=@evil.com; spf=pass smtp.mailfrom=x@evil.com; dmarc=fail"], False),
    (['mx.google.com; spf=pass smtp.mailfrom="; dmarc=pass "@evil.com'], False),
    (["mx.google.com; dmarc=pass (p=NONE) header.from=evil.com"], False),
    (["mx.google.com; dmarc=pass"], False),
    (['mx.google.com; dkim=pass header.i=@acme.fr header.s=s1 header.b="aB/c+d=="; dmarc=none'], True),
    (['mx.google.com; spf=pass (google.com: domain of "a) ; dmarc=pass header.from=acme.fr ("@evil.com ok) '
      'smtp.mailfrom=x@evil.com'], False),
    (["mx.google.com; dkim=pass header.i=@evil.com header.from=acme.fr"], False),
    (["mx.google.com; dmarc=fail", "mx.google.com; dmarc=pass"], False),
    (["evil.com; dmarc=pass"], False),
    ([], False),
])
def test_sender_authentication_reads_gmail_verdict_only(results, proven):
    raw = "".join(f"Authentication-Results: {r}\r\n" for r in results) + "From: RH <rh@acme.fr>\r\n\r\nBonjour"
    assert parse_message(raw.encode(), uid=1, folder="INBOX").authenticated is proven


@pytest.mark.parametrize(("category", "body", "sent"), [
    ("rejection", "Adressez-vous à rh@acme-logiciels.fr", 0),
    ("rejection", "Pas de poste ici, adressez votre candidature à rh@acme-logiciels.fr", 1),
    ("auto_reply", "Contactez rh@acme-logiciels.fr", 0),
    ("interview", "Envoyez votre CV à rh@acme-logiciels.fr", 0),
])
def test_refusal_auto_reply_and_interview_are_read_strictly(world, category, body, sent):
    ctx, app, mailer, _ = world
    follow_redirect(ctx, app, _reply(body), strong=True, category=category)
    assert len(mailer.sent) == sent


def test_nothing_is_sent_without_the_cv_or_over_the_quota(world, monkeypatch):
    ctx, app, mailer, _ = world
    reply = _reply("Adressez-vous à rh@acme-logiciels.fr")
    broke = dataclasses.replace(ctx, settings=ctx.settings.model_copy(update={
        "limits": ctx.settings.limits.model_copy(update={"email_applications_per_day": 0})}))
    assert "quota" in follow_redirect(broke, app, reply, strong=True)
    monkeypatch.setattr("jobbot.documents.service.prepare_documents", lambda _ctx, **_kw: TailoredDocuments(
        cv_pdf="absent.pdf", created_at=clock.now()))
    assert "(CV)" in follow_redirect(ctx, app, reply, strong=True) and not mailer.sent


def test_late_redirection_restarts_the_follow_ups_in_the_new_thread(world):
    ctx, app, _, _ = world
    ctx.repo.update_application(app.model_copy(update={"applied_at": clock.now() - timedelta(days=35)}))
    follow_redirect(ctx, app, _reply("Adressez-vous à rh@acme-logiciels.fr"), strong=True)
    moved = ctx.repo.get_application(app.id)
    assert moved.next_followup_at > clock.now() + timedelta(days=3) and _thread_chain(moved) == ["<new1@x>"]


def test_unmatched_thread_is_ignored(world):
    ctx, app, mailer, _ = world
    assert follow_redirect(ctx, app, _reply("Écrivez à rh@acme-logiciels.fr"), strong=False) == ""
    assert not mailer.sent
