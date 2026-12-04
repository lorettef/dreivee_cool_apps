"""Admission immediately before HTTPX dispatch, shared across Django workers."""
import os
from uuid import UUID

import httpx
from django.db import DatabaseError, connection, transaction

KINDS = ("stt", "llm", "tts", "embeddings", "warmup")
VOICE_KINDS = ("stt", "llm", "tts")
LIVE_HOSTS = {
    "stt": ("api.groq.com",),
    "llm": ("api.openai.com", "api.deepseek.com"),
    "tts": ("api.fish.audio",),
    "embeddings": ("api.openai.com",),
}


class BudgetDenied(httpx.RequestError):
    pass


class BudgetExhausted(BudgetDenied):
    pass


def controlled():
    return bool(os.getenv("DRIVEE_AI_BUDGET_RUN")) or os.getenv("DRIVEE_AI_BUDGET_REQUIRED", "0") != "0"


def unmetered(category):
    if controlled() or os.getenv("DRIVEE_AI_UNMETERED") != "1" or os.getenv("DRIVEE_QA_MANUAL_VOICE") == "1":
        return False
    return category in VOICE_KINDS if os.getenv("DJANGO_PRODUCTION") == "1" else category in KINDS


def run_id():
    try:
        return UUID(os.environ["DRIVEE_AI_BUDGET_RUN"])
    except (ValueError, KeyError):
        return None


def remaining(kind):
    if not controlled():
        return None
    from .models import AIRequestBudget

    try:
        budget = AIRequestBudget.objects.filter(pk=run_id(), closed=False).first()
        if budget is not None:
            return max(0, min(budget.maximum - budget.used,
                              budget.limits.get(kind, budget.maximum) - budget.attempts.get(kind, 0)))
    except (DatabaseError, TypeError, AttributeError):
        pass
    return 0


def allowed_destination(kind, url):
    return (
        kind in LIVE_HOSTS
        and url.scheme == "https"
        and url.host in LIVE_HOSTS[kind]
        and url.port in (443, None)
        and not url.userinfo
    )


def reserve(kind, request):
    experiment = run_id()
    if experiment is None:
        raise BudgetDenied("AI budget is not configured.", request=request)
    from .models import AIRequestBudget

    try:
        if kind not in KINDS or connection.in_atomic_block or not connection.get_autocommit():
            raise BudgetDenied("AI budget admission is unavailable.", request=request)
        with transaction.atomic(durable=True):
            budget = AIRequestBudget.objects.select_for_update().filter(pk=experiment).first()
            if budget is None or budget.closed:
                raise BudgetDenied("AI run budget is unavailable.", request=request)
            if budget.used >= budget.maximum:
                raise BudgetExhausted("AI run budget is exhausted.", request=request)
            attempts = budget.attempts.get(kind, 0)
            if attempts >= budget.limits.get(kind, budget.maximum):
                raise BudgetExhausted("AI component budget is exhausted.", request=request)
            budget.attempts[kind] = attempts + 1
            budget.used += 1
            budget.save(update_fields=["attempts", "used"])
    except (DatabaseError, TypeError, AttributeError) as exc:
        raise BudgetDenied("AI budget admission is unavailable.", request=request) from exc


def hooks(kind):
    def before_request(request):
        category = request.extensions.setdefault("drivee_ai_component", kind if request.method == "POST" else "warmup")
        if os.getenv("DRIVEE_AI_LIVE_EGRESS") != "1":
            raise BudgetDenied("External AI requests are disabled.", request=request)
        if not allowed_destination(kind, request.url):
            raise BudgetDenied("AI destination is outside the allowed provider.", request=request)
        if not unmetered(category):
            reserve(category, request)

    return {"request": [before_request]}
