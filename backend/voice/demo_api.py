import json
import logging
import os
import re
import time
from datetime import datetime
from hashlib import sha256
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.decorators import api_view, parser_classes, throttle_classes
from rest_framework.exceptions import NotFound
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle

from . import agenda, ai_budget, demand, earnings, final_replay, order_scoring, replay, shift_summary, work_area, zone_relocation
from .session_access import browser_owner, owned_rides, preference_key, reject_driver_override, require_owner
from .demo_intent import STATUS_CHOICE, asks_shift_income, asks_shift_summary, extract_route_destination, interpret, local_intent, normalize, spoken_bid_amount
from .demo_ride import apply_command, existing_bid_reply, initial_state, order_book
from .driver_tools import ACTIONS
from .llm_service import AssistantUnavailable
from .models import DemoDriverPreferences, DemoRide, FinalReplay
from .overlap import REPEAT
from .prepared_speech import CLIPS, clip_url, select_clip, voice_matches
from .word_forms import plural, spoken_route
from .transcription import is_transcription_artifact
from .history import reply_for_driver
from .rag import service as rag_service
from .route_addresses import find_address, resolve_city_route


class DemoContext(serializers.Serializer):
    spoken_order = serializers.RegexField(r"^(?:market|theatre|[0-9]+)$", max_length=24, required=False)
    opened_feed_order = serializers.RegexField(r"^(?:market|theatre|[0-9]+)$", max_length=24, required=False)
    opened_feed_fare = serializers.IntegerField(min_value=1, required=False)
    spoken_order_version = serializers.RegexField(r"^[0-9a-f]{24}$", required=False)
    displayed_order_versions = serializers.DictField(
        child=serializers.RegexField(r"^[0-9a-f]{24}$"), required=False,
    )
    speech_overlap = serializers.BooleanField(required=False)
    map_zone = serializers.IntegerField(min_value=1, max_value=9007199254740991, required=False)
    destination_zone = serializers.IntegerField(min_value=1, max_value=9007199254740991, required=False)
    driver_position = serializers.ListField(child=serializers.FloatField(min_value=-180, max_value=180),
                                           min_length=2, max_length=2, required=False)
    session = serializers.UUIDField()
    request_id = serializers.UUIDField()
    advice_claim = serializers.UUIDField(required=False)
    revision = serializers.IntegerField(min_value=0)
    map_district = serializers.ChoiceField(choices=list(demand.DISTRICTS), required=False)
    map_event_id = serializers.ChoiceField(choices=demand.EVENT_IDS, allow_null=True, required=False)
    map_period = serializers.ChoiceField(choices=[0, 30], required=False)
    district_drive = serializers.BooleanField(required=False)
    feed_order_ids = serializers.ListField(child=serializers.RegexField(r"^(?:market|theatre|[0-9]+)$", max_length=24),
                                          max_length=2, required=False)
    enroute_order = serializers.RegexField(r"^(?:market|theatre|[0-9]+)$", max_length=24, required=False)
    smart_enabled = serializers.BooleanField(required=False)
    shown_notice = serializers.RegexField(r"^(?:market|theatre|[0-9]+)$", max_length=24, required=False)
    shown_notice_deadline = serializers.IntegerField(min_value=1, required=False)
    shown_notice_fare = serializers.IntegerField(min_value=1, required=False)
    driver_id = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=32767)


class HistoryMessage(serializers.Serializer):
    role = serializers.ChoiceField(choices=["user", "assistant"])
    content = serializers.CharField(max_length=2000)


class DemoMessage(serializers.Serializer):
    text = serializers.CharField()
    time = serializers.IntegerField()


class DemoDraft(serializers.Serializer):
    recipient = serializers.ChoiceField(choices=["passenger", "support"])
    text = serializers.CharField(allow_blank=True)


class SubmittedOffer(serializers.Serializer):
    order = serializers.CharField()
    price = serializers.IntegerField()
    confirmed = serializers.BooleanField(required=False)


class EarningsMode(serializers.Serializer):
    city_only = serializers.BooleanField(required=False)
    work_area = serializers.CharField(required=False, allow_null=True)
    home_direction = serializers.CharField(required=False, allow_null=True)
    enabled = serializers.BooleanField()
    configuring = serializers.BooleanField()
    suggested_fare = serializers.IntegerField(allow_null=True, required=False)
    min_fare = serializers.IntegerField(allow_null=True)
    max_pickup = serializers.IntegerField(allow_null=True)
    max_pickup_m = serializers.IntegerField(allow_null=True, required=False)
    offer = SubmittedOffer(allow_null=True)


class DemandSelection(serializers.Serializer):
    plan_text = serializers.CharField(required=False)
    sequence = serializers.IntegerField()
    action = serializers.ChoiceField(choices=["demand_forecast", "demand_plan", "demand_events", "demand_show", "demand_depart", "demand_cancel_route"])
    event_id = serializers.ChoiceField(choices=demand.EVENT_IDS, required=False)
    district = serializers.CharField()
    period = serializers.IntegerField()
    weekday = serializers.IntegerField(min_value=0, max_value=6, required=False)
    hour = serializers.IntegerField(min_value=0, max_value=23, required=False)


class ReplayShift(serializers.Serializer):
    shift_id = serializers.IntegerField()
    start = serializers.CharField()
    end = serializers.CharField()
    started_at = serializers.FloatField(allow_null=True)
    earnings = serializers.IntegerField(required=False)
    manual_feed_at = serializers.FloatField(required=False)
    competition = serializers.BooleanField(required=False)


class CompletedTrip(serializers.Serializer):
    pickup = serializers.CharField()
    destination = serializers.CharField()
    completed_at = serializers.IntegerField()


class ZoneAdvice(serializers.Serializer):
    title = serializers.CharField()
    detail = serializers.CharField()
    speech = serializers.CharField()
    zone = serializers.IntegerField(required=False)


class DemoSnapshot(serializers.Serializer):
    route_destination = serializers.DictField(allow_null=True, required=False)
    zone_advice = ZoneAdvice(required=False)
    revision = serializers.IntegerField()
    snapshot_at_ms = serializers.FloatField(required=False)
    stage = serializers.ChoiceField(choices=["offer", "pickup", "waiting", "trip", "completed"])
    stage_started_at_ms = serializers.IntegerField(required=False)
    trip_prompt = serializers.ChoiceField(choices=["finish", "cancel"], required=False)
    visible = serializers.ListField(child=serializers.CharField())
    order = serializers.CharField(allow_null=True)
    price = serializers.IntegerField()
    ratings = serializers.DictField(child=serializers.IntegerField())
    completed_fares = serializers.DictField(child=serializers.IntegerField(), required=False)
    completed_trips = serializers.DictField(child=CompletedTrip(), required=False)
    messages = DemoMessage(many=True)
    draft = DemoDraft(allow_null=True)
    earnings = EarningsMode(default=earnings.initial_mode)
    demand = DemandSelection(required=False)
    orders = serializers.DictField(required=False)
    order_versions = serializers.DictField(child=serializers.CharField(), required=False)
    notification_ids = serializers.ListField(child=serializers.CharField(), required=False)
    smart_order_ids = serializers.ListField(child=serializers.CharField(), required=False)
    feed_ids = serializers.ListField(child=serializers.CharField(), required=False)
    recorded_sources = serializers.DictField(required=False)
    replay = ReplayShift(required=False)
    replay_ended = serializers.BooleanField(required=False)
    shift_ended_at_ms = serializers.IntegerField(required=False)
    smart_enabled = serializers.BooleanField(required=False)
    work_state = serializers.ChoiceField(choices=["paused", "ended"], required=False)
    break_due = serializers.BooleanField(required=False)


class DemoLogDetails(serializers.Serializer):
    action = serializers.ChoiceField(choices=["announce", "recommend", "info"])
    order_id = serializers.CharField(required=False)
    order_ids = serializers.ListField(child=serializers.CharField(), required=False)
    bid = serializers.IntegerField(required=False)
    driver_bid = serializers.IntegerField(required=False)
    notice_expires_at_ms = serializers.IntegerField(required=False)
    order_version = serializers.CharField(required=False)


class DemoReply(serializers.Serializer):
    answer = serializers.CharField()
    tts_text = serializers.CharField(required=False)
    audio_url = serializers.CharField(required=False)
    log_details = DemoLogDetails(required=False)
    state = DemoSnapshot()
    smart_enabled = serializers.BooleanField(required=False)


class DemoCommandRequest(DemoContext):
    route_name = serializers.CharField(max_length=200, required=False)
    route_osm = serializers.BooleanField(required=False)
    route_point = serializers.ListField(child=serializers.FloatField(min_value=-180, max_value=180),
                                        min_length=2, max_length=2, required=False)
    route_zone = serializers.IntegerField(min_value=1, max_value=9007199254740991, required=False)
    from_feed = serializers.BooleanField(required=False)
    action = serializers.ChoiceField(choices=[
        *ACTIONS, "shift_income", "restore", "send_passenger", "resume", "earnings_step", "earnings_stop",
        "smart_enable", "smart_disable", "notice_skip", "cancel_trip", "request_finish", "dismiss_trip_prompt",
        "shift_pause", "shift_close", "break_later", "route_set", "route_clear", "route_extract", "route_lookup",
    ])
    order = serializers.RegexField(r"^(?:market|theatre|[0-9]+)$", max_length=24, required=False)
    value = serializers.IntegerField(required=False)
    expected_fare = serializers.IntegerField(min_value=1, required=False)
    order_version = serializers.RegexField(r"^[0-9a-f]{24}$", required=False)
    notification_expires_at_ms = serializers.IntegerField(min_value=1, required=False)
    text = serializers.CharField(max_length=500, required=False)
    district = serializers.ChoiceField(choices=list(demand.DISTRICTS), required=False)
    period = serializers.ChoiceField(choices=[0, 30], required=False)
    weekday = serializers.IntegerField(min_value=0, max_value=6, required=False)
    hour = serializers.IntegerField(min_value=0, max_value=23, required=False)


class DemoThrottle(AnonRateThrottle):
    scope = "demo_command"

    def get_rate(self):
        return "120/min" if settings.VOICE_RATE_LIMITS_ENABLED else None


def result(ride, answer, status="ok", speech=None, audio_url=None, *, end_conversation=False, log_details=None, smart_enabled=None):
    if status == "ok" and not audio_url and not end_conversation:
        prepared, audio_url = select_clip(speech or answer, {})
        speech = prepared or speech
    state = ride.state
    orders = order_book(state)
    dismissed = state.get("dismissed_notices", {})
    candidates = [key for key in state.get("notification_ids", ()) if key in orders
                  and orders[key].get("notification_expires_at_ms") != dismissed.get(key)]
    mode = state.get("earnings", {})
    notice_orders = {key: order_scoring.notification_order(orders[key]) for key in candidates}
    ranked = order_scoring.ranked_offers(candidates, notice_orders, mode, work_area.DRIVER_START)
    snapshot_state = {**state, "earnings": {**earnings.initial_mode(), **mode, **mode.get("pending_preferences", {})},
                      "break_due": shift_summary.break_due(state, time.time()),
                      "revision": ride.revision, "smart_order_ids": [key for key, _, _ in ranked]}
    if state.get("replay", {}).get("final_session"):
        snapshot_state["order_versions"] = {key: recommendation_version(state, key) for key in state["visible"]}
    if "shift_ended_at" in state:
        snapshot_state["shift_ended_at_ms"] = round(state["shift_ended_at"] * 1000)
    if state.get("wellbeing_pending"):
        snapshot_state.pop("zone_advice", None)
    snapshot = DemoSnapshot(snapshot_state).data
    payload = {"answer": answer, "state": snapshot, "status": status}
    if speech:
        payload["tts_text"] = speech
    if audio_url:
        payload["audio_url"] = audio_url
    if end_conversation:
        payload["end_conversation"] = True
    if log_details:
        payload["log_details"] = log_details
    if smart_enabled is not None:
        payload["smart_enabled"] = smart_enabled
    return payload


def run_demo(context, cmd=None, transcript=None, history=()):
    return next(demo_events(context, cmd, transcript, history, streaming=False))[1]


# Catch a separate passenger imperative even if the interpreter treats the
# combined transcript as small talk. Resolved actions are guarded separately.
ORDER_VERB = re.compile(r"\b(?:бери|беру|возьми|принимай|прими|откликнись|ставь|"
                        r"(?:отмени|отклони) (?:этот |эту )?(?:заказ|поездку|заявку))\b")
ORDER_ACTIONS = {"accept", "bid", "decline", "notice_skip", "proactive_accept", "proactive_bid", "proactive_skip",
                 "request_cancel", "cancel_trip", "finish", "finish_direct", "confirm_finish",
                 "earnings_configure", "clarify_bid", "smart_enable", "smart_disable", "route_lookup", "route_set"}
PICKUP_QUESTION = re.compile(
    r"(?:а )?(?:далеко ехать|далеко подавать|сколько (?:еще )?(?:времени )?"
    r"(?:ехать до пассажира|до пассажира|до подачи|подача займет))"
)


def pickup_answer(ride, context):
    state = ride.state
    stage = state["stage"]
    notice = context.get("shown_notice") if context.get("shown_notice_deadline") and stage in {"offer", "trip"} else None
    if stage == "waiting" or (stage == "trip" and not notice):
        text = "Вы уже на месте. Ждём пассажира." if stage == "waiting" else "Подача завершена. Поездка уже началась."
        return result(ride, text, log_details={"action": "info", "order_id": state["order"]})
    if stage == "pickup":
        key = state["order"]
    elif stage == "offer" or notice:
        key = notice or context.get("opened_feed_order") or context.get("spoken_order")
        if notice:
            item = order_book(state).get(key, {})
            if (key not in state.get("notification_ids", ()) or
                    item.get("notification_expires_at_ms") != context["shown_notice_deadline"]):
                return result(ride, "Время отклика на уведомление истекло.")
        elif context.get("opened_feed_order"):
            if key not in state["visible"]:
                return result(ride, "Этот заказ уже недоступен.")
        elif key and (key not in state["visible"] or
                    context.get("spoken_order_version") != recommendation_version(state, key)):
            return result(ride, "Озвученный заказ уже недоступен.")
        if not key and not state.get("replay", {}).get("competition") and state.get("focus") in state["visible"]:
            key = state["focus"]
        if not key:
            return result(ride, "По какому заказу уточнить время подачи?")
    else:
        return result(ride, "Сейчас нет активной подачи.")
    item = order_book(state).get(key, {})
    if notice:
        item = order_scoring.notification_order(item)
    minutes = item.get("pickup_minutes")
    if minutes is None:
        return result(ride, "Время подачи пока неизвестно.")
    log_details = {"action": "info", "order_id": key}
    if stage == "pickup":
        started = state.get("stage_started_at_ms")
        if started is None:
            return result(ride, "Оставшееся время подачи пока неизвестно.", log_details=log_details)
        remaining = minutes * 60 - max(0, time.time() - started / 1000)
        if remaining <= 0:
            return result(ride, "Расчётное время подачи истекло.", log_details=log_details)
        if remaining < 60:
            return result(ride, "До пассажира меньше минуты.", log_details=log_details)
        minutes = int((remaining + 30) // 60)
    unit = plural(minutes, ("минута", "минуты", "минут"))
    return result(ride, f"До пассажира примерно {minutes} {unit}.", log_details=log_details)


def demo_events(context, cmd=None, transcript=None, history=(), *, streaming=True):
    ride, _ = DemoRide.objects.get_or_create(pk=context["session"], defaults={"state": initial_state()})
    replay.refresh(ride.state)
    if cmd and cmd["action"] == "route_extract":
        yield "answer", result(ride, extract_route_destination(cmd["text"]) if cmd.get("text") else "")
        return
    if transcript and is_transcription_artifact(transcript):
        yield "answer", result(ride, "")
        return
    if ride.state.get("replay", {}).get("started_at", 0) is None:
        yield "answer", result(ride, "Сначала запусти смену.")
        return
    caution = bool(transcript and context.get("speech_overlap"))
    if transcript and os.getenv("DRIVEE_LOCAL_VOICE_TRACE") == "1" and os.getenv("DJANGO_PRODUCTION") != "1":
        logging.getLogger("voice.timing").info(
            "voice_input request_id=%s stage=%s replay=%s overlap=%s transcript=%s",
            context["request_id"], ride.state["stage"], "replay" in ride.state, caution,
            json.dumps(transcript, ensure_ascii=False),
        )
    if caution and ORDER_VERB.search(normalize(transcript)):
        yield "answer", result(ride, REPEAT, speech=REPEAT)
        return
    if (transcript and not caution and ride.state.get("replay", {}).get("competition")
            and normalize(transcript) in {"сравни первый и второй заказ", "назови первые два заказа"}):
        order_ids = [key for key in context.get("feed_order_ids", ride.state["feed_ids"]) if key in ride.state["visible"]]
        if len(order_ids) < 2:
            yield "answer", result(ride, "Для сравнения нужно два доступных заказа.")
        else:
            orders = order_book(ride.state)
            text = "; ".join(f'заказ {key}: {orders[key]["fare"]} рублей' for key in order_ids)
            yield "answer", result(ride, text, log_details={"action": "info", "order_ids": order_ids})
        return
    if transcript and PICKUP_QUESTION.fullmatch(normalize(transcript)):
        yield "answer", pickup_answer(ride, context)
        return
    if (transcript and agenda.matches_question(normalize(transcript))
            and not (rag_service.enabled() and rag_service.is_rag_question(transcript))):
        answer = agenda.answer_question(transcript)
        yield "answer", result(ride, answer["text"], speech=answer["tts_text"])
        return
    reply = ""
    speech = None
    hold = ride.state.get("voice_recommendation_hold")
    notice = context.get("shown_notice") if context.get("shown_notice_deadline") else None
    opened = context.get("opened_feed_order")
    card = notice or (opened if ride.state["stage"] == "offer" else None)
    accepts_open_card = card and transcript and ride.state["stage"] in {"offer", "trip"} and normalize(transcript) in {
            "бери", "бери заказ", "бери его", "прими", "прими заказ", "принять", "принять заказ",
            "возьми", "возьми заказ", "возьми его", "бери возьми"}
    if accepts_open_card:
        cmd = {"action": "accept", "order": card}
    elif hold and transcript and not caution and normalize(transcript) in {
            "да", "бери", "бери заказ", "бери его", "взять", "возьми", "прими", "прими заказ", "принять", "принять заказ"}:
        cmd = {"action": "accept", "order": hold["order"], "voice_hold": hold["until"]}
    elif ride.state["stage"] == "offer" and context.get("advice_claim") and transcript and normalize(transcript) in {"да", "давай", "предложи", "нет", "пропусти"}:
        cmd = {"action": "proactive_skip" if normalize(transcript) in {"нет", "пропусти"} else "proactive_bid"}
    elif transcript and earnings.STOP.fullmatch(normalize(transcript)):
        cmd = {"action": "earnings_stop"}
    elif transcript and ride.revision == context["revision"] and ride.last_request != context["request_id"]:
        historical = None
        if (context.get("driver_id") is not None and not asks_shift_summary(transcript)
                and not (ride.state.get("replay") and asks_shift_income(transcript))):
            historical = reply_for_driver(transcript, int(context["driver_id"]))
        if historical is not None:
            yield "answer", commit_demo(ride, context, None, historical["text"], None, transcript)
            return
        daily_events = normalize(transcript) == "какие события сегодня"
        event_query = "Какие события сегодня?" if daily_events else transcript
        if daily_events or (rag_service.enabled() and rag_service.is_rag_question(event_query)):
            clock = replay.event_clock(ride.state, datetime.now(rag_service.YAKUTSK))
            facts = rag_service.retrieve(event_query, session_id=context["session"], event_clock=clock)
            rag_reply = rag_service.answer(facts)
            if daily_events and not facts:
                listed = agenda.festival_on(clock.date())
                if listed:
                    text = f"По программе фестиваля ЯСИА на {clock:%d.%m.%Y}. " + "; ".join(listed)
                else:
                    titles = ", ".join(event["title"] for event in demand.EVENT_SCHEDULE["events"].values())
                    text = f"За {clock:%d.%m.%Y} нет подтверждённых событий в подборке. Пример из демо: {titles}."
                yield "answer", result(ride, text)
                return
            if rag_reply is not None:
                yield "answer", result(ride, rag_reply["text"], speech=rag_reply.get("tts_text"))
                return
            if agenda.matches_question(normalize(transcript)):
                answer = agenda.answer_question(transcript)
                yield "answer", result(ride, answer["text"], speech=answer["tts_text"])
                return
        try:
            turn_state = {**ride.state, "district_drive": context.get("district_drive", False),
                          "awaiting_status_choice": ride.last_reply == STATUS_CHOICE,
                          "driver_position": context.get("driver_position", work_area.DRIVER_START),
                          "enroute_order": context.get("enroute_order"),
                          "destination_zone": context.get("destination_zone"),
                          "spoken_order": context.get("spoken_order"),
                          "shown_notice": context.get("shown_notice") if context.get("shown_notice_deadline") else None}
            if "feed_order_ids" in context:
                turn_state["feed_order_ids"] = context["feed_order_ids"]
            cmd, model_reply = yield from interpret(
                transcript, turn_state, history,
                streaming and not caution and not ride.state.get("notification_ids")
                and not ride.state.get("replay", {}).get("competition"), context["request_id"],
            )
            if model_reply:
                reply, speech = model_reply["text"], model_reply["tts_text"]
        except AssistantUnavailable:
            yield "answer", result(ride, "Не разобрала фразу. Попробуй ещё раз.", "partial")
            return
    if caution and cmd and cmd["action"] in ORDER_ACTIONS:
        yield "answer", result(ride, REPEAT, speech=REPEAT)
        return
    if cmd and cmd["action"] == "route_lookup":
        if ride.state.get("replay", {}).get("shift_id"):
            yield "answer", result(ride, "Для этой смены назови номер зоны.")
            return
        destination, message = resolve_city_route(cmd.get("text", ""))
        if not destination:
            yield "answer", result(ride, message)
            return
        cmd = {"action": "route_set", "resolved": destination}
    if transcript and cmd and cmd["action"] == "finish":
        cmd = {**cmd, "action": "request_finish"}
    elif transcript and cmd and cmd["action"] == "finish_direct":
        cmd = {"action": "finish", "order": ride.state["order"]}
    elif transcript and cmd and cmd["action"] == "confirm_finish" and ride.state.get("trip_prompt") == "finish":
        cmd = {"action": "finish", "order": ride.state["order"]}
    if accepts_open_card or (card and transcript and cmd and cmd["action"] == "bid"
                             and not cmd.get("order") and ride.state["stage"] in {"offer", "trip"}):
        item = order_book(ride.state).get(card)
        if card not in ride.state["visible"] or not item:
            yield "answer", result(ride, "Этот заказ уже недоступен.")
            return
        if notice:
            context = {**context, "notification_expires_at_ms": context["shown_notice_deadline"]}
            fare = context.get("shown_notice_fare", order_scoring.notification_order(item)["fare"])
        else:
            fare = context.get("opened_feed_fare")
            if fare is None:
                yield "answer", result(ride, "Проверь цену в карточке заказа.")
                return
        cmd = {**cmd, "order": card, "expected_fare": fare,
               "from_feed": not notice and item.get("fare_paused_at_ms") is None}
    if (transcript and cmd and not cmd.get("expected_fare")
            and cmd["action"] in ("bid", "accept", "decline") and not cmd.get("order")
            and ride.state["stage"] == "offer"):
        key, version = context.get("spoken_order"), context.get("spoken_order_version")
        if key and version:
            cmd = {**cmd, "order": key}
            context = {**context, "order_version": version}
        elif ride.state.get("replay", {}).get("competition") and not context.get("advice_claim"):
            yield "answer", commit_demo(ride, context, None, "Назови номер заказа или попроси рекомендацию.", None, transcript)
            return
    notice = ride.state.get("recommended_notice")
    if (transcript and notice and cmd and cmd["action"] in ("bid", "accept")
            and not cmd.get("order") and not cmd.get("expected_fare")):
        cmd = {**cmd, "order": notice["order"]}
        context = {**context, "notification_expires_at_ms": notice["deadline"]}
    if transcript and cmd and not cmd.get("order") and ride.state["stage"] == "offer" and not context.get("district_drive"):
        if ride.state.get("proactive_offer") or context.get("advice_claim"):
            if cmd["action"] == "bid":
                cmd = {**cmd, "action": "proactive_bid"}
            elif cmd["action"] == "accept" and not cmd.get("expected_fare"):
                cmd = {**cmd, "action": "proactive_accept"}
        elif cmd["action"] == "accept" and not cmd.get("expected_fare") and ride.state.get("focus"):
            cmd = {**cmd, "order": ride.state["focus"]}
    if cmd and cmd.get("from_feed"):
        context = {**context, "from_feed": True}
    if (transcript and cmd and "voice_hold" not in cmd and not context.get("from_feed") and "notification_expires_at_ms" not in context
            and cmd["action"] in ("accept", "decline", "bid", "notice_skip") and context.get("shown_notice")
            and context.get("shown_notice_deadline") and cmd.get("order") in (None, context["shown_notice"])):
        cmd = {**cmd, "order": context["shown_notice"],
               "action": ("decline" if context.get("district_drive") else "notice_skip")
               if cmd["action"] in ("decline", "notice_skip") else cmd["action"]}
        context = {**context, "notification_expires_at_ms": context["shown_notice_deadline"]}
    if (cmd and "replay" in ride.state and cmd["action"] in ("accept", "decline", "bid")
            and cmd.get("order") is None and cmd.get("expected_fare") is None
            and ride.state["stage"] == "offer" and ride.state.get("focus") and not context.get("district_drive")):
        cmd = {**cmd, "order": ride.state["focus"]}
    if (transcript and cmd and cmd["action"] in ("accept", "decline", "bid")
            and not cmd.get("order") and cmd.get("expected_fare") is None
            and "displayed_order_versions" in context and not context.get("district_drive")):
        displayed = context.get("feed_order_ids", ())
        if len(displayed) == 1:
            cmd = {**cmd, "order": displayed[0]}
    if transcript and cmd and ride.state.get("replay", {}).get("competition") and cmd["action"] in ("bid", "accept", "proactive_bid"):
        amount = spoken_bid_amount(transcript, awaiting_bid=cmd["action"] != "accept" and bool(
            context.get("spoken_order") or context.get("advice_claim") or ride.state.get("pending")))
        if amount is not None and amount == (cmd.get("value") or cmd.get("expected_fare")):
            context = {**context, "driver_bid": amount}
    yield "answer", commit_demo(ride, context, cmd, reply, speech, transcript)


def demo_log_details(ride, cmd, context):
    if not cmd:
        return None
    state = ride.state
    orders = order_book(state)
    action = cmd["action"]
    if action == "recommend" and order_scoring.can_recommend_now(state) and state.get("focus"):
        order_id = state["focus"]
        bid = max(orders[order_id]["fare"], state["earnings"].get("min_fare") or 0)
        details = {"action": "recommend", "order_id": order_id, "bid": bid}
        if "replay" in state:
            details["order_version"] = recommendation_version(state, order_id)
        deadline = orders[order_id].get("notification_expires_at_ms")
        if deadline and order_id not in state.get("feed_ids", ()) and order_id in state.get("notification_ids", ()):
            details["notice_expires_at_ms"] = deadline
        return details
    if action == "earnings_step":
        offer = state["earnings"].get("offer")
        if offer:
            return {"action": "announce", "order_id": offer["order"], "bid": offer["price"]}
        if state["stage"] == "pickup":
            return {"action": "info", "order_id": state["order"], "bid": state["price"]}
        return {"action": "info", **({"order_id": cmd["order"]} if cmd.get("order") else {})}
    offer = state["earnings"].get("offer")
    if offer and action in ("bid", "accept", "select_order"):
        return {"action": "info", "order_id": offer["order"], "bid": offer["price"]}
    if action in ("bid", "accept"):
        if state["stage"] in ("pickup", "waiting", "trip") and cmd.get("order") in (None, state["order"]):
            return {"action": "info", "order_id": state["order"], "bid": state["price"]}
    order_id = cmd.get("order")
    if not order_id and action in ("bid", "accept", "decline"):
        order_id = context.get("enroute_order")
    if not order_id and action in ("bid", "accept", "decline", "arrive", "start", "finish", "meeting", "destination", "rate"):
        order_id = state.get("order") or state.get("focus")
    details = {"action": "info"}
    if order_id:
        details["order_id"] = order_id
    return details


def recommendation_version(state, key):
    item = order_book(state)[key]
    fields = ("fare", "suggested_fare", "counter_limit", "pickup_m", "notification_expires_at_ms", "feed_expires_at_ms")
    if "feed_occurrence" in item:
        fields += ("feed_occurrence",)
    values = tuple(item.get(field) for field in fields)
    if "notification_terms" in item:
        values += (tuple(sorted(item["notification_terms"].items())),)
    return sha256(repr(values).encode()).hexdigest()[:24]


def proactive_terms(state, key, origin, destination_zone=None, *, notice):
    if state.get("wellbeing_pending") or key not in state["visible"] or not order_scoring.can_recommend_now(state):
        return None
    order = order_book(state)[key]
    if not order_scoring.matches_destination_zone(order, destination_zone):
        return None
    if notice:
        deadline = order.get("notification_expires_at_ms")
        if (key not in state.get("notification_ids", ()) or not deadline or deadline <= time.time() * 1000 or
                state.get("dismissed_notices", {}).get(key) == deadline):
            return None
        order = order_scoring.notification_order(order)
    else:
        if key not in state.get("feed_ids", state["visible"]):
            return None
        deadline = None
    terms = order_scoring.offer_terms(order, state["earnings"], origin)
    return (terms, deadline) if terms else None


def pending_proactive_is_current(state, pending, origin, destination_zone=None):
    deadline = pending["deadline"]
    current = proactive_terms(state, pending["order"], origin, destination_zone, notice=deadline is not None)
    if current is None or current[1] != deadline:
        return False
    return "order_version" not in pending or pending["order_version"] == recommendation_version(
        state, pending["order"])


PROACTIVE_DELIVERY_TIMEOUT = 8

def restore_unheard_proactive(state, pending):
    key = pending["order"]
    state.pop("proactive_offer", None)
    for field, saved in (("proactive_seen", "previous_seen"), ("proactive_seen_terms", "previous_terms")):
        history = state.get(field, {})
        if isinstance(history, dict):
            if pending.get(saved) is not None:
                history[key] = pending[saved]
            else:
                history.pop(key, None)
        elif key in history:
            history.remove(key)


def proactive_price_signature(state, key, *, notice):
    order = order_book(state)[key]
    if notice:
        order = order_scoring.notification_order(order)
    return [order.get(field) for field in ("fare", "pickup_minutes", "trip_minutes", "suggested_fare")]


class ProactiveRequest(DemoContext):
    candidate_deadline = serializers.IntegerField(required=False, allow_null=True)
    candidate = serializers.CharField(max_length=24, required=False)
    bid = serializers.IntegerField(min_value=1, required=False)
    release = serializers.UUIDField(required=False)
    await_delivery = serializers.BooleanField(required=False)
    audio_started = serializers.UUIDField(required=False)
    order_version = serializers.RegexField(r"^[0-9a-f]{24}$", required=False)
    validate_only = serializers.BooleanField(required=False)


@extend_schema(exclude=True)
@api_view(["POST"])
def proactive_recommendation(request):
    form = ProactiveRequest(data=request.data)
    form.is_valid(raise_exception=True)
    context = form.validated_data
    reject_driver_override(context)
    origin = context.get("driver_position", work_area.DRIVER_START)
    destination_zone = context.get("destination_zone")
    with transaction.atomic():
        ride = owned_rides(DemoRide.objects.select_for_update(), request).filter(pk=context["session"]).first()
        if ride is None:
            return Response(status=204)
        state = ride.state
        pending = state.get("proactive_offer")
        if "audio_started" in context:
            if pending and pending["claim"] == str(context["audio_started"]) and "delivery_expires_at" in pending:
                pending.pop("delivery_expires_at")
                pending["delivered"] = True
                ride.save(update_fields=["state"])
            return Response(status=204)
        if "release" in context:
            if pending and pending["claim"] == str(context["release"]) and not pending.get("delivered"):
                restore_unheard_proactive(state, pending)
                ride.save(update_fields=["state"])
            return Response(status=204)
        if pending and pending.get("delivery_expires_at", float("inf")) <= time.time():
            restore_unheard_proactive(state, pending)
            ride.save(update_fields=["state"])
            pending = None
        replay.refresh(state)
        if context.get("validate_only"):
            key = context.get("candidate")
            valid = (order_scoring.can_recommend_now(state) and
                     key in order_scoring.available_order_ids(state, context.get("enroute_order"))
                     and context.get("order_version") == recommendation_version(state, key))
            return Response(status=200 if valid else 204)
        mode = state["earnings"]
        if (ride.revision != context["revision"] or state["stage"] != "offer" or state.get("work_state")
                or not state.get("driver_free", True) or state.get("replay_ended")
                or state.get("pending") or state.get("draft")
                or mode["enabled"] or mode["configuring"] or mode["offer"]):
            return Response(status=204)
        if context.get("district_drive") and not context.get("enroute_order"):
            return Response(status=204)
        if pending and pending_proactive_is_current(state, pending, origin, destination_zone):
            return Response(status=204)
        seen = state.get("proactive_seen", {})
        if isinstance(seen, list):
            seen = dict.fromkeys(seen, ["order"])
        final = state.get("replay", {}).get("final_session")
        orders = order_book(state)
        occurrences = {key: replay.order_occurrences(orders[key]) if final else {"order"} for key in state["visible"]}
        ids = order_scoring.available_order_ids(state, context.get("enroute_order"))
        channels = (True, False) if context.get("smart_enabled", True) and state.get("driver_free", True) else (False,)
        seen_terms = state.get("proactive_seen_terms", {})
        options = []
        for key in ids:
            same_appearance = occurrences[key].intersection(seen.get(key, ()))
            for notice in channels:
                source = "notice" if notice else "feed"
                previous = seen_terms.get(key)
                if same_appearance and (not previous or previous["source"] != source or
                        previous["terms"] == proactive_price_signature(state, key, notice=notice)):
                    continue
                if terms := proactive_terms(state, key, origin, destination_zone, notice=notice):
                    options.append((key, terms))
        if not options:
            return Response(status=204)
        key, ((_, price), deadline) = max(options, key=lambda option: (option[1][1] is not None, option[1][0][0]))
        order = order_book(state)[key]
        if deadline is not None:
            order = order_scoring.notification_order(order)
        price = min(order["counter_limit"], max(price, order.get("suggested_fare", price)))
        version = recommendation_version(state, key)
        if "candidate" in context:
            if ((context["candidate"], context.get("bid")) != (key, price) or
                    context.get("candidate_deadline", deadline) != deadline or
                    context.get("order_version", version) != version):
                return Response(status=204)
            claim = str(context["request_id"])
            state["proactive_offer"] = {
                "order": key, "bid": price, "deadline": deadline, "claim": claim, "order_version": version,
                "previous_seen": seen.get(key), "previous_terms": seen_terms.get(key),
            }
            if context.get("await_delivery"):
                state["proactive_offer"]["delivery_expires_at"] = time.time() + PROACTIVE_DELIVERY_TIMEOUT
            seen[key] = sorted(occurrences[key])
            state["proactive_seen"] = seen
            seen_terms[key] = {"source": "notice" if deadline is not None else "feed",
                               "terms": proactive_price_signature(state, key, notice=deadline is not None)}
            state["proactive_seen_terms"] = seen_terms
            ride.save(update_fields=["state"])
            return Response({"claim": claim})
        rubles = shift_summary.plural(price, ("рубль", "рубля", "рублей"))
        route = spoken_route(order, zoned=bool(state.get("replay", {}).get("shift_id")))
        if price == order["fare"]:
            price_phrase, question = f"Пассажир предлагает {price} {rubles}.", "Берём?"
        else:
            fare = order["fare"]
            fare_rubles = shift_summary.plural(fare, ("рубль", "рубля", "рублей"))
            price_phrase = f"Пассажир предлагает {fare} {fare_rubles}."
            question = f"Предложить {price} {rubles}?"
        advice = {"order": key, "bid": price, "order_version": version, "price_phrase": price_phrase, "answer": f"{price_phrase} {route} {question}"}
        if price_phrase in CLIPS and voice_matches():
            advice["price_audio_url"] = clip_url(price_phrase)
        if deadline is not None:
            advice["deadline"] = deadline
        return Response(advice)


def report_shift(state, now, *, archive=False):
    if not archive:
        return shift_summary.answer(state, now)
    shift = state.get("replay", {})
    metadata = idle = None
    if shift.get("shift_id") and not shift.get("final_session"):
        try:
            with transaction.atomic():
                metadata = replay.archive_shift(shift["shift_id"])
        except replay.ArchiveUnavailable:
            pass
        if metadata:
            try:
                with transaction.atomic():
                    idle = shift_summary.archived_idle(metadata)
            except replay.ArchiveUnavailable:
                pass
    if metadata is None:
        return "Итоги архивной смены недоступны."
    return shift_summary.answer(state, now, metadata, idle)


def new_shift_state(request, owner, *, zones=False):
    state = initial_state()
    profile = request.query_params.get("preference_profile")
    if profile is not None:
        profile_id = preference_key(owner, serializers.UUIDField().run_validation(profile))
        conditions = DemoDriverPreferences.objects.filter(pk=profile_id).values_list("conditions", flat=True).first()
        state.update(preference_profile=str(profile_id), earnings=earnings.initial_mode(conditions))
    if zones:
        work_area.clear_named_area(state["earnings"])
    return state


def save_preferences(state, updates):
    if not updates or "preference_profile" not in state:
        return
    profile, _ = DemoDriverPreferences.objects.select_for_update().get_or_create(pk=state["preference_profile"])
    profile.conditions.update(updates)
    profile.save(update_fields=["conditions"])


def commit_demo(ride, context, cmd, reply, speech, transcript=None):
    with transaction.atomic():
        ride = DemoRide.objects.select_for_update().get(pk=ride.pk)
        replay.refresh(ride.state)
        if ride.last_request == context["request_id"]:
            return result(ride, ride.last_reply, speech=ride.state.get("last_speech"),
                          audio_url=ride.state.get("last_audio_url"),
                          end_conversation=ride.state.get("last_end_conversation", False),
                          log_details=ride.state.get("last_log_details"),
                          smart_enabled=ride.state.get("last_smart_enabled"))
        request_id = str(context["request_id"])
        receipts = ride.state.get("offer_receipts", [])
        for receipt in reversed(receipts):
            if receipt["request_id"] == request_id:
                return result(ride, receipt["answer"], speech=receipt["speech"], audio_url=receipt["audio_url"],
                              log_details=receipt.get("log_details"))
        hold = ride.state.get("voice_recommendation_hold")
        if cmd and cmd["action"] == "earnings_step" and hold and time.time() < hold["until"]:
            return result(ride, "")
        if cmd and "voice_hold" in cmd:
            if (not hold or hold["until"] != cmd["voice_hold"] or hold["order"] != cmd["order"]
                    or time.time() >= hold["until"]):
                return result(ride, "Этот заказ уже недоступен.")
        if cmd and "voice_hold" not in cmd and cmd["action"] in ("accept", "bid", "decline", "select_order"):
            key = cmd.get("order")
            if (transcript and cmd.get("expected_fare") and cmd["action"] in ("accept", "bid")
                    and key in ride.state["visible"] and key in (context.get("shown_notice"), context.get("opened_feed_order"))
                    and not ride.state["earnings"].get("offer")):
                item = order_book(ride.state)[key]
                if "notification_expires_at_ms" in context:
                    if (key not in ride.state.get("notification_ids", ()) or
                            item.get("notification_expires_at_ms") != context["notification_expires_at_ms"]):
                        return result(ride, "Время отклика на уведомление истекло.")
                    item = order_scoring.notification_order(item)
                if item["fare"] != cmd["expected_fare"]:
                    fare = item["fare"]
                    unit = plural(fare, ("рубль", "рубля", "рублей"))
                    return result(ride, f"Теперь пассажир предлагает {fare} {unit}. Скажи «Прими» или назови свою цену.")
            version = context.get("order_version") or context.get("displayed_order_versions", {}).get(key)
            if version and (key not in ride.state["visible"] or version != recommendation_version(ride.state, key)):
                offer = ride.state["earnings"].get("offer")
                if cmd["action"] in ("bid", "accept") and offer and key == offer["order"]:
                    return result(ride, "Отклик уже отправлен. Ждём пассажира.",
                                  log_details=demo_log_details(ride, cmd, context))
                notice_deadline = context.get("notification_expires_at_ms")
                if notice_deadline is not None and notice_deadline <= time.time() * 1000:
                    return result(ride, "Время отклика на уведомление истекло.")
                if key not in ride.state["visible"]:
                    return result(ride, "Этот заказ уже недоступен.")
                return result(ride, "Условия заказа изменились. Проверь актуальный заказ.")
        end_conversation = bool(cmd and cmd["action"] == "conversation_end")
        smart_enabled = None
        now = time.time()
        shift_summary.track(ride.state, now)
        if cmd and cmd["action"] in ("proactive_bid", "proactive_accept", "proactive_skip"):
            pending = ride.state.get("proactive_offer")
            origin = context.get("driver_position", work_area.DRIVER_START)
            if (not pending or (context.get("advice_claim") and pending["claim"] != str(context["advice_claim"]))
                    or not pending_proactive_is_current(ride.state, pending, origin, context.get("destination_zone"))):
                return result(ride, "Этот заказ уже недоступен.")
            if cmd["action"] == "proactive_bid":
                cmd = {"action": "bid", "order": pending["order"], "value": cmd.get("value", pending["bid"]),
                       "proactive": True}
            elif cmd["action"] == "proactive_accept":
                cmd = {"action": "accept", "order": pending["order"], "proactive": True}
            else:
                cmd = {**cmd, "order": pending["order"]}
            if pending["deadline"] is not None:
                context = {**context, "notification_expires_at_ms": pending["deadline"]}
        if "notification_expires_at_ms" in context:
            key = (cmd or {}).get("order")
            deadline = context["notification_expires_at_ms"]
            if (key not in ride.state.get("notification_ids", ()) or
                    ride.state["orders"][key].get("notification_expires_at_ms") != deadline or
                    ride.state.get("dismissed_notices", {}).get(key) == deadline):
                return result(ride, "Время отклика на уведомление истекло.")
        elif context.get("from_feed") and cmd and cmd.get("order") not in ride.state.get("feed_ids", ()):
            return result(ride, "Этот заказ уже недоступен.")
        if cmd and cmd["action"] == "resume":
            ride.state.pop("demand", None)
            ride.state.update(focus=None, pending=None, draft=None)
            ride.state.setdefault("earnings", earnings.initial_mode()).update(enabled=False, configuring=False, suggested_fare=None)
            ride.state["earnings"].pop("pending_preferences", None)
            reply = "Состояние поездки восстановлено."
        elif cmd and cmd["action"] == "earnings_stop":
            reply = apply_command(ride.state, cmd)
        elif ride.revision != context["revision"]:
            if cmd and cmd["action"] == "earnings_step":
                return result(ride, "")
            stale_cmd = cmd or (local_intent(transcript, ride.state) if transcript else None)
            previous_bid = stale_cmd and existing_bid_reply(ride.state, stale_cmd, context.get("enroute_order"))
            if previous_bid:
                speech, audio_url = select_clip(previous_bid, {})
                return result(ride, previous_bid, speech=speech, audio_url=audio_url,
                              log_details=demo_log_details(ride, stale_cmd, context))
            return result(ride, "Состояние поездки изменилось. Повтори команду.")
        elif end_conversation:
            reply = "Буду молчать."
        elif cmd and cmd["action"] == "wellbeing_start":
            ride.state["wellbeing_pending"] = True
            ride.state.pop("proactive_offer", None)
            ride.state.pop("recommended_notice", None)
        elif cmd and cmd["action"] == "wellbeing_done":
            ride.state.pop("wellbeing_pending", None)
        elif cmd and cmd["action"] == "read_status":
            free = ride.state.get("smart_enabled", ride.state.get("driver_free", context.get("smart_enabled", False)))
            free = free and not ride.state.get("work_state") and not ride.state.get("replay_ended")
            reply = "Сейчас статус «Свободен»." if free else "Сейчас статус «Занят»."
        elif cmd and cmd["action"] == "clarify_status":
            reply = STATUS_CHOICE
        elif cmd and cmd["action"] == "explain_status":
            reply = "Скажи «Поставь статус занят» или «Поставь статус свободен»."
        elif cmd and cmd["action"] in ("shift_start", "smart_enable", "smart_disable"):
            smart_enabled = cmd["action"] != "smart_disable"
            if smart_enabled and (ride.state.get("work_state") == "ended" or ride.state.get("replay_ended")):
                smart_enabled = False
                reply = "Смена завершена. Начни заново."
            else:
                if smart_enabled:
                    if ride.state.get("work_state") == "paused":
                        ride.state["break_due_at"] = now + shift_summary.BREAK_INTERVAL
                        ride.state.pop("break_advice_acknowledged", None)
                    ride.state.pop("work_state", None)
                reply = "Уведомления о новых заказах " + ("включены." if smart_enabled else "отключены.")
                if cmd["action"] in ("smart_enable", "smart_disable") and transcript:
                    reply = "Статус изменён на «Свободен»." if smart_enabled else "Статус изменён на «Занят»."
                    if cmd.get("stop_auto_replies"):
                        apply_command(ride.state, {"action": "earnings_stop"})
                        reply += " Автоотклики выключены."
                if cmd["action"] == "shift_start":
                    reply = "Вы на линии. Слежу за заказами."
            ride.state["driver_free"] = smart_enabled
        elif cmd and cmd["action"] in ("route_set", "route_clear"):
            destination = None
            if cmd["action"] == "route_set":
                if ride.state["stage"] != "offer" or ride.state.get("replay_ended") or ride.state.get("work_state") == "ended":
                    return result(ride, "Поиск по пути доступен между поездками.")
                place_key = cmd.get("place") or next((key for key, place in work_area.FILTER_PLACES.items()
                    if place["name"] == context.get("route_name")), None)
                if ("route_zone" in context) != bool(ride.state.get("replay", {}).get("shift_id")):
                    return result(ride, "Укажите пункт назначения в формате этой смены.")
                if "route_zone" in context:
                    destination = {"name": context["route_name"], "zone": context["route_zone"]}
                elif cmd.get("resolved"):
                    destination = {**cmd["resolved"], "origin": context.get("driver_position", work_area.DRIVER_START)}
                elif place_key:
                    place = work_area.FILTER_PLACES[place_key]
                    destination = {"name": place["name"], "point": place["point"], "place": place_key,
                                   "mode": cmd.get("mode", "along"),
                                   "origin": context.get("driver_position", work_area.DRIVER_START)}
                elif context.get("route_osm"):
                    destination = find_address(context["route_name"])
                    if not destination:
                        return result(ride, "Не нашла этот адрес. Уточни улицу и номер дома.")
                    destination = {**destination, "origin": context.get("driver_position", work_area.DRIVER_START)}
                else:
                    destination = {"name": context["route_name"], "point": context["route_point"],
                                   "origin": context.get("driver_position", work_area.DRIVER_START),
                                   "osmAddress": context.get("route_osm", False)}
                reply = {"pickup": "Показываю заказы с посадкой в этом месте.",
                         "dropoff": "Показываю заказы с высадкой в этом месте."}.get(
                             destination.get("mode"), "Включила поиск заказов по пути.")
            else:
                previous = ride.state.get("route_destination") or {}
                reply = ("Сняла фильтр места." if previous.get("mode") in {"pickup", "dropoff"}
                         else "Выключила поиск заказов по пути.")
            ride.state["route_destination"] = destination
            ride.state.pop("voice_recommendation_hold", None)
            ride.state.pop("proactive_offer", None)
            ride.state.pop("recommended_notice", None)
            ride.state.update(focus=None, pending=None)
            replay.refresh(ride.state, now)
        elif cmd and cmd["action"] == "feed_refresh":
            replay.advance_manual_feed(ride.state, time.time())
            reply = "Заказы обновлены."
        elif cmd and cmd["action"] == "notice_skip":
            deadline = context.get("notification_expires_at_ms")
            if not deadline:
                return result(ride, "Время отклика на уведомление истекло.")
            ride.state.setdefault("dismissed_notices", {})[cmd["order"]] = deadline
            if ride.state.get("proactive_offer", {}).get("order") == cmd["order"]:
                ride.state.pop("proactive_offer")
            if ride.state.get("replay", {}).get("final_session"):
                replay.refresh(ride.state, now)
            reply = "Пропустила уведомление."
        elif cmd and cmd["action"] == "proactive_skip":
            key = ride.state.pop("proactive_offer")["order"]
            deadline = order_book(ride.state)[key].get("notification_expires_at_ms")
            if deadline:
                ride.state.setdefault("dismissed_notices", {})[key] = deadline
            reply = "Пропустила рекомендацию."
        elif cmd and cmd["action"] in ("shift_summary", "archive_shift_summary"):
            reply = report_shift(ride.state, now, archive=cmd["action"] == "archive_shift_summary")
        elif cmd and cmd["action"] == "break_advice":
            if ride.state.get("work_state") or ride.state.get("replay_ended"):
                reply = "Смена на паузе." if ride.state.get("work_state") == "paused" else "Смена завершена."
            else:
                ride.state["break_advice_acknowledged"] = True
                reply = "Лучше остановиться в безопасном месте и сделать перерыв."
        elif cmd and cmd["action"] == "break_later":
            if shift_summary.break_due(ride.state, now) or (
                ride.state.get("break_advice_acknowledged") and not ride.state.get("work_state")
                and not ride.state.get("replay_ended")
            ):
                ride.state.pop("break_advice_acknowledged", None)
                ride.state["break_due_at"] = now + shift_summary.BREAK_SNOOZE
                reply = "Напомню через полчаса между заказами."
            else:
                reply = "Сейчас нет напоминания о перерыве."
        elif cmd and cmd["action"] in ("shift_pause", "shift_close"):
            state = ride.state
            if state["stage"] not in ("offer", "completed") or state["earnings"]["offer"]:
                reply = "Сначала заверши активный заказ."
            elif state.get("work_state") == "ended":
                reply = "Смена уже завершена."
            else:
                smart_enabled = False
                state.pop("proactive_offer", None)
                if cmd["action"] == "shift_pause":
                    state["work_state"] = "paused"
                    reply = "Смена на паузе. Ваши условия сохранены."
                else:
                    earnings.configure(state["earnings"], {"action": "earnings_stop"}, (), work_area.DRIVER_START)
                    state["work_state"] = "ended"
                    state["shift_ended_at"] = now
                    shift_summary.track(state, now)
                    replay.refresh(state, now)
                    reply = "Смена завершена. " + report_shift(state, now)
        elif cmd and (cmd["action"] == "archive_shift_income" or (cmd["action"] == "shift_income" and ride.state.get("replay", {}).get("shift_id") == replay.SYNTHETIC_ARCHIVE_ID)):
            shift = ride.state.get("replay", {})
            if "earnings" not in shift and shift.get("shift_id", 0) > 0 and not cmd.get("public_demo"):
                # Prepared fragments and sessions opened before the archive total was saved.
                try:
                    with transaction.atomic():
                        metadata = replay.archive_shift(shift["shift_id"])
                except replay.ArchiveUnavailable:
                    metadata = None
                if metadata is not None:
                    shift["earnings"] = metadata["earnings"]
            if "earnings" in shift:
                reply = f'За архивную смену №{shift["shift_id"]} заработок составил {shift["earnings"]} ₽.'
            else:
                reply = "Итог архивной смены сейчас недоступен."
        elif cmd and cmd["action"].startswith("demand_"):
            reply = demand.apply(ride.state, cmd, context)
        elif cmd:
            previous_stage = ride.state["stage"]
            previous_order = ride.state.get("order")
            if previous_stage == "completed" and cmd["action"] in ("rate", "skip_rating"):
                cmd = {**cmd, "order": previous_order}
            before = set(ride.state["visible"])
            mode = ride.state["earnings"]
            previous_preferences = {key: mode.get(key) for key in earnings.PREFERENCE_FIELDS}
            pending_preferences = set(mode.get("pending_preferences", {}))
            previous_offer = ride.state["earnings"].get("offer")
            if cmd["action"] == "earnings_step" and not ride.state["earnings"].get("offer") and any(
                "fare_paused_at_ms" in saved["item"] for saved in ride.state.get("fare_reservations", {}).values()
            ):
                return result(ride, "")
            if cmd["action"] == "earnings_step" and context.get("shown_notice_deadline"):
                cmd = {**cmd, "shown_notice": context.get("shown_notice"), "shown_notice_deadline": context["shown_notice_deadline"]}
            if cmd["action"] == "earnings_configure" and work_area.uses_zones(ride.state):
                if work_area.has_incompatible_area(ride.state, cmd):
                    return result(ride, work_area.REPLAY_AREA_WARNING)
                cmd = {key: value for key, value in cmd.items() if key not in ("work_area", "home_direction")}
            reply = apply_command(ride.state, cmd, next_notice=bool(context.get("notification_expires_at_ms")),
                                  on_district_route=context.get("district_drive", False),
                                  enroute_order=context.get("enroute_order"),
                                  origin=context.get("driver_position", work_area.DRIVER_START),
                                  smart_enabled=context.get("smart_enabled", True),
                                  destination_zone=context.get("destination_zone"))
            if cmd["action"] == "earnings_configure" and not ride.state.get("work_state"):
                updates = {key: mode.get(key) for key, old in previous_preferences.items() if mode.get(key) != old}
                if mode["enabled"] and not cmd.get("preference_only"):
                    pending_preferences.update(cmd)
                    updates.update({key: mode.get(key) for key in earnings.PREFERENCE_FIELDS if key in pending_preferences})
                elif cmd.get("preference_only"):
                    updates.update({key: mode.get(key) for key in earnings.PREFERENCE_FIELDS if key in cmd})
                if "work_area" in updates or "home_direction" in updates:
                    updates.update(work_area=mode["work_area"], home_direction=mode["home_direction"])
                save_preferences(ride.state, updates)
                if updates:
                    ride.state.pop("proactive_offer", None)
            if previous_stage != ride.state["stage"]:
                ride.state.pop("zone_advice", None)
                shift = ride.state.get("replay", {})
                if (previous_stage == "completed" and ride.state["stage"] == "offer" and shift.get("shift_id")
                        and not mode.get("offer") and not ride.state.get("work_state") and not ride.state.get("replay_ended")):
                    area = ride.state["orders"].get(previous_order, {}).get("dropoff_area")
                    ride.state["zone_advice"] = zone_relocation.after_dropoff(shift, area, now)
                ride.state.pop("trip_prompt", None)
                ride.state["stage_started_at_ms"] = round(now * 1000)
            if cmd.get("proactive") and (ride.state["earnings"].get("offer") or ride.state["stage"] != "offer"):
                ride.state.pop("proactive_offer", None)
            if (cmd["action"] in ("recommend", "select_order") and ride.state.get("focus") or ride.state["earnings"]["enabled"]
                    or ride.state["earnings"]["configuring"]):
                ride.state.pop("proactive_offer", None)
            if cmd["action"] == "earnings_step" and not reply:
                return result(ride, "")
            if "replay" in ride.state:
                submitted = ride.state["earnings"].get("offer")
                if submitted:
                    ride.state.get("fare_reservations", {}).pop(submitted["order"], None)
                    ride.state["orders"][submitted["order"]].pop("fare_paused_at_ms", None)
                removed = before.difference(ride.state["visible"])
                if cmd["action"] == "earnings_step" and previous_offer and not submitted and ride.state["stage"] == "offer":
                    removed.add(previous_offer["order"])
                for key in removed:
                    ride.state.get("fare_reservations", {}).pop(key, None)
                if cmd["action"] == "finish" and ride.state["stage"] == "completed":
                    removed.add(ride.state["order"])
                if cmd["action"] == "decline" and ride.state["replay"].get("final_session"):
                    declined = ride.state.setdefault("declined_occurrences", {})
                    for key in removed:
                        declined[key] = sorted(replay.order_occurrences(ride.state["orders"][key]))
                    ride.state["feed_ids"] = [key for key in ride.state["feed_ids"] if key not in removed]
                else:
                    ride.state["replay_hidden"] = sorted(set(ride.state.get("replay_hidden", ())) | removed)
                ride.state["notification_ids"] = [
                    key for key in ride.state["notification_ids"] if key in ride.state["visible"]
                ]
            if ride.state["stage"] != "offer":
                ride.state.pop("demand", None)
        shift_summary.track(ride.state, now)
        ride.revision += 1
        ride.last_request = context["request_id"]
        ride.last_reply = reply
        audio_url = None
        if cmd and reply and not speech and not end_conversation:
            speech, audio_url = select_clip(reply, ride.state)
        ride.state["last_speech"] = speech
        ride.state["last_audio_url"] = audio_url
        ride.state["last_end_conversation"] = end_conversation
        ride.state["last_smart_enabled"] = smart_enabled
        if smart_enabled is not None:
            ride.state["smart_enabled"] = smart_enabled
        log_details = demo_log_details(ride, cmd, context) if reply else None
        if log_details and "driver_bid" in context:
            log_details["driver_bid"] = context["driver_bid"]
        if log_details and log_details.get("notice_expires_at_ms"):
            speech = f'{log_details["bid"]} рублей. Ставить?'
            audio_url = None
            ride.state.update(last_speech=speech, last_audio_url=audio_url)
        if cmd and cmd["action"] in ("recommend", "select_order", "resume", "restore", "accept", "bid"):
            ride.state.pop("recommended_notice", None)
            if log_details and log_details.get("notice_expires_at_ms"):
                ride.state["recommended_notice"] = {
                    "order": log_details["order_id"], "deadline": log_details["notice_expires_at_ms"],
                }
        ride.state["last_log_details"] = log_details
        if transcript:
            ride.state.pop("voice_recommendation_hold", None)
            key = (log_details or {}).get("order_id")
            if (cmd and cmd["action"] == "recommend" and key in ride.state.get("feed_ids", ())
                    and ride.state.get("replay", {}).get("shift_id") == 0):
                item = dict(order_book(ride.state)[key])
                item.pop("notification_expires_at_ms", None)
                item.pop("notification_terms", None)
                ride.state["voice_recommendation_hold"] = {"order": key, "item": item, "until": now + 10}
                log_details.pop("order_version", None)
        if cmd and cmd["action"] in ("bid", "accept"):
            receipt = {"request_id": request_id, "answer": reply, "speech": speech, "audio_url": audio_url,
                       "log_details": log_details}
            ride.state["offer_receipts"] = [*receipts[-31:], receipt]
        ride.save()
        return result(ride, reply, speech=speech, audio_url=audio_url, end_conversation=end_conversation,
                      log_details=log_details, smart_enabled=smart_enabled)


def authorized_demo(request, context, *, create=False):
    reject_driver_override(context)
    owner = browser_owner(request, create=create)
    if create:
        ride, _ = DemoRide.objects.get_or_create(
            pk=context["session"], defaults={"state": initial_state, "owner": owner})
        require_owner(ride, owner)
        return ride
    ride = DemoRide.objects.filter(pk=context["session"], owner=owner).first()
    if ride is None:
        raise NotFound("Смена не найдена.")
    return ride


@extend_schema(operation_id="applyDemoCommand", request=DemoCommandRequest, responses={200: DemoReply})
@api_view(["POST"])
@throttle_classes([DemoThrottle])
def demo_command(request):
    serializer = DemoCommandRequest(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    authorized_demo(request, data, create=True)
    if data["action"] == "route_set" and (
            not data.get("route_name") or ("route_zone" in data) == ("route_point" in data)):
        raise serializers.ValidationError("Укажите один адрес или одну зону назначения.")
    fields = ("action", "order", "text", "value", "expected_fare", "district", "period", "weekday", "hour")
    command = {key: data[key] for key in fields if key in data}
    if request.headers.get("X-Drivee-Public-Demo") == "1":
        if data["action"] not in ("bid", "accept", "earnings_step", "arrive", "start", "request_finish", "dismiss_trip_prompt", "finish", "rate", "skip_rating", "shift_close", "decline", "smart_enable", "smart_disable", "shift_pause", "break_later", "request_cancel", "cancel_trip", "send_passenger", "shift_income", "demand_forecast", "demand_plan", "demand_events", "demand_show", "demand_depart", "demand_cancel_route"):
            return Response(status=403)
        ride = owned_rides(DemoRide.objects, request).filter(pk=data["session"], state__has_key="replay").first()
        if ride is None or not is_public_replay(ride.state["replay"]):
            return Response(status=404)
        if data["action"] == "earnings_step" and not ride.state["earnings"].get("offer") and ride.last_request != data["request_id"]:
            return Response(status=409)
        command["public_demo"] = True
    return Response(run_demo(data, command))


@extend_schema(exclude=True)
@api_view(["GET", "POST"])
@throttle_classes([DemoThrottle])
def start_replay(request):
    public_demo = request.headers.get("X-Drivee-Public-Demo") == "1"
    catalog = replay.shift_catalog(public=public_demo)
    id_field = serializers.IntegerField(min_value=1, max_value=2147483647)
    if request.method == "GET":
        if "shift_id" not in request.query_params:
            return Response(sorted((meta for _, meta in catalog.values()), key=lambda row: row["start"]))
        shift_id = id_field.run_validation(request.query_params["shift_id"])
        sample = catalog[shift_id][1] if shift_id in catalog else None
        if public_demo or shift_id == replay.SYNTHETIC_ARCHIVE_ID:
            if sample:
                return Response({**sample, "preview_start": sample["start"], "preview_end": sample["end"]})
            return Response({"detail": "Смена не найдена."}, status=404)
        try:
            metadata = replay.archive_shift(shift_id)
        except replay.ArchiveUnavailable:
            if not sample:
                raise
            metadata = None
        if metadata:
            preview = sample or {"start": metadata["start"], "end": metadata["preview_end"]}
            return Response({**metadata, "preview_start": preview["start"], "preview_end": preview["end"]})
        if sample:
            return Response({**sample, "preview_start": sample["start"], "preview_end": sample["end"]})
        return Response({"detail": "Смена не найдена."}, status=404)
    shift_id = id_field.run_validation(request.data.get("shift_id", 70736))
    owner = browser_owner(request, create=True)
    full_archive = serializers.BooleanField().run_validation(request.data.get("full_archive", False))
    session = serializers.UUIDField().run_validation(request.data["session"]) if "session" in request.data else uuid4()
    defer_start = serializers.BooleanField().run_validation(request.data.get("defer_start", False))
    existing = DemoRide.objects.filter(pk=session).first()
    if existing is not None:
        require_owner(existing, owner)
    if defer_start:
        if existing:
            if (existing.state.get("replay", {}).get("shift_id") != shift_id
                    or bool(existing.state.get("replay", {}).get("full_archive")) != full_archive):
                return Response({"detail": "Эта сессия относится к другому демо."}, status=409)
            replay.refresh(existing.state)
            return Response({"session": str(existing.pk), **result(existing, "")})
    archived = full_archive or shift_id not in catalog
    if public_demo and archived:
        return Response({"detail": "Смена не найдена."}, status=404)
    metadata = replay.archive_shift(shift_id) if archived else catalog[shift_id][1]
    if metadata is None:
        return Response({"detail": "Смена не найдена."}, status=404)
    state = new_shift_state(request, owner, zones=True)
    state["completed_fares"] = {}
    state["replay"] = {"shift_id": metadata["shift_id"], "start": metadata["start"],
                       "end": metadata["end"] if full_archive else metadata.get("preview_end", metadata["end"]),
                       "started_at": None if defer_start else time.time()}
    manual_feed = serializers.BooleanField().run_validation(request.data.get("manual_feed", False))
    snapshot_feed = "manual_feed" in request.data and not manual_feed
    if full_archive:
        state["replay"].update(full_archive=True, snapshot_feed=True)
    elif manual_feed:
        state["replay"]["manual_feed_at"] = 0
    elif snapshot_feed:
        state["replay"]["snapshot_feed"] = True
    if archived:
        state["replay"]["archive"] = True
        state["replay"]["earnings"] = metadata["earnings"]
    if public_demo or shift_id == replay.SYNTHETIC_ARCHIVE_ID:
        state["replay"]["public_demo"] = True
    if shift_id == replay.SYNTHETIC_ARCHIVE_ID:
        state["replay"]["earnings"] = metadata["earnings"]
    if defer_start and replay.csv_timeline(state["replay"]) is None:
        return Response({"detail": "Смена не найдена."}, status=404)
    replay.refresh(state)
    ride, created = DemoRide.objects.get_or_create(pk=session, defaults={"state": state, "owner": owner})
    require_owner(ride, owner)
    if (ride.state.get("replay", {}).get("shift_id") != shift_id
            or bool(ride.state.get("replay", {}).get("full_archive")) != full_archive):
        return Response({"detail": "Эта сессия относится к другому демо."}, status=409)
    if not created:
        if "preference_profile" in state and "preference_profile" not in ride.state:
            with transaction.atomic():
                ride = DemoRide.objects.select_for_update().get(pk=session)
                if "preference_profile" not in ride.state:
                    ride.state["preference_profile"] = state["preference_profile"]
                    ride.save(update_fields=["state"])
        shift = ride.state["replay"]
        if not full_archive and ((manual_feed and "manual_feed_at" not in shift) or
                (snapshot_feed and not shift.get("snapshot_feed"))):
            with transaction.atomic():
                ride = DemoRide.objects.select_for_update().get(pk=ride.pk)
                shift = ride.state["replay"]
                if manual_feed and "manual_feed_at" not in shift:
                    shift["manual_feed_at"] = max(0, time.time() - shift["started_at"]) if shift["started_at"] is not None else 0
                    shift.pop("snapshot_feed", None)
                elif snapshot_feed and not shift.get("snapshot_feed"):
                    shift["snapshot_feed"] = True
                    shift.pop("manual_feed_at", None)
                else:
                    shift = None
                if shift is not None:
                    ride.revision += 1
                    ride.save(update_fields=["state", "revision"])
        replay.refresh(ride.state)
    return Response({"session": str(ride.pk), **result(ride, "")}, status=201 if created else 200)


class FinalReplayReply(DemoReply):
    session = serializers.UUIDField()


FINAL_UPLOAD_SCHEMA = {
    "type": "object",
    "properties": {
        **{name: {"type": "string", "format": "binary"}
           for name in ("feed_snapshots", "smart_notifications", "orders", "zone_distances")},
        "session": {"type": "string", "format": "uuid"},
        "source_session": {"type": "string", "format": "uuid"},
        "defer_start": {"type": "boolean", "default": True},
    },
    "oneOf": [
        {"required": ["feed_snapshots", "smart_notifications", "orders"],
         "not": {"required": ["source_session"]}},
        {"required": ["source_session"]},
    ],
}


@extend_schema(operation_id="prepareFinalReplay", request={"multipart/form-data": FINAL_UPLOAD_SCHEMA},
               responses={200: FinalReplayReply, 201: FinalReplayReply})
@api_view(["POST"])
@parser_classes([MultiPartParser])
@throttle_classes([DemoThrottle])
def upload_final_replay(request):
    owner = browser_owner(request, create=True)
    session = serializers.UUIDField().run_validation(request.data["session"]) if "session" in request.data else uuid4()
    if os.getenv("DRIVEE_QA_MANUAL_VOICE") == "1":
        session = ai_budget.run_id()
        if session is None:
            return Response({"detail": "Контрольный запуск не настроен."}, status=503)
        if "source_session" in request.data:
            return Response({"detail": "Для перезапуска нужен новый контрольный запуск."}, status=409)
    defer_start = serializers.BooleanField().run_validation(request.data.get("defer_start", True))
    existing = DemoRide.objects.filter(pk=session).first()
    if existing:
        require_owner(existing, owner)
        if existing.state.get("replay", {}).get("final_session") != str(session):
            return Response({"detail": "Эта сессия относится к другому демо."}, status=409)
        replay.refresh(existing.state)
        return Response({"session": str(existing.pk), **result(existing, "")})
    source_id = None
    if "source_session" in request.data:
        source_id = serializers.UUIDField().run_validation(request.data["source_session"])
        source = FinalReplay.objects.filter(ride_id=source_id, ride__owner=owner).first()
        if source is None:
            return Response({"detail": "Смена не найдена."}, status=404)
        timeline = source.timeline
    else:
        timeline = final_replay.import_fragment(request.FILES)
    state = new_shift_state(request, owner, zones=True)
    state["completed_fares"] = {}
    with transaction.atomic():
        state["replay"] = {**timeline[0], "final_session": str(session),
                           "started_at": None if defer_start or source_id is not None else time.time()}
        if request.headers.get("X-Drivee-Public-Demo") == "1":
            state["replay"]["public_demo"] = True
        ride, created = DemoRide.objects.get_or_create(pk=session, defaults={"state": state, "owner": owner})
        require_owner(ride, owner)
        if created:
            FinalReplay.objects.create(ride=ride, timeline=timeline)
        elif ride.state.get("replay", {}).get("final_session") != str(session):
            return Response({"detail": "Эта сессия относится к другому демо."}, status=409)
    replay.refresh(ride.state)
    return Response({"session": str(session), **result(ride, "")}, status=201 if created else 200)


@extend_schema(exclude=True)
@api_view(["PUT"])
def open_demo_feed(request, session):
    owner = browser_owner(request, create=True)
    with transaction.atomic():
        ride, _ = DemoRide.objects.select_for_update().get_or_create(
            pk=session, defaults={"state": lambda: new_shift_state(request, owner), "owner": owner})
        require_owner(ride, owner)
        state = ride.state
        if "replay" in state and state["replay"]["shift_id"] != 0:
            return Response(status=409)
        if "preference_profile" not in state and "preference_profile" in request.query_params:
            profile_id = serializers.UUIDField().run_validation(request.query_params["preference_profile"])
            state["preference_profile"] = str(preference_key(owner, profile_id))
            ride.save(update_fields=["state"])
        if "replay" not in state:
            state["replay"] = replay.demo_clock(time.time())
            state["replay_hidden"] = sorted(set(order_book(state)) - set(state["visible"]))
            state["orders"] = {key: {**item, "id": key, "suggested_fare": item["counter_limit"],
                                     "pickup_m": 1200 if key == "market" else 2400}
                               for key, item in order_book(state).items()}
            if not ride.revision:
                state["completed_fares"] = {}
            ride.save(update_fields=["state"])
        replay.refresh(state)
        return Response({"session": str(ride.pk), **result(ride, "")})


def is_public_replay(shift):
    return not shift.get("archive") and (shift.get("public_demo") or shift.get("shift_id") == 0)


class ReplayFareTimer(serializers.Serializer):
    from_feed = serializers.BooleanField(required=False)
    order = serializers.CharField()
    paused = serializers.BooleanField()
    deadline = serializers.IntegerField()
    revision = serializers.IntegerField()


@extend_schema(exclude=True)
@api_view(["GET", "POST", "PUT", "PATCH"])
def replay_snapshot(request, session):
    rides = owned_rides(DemoRide.objects, request)
    if request.headers.get("X-Drivee-Public-Demo") == "1":
        ride = rides.filter(pk=session).first()
        if ride is None or not is_public_replay(ride.state.get("replay", {})):
            return Response(status=404)
    if request.method == "PATCH":
        with transaction.atomic():
            ride = rides.select_for_update().filter(pk=session, state__has_key="replay").first()
            if ride is None:
                return Response({"detail": "Смена не найдена."}, status=404)
            shift = ride.state["replay"]
            if shift["started_at"] is None:
                if replay.csv_timeline(shift) is None:
                    return Response({"detail": "Смена не найдена."}, status=404)
                now = time.time()
                shift["started_at"] = now
                replay.refresh(ride.state, now)
                ride.revision += 1
                ride.save(update_fields=["state", "revision"])
            else:
                replay.refresh(ride.state)
            return Response({"session": str(session), **result(ride, "")}, headers={"Cache-Control": "no-store"})
    if request.method == "PUT":
        with transaction.atomic():
            ride = rides.select_for_update().filter(pk=session, state__has_key="replay").first()
            if ride is None:
                return Response({"detail": "Смена не найдена."}, status=404)
            shift = ride.state["replay"]
            if "manual_feed_at" not in shift:
                return Response({"detail": "Лента этой смены обновляется автоматически."}, status=409)
            now = time.time()
            replay.advance_manual_feed(ride.state, now)
            ride.revision += 1
            ride.save(update_fields=["state", "revision"])
            return Response({"session": str(ride.pk), **result(ride, "")}, headers={"Cache-Control": "no-store"})
    if request.method == "POST":
        form = ReplayFareTimer(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        with transaction.atomic():
            ride = rides.select_for_update().filter(pk=session, state__has_key="replay").first()
            if ride is None:
                return Response(status=404)
            now = time.time()
            state = ride.state
            replay.refresh(state, now)
            key = data["order"]
            item = state["orders"].get(key, {}).copy()
            field = "notification_expires_at_ms" if key in state["notification_ids"] and not data.get("from_feed") else "feed_expires_at_ms"
            if (ride.revision != data["revision"] or state["stage"] != "offer" or state["earnings"].get("offer")
                    or key not in state["visible"] or item.get(field) != data["deadline"]):
                return Response(result(ride, "Заказ изменился."), status=409)
            reservations = state.setdefault("fare_reservations", {})
            shift = state["replay"]
            fixed_deadline = shift.get("snapshot_feed") or shift.get("final_session")
            now_ms = round(now * 1000)
            if field == "feed_expires_at_ms":
                item.pop("notification_expires_at_ms", None)
                item.pop("notification_terms", None)
            if data["paused"]:
                if any(other != key and "fare_paused_at_ms" in (state["orders"].get(other, {}) if fixed_deadline else entry["item"])
                       for other, entry in reservations.items()):
                    return Response(result(ride, "Уже открыта другая ставка."), status=409)
                item.setdefault("fare_paused_at_ms", now_ms)
            elif "fare_paused_at_ms" in item:
                extension = now_ms - item.pop("fare_paused_at_ms")
                if not fixed_deadline:
                    item[field] += extension
                    if "feed_started_at_ms" in item:
                        item["feed_started_at_ms"] += extension
            reservations[key] = {"item": item}
            state["orders"][key] = item.copy()
            ride.revision += 1
            ride.save()
            return Response(result(ride, ""))
    ride = rides.filter(pk=session, state__has_key="replay").first()
    if ride is None:
        return Response({"detail": "Смена не найдена."}, status=404)
    shift = ride.state["replay"]
    if shift["shift_id"] and not shift.get("archive") and not shift.get("final_session"):
        if not replay.configured_slice(shift["shift_id"]):
            return Response({"detail": "Смена не найдена."}, status=404)
    replay.refresh(ride.state)
    return Response({"session": str(ride.pk), **result(ride, "")}, headers={"Cache-Control": "no-store"})
