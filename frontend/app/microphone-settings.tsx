import type { RefObject } from "react";

export function drawMicrophoneLevel(canvas: HTMLCanvasElement, levels: number[]) {
  const draw = canvas.getContext("2d");
  if (!draw) return;
  const { width, height } = canvas;
  draw.clearRect(0, 0, width, height);
  draw.fillStyle = "#146414";
  const barWidth = width / 120;
  levels.forEach((level, index) => {
    const barHeight = Math.max(1, Math.min(height, (level + 80) * height / 80));
    draw.fillRect(index * barWidth, height - barHeight, barWidth - 1, barHeight);
  });
}

export function MicrophoneSettings({ threshold, meter, connected, error, aboveThreshold, listening, phase, transcript, onChange, onTest }: {
  threshold: number;
  meter: RefObject<HTMLCanvasElement | null>;
  connected: boolean;
  error: string;
  aboveThreshold: boolean;
  listening: boolean;
  phase: "waiting" | "recording" | "recognizing";
  transcript: string;
  onChange: (value: number) => void;
  onTest?: () => void;
}) {
  const caption = !connected ? error || "Подключаем микрофон…" :
    phase === "recording" ? "Речь обнаружена · записываем" :
    phase === "recognizing" ? "Распознаём через Groq…" :
    listening ? "Ждём речь выше порога" :
    aboveThreshold ? "Сигнал выше порога" : "Сигнал ниже порога";
  return <section className="grid gap-3 pt-4">
    <label className="grid gap-2">
      <span>Порог микрофона <strong className="tabular-nums">{threshold} dBFS</strong></span>
      <input type="range" min={-75} max={-18} value={threshold} className="w-full accent-[#146414]"
        aria-valuetext={`${threshold} dBFS`} onChange={event => onChange(event.target.valueAsNumber)} />
    </label>
    <div className="relative">
      <canvas ref={meter} width={480} height={100} className="block w-full rounded bg-muted"
        aria-label="Уровень микрофона до отсечения" />
      <span className="pointer-events-none absolute inset-x-0 border-t-2 border-dashed border-amber-700"
        style={{ bottom: `${(threshold + 80) / 80 * 100}%` }} aria-hidden="true" />
    </div>
    <p role="status" className="flex items-center gap-2 text-sm font-medium">
      <span aria-hidden="true" className={`size-2 shrink-0 rounded-full ${phase === "recording" || aboveThreshold
        ? "bg-[#146414]" : "bg-muted-foreground"}`} />
      {caption}
    </p>
    {onTest && <button type="button" onClick={onTest} className="rounded-lg border px-2 text-left text-sm font-medium">
      {listening ? "Остановить проверку" : "Проверить распознавание"}
    </button>}
    {(listening || transcript) && <div className="grid gap-1 rounded-lg bg-muted p-3 text-sm">
      <strong>Что услышал Groq</strong>
      <p aria-live="polite">{transcript || "Скажите короткую фразу. Текст появится после паузы."}</p>
      <p className="text-muted-foreground">Во время проверки команды не выполняются.</p>
    </div>}
    <p className="text-sm text-muted-foreground">Сдвиг вправо отсекает больше тихого звука. Порог меняется сразу.</p>
  </section>;
}
