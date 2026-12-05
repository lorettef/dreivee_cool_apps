"use client";

import { type ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ArrowLeft, Mic, MicOff, SendHorizontal, X } from "lucide-react";
import axios from "axios";
import type { VoiceAnswerResponse } from "@/shared/api/generated/types";
import { streamAnswer, VoiceConnectionLost } from "./stream-answer";
import type { VoiceTiming } from "./voice-timing";
import { recommendationSource } from "./demo-log";
import type { useReplySpeech } from "./use-reply-speech";
import { arrivalCommand, type Ride } from "./demo-order";
import { AssistantAvatar, type AvatarState } from "./assistant-avatar";

type Turn = {
  question: string;
  sentAt: number;
  notice?: string;
  failed?: boolean;
  speechOverlap?: boolean;
  reply?: string;
  speech?: string;
  clipUrl?: string;
  repliedAt?: number;
};

const clock = new Intl.DateTimeFormat("ru-RU", { hour: "2-digit", minute: "2-digit" });
const date = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "long", year: "numeric" });
const betweenOrders = ["Начнём смену", "Откликайся сама от 600 рублей", "Какой заказ лучше?", "Где выше спрос?", "Сколько я заработал?", "Подведи итоги смены", "Какие события сегодня?"];
const pickupQuestion = "Куда подавать машину?";

function ChatMessage({ driver = false, text, time }: { driver?: boolean; text: string; time?: number }) {
  return <p className={driver ? "phone-message from-driver" : "phone-message"}>
    <span className="sr-only">{driver ? "Вы" : "Помощник"}: </span>{text}
    {time !== undefined && <time dateTime={new Date(time).toISOString()}>{clock.format(time)}</time>}
  </p>;
}

export function useConversation(ride: Ride, apiOrigin: string, session: { current: number },
  active: boolean, play: ReturnType<typeof useReplySpeech>["play"],
  stop: () => void, waitingCue: (timing?: VoiceTiming) => (() => void) | undefined,
  endConversation: (timing?: VoiceTiming) => Promise<void>,
  setSmartStatus: (enabled: boolean, state?: { work_state?: Ride["workState"]; stage: Ride["stage"] }, answer?: string) => void,
  rememberOrder: (id: string, version: string) => void) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const pending = useRef<{ done: Promise<void>; interrupted: boolean } | null>(null);
  function interrupt() {
    if (pending.current) pending.current.interrupted = true;
    stop();
    return pending.current?.done;
  }
  async function send(text: string, capturedContext = ride.context(), timing?: VoiceTiming, speechOverlap = false) {
    const question = text.trim();
    if (!question || pending.current) return timing?.cancel(question ? "answer_pending" : "empty_transcript");
    let complete!: () => void;
    const request = { done: new Promise<void>(resolve => { complete = resolve; }), interrupted: false };
    pending.current = request;
    const voiceSession = session.current;
    const sentAt = Date.now();
    const history = turns.filter(turn => turn.question && turn.reply && !turn.failed && !turn.speechOverlap).slice(-50).flatMap(turn => [
      { role: "user" as const, content: turn.question },
      { role: "assistant" as const, content: turn.reply! },
    ]);
    setTurns(previous => [...previous, { question, sentAt, speechOverlap }]);
    let reply = "Не удалось получить ответ помощника. Попробуйте ещё раз.";
    let speech: string | undefined;
    let clipUrl: string | undefined;
    let shouldEnd = false;
    let noticeDeadline: number | undefined;
    let orderVersion: string | undefined;
    let recommendedOrder: string | undefined;
    let prefix = "";
    let finishSpeech: ((text: string) => void) | undefined;
    let cancelCue: (() => void) | undefined;
    const voiceActive = () => active && session.current === voiceSession;
    try {
      const demo = await capturedContext;
      const payload = { transcript: question, demo: { ...demo, ...(timing && { request_id: timing.requestId }),
        ...(speechOverlap && { speech_overlap: true }) }, history };
      const result = voiceActive() ? await streamAnswer(apiOrigin, payload, phrase => {
        if (!voiceActive() || request.interrupted || prefix || !phrase) return;
        cancelCue?.();
        prefix = phrase;
        timing?.answerReady();
        const remainder = new Promise<string>(resolve => { finishSpeech = resolve; });
        play(phrase, remainder, timing);
      }, () => {
        if (voiceActive() && !prefix && !cancelCue) cancelCue = waitingCue(timing);
      }, voiceActive) : (await axios.post<VoiceAnswerResponse>(apiOrigin + "/api/voice/answer/", payload, { withCredentials: true })).data;
      timing?.answerReady();
      const current = !result.state || ride.sync(result.state);
      if (current && session.current === voiceSession && result.smart_enabled !== undefined) {
        setSmartStatus(result.smart_enabled, result.state, result.answer);
      }
      noticeDeadline = result.log_details?.notice_expires_at_ms;
      orderVersion = result.log_details?.order_version;
      recommendedOrder = result.log_details?.order_id;
      if (result.log_details) {
        const details = result.log_details;
        timing?.log.details(details.action === "recommend"
          ? { ...details, source: recommendationSource(noticeDeadline) } : details);
      }
      if (result.status === "ok" && result.answer.trim()) {
        reply = result.answer;
        speech = result.tts_text?.trim() || reply;
        clipUrl = result.audio_url;
        shouldEnd = result.end_conversation === true;
      }
    } catch (error) {
      if (error instanceof VoiceConnectionLost) {
        reply = "Связь прервалась. Не удалось проверить статус команды.";
      }
    } finally {
      cancelCue?.();
      pending.current = null;
      complete();
    }
    setTurns(previous => previous.map(turn => turn.reply === undefined && turn.sentAt === sentAt
      ? { ...turn, reply, speech, clipUrl, failed: !speech, repliedAt: Date.now() } : turn));
    if (shouldEnd && voiceActive()) {
      finishSpeech?.("");
      void endConversation(timing);
      return;
    }
    const matches = speech?.startsWith(prefix);
    finishSpeech?.(!request.interrupted && matches ? speech!.slice(prefix.length).trim() : "");
    if (request.interrupted) return;
    if (voiceActive()) {
      if (prefix && !matches) stop();
      if (speech && (!prefix || !matches)) {
        if (noticeDeadline === undefined && !orderVersion) {
          void play(speech, undefined, timing, clipUrl);
        } else {
          const deadline = noticeDeadline;
          let expired = deadline !== undefined && ride.clock.now() >= deadline;
          let unavailable = false;
          if (!expired) {
            const started = await play(speech, undefined, timing, clipUrl, undefined, timing?.log, async signal => {
              expired = deadline !== undefined && ride.clock.now() >= deadline;
              if (!voiceActive() || request.interrupted || expired) return false;
              if (orderVersion && recommendedOrder) {
                try {
                  const response = await fetch(`${apiOrigin}/api/demo/recommendation/`, {
                    method: "POST", credentials: "include", headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ ...await ride.context(), candidate: recommendedOrder,
                      order_version: orderVersion, validate_only: true }), signal,
                  });
                  unavailable = response.status !== 200;
                } catch {
                  unavailable = !signal.aborted;
                  return false;
                }
              }
              expired = deadline !== undefined && ride.clock.now() >= deadline;
              return voiceActive() && !request.interrupted && !expired && !unavailable;
            }, () => {
              if (recommendedOrder && orderVersion) rememberOrder(recommendedOrder, orderVersion);
            });
            if (!started && !expired && !unavailable) timing?.finish("cancelled");
          }
          if ((expired || unavailable) && voiceActive() && !request.interrupted) {
            const message = expired ? "Время отклика на уведомление истекло." : "Заказ уже недоступен.";
            setTurns(previous => previous.map(turn => turn.sentAt === sentAt
              ? { ...turn, reply: message, speech: message, clipUrl: undefined } : turn));
            timing?.log.details({ action: "info" });
            void play(message, undefined, timing);
          }
        }
      }
    }
    if (!voiceActive() || !speech) timing?.finish(voiceActive() ? "answer_error" : "cancelled");
  }
  function announce(text: string, speech = text, clipUrl?: string) {
    const now = Date.now();
    setTurns(previous => [...previous, { question: "", sentAt: now, reply: text, speech, clipUrl, repliedAt: now }]);
  }
  return { turns, send, announce, interrupt, stage: ride.stage, tripPrompt: ride.tripPrompt, notified: ride.notified, draftMessage: ride.draft };
}

export type VoiceView = "voice" | "transcript" | "chat";

type Conversation = ReturnType<typeof useConversation>;
type DriverChatProps = Pick<Conversation, "turns" | "send" | "stage" | "tripPrompt" | "notified" | "draftMessage"> & {
  play: (text: string, clipUrl?: string) => void;
  backToOrders: () => void;
  avatarState: AvatarState;
  view: VoiceView;
  changeView: (next: VoiceView) => void;
  muted: boolean;
  toggleMic: () => void;
  connected: boolean;
  manual: boolean;
  finishPhrase: () => void;
  transcribing: boolean;
  recordingError: string;
  speaking: boolean;
  voiceStatus: string;
  speechError: string;
  earningsControl: ReactNode;
};

export function DriverChat({ turns, send, play, stage, tripPrompt, notified, draftMessage, backToOrders, avatarState,
  view, changeView, muted, toggleMic, connected, manual,
  finishPhrase, transcribing, recordingError, speaking, voiceStatus, speechError, earningsControl }: DriverChatProps) {
  const showChat = view !== "voice";
  const active = view !== "chat";
  const suggestions = tripPrompt === "finish" ? ["Да", "Нет"] :
    tripPrompt === "cancel" ? ["Отказываюсь выполнить заказ", "Ложный вызов", "Сломалась машина", "Неверный адрес", "Отмена"] :
    draftMessage?.text ? ["Отправь", "Отмена"] :
    stage === "completed" ? ["Пять звёзд", "Пропусти оценку"] :
    stage === "trip" ? ["Куда ехать?", "Заверши поездку"] :
    stage === "pickup" ? ["Я на месте", pickupQuestion, ...(notified ? [] : [arrivalCommand]), "Отмени поездку"] :
    stage === "waiting" ? ["Начни поездку", ...(notified ? [] : [arrivalCommand]), "Отмени поездку"] : betweenOrders;
  const [draft, setDraft] = useState("");
  const history = useRef<HTMLDivElement>(null);
  const orbSlot = useRef<HTMLSpanElement>(null);
  const previousOrb = useRef<DOMRect | undefined>(undefined);
  const modeButton = useRef<HTMLButtonElement>(null);

  function navigate(next: VoiceView) {
    previousOrb.current = orbSlot.current?.getBoundingClientRect();
    changeView(next);
  }

  function switchMode() {
    navigate(showChat ? "voice" : "transcript");
  }

  useLayoutEffect(() => {
    const from = previousOrb.current;
    previousOrb.current = undefined;
    const slot = orbSlot.current;
    if (!from || !slot) return;
    modeButton.current?.focus({ preventScroll: true });
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const to = slot.getBoundingClientRect();
    if (!to.width || !from.width) return;
    const dx = from.x + from.width / 2 - to.x - to.width / 2;
    const dy = from.y + from.height / 2 - to.y - to.height / 2;
    const motion = slot.animate([
      { transform: `translate(${dx}px, ${dy}px) scale(${from.width / to.width})` },
      { transform: "none" },
    ], { duration: 480, easing: "cubic-bezier(.32,0,.16,1)" });
    return () => motion.cancel();
  }, [view]);

  useEffect(() => {
    if (history.current) history.current.scrollTop = history.current.scrollHeight;
  }, [turns, showChat]);

  const last = turns.at(-1);
  const processing = transcribing || Boolean(last && !last.reply);
  const caption = recordingError || (transcribing ? "" : last?.reply ?? last?.question ??
    (muted ? "Можно написать сообщение." : connected ? "Можно говорить или писать." : "Разрешите доступ к микрофону."));
  const micLabel = muted ? "Включить микрофон" : "Выключить микрофон";
  const micButton = <button type="button" className="mic-toggle" aria-label={micLabel} title={micLabel}
    aria-pressed={!muted} onClick={toggleMic}>
    {muted ? <MicOff size={18} /> : <Mic size={18} />}
  </button>;
  const exitButton = <button type="button" className="voice-exit" aria-label="Завершить голосовой режим"
    title="Завершить голосовой режим" onClick={() => navigate("chat")}>
    <X size={20} />
  </button>;

  return (
    <section className="driver-phone" aria-labelledby="chat-title">
      <header className="phone-header">
        {showChat && <button className="ride-back" type="button" aria-label="К карте заказов" onClick={backToOrders}><ArrowLeft size={18} /></button>}
        {showChat && <button ref={modeButton} type="button" className="orb-return"
          aria-label={active ? "Вернуться к разговору" : "Начать голосовой разговор"}
          title={active ? "Вернуться к разговору" : "Начать голосовой разговор"} onClick={switchMode}>
          <span ref={orbSlot} className="orb-slot"><AssistantAvatar state={avatarState} /></span>
        </button>}
        <div>
          <h2 id="chat-title">{showChat ? "Drive Assistant" : "Голосовой режим"}</h2>
          <p>Помощник водителя{view === "transcript" && <> · <span role="status">{voiceStatus}</span></>}</p>
        </div>
        {earningsControl}
      </header>
      {showChat ? <>
      <div ref={history} className="phone-history" role="log" aria-label="История диалога" tabIndex={0}>
        {turns.length === 0 && <p className="passenger-empty">Спросите о смене или включите голосовой режим.</p>}
        {turns.map(({ question, sentAt, reply, speech, clipUrl, repliedAt, notice }, index) => <div className="phone-turn" key={index}>
          {(index === 0 || date.format(sentAt) !== date.format(turns[index - 1].sentAt)) &&
            <p className="phone-date">{date.format(sentAt)}</p>}
          {question && <ChatMessage driver text={question} time={sentAt} />}
          <ChatMessage text={reply ?? "Готовлю ответ…"} time={repliedAt} />
          {speech && <button type="button" className="text-xs underline" onClick={() => play(speech, clipUrl)}>Прослушать ответ</button>}
          {notice && <p className="phone-notice" role="status">{notice}</p>}
        </div>)}
        {recordingError && <p className="phone-notice" role="alert">{recordingError}</p>}
      </div>
      <div className="phone-suggestions" role="group" aria-label="Быстрые вопросы">
        {suggestions.map(question => <button type="button" key={question} onClick={() => send(question)}>{question}</button>)}
      </div>
      </> : <>
        <div className="phone-voice" data-processing={processing} data-speaking={speaking}>
          <button ref={modeButton} type="button" className="orb-open" aria-label="Перейти в переписку" title="Перейти в переписку" onClick={switchMode}>
            <span ref={orbSlot} className="orb-slot"><AssistantAvatar state={avatarState} large /></span>
          </button>
          <div className="phone-caption" role="status" aria-atomic="true">
            <h3>{voiceStatus}</h3><p>{caption}</p>
          </div>
        </div>
      </>}
      {manual && <button type="button" onClick={finishPhrase}>Отправить запись</button>}
      <form className="phone-compose" onSubmit={event => {
        event.preventDefault();
        if (!draft.trim() || processing) return;
        send(draft);
        setDraft("");
      }}>
        <input maxLength={2000} aria-label="Сообщение водителя" placeholder="Введите сообщение" value={draft}
          onChange={event => setDraft(event.target.value)} />
        {draft.trim() && <button type="submit" aria-label="Отправить"><SendHorizontal size={18} /></button>}
        {active && micButton}
        {active && exitButton}
      </form>
      {speechError && <p className="phone-notice" role="status">{speechError}</p>}
    </section>
  );
}
