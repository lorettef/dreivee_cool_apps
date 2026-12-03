export const orderSourceLabels = { feed: "Лента", smart: "Смарт-уведомление" } as const;
type OrderSource = keyof typeof orderSourceLabels;
export function recommendationSource(deadline?: number | null): OrderSource {
  return deadline == null ? "feed" : "smart";
}
export type LogDetails = { action: "announce" | "recommend" | "info"; order_id?: string; order_ids?: string[]; bid?: number; driver_bid?: number; source?: OrderSource };

type Event = {
  speaker: "driver" | "assistant";
  action: "command" | LogDetails["action"];
  order_id?: string;
  order_ids?: string[];
  bid?: number;
  verifiedBid?: boolean;
  source?: OrderSource;
  text: string;
  real: number;
};

export type LogEntry = {
  id: string;
  manual?: boolean;
  driver?: Event;
  assistant?: Event;
  assistantSegments?: Event[];
  unmeasuredCommand?: string;
  timing?: {
    outcome: string;
    http_status?: number;
    capture_ms: number;
    silence_ms?: number;
    recorder_ms?: number;
    file_prepare_ms?: number;
    early_stt?: boolean;
    elapsed_ms: number;
    stt_ms?: number;
    provider_stt_ms?: number;
    answer_ms?: number;
    audio_start_ms?: number;
    audio_source?: string;
  };
};

type DemoLog = { start: number; entries: LogEntry[]; shiftStart?: string; shiftEnd?: string; endedAt?: number; competition?: boolean };
const storageKey = "drive-demo-log";
const activeKey = "drive-active-log";

function logKey() {
  try { return sessionStorage.getItem(activeKey) ?? storageKey; } catch { return storageKey; }
}

function readTabLog(key: string): DemoLog | undefined {
  try {
    const value = sessionStorage.getItem(key);
    return value ? JSON.parse(value) : undefined;
  } catch { return undefined; }
}

export function readShiftLog(session: string) {
  return readDemoLog(`${storageKey}-${session}`);
}

function readStoredEntries(storage: Storage, prefix: string, entries: Map<string, LogEntry>) {
  for (let i = 0; i < storage.length; i++) {
    const key = storage.key(i);
    if (!key?.startsWith(prefix)) continue;
    const value = storage.getItem(key);
    if (value) {
      const entry: LogEntry = JSON.parse(value);
      entries.set(entry.id, entry);
    }
  }
}

export function readDemoLog(key = logKey()): DemoLog | undefined {
  let header = readTabLog(key);
  if (!key.startsWith(storageKey + "-")) return header;
  const entries = new Map((header?.entries ?? []).map(entry => [entry.id, entry]));
  const prefix = key + ":";
  try {
    const shared = localStorage.getItem(key);
    if (shared) {
      header = JSON.parse(shared);
      readStoredEntries(localStorage, prefix, entries);
    }
  } catch { /* Continue with the entries available in this tab. */ }
  try {
    readStoredEntries(sessionStorage, prefix, entries);
  } catch { /* Tab storage may be disabled. */ }
  return header && { ...header, entries: [...entries.values()] };
}

export function startDemoLog(replay?: { session: string; start: string; started_at: number; end?: string; endedAt?: number; competition?: boolean }) {
  const key = replay ? `${storageKey}-${replay.session}` : storageKey;
  try { sessionStorage.setItem(activeKey, key); } catch { /* Storage may be disabled. */ }
  const initial = { start: replay ? replay.started_at * 1000 : Date.now(), entries: [],
    shiftStart: replay?.start, shiftEnd: replay?.end, endedAt: replay?.endedAt, competition: replay?.competition };
  try {
    if (!sessionStorage.getItem(key)) saveDemoLog(key, initial);
  } catch { /* Shared storage may still be available. */ }
  if (replay) {
    try {
      if (replay.endedAt !== undefined || !localStorage.getItem(key)) localStorage.setItem(key, JSON.stringify(initial));
      for (const entry of readTabLog(key)?.entries ?? []) {
        const entryKey = `${key}:${entry.id}`;
        if (!localStorage.getItem(entryKey)) localStorage.setItem(entryKey, JSON.stringify(entry));
      }
    } catch { /* Fall back to the existing tab-local journal. */ }
  }
}

export function resetHomeDemoLog(session: string | null) {
  const log = readDemoLog(storageKey);
  if (session && log?.entries.length) saveDemoLog(`${storageKey}-${session}`, log);
  sessionStorage.removeItem(storageKey);
}

function saveDemoLog(key: string, log: DemoLog) {
  try { sessionStorage.setItem(key, JSON.stringify(log)); } catch { return; }
  notifyLogChange(key);
}

function notifyLogChange(key: string) {
  if (typeof window !== "undefined") window.dispatchEvent(new CustomEvent("drive-log-update", { detail: key }));
}

export function watchShiftLog(session: string, update: (log: DemoLog | undefined) => void) {
  const key = `${storageKey}-${session}`;
  const changed = (event: globalThis.Event) => {
    if ((event as CustomEvent<string>).detail === key) update(readDemoLog(key));
  };
  const storageChanged = (event: StorageEvent) => {
    if (event.key === null || event.key === key || event.key.startsWith(key + ":")) update(readDemoLog(key));
  };
  window.addEventListener("drive-log-update", changed);
  window.addEventListener("storage", storageChanged);
  update(readDemoLog(key));
  return () => {
    window.removeEventListener("drive-log-update", changed);
    window.removeEventListener("storage", storageChanged);
  };
}

export function createLogEntry(id: string, speechEnd?: number, details: LogDetails = { action: "info" },
  epochOffset = performance.timeOrigin, manual = false) {
  const entry: LogEntry = manual ? { id, manual } : { id };
  const key = logKey();
  const competition = Boolean(readTabLog(key)?.competition);
  function save() {
    if (key.startsWith(storageKey + "-")) {
      const entryKey = `${key}:${id}`;
      const serialized = JSON.stringify(entry);
      let storedShared = false;
      try {
        if (localStorage.getItem(key)) {
          // One key per interaction prevents simultaneous tabs from replacing each other's log.
          localStorage.setItem(entryKey, serialized);
          storedShared = true;
        }
      } catch { /* Retry this interaction in tab storage. */ }
      if (storedShared) {
        try { sessionStorage.removeItem(entryKey); } catch { /* Tab storage may be disabled. */ }
        notifyLogChange(key);
        return;
      }
      if (readTabLog(key)) {
        try {
          sessionStorage.setItem(entryKey, serialized);
          notifyLogChange(key);
          return;
        } catch { /* The tab may have reached its quota too. */ }
      }
    }
    const log = readDemoLog(key) ?? { start: speechEnd ?? Date.now(), entries: [] };
    log.entries = [...log.entries.filter(item => item.id !== id), entry];
    saveDemoLog(key, log);
  }
  return {
    competition,
    command(text: string) {
      if (!text.trim()) return;
      if (speechEnd === undefined) entry.unmeasuredCommand = text;
      else entry.driver = { speaker: "driver", action: "command", text, real: speechEnd };
      save();
    },
    details(value: LogDetails) {
      details = value;
      if (entry.driver) Object.assign(entry.driver, { order_id: value.order_id, order_ids: value.order_ids,
        bid: competition ? value.driver_bid : value.bid, verifiedBid: competition && value.driver_bid !== undefined });
      if (entry.assistant) Object.assign(entry.assistant, value);
      for (const segment of entry.assistantSegments ?? []) Object.assign(segment, value);
      if (entry.driver || entry.assistant) save();
    },
    spoken(text: string, at = epochOffset + performance.now(), continuation = false) {
      if (entry.assistant) entry.assistant.text += " " + text;
      else entry.assistant = { speaker: "assistant", ...details, text, real: at };
      if (competition) {
        const segmentDetails: LogDetails = continuation && details.action === "recommend"
          ? { ...details, action: "info", bid: undefined } : details;
        (entry.assistantSegments ??= []).push({ speaker: "assistant", ...segmentDetails, text, real: at });
      }
      save();
    },
    timing(value: LogEntry["timing"]) {
      entry.timing = value;
      save();
    },
    epochAt: (at: number) => epochOffset + at,
  };
}

export type DemoLogEntryWriter = ReturnType<typeof createLogEntry>;

const shiftDate = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Yakutsk", year: "numeric", month: "2-digit", day: "2-digit" });
const columns = ["ts", "speaker", "order_id", "action", "bid", "text", "real_ts"];

export function logRows(log: DemoLog) {
  const shiftStart = Date.parse(log.shiftStart ? log.shiftStart.replace(" ", "T") + "Z" : shiftDate.format(log.start) + "T18:00:00Z");
  const shiftEnd = log.shiftEnd ? Date.parse(log.shiftEnd.replace(" ", "T") + "Z") : Infinity;
  return log.entries.flatMap(entry =>
    [entry.driver, ...(entry.assistantSegments ?? [entry.assistant])].filter((event): event is Event => event !== undefined)
      .map(event => ({ ...event, entryId: entry.id, manual: entry.manual,
        latencyMs: event.speaker === "assistant" ? responseLatency(entry) : undefined })))
    .sort((a, b) => a.real - b.real)
    .map(event => ({
      ...event,
      ts: new Date(Math.min(shiftEnd, shiftStart + Math.max(0, Math.min(event.real, log.endedAt ?? Infinity) - log.start)))
        .toISOString().slice(0, 19).replace("T", " "),
      real_ts: new Date(event.real).toISOString(),
    }));
}

export function logCsv(log: DemoLog) {
  const escape = (value?: string | number) => {
    const text = String(value ?? "");
    return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
  };
  const limit = log.competition && log.shiftStart && log.shiftEnd
    ? log.start + Date.parse(log.shiftEnd.replace(" ", "T") + "Z") - Date.parse(log.shiftStart.replace(" ", "T") + "Z")
    : Infinity;
  const firstAllowed = log.competition ? log.start : -Infinity;
  const rows = logRows(log).filter(event => event.real >= firstAllowed && event.real < limit).flatMap(({ ts, speaker, order_id, order_ids, action, bid, verifiedBid, text, real_ts }) => {
    // Export only tariffs evidenced by the recorded phrase, never a calculated fallback.
    const amount = bid === undefined ? undefined : `(?<![\\d.,])${bid}(?![\\d.,]\\d|\\d)`;
    const monetary = amount && new RegExp(
      `${amount}\\s*(?:₽|руб(?:ль|ля|лей)?(?![а-яё]))|(?:ставка|ставлю|ставим|тариф|предложить)\\s+["«]?${amount}`, "iu",
    ).test(text);
    const recordedBid = log.competition && !verifiedBid && (speaker === "driver" || !monetary) ? undefined : bid;
    return [...new Set([...(order_id ? [order_id] : []), ...(order_ids ?? [])])].concat(order_id || order_ids?.length ? [] : [""])
      .map(id => [ts, speaker, id, action, recordedBid, text, real_ts.slice(0, 23).replace("T", " ")].map(escape).join(","));
  });
  return [columns.join(","), ...rows].join("\r\n") + "\r\n";
}

export function downloadLogCsv(log: DemoLog) {
  const url = URL.createObjectURL(new Blob([logCsv(log)], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = log.competition ? "LEDOROOB_log.csv" : "log.csv";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function responseLatency({ driver, assistant, manual }: LogEntry) {
  if (!manual && driver && assistant && assistant.real >= driver.real) {
    return Math.trunc(assistant.real) - Math.trunc(driver.real);
  }
}

const seconds = new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const formatDuration = (ms?: number) => ms === undefined ? "—" : `${seconds.format(ms / 1000)} с`;

export function medianLatency(values: number[]) {
  if (!values.length) return undefined;
  const sorted = values.slice().sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

export function baseSpeedScore(ms?: number) {
  if (ms === undefined) return undefined;
  if (ms <= 1000) return 20;
  if (ms <= 1500) return 16;
  if (ms <= 2000) return 12;
  if (ms <= 3000) return 6;
  return 0;
}
