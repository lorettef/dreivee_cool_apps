"use client";

import { Download } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { downloadLogCsv, formatDuration, logRows, orderSourceLabels, readShiftLog, watchShiftLog } from "../demo-log";
import styles from "./replay.module.css";

export function ShiftJournal({ session }: { session: string }) {
  const [log, setLog] = useState<ReturnType<typeof readShiftLog>>();
  useEffect(() => watchShiftLog(session, setLog), [session]);
  const rows = log ? logRows(log).reverse() : [];

  return <section className={styles.journal} aria-labelledby="shift-journal-title">
    <header><h2 id="shift-journal-title"><Link href={`/logs/?session=${encodeURIComponent(session)}`}>Журнал смены</Link></h2>
      <button type="button" className="docs-link" disabled={!rows.length} onClick={() => log && downloadLogCsv(log)}>
        <Download size={16} aria-hidden="true" /> Скачать {log?.competition ? "LEDOROOB_log.csv" : "log.csv"}
      </button>
    </header>
    {rows.length ? <ol tabIndex={0} aria-label="Реплики смены">
      {rows.map(row => <li key={row.entryId + row.speaker + row.real_ts}>
        <time>{row.ts.slice(11)}</time><div><strong>{row.speaker === "driver" ? "Водитель" : "Драйви"}</strong>
          {row.source && <small className={styles.source}>{orderSourceLabels[row.source]}</small>}
          {row.latencyMs !== undefined && <small className={styles.latency} title="От конца фразы водителя до первого звука ответа Драйви">Ответила через {formatDuration(row.latencyMs)}</small>}
          <p>{row.text}</p></div>
      </li>)}
    </ol> : <p>Здесь появятся голосовые команды и ответы Драйви.</p>}
  </section>;
}
