"use client";

import Link from "next/link";
import Image from "next/image";
import { useRouter } from "next/navigation";
import { ShiftUpload } from "./shift-upload";
import { ShiftJournal } from "./shift-journal";
import styles from "./replay.module.css";
import { ArrowLeft, ArrowUpRight, List, RotateCcw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { replaySessionKey, type ReplaySession } from "../demo-order";
import { VoiceRecorder } from "../voice-recorder";
import { withPreferenceProfile } from "../preference-profile";
import { createReplayClock, type ReplayClock } from "../replay-clock";

function ShiftClock({ state, endedAt, clock }: { state: ReplaySession["state"]; endedAt?: number; clock: ReplayClock }) {
  const replay = state.replay;
  const [, tick] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => tick(value => value + 1), 1000);
    return () => window.clearInterval(timer);
  }, []);
  if (!replay) return null;
  const asUtc = (value: string) => Date.parse(value.replace(" ", "T") + "Z");
  const now = replay.competition ? clock.now() : endedAt ?? state.shift_ended_at_ms ?? clock.now();
  const elapsed = replay.started_at == null ? 0 : Math.max(0, now - replay.started_at * 1000);
  const stamp = Math.min(asUtc(replay.end), asUtc(replay.start) + elapsed);
  return <span className="case-clock"><span className="case-clock-caption">Время смены </span><strong>{new Date(stamp).toISOString().slice(11, 19)}</strong></span>;
}

type Shift = Pick<NonNullable<ReplaySession["state"]["replay"]>, "shift_id" | "start" | "end">;

const finalSessionKey = `${replaySessionKey}-final`;

function shiftTime({ start, end }: Shift) {
  const date = new Intl.DateTimeFormat("ru-RU", { dateStyle: "long", timeZone: "UTC" });
  return `${date.format(new Date(start.slice(0, 10) + "T00:00:00Z"))} · ${start.slice(11, 19)}–${end.slice(11, 19)}`;
}

type ArchiveShift = Shift & { driver_id?: number; rides?: number; earnings?: number; preview_start: string; preview_end: string };

function ShiftSearch({ apiOrigin }: { apiOrigin: string }) {
  const [value, setValue] = useState("");
  const [query, setQuery] = useState<{ id: string }>();
  const [match, setMatch] = useState<ArchiveShift>();
  const [status, setStatus] = useState("");
  useEffect(() => {
    if (!query) return;
    const controller = new AbortController();
    async function find(id: string) {
      try {
        const response = await fetch(`${apiOrigin}/api/demo/replay/?shift_id=${encodeURIComponent(id)}`,
          { signal: controller.signal, cache: "no-store", credentials: "include" });
        if (!response.ok) throw new Error(response.status === 404 ? "Смена с таким номером не найдена." :
          response.status === 400 ? "Введите корректный номер смены." : "Архив смен временно недоступен.");
        const data: ArchiveShift = await response.json();
        if (!controller.signal.aborted) { setMatch(data); setStatus(""); }
      } catch (error) {
        if (!controller.signal.aborted) setStatus(error instanceof TypeError ? "Нет связи с архивом." :
          error instanceof Error ? error.message : "Не удалось найти смену.");
      }
    }
    void find(query.id);
    return () => controller.abort();
  }, [query, apiOrigin]);
  return <div className={styles.search}>
    <form onSubmit={event => {
      event.preventDefault();
      setMatch(undefined);
      setStatus("Ищем смену…");
      setQuery({ id: value.trim() });
    }}>
      <label htmlFor="shift-number">Номер смены</label>
      <div><input id="shift-number" type="text" inputMode="numeric" pattern="[1-9][0-9]{0,9}" required
        placeholder="Например, 1" value={value} onChange={event => {
          setValue(event.target.value); setQuery(undefined); setMatch(undefined); setStatus("");
        }} />
        <button type="submit" className="case-start">Найти</button></div>
    </form>
    <div aria-live="polite">
      {status && <p>{status}</p>}
      {match && <article>
        <h3>Смена №{match.shift_id}</h3>
        <p>{shiftTime(match)}</p>
        {match.driver_id !== undefined && <p>Водитель №{match.driver_id} · Поездок за смену: {match.rides} · Заработок: {match.earnings?.toLocaleString("ru-RU")} ₽</p>}
        {match.driver_id === undefined && match.earnings !== undefined && <p>Заработок за смену: {match.earnings.toLocaleString("ru-RU")} ₽</p>}
        <Link className="docs-link" href={`/replay/?shift=${match.shift_id}`}>Открыть фрагмент {match.preview_start.slice(11, 19)}–{match.preview_end.slice(11, 19)}</Link>
        <Link className="docs-link" href={`/replay/?shift=${match.shift_id}&full=1`}>Открыть с начала смены</Link>
      </article>}
    </div>
  </div>;
}

export default function ReplayDemo({ apiOrigin, shift, finalSession, fullArchive = false }: { apiOrigin: string; shift?: string; finalSession?: string; fullArchive?: boolean }) {
  const router = useRouter();
  const [clock, setClock] = useState(createReplayClock);
  const [replay, setReplay] = useState<ReplaySession>();
  const [catalog, setCatalog] = useState<Shift[]>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  const [endedAt, setEndedAt] = useState<number>();
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState("");
  const [lastFinal, setLastFinal] = useState<string>();
  const pending = useRef(false);
  const finalRequest = useRef<string | null>(null);
  const isFinal = finalSession !== undefined;
  const prepared = replay?.state.replay?.started_at === null;
  const key = fullArchive ? `${replaySessionKey}-full-${shift}` : shift === "70736" ? replaySessionKey : `${replaySessionKey}-${shift}`;

  useEffect(() => {
    const controller = new AbortController();
    async function open() {
      setLoading(true);
      setError("");
      try {
        const url = `${apiOrigin}/api/demo/replay/`;
        const sent = performance.now();
        if (finalSession !== undefined) {
          if (!/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(finalSession)) throw new Error("Смена не найдена.");
          const response = await fetch(`${url}${finalSession}/`, { signal: controller.signal, cache: "no-store", credentials: "include" });
          if (!response.ok) throw new Error(response.status === 404 ? "Смена не найдена." : "Не удалось открыть смену.");
          const result: ReplaySession = await response.json();
          if (result.state.replay?.shift_id !== -1) throw new Error("Смена не найдена.");
          if (!controller.signal.aborted) {
            clock.observe(result.state.snapshot_at_ms, sent);
            try { sessionStorage.setItem(finalSessionKey, result.session); } catch { /* Storage may be disabled. */ }
            setReplay(result);
          }
          return;
        }
        if (shift === undefined) {
          try { setLastFinal(sessionStorage.getItem(finalSessionKey) ?? undefined); } catch { /* Storage may be disabled. */ }
          const response = await fetch(url, { signal: controller.signal, cache: "no-store", credentials: "include" });
          if (!response.ok) throw new Error("Не удалось загрузить смены.");
          const rows: Shift[] = await response.json();
          if (!controller.signal.aborted) setCatalog(rows);
          return;
        }
        if (!/^[1-9]\d*$/.test(shift)) throw new Error("Смена не найдена.");
        let session = crypto.randomUUID().toString();
        try {
          session = sessionStorage.getItem(key) || session;
          sessionStorage.setItem(key, session);
        } catch { /* Session can still run without browser storage. */ }
        const openSession = (id: string) => fetch(withPreferenceProfile(url), {
          method: "POST", credentials: "include", headers: { "Content-Type": "application/json" },
          signal: controller.signal, body: JSON.stringify({ shift_id: shift, session: id, manual_feed: false, defer_start: true, full_archive: fullArchive }),
        });
        let response = await openSession(session);
        if (response.status === 409) {
          session = crypto.randomUUID();
          response = await openSession(session);
          if (response.ok) {
            try { sessionStorage.setItem(key, session); } catch { /* Browser storage is optional. */ }
          }
        }
        if (!response.ok) throw new Error(response.status === 404 ? "Смена не найдена." : "Не удалось открыть смену.");
        const result: ReplaySession = await response.json();
        if (!controller.signal.aborted) {
          clock.observe(result.state.snapshot_at_ms, sent);
          setReplay(result);
        }
      } catch (cause) {
        if (!controller.signal.aborted) setError(cause instanceof TypeError ? "Сервер смен недоступен." :
          cause instanceof Error ? cause.message : "Не удалось открыть смену.");
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void open();
    return () => controller.abort();
  }, [apiOrigin, shift, finalSession, key, attempt, clock]);

  function restart() {
    if (pending.current) return;
    if (finalSession) {
      const files = new FormData();
      files.set("source_session", finalSession);
      void startFinal(files);
      return;
    }
    try { sessionStorage.removeItem(key); } catch { /* Storage may be disabled. */ }
    setLoading(true);
    setClock(createReplayClock());
    setEndedAt(undefined);
    setReplay(undefined);
    setAttempt(value => value + 1);
  }

  async function startFinal(files: FormData) {
    if (pending.current) return;
    pending.current = true;
    setUploading(true);
    setUploadError("");
    finalRequest.current ??= crypto.randomUUID();
    files.set("session", finalRequest.current);
    files.set("defer_start", "true");
    try {
      const response = await fetch(withPreferenceProfile(`${apiOrigin}/api/demo/replay/final/`), { method: "POST", body: files, credentials: "include" });
      const data = await response.json();
      if (!response.ok) {
        const message = Array.isArray(data) ? data[0] : data.detail;
        throw new Error(typeof message === "string" ? message : "Не удалось загрузить файлы финала.");
      }
      router.push(`/replay/?final=${encodeURIComponent(data.session)}`);
      return;
    } catch (cause) {
      setUploadError(cause instanceof TypeError ? "Сервер смен недоступен." :
        cause instanceof Error && !(cause instanceof SyntaxError) ? cause.message : "Не удалось загрузить файлы финала.");
      pending.current = false;
      setUploading(false);
    }
  }

  async function begin(session: string) {
    if (pending.current) return;
    pending.current = true;
    setUploading(true);
    setError("");
    try {
      const sent = performance.now();
      const response = await fetch(`${apiOrigin}/api/demo/replay/${session}/`, { method: "PATCH", credentials: "include" });
      if (!response.ok) throw new Error();
      const result = await response.json() as ReplaySession;
      clock.observe(result.state.snapshot_at_ms, sent);
      setReplay(result);
    } catch {
      setError("Не удалось запустить смену. Проверьте соединение и повторите.");
    } finally {
      pending.current = false;
      setUploading(false);
    }
  }

  const journalHref = replay ? `/logs/?session=${encodeURIComponent(replay.session)}` : undefined;
  const shiftLabel = isFinal ? "Финальная смена" : `Смена №${shift}`;
  const restartButton = (className: string) => <button className={className} type="button" aria-label="Начать заново"
    disabled={loading || uploading} onClick={restart}><RotateCcw size={16} aria-hidden="true" /><span>Начать заново</span></button>;

  if (shift === undefined && !isFinal) return <main className={styles.picker}>
    <Link className={styles.back} href="/#demo"><ArrowLeft size={17} /> К демо</Link>
    <header className={styles.hero}>
      <h1>Какую смену<br /><span>запустим?</span></h1>
      <Image src="/scenarios/auto-bids-selection.png" alt="" width={360} height={360} sizes="(max-width: 600px) 30vw, 260px" />
    </header>
    <div className={styles.choices}>
      <section id="shift-archive" className={styles.card} aria-labelledby="archive-title">
        <h2 id="archive-title">Открыть готовую смену</h2>
        <ShiftSearch apiOrigin={apiOrigin} />
        {loading && <p role="status">Загружаем смены…</p>}
        {error && <p role="alert">{error} <button className="docs-link" onClick={() => setAttempt(value => value + 1)}>Повторить</button></p>}
        {catalog && <nav className={styles.catalog} aria-label="Подготовленные фрагменты">
          {catalog.map(row => <Link key={row.shift_id} href={`/replay/?shift=${row.shift_id}`}>
            <span><strong>Смена №{row.shift_id}</strong><small>{shiftTime(row)}</small></span>
            <ArrowUpRight size={20} aria-hidden="true" /></Link>)}
          {!catalog.length && <p>Доступных смен пока нет.</p>}
        </nav>}
      </section>
      <ShiftUpload busy={uploading} error={uploadError} clearError={() => {
        setUploadError("");
        finalRequest.current = null;
      }} start={startFinal} returnSession={lastFinal} />
    </div>
  </main>;

  return <div className="drive-shell case-shell">
    <header className="case-playbar" data-shift={shift !== undefined || isFinal ? true : undefined}>
      <Link className="docs-link case-back" href={shift === undefined && !isFinal ? "/#demo" : "/replay/"}
        aria-label={shift === undefined && !isFinal ? "К демо" : "Все смены"}>
        <ArrowLeft size={16} aria-hidden="true" /><span>{shift === undefined && !isFinal ? "К демо" : "Все смены"}</span>
      </Link>
      <div className={`case-shift ${styles.mobileOnly}`}>{replay && <ShiftClock state={replay.state} endedAt={endedAt} clock={clock} />}<h1>{shiftLabel}</h1></div>
      {replay && <div className={`case-actions ${styles.mobileOnly}`}>
        {journalHref && !prepared && <Link className="docs-link case-mobile-logs" href={journalHref} aria-label="Открыть журнал этой смены"><List size={16} aria-hidden="true" /></Link>}
        {restartButton("docs-link case-restart")}
      </div>}
    </header>
    <main className="case-replay">
      {uploadError && <p role="alert">{uploadError}</p>}
      {error && <div role="alert">{error} {!replay && <button type="button" className="docs-link" onClick={() => setAttempt(value => value + 1)}>Повторить</button>}</div>}
      {loading && <p role="status">Загрузка…</p>}
      {prepared && replay && <button type="button" className="case-start" disabled={uploading}
        onClick={() => void begin(replay.session)}>Запустить смену</button>}
      {replay && <VoiceRecorder key={replay.session} apiOrigin={apiOrigin} replaySession={replay} startFree={isFinal}
        onShiftEnd={setEndedAt} replayClock={clock}
        shiftPanel={<aside className={styles.sidebar}><section className={styles.livePanel}>
          <div className={styles.shiftMeta}><ShiftClock state={replay.state} endedAt={endedAt} clock={clock} /></div>
          <h1>{shiftLabel}</h1>
          <p>Включите помощницу в телефоне и попробуйте одну из команд.</p>
          <ul>{[isFinal ? "Какой заказ лучше?" : "Начнём смену", "Откликайся сама от 600 рублей", "Сколько я заработал?"].map(phrase =>
            <li key={phrase}>«{phrase}»</li>)}</ul>
          {restartButton(styles.restart)}
        </section><ShiftJournal session={replay.session} /></aside>} />}
    </main>
  </div>;
}
