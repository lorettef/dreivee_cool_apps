"use client";

import { useEffect, useEffectEvent, useRef, useState, type ReactNode } from "react";
import { CircleDollarSign, List, Menu, Settings, SlidersHorizontal, Star, Wallet, X } from "lucide-react";
import { Dialog } from "radix-ui";
import axios, { isAxiosError } from "axios";
import type { VoiceTranscript } from "@/shared/api/generated/types";
import Image from "next/image";
import { BannerAvatar } from "./banner-avatar";
import { HomeDemoReset } from "./home-demo-reset";
import Link from "next/link";
import { useMutation } from "@tanstack/react-query";
import { transcribeVoice } from "@/shared/api/generated/clients/transcribeVoice";
import { DriverChat, type VoiceView, useConversation } from "./driver-chat";
import { DriverIncome } from "./driver-income";
import { useReplySpeech } from "./use-reply-speech";
import { useVoiceInput } from "./use-voice-input";
import { useWakePhrase } from "./use-wake-phrase";
import { addressedCommand, repeatsPlayback } from "./cabin-noise";
import { checkRecording, DriverVoiceSetting, driverVoiceKey } from "./driver-voice";
import { startVoiceTiming } from "./voice-timing";
import type { VoiceTiming } from "./voice-timing";
import { endsConversation, farewell, farewellClip, waitForFarewell } from "./conversation-end";
import { DriverOrders, useDemoRide, type ReplaySession, type Ride } from "./demo-order";
import greetings from "../public/voice/greetings.json";
import modeReplies from "../public/voice/mode-replies.json";
import { findRouteDestination, type RouteDestination } from "./ride-routes";
import driverPhoto from "./portraits/driver.jpg";
import yanPhoto from "./portraits/market-passenger.jpg";
import igorPhoto from "./portraits/support-1.jpg";
import williamPhoto from "./portraits/support-2.jpg";
import petrPhoto from "./portraits/theatre-passenger.jpg";
import { createLogEntry, recommendationSource, startDemoLog, type LogDetails } from "./demo-log";
import type { ReplayClock } from "./replay-clock";

const modeGreeting = modeReplies.intro;
const driverTabs = [
  { label: "Лента заказов", Icon: List }, { label: "Доходы", Icon: CircleDollarSign },
  { label: "Приоритет", Icon: Star }, { label: "Оплата", Icon: Wallet },
] as const;
const teamMembers = [
  { name: "Вильям Иванов", role: "DevOps-инженер", photo: williamPhoto },
  { name: "Иван Новгородов", role: "Менеджер", photo: driverPhoto },
  { name: "Игорь Шарин", role: "Frontend-разработчик", photo: igorPhoto },
  { name: "Пётр Павлов", role: "Дизайнер", photo: petrPhoto },
  { name: "Ян Ефимов", role: "Backend-разработчик", photo: yanPhoto },
];

export function VoiceRecorder({ apiOrigin, replaySession, shiftPanel, startFree = false, embedded = false, onShiftEnd, replayClock }: {
  apiOrigin: string; replaySession?: ReplaySession; shiftPanel?: ReactNode; startFree?: boolean; embedded?: boolean;
  onShiftEnd?: (stamp: number | undefined) => void;
  replayClock?: ReplayClock;
}) {
  const workspace = useRef<HTMLDivElement>(null);
  const [shiftReport, setShiftReport] = useState("");
  useEffect(() => {
    const viewport = window.visualViewport;
    const shell = embedded ? workspace.current : workspace.current?.closest<HTMLElement>(".drive-shell");
    if (!viewport || !shell) return;
    // Some mobile keyboards shrink only the visual viewport.
    const resize = () => {
      if (viewport.scale === 1) shell.style.setProperty("--visible-height", `${viewport.height}px`);
    };
    resize();
    viewport.addEventListener("resize", resize);
    return () => {
      viewport.removeEventListener("resize", resize);
      shell.style.removeProperty("--visible-height");
    };
  }, [embedded]);
  const [view, setView] = useState<VoiceView>("chat");
  const [muted, setMuted] = useState(false);
  const [error, setError] = useState("");
  const [assistantOpen, setAssistantOpen] = useState(false);
  const [compactVoice, setCompactVoice] = useState(false);
  const [enRouteDestination, setEnRouteDestination] = useState<RouteDestination | null>(null);
  const awaitingRouteDestination = useRef(false);
  const [endingConversation, setEndingConversation] = useState(false);
  const greetingIndex = useRef(0);
  const [introduced, setIntroduced] = useState(false);
  const [choosingMode, setChoosingMode] = useState(false);
  const [voiceAdvice, setVoiceAdvice] = useState(false);
  const [proactiveSuppressed, setProactiveSuppressed] = useState(false);
  const [noisyCabin, setNoisyCabin] = useState(false);
  const [bargeIn, setBargeIn] = useState(true);
  const [driverVoice, setDriverVoice] = useState<string | null>(null);
  const [enrollingVoice, setEnrollingVoice] = useState(false);
  const [checkingVoice, setCheckingVoice] = useState(false);
  const [preparingAdvice, setPreparingAdvice] = useState(false);
  const [speakerHint, setSpeakerHint] = useState("");
  const voiceCheck = useRef<AbortController | null>(null);
  useEffect(() => {
    try { setNoisyCabin(localStorage.getItem("drive-noisy-cabin") === "1"); } catch { /* Storage may be disabled. */ }
    try { setBargeIn(localStorage.getItem("drive-barge-in") !== "0"); } catch { /* Optional persistence. */ }
    try { setDriverVoice(localStorage.getItem(driverVoiceKey)); } catch { /* Storage may be disabled. */ }
    const syncProfile = (event: StorageEvent) => {
      if (event.key !== null && event.key !== driverVoiceKey) return;
      session.current++;
      voiceCheck.current?.abort();
      setSpeakerHint("");
      setDriverVoice(event.newValue);
    };
    window.addEventListener("storage", syncProfile);
    return () => { window.removeEventListener("storage", syncProfile); voiceCheck.current?.abort(); };
  }, []);
  const microphoneCommand = useEffectEvent((text: string, verified: boolean) => {
    if (/^\s*продолжение следует[.!…\s]*$/iu.test(text)) return undefined;
    if (driverVoice) return verified ? addressedCommand(text) ?? text : undefined;
    return noisyCabin ? addressedCommand(text) : text;
  });
  const adviceReply = useRef<string | null>(null);
  const driverTurn = useRef(0);
  const [dialogueQuiet, setDialogueQuiet] = useState(false);
  const lastAudibleOrder = useRef<{ spoken_order: string; spoken_order_version: string } | undefined>(undefined);
  const [shiftChoice, setShiftChoice] = useState<"queued" | "asking" | null>(null);
  const [free, setFree] = useState(() => !replaySession?.state.work_state && !replaySession?.state.replay_ended &&
    (replaySession?.state.smart_enabled ?? startFree));
  const [statusPending, setStatusPending] = useState(false);
  const [driverTab, setDriverTab] = useState(0);
  const [filter, setFilter] = useState("Все");
  const [statusToast, setStatusToast] = useState("");
  const [driverDrawer, setDriverDrawer] = useState<"menu" | "settings">("menu");
  const [driverDrawerOpen, setDriverDrawerOpen] = useState(false);
  const [deviceScreen, setDeviceScreen] = useState<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!statusToast) return;
    const timer = window.setTimeout(() => setStatusToast(""), 2600);
    return () => window.clearTimeout(timer);
  }, [statusToast]);
  const ride = useDemoRide(apiOrigin, replaySession, { smartEnabled: free, showFeed: driverTab === 0 && filter !== "Курьер", enRouteDestination, setEnRouteDestination, replayClock });
  useEffect(() => {
    const replay = replaySession?.state.replay;
    if (replay?.started_at === null) return;
    startDemoLog(replay && replay.started_at != null && replaySession
      ? { ...replay, started_at: replay.started_at, session: replaySession.session,
        endedAt: replay.competition ? undefined : ride.shiftEndedAt } : undefined);
  }, [replaySession, ride.shiftEndedAt]);
  useEffect(() => onShiftEnd?.(ride.shiftEndedAt), [onShiftEnd, ride.shiftEndedAt]);
  useEffect(() => {
    if (ride.replayEnded || ride.workState) setFree(false);
    else if (ride.smartEnabled !== undefined) setFree(ride.smartEnabled);
  }, [ride.replayEnded, ride.workState, ride.smartEnabled]);
  const introKey = ride.sessionId && `drive-mode-intro-${ride.sessionId}`;
  useEffect(() => {
    if (!introKey) return;
    try { setIntroduced(sessionStorage.getItem(introKey) === "1"); } catch { /* Storage may be disabled. */ }
  }, [introKey]);
  useEffect(() => {
    if (!ride.demand) return;
    setDriverTab(0);
    setAssistantOpen(false);
    setView(current => current === "transcript" ? "voice" : current);
  }, [ride.demand?.sequence]);
  const session = useRef(0);
  useEffect(() => () => { session.current++; }, []);
  const { mutateAsync, reset, isPending, error: uploadError } = useMutation({
    retry: false,
    networkMode: "always",
    async mutationFn({ audio, recordingId }: { audio: File; recordingId?: string }) {
      if (!recordingId) {
        try {
          return await transcribeVoice({ audio }, { baseURL: apiOrigin, signal: AbortSignal.timeout(15000) });
        } catch (cause) {
          const status = isAxiosError(cause) ? cause.response?.status : undefined;
          if (!isAxiosError(cause) || (status !== undefined && status !== 502 && status !== 504)) throw cause;
          return transcribeVoice({ audio }, { baseURL: apiOrigin, signal: AbortSignal.timeout(10000) });
        }
      }
      const body = new FormData();
      body.set("audio", audio);
      const response = await axios.post<VoiceTranscript>(apiOrigin + "/api/voice/transcribe/", body, {
        withCredentials: true, signal: AbortSignal.timeout(15000),
        headers: { "X-Voice-Recording": recordingId, "X-Voice-Source": "manual" },
      });
      return response.data;
    },
  });
  const response = isAxiosError(uploadError) ? uploadError.response : undefined;
  const status = response?.status;
  const budgetExhausted = response?.data?.code === "voice_budget_exhausted";
  const coolingDown = status === 429 || status === 503;
  useEffect(() => {
    if (!coolingDown) return;
    const retryAfter = Number(response?.headers["retry-after"]);
    const seconds = retryAfter > 0 ? retryAfter : status === 429 ? 60 : 15;
    const timer = window.setTimeout(reset, seconds * 1000);
    return () => window.clearTimeout(timer);
  }, [coolingDown, response, status, reset]);
  const prepared = replaySession?.state.replay?.started_at === null;
  const active = !prepared && view !== "chat";
  const listening = active && !muted && !endingConversation && !enrollingVoice;
  const { speaking, playingText, mobilePlayback, speechError, prepare, play, stop, waitingCue, audioContext } =
    useReplySpeech(apiOrigin, workspace, listening && bargeIn);
  const competition = ride.replay?.competition === true;
  const rememberOrder = (order: string, version: string) => {
    lastAudibleOrder.current = { spoken_order: order, spoken_order_version: version };
  };
  const conversation = useConversation(ride, apiOrigin, session, active, play, stop, waitingCue,
    finishVoiceConversation, setSmartStatus, rememberOrder);
  useEffect(() => {
    if (listening) void fetch(apiOrigin + "/api/voice/warmup/", { method: "POST" }).catch(() => {});
  }, [apiOrigin, listening]);
  const transcribing = isPending;
  const processing = checkingVoice || transcribing || endingConversation ||
    conversation.turns.some(turn => turn.reply === undefined);
  const mode = ride.earnings;
  const showDriverWorkspace = !assistantOpen && (ride.stage === "offer" || ride.stage === "completed");
  const districtDriveOpen = showDriverWorkspace && !ride.showDemand && Boolean(ride.drive);
  const showDriverChrome = showDriverWorkspace && !ride.showDemand && !ride.drive;
  useEffect(() => {
    if (ride.onRide) setDriverTab(0);
  }, [ride.onRide]);
  function setSmartStatus(enabled: boolean,
    state?: { work_state?: Ride["workState"]; stage: Ride["stage"] }, answer?: string) {
    const workState = state?.work_state;
    setFree(enabled);
    setStatusToast(workState ? (workState === "paused" ? "Смена на паузе" : "Смена завершена") :
      answer ?? (enabled ? "Уведомления о новых заказах включены" : "Уведомления о новых заказах отключены"));
    setShiftChoice(null);
  }
  async function changeWorkStatus(action: "smart_enable" | "smart_disable" | "shift_pause" | "shift_close" | "break_later") {
    setStatusPending(true);
    try {
      const requestedAt = Date.now();
      const result = await ride.command({ action });
      if (action === "shift_close" && result?.state.work_state === "ended" && result.answer) {
        const log = createLogEntry(crypto.randomUUID(), requestedAt, { action: "info" }, ride.clock.epochOffset(), true);
        log.command("Закончить смену");
        log.spoken(result.answer, Date.now());
        setShiftReport(result.answer);
      }
      if (result?.smart_enabled !== undefined) {
        setSmartStatus(result.smart_enabled, result.state, result.answer);
      } else if (result?.answer) {
        setStatusToast(result.answer);
      }
    } finally {
      setStatusPending(false);
    }
  }
  function selectDriverTab(index: number) {
    setDriverTab(index);
    if (index === 0 && ride.showDemand) ride.toggleDemand();
  }
  function openDriverDrawer(drawer: typeof driverDrawer) {
    setDriverDrawer(drawer);
    setDriverDrawerOpen(true);
  }
  const driverPanel = showDriverChrome && driverTab > 0 ? (driverTab === 1 ?
    <DriverIncome completedFares={ride.completedFares} completedTrips={ride.completedTrips} archivedEarnings={ride.replay?.earnings} /> :
    <section className="demo-driver-tab-panel" aria-label={driverTabs[driverTab].label}>
      <h2>{driverTabs[driverTab].label}</h2>
      <p>{driverTab === 2 ? "В демо нет данных о приоритете" : "В демо нет данных об оплате"}</p>
    </section>
  ) : undefined;
  const stopping = useRef(false);
  const stepPending = useRef(false);
  const [retry, setRetry] = useState(0);
  const [stopPending, setStopPending] = useState(false);
  const [stopRequested, setStopRequested] = useState(false);
  const [announcements, setAnnouncements] = useState<{text: string; url?: string; details?: LogDetails}[]>([]);
  const sayNext = useEffectEvent(({ text, url, details }: typeof announcements[number]) => {
    const log = createLogEntry(crypto.randomUUID(), undefined, details, ride.clock.epochOffset());
    void play(text, undefined, undefined, url, undefined, log);
  });
  useEffect(() => {
    if (!mode?.enabled) {
      setAnnouncements([]);
      setStopRequested(false);
    }
  }, [mode?.enabled]);
  function report(result: {answer: string; tts_text?: string; audio_url?: string; log_details?: LogDetails}) {
    const text = result.tts_text || result.answer;
    conversation.announce(result.answer, text, result.audio_url);
    if (active) setAnnouncements(previous => [...previous, { text, url: result.audio_url, details: result.log_details }]);
  }
  const hasMode = Boolean(mode?.enabled || mode?.configuring);
  const panelOpen = active || assistantOpen;
  const offeredOnWay = ride.drive?.phase === "offered" ? ride.drive.orderId : undefined;
  const resolvingReplayOffer = Boolean(ride.replay && mode?.offer);
  const hasSmartCandidate = ride.smartOrderIds.some(id => ride.stage !== "trip" || id !== ride.order.id);
  const automaticReady = free && mode?.enabled && !stopRequested && !statusPending && !shiftChoice &&
    !ride.workState && !ride.replayEnded && (!ride.drive || offeredOnWay);
  const stepBlocked = stopPending || ((processing || (speaking && !hasSmartCandidate)) && !resolvingReplayOffer);
  const canAdvance = (ride.stage === "trip" && Boolean(mode?.offer && !mode.offer.confirmed)) ||
    (ride.stage === "offer" && Boolean(mode?.offer || (automaticReady && ride.visibleOrders.length))) ||
    (ride.stage === "trip" && automaticReady && !mode?.offer && hasSmartCandidate);
  const runStep = useEffectEvent(async () => {
    if (!canAdvance || stepBlocked || stopping.current || stepPending.current) return;
    stepPending.current = true;
    const id = session.current;
    try {
      const result = await ride.command({ action: "earnings_step", order: offeredOnWay });
      if (result?.answer && id === session.current && !stopping.current && panelOpen) report(result);
    } finally {
      stepPending.current = false;
      setRetry(value => value + 1);
    }
  });
  useEffect(() => {
    if (!canAdvance || stepBlocked) return;
    const delay = ride.error ? 5000 : mode?.offer ? 2400 : 650;
    const timer = window.setTimeout(() => void runStep(), delay);
    return () => window.clearTimeout(timer);
  }, [canAdvance, offeredOnWay, stepBlocked, retry, mode?.offer?.order, mode?.offer?.price, resolvingReplayOffer, ride.error]);

  async function disableMode(announce: boolean) {
    if (stopping.current) return;
    stopping.current = true;
    setStopRequested(true);
    setStopPending(true);
    const id = session.current;
    try {
      const result = await ride.command({ action: "earnings_stop" });
      if (result) setStopRequested(false);
      if (announce && result && id === session.current) {
        const text = result.tts_text || result.answer;
        conversation.announce(result.answer, text, result.audio_url);
        if (active) void play(text, undefined, undefined, result.audio_url);
      }
    } finally {
      stopping.current = false;
      setStopPending(false);
    }
  }
  function toggleEarnings() {
    setChoosingMode(false);
    if (hasMode) {
      void disableMode(true);
      return;
    }
    void conversation.send("Откликайся сама");
  }
  const earningsLabel = mode?.configuring ? "Отменить настройку откликов" :
    mode?.enabled ? "Откликаться только по команде" : "Откликаться за меня";
  const earningsControl = <button type="button" className="earnings-toggle" disabled={stopPending || (!hasMode && processing)}
    aria-label={earningsLabel} title={earningsLabel} aria-pressed={mode?.configuring ? "mixed" : Boolean(mode?.enabled)}
    onClick={toggleEarnings}>
    {mode?.configuring ? <SlidersHorizontal size={19} aria-hidden="true" /> : (
      <CircleDollarSign size={19} aria-hidden="true">
        {!mode?.enabled && <path d="M2 2l20 20" />}
      </CircleDollarSign>
    )}
  </button>;
  async function sendDriverReply(text: string, context = ride.context(), timing?: VoiceTiming, cautious = false) {
    driverTurn.current++;
    const command = text.toLowerCase().trim().replace(/[.!?]+$/u, "");
    const cancelRoute = /^(?:отмени|выключи|отключи|сними|останови) (?:поиск |фильтр )?(?:заказов|заказы) по пути$/u.test(command);
    const routeRequest = /^(?:найди|найти|ищи|покажи|включи поиск) заказы по пути(?:\s+(.+))?$/u.exec(command);
    const routeWithZone = /^еду в (зону .+?)[,.]? (?:найди|ищи|покажи) заказы по пути$/u.exec(command);
    const startRoute = routeRequest ?? routeWithZone;
    if (cancelRoute || startRoute || awaitingRouteDestination.current) {
      const destinationName = startRoute ? startRoute[1]?.replace(/^(?:до|к|в|на)\s+/u, "") : command;
      const byZone = Boolean(ride.replay?.shift_id);
      const destination = destinationName && findRouteDestination(destinationName, byZone);
      let reply: { text: string; url?: string };
      if (cancelRoute) {
        awaitingRouteDestination.current = false;
        setEnRouteDestination(null);
        reply = modeReplies.route_off;
      } else if (ride.drive || ride.stage !== "offer" || ride.replayEnded) {
        awaitingRouteDestination.current = false;
        reply = { text: "Поиск по пути доступен между поездками." };
      } else if (destination) {
        awaitingRouteDestination.current = false;
        setEnRouteDestination(destination);
        reply = modeReplies.route_on;
      } else {
        awaitingRouteDestination.current = true;
        reply = byZone
          ? { text: destinationName ? "Не поняла номер зоны. Повторите его." : "В какую зону вы едете? Назовите её номер." }
          : destinationName ? { text: "Не нашла это место. Уточните адрес или назовите район." } : modeReplies.route_destination;
      }
      conversation.announce(reply.text, reply.text, reply.url);
      timing?.answerReady();
      if (active) await play(reply.text, undefined, timing, reply.url);
      return;
    }
    const claim = adviceReply.current;
    adviceReply.current = null;
    return conversation.send(text, claim ? context.then(value => ({ ...value, advice_claim: claim })) : context, timing, cautious);
  }
  const waitForInput = speaking ? !bargeIn : processing || preparingAdvice;
  const input = useVoiceInput(listening && (bargeIn || !mobilePlayback), coolingDown || waitForInput, workspace, async (audio, speechEnd, source, sentManually, early, interruption, capture) => {
    driverTurn.current++;
    const epochOffset = ride.clock.epochOffset();
    const id = session.current;
    const spoken = lastAudibleOrder.current;
    const captured = interruption?.done ? interruption.done.then(() => ride.context()) : ride.context();
    const context = captured.then(value => ({ ...value, ...spoken }));
    async function dispatch(text: string, timing: VoiceTiming, verified = false, overlap = false) {
      if (interruption?.done) await interruption.done;
      if (id !== session.current) return timing.finish("cancelled");
      if (interruption && !verified && repeatsPlayback(text, interruption.text)) {
        input.listenAgain();
        return timing.finish("cancelled");
      }
      const transcript = microphoneCommand(text, verified);
      if (!transcript) {
        input.listenAgain();
        return timing.finish("cancelled");
      }
      timing.log.command(competition ? text : transcript);
      if (overlap) {
        const claim = adviceReply.current;
        const captured = context.then(value => ({ ...value, ...(claim ? { advice_claim: claim } : {}) }));
        void conversation.send(transcript, captured, timing, true);
        return;
      }
      const choice = transcript.toLowerCase().replace(/[.!?,]+$/u, "").trim();
      if (shiftChoice === "asking") {
        if (/^(?:пауза|перерыв|давай паузу|пауза в смене)$/u.test(choice)) {
          void conversation.send("Пауза в смене", context, timing);
          return;
        }
        if (/^(?:(?:да )?(?:заканчиваем|заканчиваю|закончи|закончить|заверши|завершить)(?: смену)?)$/u.test(choice)) {
          void conversation.send("Закончить смену", context, timing);
          return;
        }
      }
      if (choosingMode) {
        setChoosingMode(false);
        if (/^(?:(?:включи )?(?:авто ?отклик(?:и)?|режим заработка)|откликайся(?: сама)?)$/u.test(choice)) {
          void conversation.send("Откликайся сама", context, timing);
          return;
        }
        if (/^(?:(?:давай )?советы|советуй(?: заказы)?|(?:помогай |просто )?по команде)$/u.test(choice)) {
          confirmManualMode(timing);
          return;
        }
      }
      if (!endsConversation(transcript)) {
        void sendDriverReply(transcript, context, timing, Boolean(interruption && !verified));
        return;
      }
      await finishVoiceConversation(timing);
    }
    if (driverVoice) {
      const controller = new AbortController();
      voiceCheck.current?.abort();
      voiceCheck.current = controller;
      setSpeakerHint("");
      setCheckingVoice(true);
      const timing = startVoiceTiming(apiOrigin, speechEnd, source, undefined, epochOffset, capture);
      try {
        const result = await checkRecording(apiOrigin, audio, driverVoice, AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]));
        if (controller.signal.aborted || session.current !== id) return timing.finish("cancelled");
        if (result.decision === "matched" && result.transcript !== undefined) {
          timing.recognized(result.stt_latency_ms ?? 0);
          void dispatch(result.transcript, timing, true, result.speech_overlap);
        } else if (result.speech_overlap) {
          const prompt = "Слышу несколько голосов. Повторите команду, пожалуйста.";
          setSpeakerHint(prompt);
          conversation.announce(prompt);
          await play(prompt, undefined, timing);
        } else {
          setSpeakerHint(result.decision === "invalid_profile" ? "Запишите профиль заново в настройках." :
            result.decision === "short" ? "Повторите команду целиком" : "Голос не подтверждён");
          timing.finish("cancelled");
        }
      } catch (cause) {
        if (!controller.signal.aborted && session.current === id) setSpeakerHint("Не удалось проверить голос. Повторите команду.");
        timing.finish("stt_error", undefined, isAxiosError(cause) ? cause.response?.status : undefined);
      } finally {
        if (voiceCheck.current === controller) { voiceCheck.current = null; setCheckingVoice(false); }
      }
      return;
    }
    if (early) {
      if (uploadError) reset();
      const timing = startVoiceTiming(apiOrigin, speechEnd, source, early.upload, epochOffset, capture);
      timing.recognized(early.reply.stt_latency_ms, early.received);
      void dispatch(early.reply.transcript, timing, false, early.reply.speech_overlap);
      return;
    }
    const timing = startVoiceTiming(apiOrigin, speechEnd, source, undefined, epochOffset, capture);
    void mutateAsync({ audio, recordingId: sentManually ? crypto.randomUUID() : undefined }).then(result => {
      timing.recognized(result.stt_latency_ms);
      void dispatch(result.transcript, timing, false, result.speech_overlap);
    }, cause => timing.finish("stt_error", undefined, isAxiosError(cause) ? cause.response?.status : undefined));
  }, message => {
    setError(message);
    setMuted(true);
  }, (audio, signal) => transcribeVoice({ audio }, { baseURL: apiOrigin, signal }),
  audioContext, noisyCabin, Boolean(driverVoice), playingText, conversation.interrupt);
  const sayModePrompt = useEffectEvent((prompt: "intro" | "shift_question") => {
    const clip = modeReplies[prompt];
    if (prompt === "intro") {
      setIntroduced(true);
      try { if (introKey) sessionStorage.setItem(introKey, "1"); } catch { /* Storage may be disabled. */ }
      setChoosingMode(true);
    } else {
      setShiftChoice("asking");
    }
    conversation.announce(clip.text, clip.text, clip.url);
    const log = createLogEntry(crypto.randomUUID(), undefined, { action: "info" }, ride.clock.epochOffset());
    void play(clip.text, undefined, undefined, clip.url, undefined, log);
  });
  useEffect(() => {
    if (!listening || processing || speaking || !input.connected || mode?.offer || ride.workState) return;
    const prompt = shiftChoice === "queued" ? "shift_question" :
      !compactVoice && free && !introduced && !hasMode && ride.stage === "offer" ? "intro" : null;
    if (!prompt) return;
    const timer = window.setInterval(() => {
      if (input.capturingSpeech.current || document.hidden) return;
      window.clearInterval(timer);
      sayModePrompt(prompt);
    }, 120);
    return () => window.clearInterval(timer);
  }, [compactVoice, free, hasMode, input.capturingSpeech, input.connected, introduced, listening, mode?.offer, processing,
    ride.stage, ride.workState, shiftChoice, speaking]);
  useEffect(() => {
    if (ride.stage !== "offer" && ride.stage !== "completed") setShiftChoice(null);
  }, [ride.stage]);
  useEffect(() => {
    if (!active || enrollingVoice || speaking || processing || !announcements.length) return;
    const timer = window.setInterval(() => {
      if (input.capturingSpeech.current || document.hidden) return;
      window.clearInterval(timer);
      sayNext(announcements[0]);
      setAnnouncements(previous => previous.slice(1));
    }, 120);
    return () => window.clearInterval(timer);
  }, [active, enrollingVoice, speaking, processing, announcements, input.capturingSpeech]);
  const proactivePending = useRef(false);
  const spokenRelocation = useRef<Ride["relocation"]>(null);
  const spokenBreak = useRef(false);
  const canReadAdvice = useEffectEvent(() => Boolean(free && !proactiveSuppressed && !dialogueQuiet && (voiceAdvice || listening) &&
    !driverDrawerOpen && !processing && !speaking && !shiftChoice && !choosingMode && !statusPending &&
    !enrollingVoice && !input.capturingSpeech.current && !document.hidden &&
    !workspace.current?.querySelector('[role="dialog"]') &&
    workspace.current?.querySelector('[data-advice-ready]')?.getClientRects().length));
  const readShiftAdvice = useEffectEvent(async () => {
    const remindBreak = Boolean(ride.breakDue && !spokenBreak.current);
    const advice = ride.relocation;
    if (proactivePending.current || !canReadAdvice() ||
      (!remindBreak && (!advice || spokenRelocation.current === advice))) return;

    const text = remindBreak
      ? "Пора сделать перерыв. Когда безопасно остановитесь, скажите «Поставь смену на паузу» или «Напомни через 30 минут»."
      : advice!.speech;
    if (remindBreak) spokenBreak.current = true;
    else spokenRelocation.current = advice;
    const log = createLogEntry(crypto.randomUUID());
    proactivePending.current = true;
    setPreparingAdvice(true);
    try {
      const started = await play(text, undefined, undefined, undefined, 8000, log,
        async () => canReadAdvice() && (remindBreak ? Boolean(ride.breakDue) : ride.relocation === advice));
      if (started) conversation.announce(remindBreak ? text : advice!.detail, text);
    } finally {
      setPreparingAdvice(false);
      proactivePending.current = false;
    }
  });
  useEffect(() => {
    if (!ride.breakDue && ride.stage === "offer" && !mode?.offer) spokenBreak.current = false;
    if ((!ride.breakDue && !ride.relocation) || (!voiceAdvice && !listening)) return;
    const timer = window.setInterval(() => void readShiftAdvice(), 350);
    return () => window.clearInterval(timer);
  }, [ride.breakDue, ride.stage, ride.relocation, voiceAdvice, listening, mode?.offer]);
  const betweenConversations = free && !proactiveSuppressed && !dialogueQuiet &&
    (competition && listening || voiceAdvice && (!active || (listening && compactVoice)) && !assistantOpen) &&
    !driverDrawerOpen && !processing &&
    !choosingMode && !shiftChoice && !statusPending && !ride.workState &&
    !mode?.enabled && !mode?.configuring && !mode?.offer && ride.stage === "offer" &&
    !ride.replayEnded && ride.visibleOrders.length > 0;
  const canSuggest = betweenConversations && !speaking && !coolingDown;
  const stillQuiet = useEffectEvent(() => canSuggest && !awaitingRouteDestination.current && !document.hidden && !input.capturingSpeech.current);
  const canAwaitReply = useEffectEvent(() => betweenConversations && !awaitingRouteDestination.current && !document.hidden);
  const orderStillVisible = useEffectEvent((id: string, deadline?: number) => {
    if (deadline != null) return ride.clock.now() < deadline &&
      ride.visibleOrders.some(item => item.id === id && item.noticeDeadline === deadline);
    return ride.feedIds?.includes(id) ?? ride.visibleOrders.some(item => item.id === id);
  });
  const suggestOrder = useEffectEvent(async () => {
    if (proactivePending.current || !stillQuiet() ||
        (canReadAdvice() && ((ride.breakDue && !spokenBreak.current) ||
          (ride.relocation && spokenRelocation.current !== ride.relocation)))) return;
    proactivePending.current = true;
    const voiceSession = session.current;
    const turn = driverTurn.current;
    const isCurrent = () => voiceSession === session.current && turn === driverTurn.current;
    const request = async (extra: Record<string, string | number | boolean | null> = {}, signal?: AbortSignal) =>
      fetch(`${apiOrigin}/api/demo/recommendation/`, {
        method: "POST", credentials: "include", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...await ride.context(), ...extra }), signal,
      });
    let claim: string | undefined;
    try {
      const response = await request({}, AbortSignal.timeout(3500));
      if (response.status !== 200 || !isCurrent() || !stillQuiet()) return;
      const advice: { order: string; bid: number; answer: string; price_phrase?: string; price_audio_url?: string; deadline?: number; order_version?: string } = await response.json();
      if (!isCurrent() || !stillQuiet()) return;
      const log = createLogEntry(crypto.randomUUID(), undefined,
        { action: "recommend", order_id: advice.order, bid: advice.bid, source: recommendationSource(advice.deadline) }, ride.clock.epochOffset());
      const first = advice.price_phrase || advice.answer;
      const tail = advice.answer.slice(first.length).trim();
      const started = await play(first, tail ? Promise.resolve(tail) : undefined, undefined, advice.price_audio_url, 8000, log, async signal => {
        if (claim) return isCurrent() && canAwaitReply() && orderStillVisible(advice.order, advice.deadline);
        if (!isCurrent() || !stillQuiet()) return false;
        claim = crypto.randomUUID();
        const checked = await request({ candidate: advice.order, bid: advice.bid, candidate_deadline: advice.deadline ?? null, request_id: claim, await_delivery: true,
          ...(advice.order_version && { order_version: advice.order_version }) }, signal);
        if (checked.status !== 200) return false;
        return isCurrent() && stillQuiet() && (advice.deadline == null || ride.clock.now() < advice.deadline);
      }, () => {
        if (advice.order_version) rememberOrder(advice.order, advice.order_version);
        if (claim) void request({ audio_started: claim }, AbortSignal.timeout(3500)).catch(() => {});
      });
      if (started && claim && isCurrent() && canAwaitReply()) {
        conversation.announce(advice.answer);
        adviceReply.current = claim;
        setMuted(false);
        setCompactVoice(true);
        setView("voice");
      }
      if (!started && claim) await request({ release: claim }, AbortSignal.timeout(3500));
    } catch {
      // A later poll can try again if the connection or current snapshot changes.
    } finally {
      proactivePending.current = false;
    }
  });
  useEffect(() => {
    if (!canSuggest) return;
    const timer = window.setInterval(() => void suggestOrder(), 1500);
    return () => window.clearInterval(timer);
  }, [canSuggest]);
  const message = error || (uploadError && status !== 429 && (
    !status ? "Связь прервалась. Проверьте сеть и повторите команду." :
    status === 413 ? "Запись слишком большая. Запишите фразу покороче." :
    budgetExhausted ? "Лимит голосовых запросов исчерпан." :
    status === 503 ? "Распознавание временно недоступно." :
    "Не удалось распознать запись. Попробуйте ещё раз."
  ));
  const voiceStatus = checkingVoice ? "Проверяю голос…" : transcribing ? "Распознаю речь…" : speaking ? "Отвечаю" : processing || preparingAdvice ? "Готовлю ответ" :
    muted ? "Микрофон выключен" : status === 429 ? "Повторите команду чуть позже" : input.manual ? "Скажите команду и нажмите «Отправить»" :
      input.ready ? (driverVoice ? speakerHint || "Слушаю водителя" : noisyCabin ? "Начните с «Драйви»" : "Слушаю вас") : "Включаем микрофон…";
  const avatarState = !active ? "idle" : speaking ? "speaking" : processing || preparingAdvice ? "thinking" :
    input.ready ? "listening" : "idle";

  function toggleMic() {
    voiceCheck.current?.abort();
    setSpeakerHint("");
    setError("");
    if (uploadError && !coolingDown) reset();
    setMuted(value => !value);
  }

  function changeView(next: VoiceView) {
    if (next === "chat") {
      voiceCheck.current?.abort();
      setSpeakerHint("");
      awaitingRouteDestination.current = false;
      adviceReply.current = null;
      setCompactVoice(false);
      setVoiceAdvice(false);
      setProactiveSuppressed(true);
      setChoosingMode(false);
      setShiftChoice(null);
      session.current++;
      setEndingConversation(false);
      setAnnouncements([]);
      if ((!ride.workState && hasMode) || processing) void disableMode(false);
      stop();
      reset();
      setError("");
    }
    if (view === "chat" && next === "voice") {
      setProactiveSuppressed(false);
      setDialogueQuiet(false);
      session.current++;
      prepare();
      setMuted(false);
    }
    setView(next);
  }

  function closeAssistant(source: "control" | "voice" = "control") {
    changeView("chat");
    setAssistantOpen(false);
    if (source === "control") {
      requestAnimationFrame(() => workspace.current?.querySelector<HTMLButtonElement>(".assistant-entry")?.focus({ preventScroll: true }));
    }
  }

  function startCompactVoice() {
    setCompactVoice(true);
    changeView("voice");
    const greeting = greetings[greetingIndex.current];
    greetingIndex.current = (greetingIndex.current + 1) % greetings.length;
    void play(greeting.text, undefined, undefined, greeting.url, 2500);
  }

  function endMapVoice(source?: "assistant-button") {
    changeView("chat");
    if (source === "assistant-button") void play(farewell, undefined, undefined, farewellClip, 2500);
  }

  const wakePhrase = useWakePhrase(prepared || active || assistantOpen || speaking || mobilePlayback || processing || enrollingVoice, startCompactVoice, !embedded);

  function confirmManualMode(timing?: VoiceTiming) {
    setVoiceAdvice(true);
    setChoosingMode(false);
    const reply = modeReplies.manual;
    conversation.announce(reply.text, reply.text, reply.url);
    timing?.answerReady();
    void play(reply.text, undefined, timing, reply.url);
  }

  async function finishVoiceConversation(timing?: VoiceTiming) {
    driverTurn.current++;
    setDialogueQuiet(true);
    const id = session.current;
    setEndingConversation(true);
    timing?.answerReady();
    try {
      await waitForFarewell(async () => { await play(farewell, undefined, timing, farewellClip); });
    } finally {
      if (id === session.current) closeAssistant("voice");
    }
  }

  return (
    <div ref={workspace} className="demo-workspace">
      <svg width="0" height="0" className="absolute pointer-events-none" aria-hidden="true" focusable="false">
        <defs>
          <radialGradient id="drive-avatar-light" cx="36%" cy="30%" r="83%">
            <stop stopColor="#c1f67e" />
            <stop offset="55%" stopColor="var(--apple-green)" />
            <stop offset="100%" stopColor="#6db52c" />
          </radialGradient>
        </defs>
      </svg>
      {shiftPanel ?? (!embedded && <section className="drive-panel" aria-labelledby="drive-title">
        <div className="drive-hero">
          <div className="hero-copy">
            <p>Стенд голосового помощника водителя</p>
            <h1 id="drive-title">Drive<br /><span>Assistant</span></h1>
          </div>
          <div className="sound-art" aria-hidden="true">
            <BannerAvatar />
          </div>
        </div>
      </section>)}
      <div className="demo-device">
        <div ref={setDeviceScreen} className="demo-device-screen" data-driver-workspace={showDriverWorkspace || undefined}
          data-driver-chrome={showDriverChrome || undefined}
          data-driver-drawer-open={showDriverChrome && driverDrawerOpen ? driverDrawer : undefined}>
          {prepared ? <p className="demo-order-search m-auto" role="status">Смена готова к запуску</p> : <>
          {showDriverChrome ? (
            <>
            <header className="demo-driver-header">
              <button type="button" aria-label="Меню" onClick={() => openDriverDrawer("menu")}><Menu size={19} aria-hidden="true" /></button>
              <button type="button" className="demo-driver-status" role="switch" aria-label="Уведомления о новых заказах"
                aria-checked={free} disabled={statusPending} onClick={() => void changeWorkStatus(free ? "smart_disable" : "smart_enable")}><span>{free ? "Свободен" : "Занят"}</span></button>
              <button type="button" aria-label="Настройки" onClick={() => openDriverDrawer("settings")}><Settings size={19} aria-hidden="true" /></button>
            </header>
            {driverTab === 0 && Boolean(ride.replay?.shift_id && (mode?.work_area || mode?.home_direction)) &&
              <p className="phone-notice" role="status">В этой смене доступны номера зон. Снимите ограничение по району, чтобы искать заказы по номеру зоны.</p>}
            {driverTab === 0 && <div className="demo-driver-filters" role="group" aria-label="Тип заказов">
              {["Все", "Город", "Курьер"].map(label => <button key={label} type="button" aria-pressed={filter === label} onClick={() => setFilter(label)}>{label}</button>)}
            </div>}
            </>
          ) : !districtDriveOpen && <div className="demo-device-top" aria-hidden="true"><span className="demo-device-island" /></div>}
          <div className="orders-screen" hidden={assistantOpen}>
            <DriverOrders key={ride.stage === "offer" ? (ride.replay || ride.visibleOrders.length ? "offers" : "empty") : ride.order.id}
              ride={ride} startVoice={startCompactVoice} assistantOpen={assistantOpen}
              onBreakChoice={changeWorkStatus} statusPending={statusPending}
              startSmartVoice={() => changeView("voice")} endVoice={endMapVoice}
              wakePhrase={wakePhrase}
              smartEnabled={free} courierOnly={filter === "Курьер"} panel={driverPanel} statusToast={showDriverChrome ? statusToast : undefined}
              showEnRoute={showDriverChrome && driverTab === 0}
              enRouteDestination={enRouteDestination} setEnRouteDestination={setEnRouteDestination}
              onMapViewChange={() => setDriverTab(0)}
              mapVoice={active && !assistantOpen ? {
                expanded: !compactVoice, expand: () => setCompactVoice(false),
                status: message || speechError || (conversation.turns.at(-1)?.failed && !processing ? "Не удалось получить ответ" :
                  ride.workState === "ended" ? "Смена завершена" : ride.workState === "paused" ? "Смена на паузе" :
                  mode?.enabled ? `Откликаюсь сама · ${voiceStatus}` : mode?.suggested_fare ? `От какой суммы? Советую ${mode.suggested_fare} ₽` :
                  mode?.configuring ? "Жду ваших условий" : voiceStatus),
                avatarState, voiceStatus: message || voiceStatus, muted, toggleMic, manual: input.manual, finishPhrase: input.finishPhrase, earningsControl,
                modeChoice: choosingMode ? (
                  <section className="assistant-mode-choice" aria-label="Режим работы помощницы">
                    <p>{modeGreeting.text}</p>
                    <div>
                      <button type="button" onClick={() => { stop(); toggleEarnings(); }}>Откликаться за меня</button>
                      <button type="button" onClick={() => confirmManualMode()}>Советы</button>
                    </div>
                  </section>
                ) : shiftChoice === "asking" ? (
                  <section className="assistant-mode-choice" aria-label="Пауза или завершение смены">
                    <p>{modeReplies.shift_question.text}</p>
                    <div>
                      <button type="button" disabled={processing} onClick={() => void conversation.send("Пауза в смене")}>Пауза</button>
                      <button type="button" disabled={processing} onClick={() => void conversation.send("Закончить смену")}>Закончить смену</button>
                    </div>
                  </section>
                ) : null,
              } : null}
              openChat={() => { changeView(active ? "transcript" : "chat"); setAssistantOpen(true); }} />
          </div>
          {assistantOpen && <DriverChat {...conversation} send={sendDriverReply} earningsControl={earningsControl} play={(text, url) => { prepare(); void play(text, undefined, undefined, url); }} avatarState={avatarState} view={view} changeView={changeView} muted={muted} toggleMic={toggleMic}
            backToOrders={() => closeAssistant()}
            connected={input.connected} manual={input.manual} finishPhrase={input.finishPhrase} transcribing={transcribing}
            recordingError={message || ""} speaking={speaking} voiceStatus={voiceStatus} speechError={speechError} />}
          {showDriverChrome ? (
            <footer className="demo-driver-footer">
              <nav className="demo-driver-nav" aria-label="Разделы приложения">
                {driverTabs.map(({ label, Icon }, index) => <button key={label} type="button"
                  aria-current={driverTab === index ? "page" : undefined} onClick={() => selectDriverTab(index)}>
                  <Icon size={17} aria-hidden="true" />{label}
                </button>)}
              </nav>
            </footer>
          ) : <div className="demo-device-bottom" aria-hidden="true" />}
          {showDriverChrome && deviceScreen && <Dialog.Root open={driverDrawerOpen} onOpenChange={setDriverDrawerOpen}>
            <Dialog.Portal container={deviceScreen}>
              <Dialog.Overlay className="demo-driver-drawer-scrim" />
              <Dialog.Content className="demo-driver-drawer" data-side={driverDrawer === "settings" ? "right" : "left"} aria-describedby={undefined}>
                {driverDrawer === "settings" ? <>
                  <Dialog.Title>Настройки</Dialog.Title>
                  <label className="voice-advice-setting">
                    <input type="checkbox" checked={bargeIn} onChange={event => {
                      setBargeIn(event.target.checked);
                      try { localStorage.setItem("drive-barge-in", event.target.checked ? "1" : "0"); } catch { /* Optional persistence. */ }
                    }} />
                    Перебивать Драйви голосом
                  </label>
                  <DriverVoiceSetting origin={apiOrigin} profile={driverVoice} enrolling={enrollingVoice} onEnroll={setEnrollingVoice}
                    onStart={() => { session.current++; voiceCheck.current?.abort(); stop(); }}
                    onProfile={profile => {
                      session.current++;
                      voiceCheck.current?.abort();
                      setSpeakerHint("");
                      setDriverVoice(profile);
                      try {
                        if (profile) localStorage.setItem(driverVoiceKey, profile);
                        else localStorage.removeItem(driverVoiceKey);
                      } catch { /* The profile can still be used for this page session. */ }
                    }} />
                  <label className="voice-advice-setting">
                    <input type="checkbox" checked={noisyCabin} onChange={event => {
                      const enabled = event.target.checked;
                      setNoisyCabin(enabled);
                      try { localStorage.setItem("drive-noisy-cabin", enabled ? "1" : "0"); } catch { /* Optional persistence. */ }
                    }} />
                    {driverVoice ? "Шумный салон" : "Шумный салон · начинайте команды с «Драйви»"}
                  </label>
                  <label className="voice-advice-setting">
                    <input type="checkbox" checked={voiceAdvice} onChange={event => {
                      const enabled = event.target.checked;
                      setVoiceAdvice(enabled);
                      if (enabled) {
                        setDialogueQuiet(false);
                        setProactiveSuppressed(false);
                      }
                      if (!active) {
                        session.current++;
                        if (enabled) prepare(); else stop();
                      }
                    }} />
                    Голосовые советы между разговорами
                  </label>
                </> : <>
                  <Dialog.Title className="sr-only">Меню водителя</Dialog.Title>
                  <div className="demo-driver-profile">
                    <Image src={driverPhoto} alt="" width={48} height={48} />
                    <div className="demo-driver-profile-details">
                      <strong>Иван</strong>
                      <div className="demo-driver-profile-rating" aria-label="Демонстрационный профиль. Рейтинг 5 из 5, 2157 поездок">
                        <span className="demo-driver-profile-stars" aria-hidden="true">
                          {Array.from({ length: 5 }, (_, index) => <Star key={index} size={13} fill="currentColor" />)}
                        </span>
                        <span aria-hidden="true">5,0 (2 157)</span>
                      </div>
                    </div>
                  </div>
                  <section className="demo-driver-team" aria-labelledby="demo-driver-team-title">
                    <h3 id="demo-driver-team-title">Команда LEDOROOB</h3>
                    <ul>
                      {teamMembers.map(member => (
                        <li key={member.name}>
                          <Image src={member.photo} alt="" width={38} height={38} />
                          <div><strong>{member.name}</strong><span>{member.role}</span></div>
                        </li>
                      ))}
                    </ul>
                  </section>
                  {embedded && <>
                    <Link className="docs-link" href="/logs/"><List size={16} aria-hidden="true" /> Логи ответов</Link>
                    <HomeDemoReset />
                  </>}
                </>}
                <Dialog.Close type="button" aria-label="Закрыть"><X size={20} aria-hidden="true" /></Dialog.Close>
              </Dialog.Content>
            </Dialog.Portal>
          </Dialog.Root>}
          </>}
        </div>
      </div>
      {replaySession && (ride.workState !== "ended" || shiftReport) &&
        <div className="col-span-full">
          {ride.workState !== "ended" && <button type="button" className="docs-link"
            disabled={statusPending || ride.onRide || !!mode?.offer}
            onClick={() => void changeWorkStatus("shift_close")}>Закончить смену</button>}
          {shiftReport && <p role="status">{shiftReport}</p>}
        </div>}
      {ride.error && <p role="alert">{ride.error}</p>}
    </div>
  );
}
