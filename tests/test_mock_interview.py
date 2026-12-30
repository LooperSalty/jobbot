"""reports.mock_interview — questions, scoring, truthfulness of the better answer, report, CLI (FakeLLM)."""

from __future__ import annotations

import dataclasses
import json

from jobbot.llm import FakeLLM
from jobbot.reports.mock_interview import QUESTION_COUNT, run_mock_interview

from .test_reports import job_with_app, run_cli  # noqa: F401 (fixture)

QUESTIONS = json.dumps({"questions": [f"Question recruteur {i} ?" for i in range(1, 8)]})


def _feedback(better: str = "J'ai travaillé en équipe sur ce sujet.", score: int = 60) -> str:
    return json.dumps({"score": score, "good": "Exemple clair.", "missing": "Un résultat.", "better_answer": better})


def _run(ctx, app, llm, answers):
    asked, shown = [], []
    replies = iter(answers)

    def ask(question: str) -> str:
        asked.append(question)
        return next(replies)

    return run_mock_interview(dataclasses.replace(ctx, llm=llm), app, ask, shown.append), asked, shown


def test_scores_answers_skips_empty_and_stops(ctx, make_job):
    _, app = job_with_app(ctx, make_job)
    llm = FakeLLM([QUESTIONS, _feedback(score=60), _feedback(score=81)])
    result, asked, shown = _run(ctx, app, llm, ["Je suis développeur.", "", "J'aime le produit.", "Q"])
    assert asked[0] == "Question 1/7 — Question recruteur 1 ?" and len(asked) == 4
    assert [t.feedback.score for t in result.turns] == [60, 81] and result.average == 70
    assert "Note : 60/100" in shown
    text = result.path.read_text(encoding="utf-8")
    assert "moyenne : 70/100" in text and "Question recruteur 3 ?" in text and "Question recruteur 2 ?" not in text


def test_better_answer_with_invented_facts_is_hidden(ctx, make_job):
    _, app = job_with_app(ctx, make_job)
    llm = FakeLLM([QUESTIONS, _feedback("J'ai augmenté les ventes de 4872 % en COBOL.")])
    result, _, shown = _run(ctx, app, llm, ["Bonjour.", "q"])
    assert result.turns[0].feedback.better_answer == "" and not any("4872" in line for line in shown)


def test_without_llm_template_questions_and_no_score(ctx, make_job):
    _, app = job_with_app(ctx, make_job)
    result, asked, shown = _run(ctx, app, FakeLLM("pas du json"), ["Ma réponse."] + [""] * (QUESTION_COUNT - 1))
    assert len(asked) == QUESTION_COUNT and result.average is None
    assert shown == ["Réponse non notée : IA indisponible."] and "non noté" in result.path.read_text(encoding="utf-8")


def test_nothing_answered_writes_nothing(ctx, make_job):
    _, app = job_with_app(ctx, make_job)
    result, _, _ = _run(ctx, app, FakeLLM([QUESTIONS]), ["q"])
    assert result.path is None and result.turns == ()


def test_cli_mock(run_cli, ctx, make_job):  # noqa: F811
    _, app = job_with_app(ctx, make_job)
    assert run_cli("mock", "4242").exit_code == 1
    res = run_cli("mock", str(app.id))  # no input: stops cleanly
    assert res.exit_code == 0 and "Aucune réponse" in res.output, res.output
