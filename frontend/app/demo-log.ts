export type LogDetails = { action: "announce" | "recommend" | "info"; order_id?: string; bid?: number };

type Event = {
  speaker: "driver" | "assistant";
  action: "command" | LogDetails["action"];
  order_id?: string;
  bid?: number;
  text: string;
  real: number;
};

export type LogEntry = {
  id: string;
  manual?: boolean;
  driver?: Event;
  assistant?: Event;
  timing?: {
    outcome: string;
    capture_ms: number;
    elapsed_ms: number;
    stt_ms?: number;
    provider_stt_ms?: number;
    answer_ms?: number;
    audio_start_ms?: number;
    audio_source?: string;
  };
};

type DemoLog = { start: number; entries: LogEntry[]; shiftStart?: string };
const storageKey = "drive-demo-log";
const activeKey = "drive-active-log";

function logKey() {
  try { return sessionStorage.getItem(activeKey) ?? storageKey; } catch { return storageKey; }
}

export function readDemoLog(key = logKey()): DemoLog | undefined {
  try {
    const value = sessionStorage.getItem(key);
    return value ? JSON.parse(value) : undefined;
  } catch {
    return undefined;
  }
}

export function startDemoLog(replay?: { session: string; start: string; started_at: number }) {
  const key = replay ? `${storageKey}-${replay.session}` : storageKey;
  try { sessionStorage.setItem(activeKey, key); } catch { /* Storage may be disabled. */ }
  if (readDemoLog(key)) return;
  saveDemoLog(key, { start: replay ? replay.started_at * 1000 : Date.now(), entries: [], shiftStart: replay?.start });
}

export function resetHomeDemoLog(session: string | null) {
  const log = readDemoLog(storageKey);
  if (session && log?.entries.length) saveDemoLog(`${storageKey}-${session}`, log);
  sessionStorage.removeItem(storageKey);
}

function saveDemoLog(key: string, log: DemoLog) {
  try { sessionStorage.setItem(key, JSON.stringify(log)); } catch { /* Storage may be disabled. */ }
}

export function createLogEntry(id: string, speechEnd?: number, details: LogDetails = { action: "info" }, manual = false) {
  const entry: LogEntry = manual ? { id, manual } : { id };
  const key = logKey();
  function save() {
    const log = readDemoLog(key) ?? { start: speechEnd ?? Date.now(), entries: [] };
    log.entries = [...log.entries.filter(item => item.id !== id), entry];
    saveDemoLog(key, log);
  }
  return {
    command(text: string) {
      if (speechEnd === undefined || !text.trim()) return;
      entry.driver = { speaker: "driver", action: "command", text, real: speechEnd };
      save();
    },
    details(value: LogDetails) {
      details = value;
      if (entry.driver) Object.assign(entry.driver, { order_id: value.order_id, bid: value.bid });
      if (entry.assistant) Object.assign(entry.assistant, value);
      if (entry.driver || entry.assistant) save();
    },
    spoken(text: string, at = performance.timeOrigin + performance.now()) {
      if (entry.assistant) entry.assistant.text += " " + text;
      else entry.assistant = { speaker: "assistant", ...details, text, real: at };
      save();
    },
    timing(value: LogEntry["timing"]) {
      entry.timing = value;
      save();
    },
  };
}

export type DemoLogEntryWriter = ReturnType<typeof createLogEntry>;

const shiftDate = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Yakutsk", year: "numeric", month: "2-digit", day: "2-digit" });
const columns = ["ts", "speaker", "order_id", "action", "bid", "text", "real_ts"];

export function logRows(log: DemoLog) {
  const shiftStart = Date.parse(log.shiftStart ? log.shiftStart.replace(" ", "T") + "Z" : shiftDate.format(log.start) + "T18:00:00Z");
  return log.entries.flatMap(({ id, driver, assistant, manual }) =>
    [driver, assistant].filter((event): event is Event => event !== undefined)
      .map(event => ({ ...event, entryId: id, manual })))
    .sort((a, b) => a.real - b.real)
    .map(event => ({
      ...event,
      ts: new Date(shiftStart + Math.max(0, event.real - log.start)).toISOString().slice(0, 19).replace("T", " "),
      real_ts: new Date(event.real).toISOString(),
    }));
}

export function logCsv(log: DemoLog) {
  const escape = (value?: string | number) => {
    const text = String(value ?? "");
    return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
  };
  const rows = logRows(log).map(({ ts, speaker, order_id, action, bid, text, real_ts }) =>
    [ts, speaker, order_id, action, bid, text, real_ts].map(escape).join(","));
  return [columns.join(","), ...rows].join("\r\n") + "\r\n";
}

export function responseLatency({ driver, assistant, manual }: LogEntry) {
  if (!manual && driver && assistant && assistant.real >= driver.real) {
    return Math.trunc(assistant.real) - Math.trunc(driver.real);
  }
}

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
