"use client";

import { ArrowLeft, ChevronDown, Download } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { baseSpeedScore, downloadLogCsv, formatDuration, logRows, medianLatency, orderSourceLabels, readDemoLog, readShiftLog, responseLatency, watchShiftLog, type LogEntry } from "../demo-log";
import styles from "./logs.module.css";

const time = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Asia/Yakutsk", hour: "2-digit", minute: "2-digit", second: "2-digit", fractionalSecondDigits: 3,
});
const actions = { command: "Команда", announce: "Уведомление", recommend: "Рекомендация", info: "Ответ" };
const outcomes: Record<string, string> = {
  playing: "Озвучено", stt_error: "Ошибка распознавания", answer_error: "Ответ не получен",
  audio_error: "Ошибка озвучки", audio_blocked: "Звук заблокирован", cancelled: "Отменено",
};
const money = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB", maximumFractionDigits: 0 });

function TurnRow({ entry, events }: { entry: LogEntry; events: ReturnType<typeof logRows> }) {
  const { driver, assistant, timing } = entry;
  const latency = responseLatency(entry);
  const orderId = assistant?.order_id ?? driver?.order_id;
  const bid = assistant?.bid ?? driver?.bid;
  const stages = [
    [timing?.early_stt ? "До отправки на раннее распознавание" : "До отправки записи", timing?.capture_ms],
    ["От конца речи до остановки записи", timing?.silence_ms],
    ["Получение последних данных записи", timing?.recorder_ms],
    ["Подготовка отправленного файла", timing?.file_prepare_ms],
    ["Распознавание", timing?.stt_ms],
    ["Из них Groq", timing?.provider_stt_ms],
    ["Подготовка ответа", timing?.answer_ms],
    ["От ответа до звука", timing?.audio_start_ms],
    ["До остановки", assistant ? undefined : timing?.elapsed_ms],
  ] as const;

  return <tr>
    <td className={styles.numeric}>{events[0]?.ts.slice(11) ?? "—"}</td>
    <td>{driver?.text ?? (entry.unmeasuredCommand ? `${entry.unmeasuredCommand} · конец речи не измерен` :
      assistant ? "—" : "Текст команды недоступен")}</td>
    <td>
      {assistant && assistant.action !== "info" && <span className={styles.kind}>{actions[assistant.action]}
        {assistant.source && ` · ${orderSourceLabels[assistant.source]}`}</span>}
      <p className={styles.utterance}>{assistant?.text ?? (timing ? outcomes[timing.outcome] : "Ожидаем ответ")}</p>
      <details className={styles.details}>
        <summary><ChevronDown size={14} aria-hidden="true" /> Время и этапы</summary>
      {timing?.http_status && <p>Ответ сервера · HTTP {timing.http_status}</p>}
      {events.length > 0 && <dl className={styles.times}>
        {events.map(event => <div key={event.speaker + event.real_ts}>
          <dt>{event.manual ? (event.speaker === "driver" ? "Ручная команда" : "Ответ") : (event.speaker === "driver" ? "Конец команды" : "Начало озвучки")}</dt>
          <dd><time dateTime={event.real_ts}>{time.format(event.real)}</time> <span>· {event.ts.slice(11)} в смене</span></dd>
        </div>)}
      </dl>}
      {timing && <dl className={styles.stages}>
        {stages.map(([label, value]) => value === undefined ? null : <div key={label}>
          <dt>{label}</dt><dd>{formatDuration(value)}</dd>
        </div>)}
      </dl>}
      </details>
    </td>
    <td className={styles.numeric}><strong>{formatDuration(latency)}</strong></td>
    <td className={styles.order}>
      {orderId ?? (bid === undefined ? "—" : null)}
      {bid !== undefined && <strong>{money.format(bid)}</strong>}
    </td>
  </tr>;
}

export default function LogsPage() {
  return <Suspense><SelectedJournal /></Suspense>;
}

function SelectedJournal() {
  const session = useSearchParams().get("session");
  return <LogsJournal key={session === null ? "active" : `shift-${session}`} session={session} />;
}

function LogsJournal({ session }: { session: string | null }) {
  const [log, setLog] = useState<ReturnType<typeof readDemoLog>>();
  useEffect(() => {
    if (session !== null) return watchShiftLog(session, setLog);
    const refresh = () => setLog(readDemoLog());
    refresh();
    window.addEventListener("storage", refresh);
    window.addEventListener("drive-log-update", refresh);
    return () => {
      window.removeEventListener("storage", refresh);
      window.removeEventListener("drive-log-update", refresh);
    };
  }, [session]);
  const rows = log ? logRows(log) : [];
  const eventsByEntry = new Map<string, typeof rows>();
  for (const row of rows) {
    const events = eventsByEntry.get(row.entryId);
    if (events) events.push(row);
    else eventsByEntry.set(row.entryId, [row]);
  }
  const entries = (log?.entries ?? []).slice().sort((a, b) =>
    (a.driver?.real ?? a.assistant?.real ?? Infinity) - (b.driver?.real ?? b.assistant?.real ?? Infinity));
  const latencies = entries.map(responseLatency).filter(value => value !== undefined);
  const median = medianLatency(latencies);
  const speed = baseSpeedScore(median);

  return <main className={styles.page}>
    <Link className={styles.back} href={session !== null || log?.shiftStart ? "/replay/" : "/#demo"}><ArrowLeft size={16} aria-hidden="true" /> {session !== null ? "К выбору смены" : "К демо"}</Link>
    <header className={styles.header}>
      <h1>{session !== null ? "Журнал этой смены" : "Логи ответов"}</h1>
      <button className={styles.download} onClick={() => {
        const latest = session === null ? readDemoLog() : readShiftLog(session);
        if (latest) downloadLogCsv(latest);
      }} disabled={!rows.length}>
        <Download size={17} aria-hidden="true" /> Скачать {log?.competition ? "LEDOROOB_log.csv" : "log.csv"}
      </button>
    </header>
    <dl className={styles.metrics}>
      <div><dt>Голосовые команды</dt><dd>{entries.filter(entry => !entry.manual && (entry.driver || entry.unmeasuredCommand || entry.timing?.outcome === "stt_error")).length}</dd></div>
      <div><dt>Замеры задержки</dt><dd>{latencies.length}</dd></div>
      <div><dt>Медиана до начала ответа</dt><dd>{formatDuration(median)}</dd></div>
      <div>
        <dt>Баллы за скорость</dt><dd>{speed === undefined ? "—" : `${speed} из 20`}</dd>
        {speed !== undefined && <p className={styles.metricNote}>По медиане, до учёта штрафов</p>}
      </div>
    </dl>
    {entries.length ? <section aria-labelledby="journal-title">
      <h2 id="journal-title" className={styles.journalTitle}>Журнал демо</h2>
      <div className={styles.tableScroll} role="region" aria-labelledby="journal-title" tabIndex={0}>
        <table className={styles.table}>
          <thead><tr>
            <th scope="col">Время смены</th><th scope="col">Команда</th><th scope="col">Ответ помощника</th>
            <th scope="col">До начала звука</th><th scope="col">Заказ и ставка</th>
          </tr></thead>
          <tbody>{entries.map(entry =>
            <TurnRow key={entry.id} entry={entry} events={eventsByEntry.get(entry.id) ?? []} />)}
          </tbody>
        </table>
      </div>
    </section> : <p className={styles.empty}>{session !== null
      ? "В этой вкладке пока нет записей для выбранной смены."
      : "Откройте демо в этой вкладке. Здесь появятся голосовые команды и итог завершённой смены."}</p>}
  </main>;
}
