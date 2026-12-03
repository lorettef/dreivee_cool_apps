"use client";

import Link from "next/link";
import { Check, FileText, Upload } from "lucide-react";
import { useState } from "react";
import styles from "./replay.module.css";

const requiredFiles = ["feed_snapshots", "smart_notifications", "orders"] as const;
const fileKeys = [...requiredFiles, "zone_distances"] as const;
type FileKey = typeof fileKeys[number];
type Selection = Partial<Record<FileKey, File>>;

export function ShiftUpload({ busy, error, start, clearError, returnSession }: {
  busy: boolean; error: string; start: (files: FormData) => void; clearError: () => void; returnSession?: string;
}) {
  const [files, setFiles] = useState<Selection>({});
  const [message, setMessage] = useState("");
  const ready = requiredFiles.every(key => files[key]);

  function select(batch: FileList, slot?: FileKey) {
    if (busy) return;
    clearError();
    const additions: Selection = {};
    const errors: string[] = [];
    for (const file of Array.from(batch)) {
      const key = slot ?? fileKeys.find(name => file.name.toLowerCase() === name + ".csv");
      if (!key || !file.name.toLowerCase().endsWith(".csv")) errors.push(`Не удалось определить файл «${file.name}».`);
      else if (additions[key]) errors.push(`Выберите один файл ${key}.csv.`);
      else additions[key] = file;
    }
    if (!errors.length) setFiles(previous => ({ ...previous, ...additions }));
    setMessage(errors.join(" "));
  }

  return <section id="final-upload" className={styles.card} aria-labelledby="upload-title">
    <h2 id="upload-title">Загрузить свою смену</h2>
    {returnSession && <Link className="docs-link" href={"/replay/?final=" + encodeURIComponent(returnSession)}>Вернуться к финальной смене</Link>}
    <form onSubmit={event => {
      event.preventDefault();
      if (!ready || busy) return;
      const data = new FormData();
      for (const key of requiredFiles) data.append(key, files[key]!);
      if (files.zone_distances) data.append("zone_distances", files.zone_distances);
      start(data);
    }}>
      <label className={styles.drop} onDragOver={event => event.preventDefault()} onDrop={event => {
        event.preventDefault();
        select(event.dataTransfer.files);
      }}>
        <Upload aria-hidden="true" size={25} />
        <strong>Выбрать файлы CSV</strong>
        <span>Добавляйте файлы одной смены по одному или сразу</span>
        <input className="sr-only" type="file" accept=".csv" multiple disabled={busy}
          onChange={event => { if (event.target.files) select(event.target.files); event.target.value = ""; }} />
      </label>
      <div className={styles.fileList} aria-live="polite">
        {fileKeys.map(key => <label className={styles.file} key={key} data-loaded={Boolean(files[key])}>
          {files[key] ? <Check size={17} aria-hidden="true" /> : <FileText size={17} aria-hidden="true" />}
          <span>{key}.csv</span><small>{files[key] ? "Выбран" : key === "zone_distances" ? "Можно добавить свою" : "Нужен файл"}</small>
          <input className="sr-only" type="file" name={key} accept=".csv" disabled={busy}
            aria-label={`${files[key] ? "Заменить" : "Выбрать"} ${key}.csv`}
            onChange={event => { if (event.target.files) select(event.target.files, key); event.target.value = ""; }} />
        </label>)}
      </div>
      {(message || error) && <p role="alert">{message || error}</p>}
      {ready && <button className="case-start" disabled={busy}>{busy ? "Загружаем…" : "Подготовить смену"}</button>}
    </form>
  </section>;
}
