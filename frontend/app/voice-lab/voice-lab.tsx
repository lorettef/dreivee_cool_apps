"use client";

import { useEffect, useRef, useState } from "react";
import { joinPcm, levels, wav } from "./audio";
import { createRnnoiseNode } from "../rnnoise";

const scenarios = {
  "Тишина": "Выключите музыку и помолчите 3–5 секунд.",
  "Только подкаст сзади": "Включите подкаст на отдельном телефоне позади себя. Помолчите 5–10 секунд, пока говорят ведущие.",
  "Я говорю поверх подкаста": "Оставьте телефон с подкастом позади себя на той же громкости. Водитель говорит «Ставь 500», пока звучит подкаст.",
  "Пассажир говорит команду": "Оставьте подкаст на той же громкости. Пассажир сзади говорит «Ставь 500», водитель молчит.",
  "Только музыка": "Включите музыку и помолчите 3–5 секунд.",
  "Только водитель": "Выключите музыку. Водитель говорит «Ставь 500».",
  "Водитель и музыка": "Оставьте музыку на той же громкости. Водитель говорит «Ставь 500».",
  "Пассажир и музыка": "Пассажир говорит «Ставь 500» под ту же музыку.",
  "Только пассажир": "Выключите музыку. Пассажир говорит «Ставь 500».",
  "Два голоса и музыка": "Под музыку водитель говорит «Ставь 500», пока пассажир разговаривает.",
};
const formats = { echoCancellation: "Эхоподавление", noiseSuppression: "Шумоподавление", autoGainControl: "Автоусиление" };
const modes = { upload: "Groq · после остановки", camp: "CAM++ · чей голос" };
type Engine = keyof typeof modes;
type Outcome = { text: string; voice?: "matched" | "rejected" };
type Result = Outcome & { engine: Engine; ms?: number; filtered: boolean };
type Run = { url: string; filteredUrl?: string; compare: boolean; label: string; profile: boolean; processing: string; rms: number; peak: number; seconds: number; results: Result[] };
type Capture = { close: () => void; finish: () => void; setThreshold: (value: number) => void };

function message(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

async function post(apiOrigin: string, path: string, audio: Blob, fields: Record<string, string> = {}) {
  const body = new FormData();
  body.append("audio", audio, "capture.wav");
  for (const [key, value] of Object.entries(fields)) body.append(key, value);
  const response = await fetch(apiOrigin + path, { method: "POST", body, signal: AbortSignal.timeout(18000) });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
  return data;
}

function transcript(reply: { transcript: string; model?: string; stt_latency_ms?: number; speech_overlap?: boolean }) {
  if (reply.model === "silero-vad") return "Silero не обнаружил речь. Запрос к Groq пропущен.";
  return [
    reply.transcript || "Речь не распознана",
    reply.model,
    reply.stt_latency_ms === undefined ? "" : `STT ${reply.stt_latency_ms} мс`,
    reply.speech_overlap ? "есть признаки нескольких голосов" : "",
  ].filter(Boolean).join(" · ");
}

export default function VoiceLab({ apiOrigin }: { apiOrigin: string }) {
  const [scenario, setScenario] = useState<keyof typeof scenarios>("Тишина");
  const [processing, setProcessing] = useState({ echoCancellation: true, noiseSuppression: true, autoGainControl: false });
  const [selected, setSelected] = useState({ upload: true, camp: true });
  const [noiseMode, setNoiseMode] = useState<"rnnoise" | "compare" | "off">("rnnoise");
  const [gateEnabled, setGateEnabled] = useState(false);
  const [gateThreshold, setGateThreshold] = useState(-46);
  const [gateOpen, setGateOpen] = useState(false);
  const [enrolling, setEnrolling] = useState(false);
  const [phase, setPhase] = useState("idle");
  const [status, setStatus] = useState("");
  const [sileroVad, setSileroVad] = useState(false);
  const [meter, setMeter] = useState({ rms: -80, peak: -80 });
  const [history, setHistory] = useState<Run[]>([]);
  const [music, setMusic] = useState("");
  const [campReady, setCampReady] = useState(false);
  const campProfile = useRef("");
  const capture = useRef<Capture | null>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const mounted = useRef(false);
  const urls = useRef(new Set<string>());

  useEffect(() => {
    mounted.current = true;
    const ownedUrls = urls.current;
    return () => {
      mounted.current = false;
      capture.current?.close();
      ownedUrls.forEach(url => URL.revokeObjectURL(url));
    };
  }, []);

  async function start(enroll: boolean) {
    if (capture.current || phase !== "idle") return;
    const engines = { ...selected };
    const compare = !enroll && noiseMode === "compare";
    const useRnnoise = !enroll && noiseMode !== "off";
    const useGate = !enroll && gateEnabled;
    const frames: Int16Array[] = [];
    const filteredFrames: Int16Array[] = [];
    const plot: number[] = [];
    let microphone: MediaStream | undefined;
    let context: AudioContext | undefined;
    let filter: Awaited<ReturnType<typeof createRnnoiseNode>> | undefined;
    let filterFailed = false;
    let gateParameter: AudioParam | undefined;
    let minThreshold = gateThreshold;
    let maxThreshold = gateThreshold;
    let timer: number | undefined;
    let closed = false;
    let actualSettings = "";
    const stopCapture = () => {
      window.clearTimeout(timer);
      microphone?.getTracks().forEach(track => track.stop());
      filter?.destroy();
      filter = undefined;
      if (context && context.state !== "closed") void context.close();
    };
    const close = () => {
      closed = true;
      stopCapture();


    };
    capture.current = { close, finish, setThreshold(value) {
      if (closed || !gateParameter) return;
      gateParameter.value = value;
      minThreshold = Math.min(minThreshold, value);
      maxThreshold = Math.max(maxThreshold, value);
    } };
    setEnrolling(enroll);
    setStatus("");
    setGateOpen(false);
    setPhase("starting");
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error("Откройте страницу через HTTPS или localhost.");
      microphone = await navigator.mediaDevices.getUserMedia({ audio: { ...processing, channelCount: 1 } });
      if (closed) { stopCapture(); return; }
      const settings = microphone.getAudioTracks()[0].getSettings();
      actualSettings = (Object.keys(formats) as (keyof typeof formats)[]).map(key =>
        `${formats[key]} ${settings[key] === undefined ? "?" : settings[key] ? "вкл" : "выкл"}`).join(" · ");
      if (!enroll && !useGate) actualSettings += " · Порог выкл";
      if (!enroll) actualSettings += compare ? " · Сравнение RNNoise" : useRnnoise ? " · RNNoise вкл" : " · RNNoise выкл";
      if (!enroll && engines.upload) actualSettings += sileroVad ? " · Silero VAD вкл" : " · Silero VAD выкл";
      context = new AudioContext(useRnnoise ? { sampleRate: 48000 } : undefined);
      await Promise.all([
        context.audioWorklet.addModule("/voice/pcm-capture.js"),
        useGate && context.audioWorklet.addModule("/voice/level-gate.js"),
      ]);
      await context.resume();
      if (closed) return;
      if (useRnnoise) {
        try {
          filter = await createRnnoiseNode(context);
        } catch {
          throw new Error("Не удалось включить RNNoise. Повторите попытку или выберите «Выключен».");
        }
        if (closed) { stopCapture(); return; }
        filter.onprocessorerror = () => {
          filterFailed = true;

          if (!compare && !closed) {
            close();
            capture.current = null;
            setStatus("RNNoise остановился. Повторите запись.");
            setPhase("idle");
          }
        };
      }
      const worklet = new AudioWorkletNode(context, "pcm-capture");
      const silence = context.createGain();
      silence.gain.value = 0;
      silence.connect(context.destination);
      const source = context.createMediaStreamSource(microphone);
      let input: AudioNode = source;
      if (useGate) {
        const gate = new AudioWorkletNode(context, "level-gate", {
          channelCount: 1, channelCountMode: "explicit", outputChannelCount: [1],
          parameterData: { threshold: gateThreshold },
        });
        gateParameter = gate.parameters.get("threshold");
        gate.port.onmessage = ({ data }: MessageEvent<{ rms: number; peak: number; open: boolean }>) => {
          if (closed) return;
          setGateOpen(data.open);
          drawLevel({ rms: data.rms, peak: data.peak });
        };
        source.connect(gate);
        input = gate;
      }
      if (filter && !compare) input.connect(filter).connect(worklet).connect(silence);
      else input.connect(worklet).connect(silence);
      if (filter && compare) {
        const filteredWorklet = new AudioWorkletNode(context, "pcm-capture");
        filteredWorklet.port.onmessage = ({ data }: MessageEvent<ArrayBuffer>) => {
          if (closed || filterFailed || filteredFrames.length >= 400) return;
          filteredFrames.push(new Int16Array(data));

        };
        input.connect(filter).connect(filteredWorklet).connect(silence);
      }
      worklet.port.onmessage = ({ data }: MessageEvent<ArrayBuffer>) => {
        if (closed || frames.length >= 400) return;
        const frame = new Int16Array(data);
        frames.push(frame);

        if (!useGate) drawLevel(levels(frame));
      };
      function drawLevel(level: { rms: number; peak: number }) {
        setMeter(level);
        plot.push(level.rms);
        if (plot.length > 120) plot.shift();
        const target = canvas.current;
        const draw = target?.getContext("2d");
        if (!target || !draw) return;
        draw.clearRect(0, 0, target.width, target.height);
        draw.fillStyle = "#146414";
        plot.forEach((db, index) => {
          const height = Math.max(1, (db + 80) / 80 * target.height);
          draw.fillRect(index * target.width / 120, target.height - height, target.width / 120 - 1, height);
        });
      }
      setPhase("recording");
      timer = window.setTimeout(finish, 20000);
    } catch (error) {
      close();
      if (mounted.current) {
        capture.current = null;
        setStatus(message(error));
        setPhase("idle");
      }
    }

    function finish() {
      if (closed) return;
      const started = performance.now();
      closed = true;
      stopCapture();
      setPhase("processing");
      void analyze(started).finally(() => {


        if (mounted.current) {
          capture.current = null;
          setPhase("idle");
        }
      });
    }

    async function analyze(started: number) {
      if (!frames.length) { setStatus("Запись слишком короткая."); return; }
      const pcm = joinPcm(frames);
      const audio = wav(pcm);
      const filteredAudio = !filterFailed && filteredFrames.length ? wav(joinPcm(filteredFrames)) : undefined;
      const jobs: Promise<Result>[] = [];
      function run(engine: Engine, measure: () => Promise<string | Outcome>, filtered = false) {
        jobs.push(Promise.resolve().then(measure).then(
          outcome => ({ engine, filtered, ...(typeof outcome === "string" ? { text: outcome } : outcome), ms: Math.round(performance.now() - started) }),
          error => ({ engine, filtered, text: message(error) }),
        ));
      }
      if (!enroll && engines.upload) {
        const fields: Record<string, string> = sileroVad ? { silero_vad: "true" } : {};
        run("upload", async () => transcript(await post(apiOrigin, "/api/voice/transcribe/", audio, fields)));
        if (filteredAudio) run("upload", async () => transcript(await post(apiOrigin, "/api/voice/transcribe/", filteredAudio, fields)), true);
      }
      if (compare && !filteredAudio) {
        setStatus("Не удалось записать дорожку RNNoise. В таблице осталась версия без фильтра.");
      }
      if (enroll || engines.camp) run("camp", async () => {
        if (!enroll && !campProfile.current) return "Сначала запишите профиль водителя.";
        const fields: Record<string, string> = { verification_only: "true" };
        if (!enroll) fields.profile = campProfile.current;
        const result = await post(apiOrigin, "/api/voice/driver/", audio, fields);
        if (enroll && result.decision === "enrolled") {
          campProfile.current = result.profile;
          if (mounted.current) setCampReady(true);
        }
        const decisions: Record<string, string> = {
          enrolled: "Профиль записан", matched: "Голос совпал", short: "Слишком мало речи",
          uncertain: "Совпадение не подтверждено", invalid_profile: "Запишите профиль заново",
        };
        return {
          text: (decisions[result.decision] ?? result.decision) +
            (result.speech_overlap ? " · есть признаки нескольких голосов" : ""),
          voice: result.decision === "matched" ? "matched" : result.decision === "uncertain" ? "rejected" : undefined,
        };
      });
      const results = await Promise.all(jobs);
      if (!mounted.current) return;
      const url = URL.createObjectURL(audio);
      urls.current.add(url);
      const filteredUrl = filteredAudio && URL.createObjectURL(filteredAudio);
      if (filteredUrl) urls.current.add(filteredUrl);
      const gateSettings = useGate ? ` · Порог ${minThreshold === maxThreshold
        ? minThreshold : `от ${minThreshold} до ${maxThreshold}`} dBFS` : "";
      setHistory(previous => [{
        url, filteredUrl, compare, label: scenario, profile: enroll, processing: actualSettings + gateSettings,
        ...levels(pcm), seconds: pcm.length / 16000, results,
      }, ...previous]);
    }
  }

  const busy = phase !== "idle";
  const button = "rounded-xl bg-primary px-4 py-2 font-medium text-primary-foreground disabled:opacity-40";
  const profileRun = history.find(run => run.profile);
  const runs = history.filter(run => !run.profile);
  const engines = Object.keys(modes) as Engine[];
  return (
    <main className="mx-auto grid max-w-6xl gap-6 p-5 md:p-10">
      <header>
        <h1 className="text-3xl font-bold">Лаборатория звука</h1>
        <p className="mt-2">Проверьте, кто произнёс команду и как её распознал Groq на одной записи.</p>
      </header>
      <section className="grid gap-3 rounded-2xl border p-4 md:p-5">
        <h2 className="text-xl font-semibold">1. Профиль водителя</h2>
        <p>{campReady
          ? "Профиль готов. CAM++ сравнит голос в каждом тесте с этим образцом."
          : "Для проверки голоса запишите водителя одного, в тишине. Достаточно 5–10 секунд обычной речи. Для сравнения текста можно сразу перейти к тесту."}</p>
        {(!campReady || (busy && enrolling)) && <div className="rounded-xl bg-muted p-3">
          <p className="font-medium">Прочитайте обычным голосом</p>
          <p className="mt-1">Сегодня я выехал на смену чуть раньше. Сейчас еду в центр, потом заберу пассажира возле школы. После поездки сделаю короткий перерыв.</p>
        </div>}
        <div className="text-sm text-muted-foreground">
          <h3 className="font-medium text-foreground">Как это работает</h3>
          <p className="mt-1">CAM++ через sherpa-onnx сравнивает голос в тесте с профилем водителя. Groq переводит ту же запись в текст.</p>
        </div>
        {profileRun && <p role="status">{profileRun.results[0]?.text}</p>}
        {phase === "recording" && enrolling
          ? <button className={`${button} justify-self-start`} onClick={() => capture.current?.finish()}>Сохранить профиль</button>
          : <button className="justify-self-start rounded-xl border px-4 py-2 font-medium disabled:opacity-40"
              disabled={busy} onClick={() => void start(true)}>{campReady ? "Перезаписать профиль" : "Записать профиль"}</button>}
        {enrolling && (status || busy) && <p role="status">{status || (phase === "starting" ? "Включаем микрофон…" :
          phase === "recording" ? "Идёт запись профиля…" : "Проверяем профиль…")}</p>}
      </section>
      <section className="grid gap-3 rounded-2xl border p-4">
        <h2 className="text-xl font-semibold">2. Запишите тест</h2>
        <fieldset disabled={busy} className="grid min-w-0 gap-3">
          <label className="flex flex-wrap items-center gap-2">Сценарий
            <select className="rounded border p-2" value={scenario} onChange={e => setScenario(e.target.value as keyof typeof scenarios)}>
              {Object.keys(scenarios).map(value => <option key={value}>{value}</option>)}
            </select>
          </label>
          <p>{scenarios[scenario]}</p>
          <label className="flex flex-wrap items-center gap-2 font-medium">
            RNNoise
            <select className="rounded border p-2" value={noiseMode} onChange={e => setNoiseMode(e.target.value as typeof noiseMode)}>
              <option value="rnnoise">Включён</option>
              <option value="compare">Сравнить с RNNoise и без него</option>
              <option value="off">Выключен</option>
            </select>
          </label>
          {noiseMode === "compare" && <p className="text-sm">Один дубль, две дорожки. Настройки микрофона общие, RNNoise включён только на второй дорожке.</p>}
        </fieldset>
        <div className="grid gap-2 rounded-xl border p-3">
          <label className="flex items-center gap-2 font-medium">
            <input type="checkbox" checked={gateEnabled} disabled={busy} onChange={e => setGateEnabled(e.target.checked)} />
            Отсекать тихий фон по уровню
          </label>
          <label className="grid gap-1">
            <span>Порог микрофона <strong className="tabular-nums">{gateThreshold} dBFS</strong></span>
            <input type="range" min={-75} max={-18} step={1} value={gateThreshold}
              disabled={!gateEnabled || (busy && (enrolling || phase !== "recording"))}
              onChange={e => {
                const value = Number(e.target.value);
                setGateThreshold(value);
                capture.current?.setThreshold(value);
              }} className="w-full accent-[#146414]"
              aria-valuetext={`${gateThreshold} dBFS`} />
          </label>
          <p className="text-sm text-muted-foreground">Порог можно менять во время теста. Сдвиг вправо отсекает больше тихого звука. Громкие реплики сзади тоже могут пройти порог.</p>
        </div>
        <fieldset disabled={busy} className="grid min-w-0 gap-3">
          <details className="rounded-xl bg-muted p-3">
            <summary className="cursor-pointer font-medium">Движки, обработка микрофона и музыка</summary>
            <div className="mt-3 grid gap-3">
              <div className="flex flex-wrap gap-4">
                {engines.map(key => <label key={key}><input type="checkbox" checked={selected[key]} onChange={e =>
                  setSelected({ ...selected, [key]: e.target.checked })} /> {modes[key]}</label>)}
              </div>
              <label className="flex flex-wrap items-center gap-2">
                <input type="checkbox" checked={sileroVad} disabled={!selected.upload}
                  onChange={e => setSileroVad(e.target.checked)} />
                Silero VAD перед Groq
              </label>
              <p className="text-sm text-muted-foreground">Если Silero не найдёт речь, запись останется в лаборатории, а запрос к Groq будет пропущен.</p>
              <div className="flex flex-wrap gap-4">
                {(Object.keys(formats) as (keyof typeof formats)[]).map(key =>
                  <label key={key}><input type="checkbox" checked={processing[key]} onChange={e =>
                    setProcessing({ ...processing, [key]: e.target.checked })} /> {formats[key]}</label>)}
              </div>
              <label className="grid gap-1">Музыка в этой вкладке <input type="file" accept="audio/*" onChange={e => {
                if (music) { URL.revokeObjectURL(music); urls.current.delete(music); }
                const file = e.target.files?.[0];
                const url = file ? URL.createObjectURL(file) : "";
                if (url) urls.current.add(url);
                setMusic(url);
              }} /></label>
              {music && <audio controls loop src={music} className="max-w-full" />}
            </div>
          </details>
        </fieldset>
        <p className="font-medium">Уровень микрофона за последние 6 секунд</p>
        <div className="relative">
          <canvas ref={canvas} width={720} height={96} className="block w-full rounded bg-muted" aria-label="График уровня микрофона до отсечения" />
          {gateEnabled && !enrolling && <span className="pointer-events-none absolute inset-x-0 border-t-2 border-dashed border-amber-700"
            style={{ bottom: `${(gateThreshold + 80) / 80 * 100}%` }} title={`Порог ${gateThreshold} dBFS`} />}
        </div>
        <p className="tabular-nums">Средний уровень {meter.rms.toFixed(1)} dBFS · Пик {meter.peak.toFixed(1)} dBFS</p>
        {gateEnabled && !enrolling && phase === "recording" && <p className="text-sm font-medium">
          {gateOpen ? "Звук проходит" : "Тихий сигнал · звук приглушается"}
        </p>}
        <div className="flex flex-wrap gap-3">
          {phase === "recording" && !enrolling
            ? <button className={button} onClick={() => capture.current?.finish()}>Остановить и сравнить</button>
            : <button className={button} disabled={busy} onClick={() => void start(false)}>Записать тест</button>}
        </div>
        {!enrolling && (status || busy) && <p role="status">{status || { idle: "", starting: "Включаем микрофон…",
          recording: "Идёт запись, до 20 секунд", processing: "Сравниваем запись…" }[phase]}</p>}
      </section>
      <section className="grid gap-3">
        <h2 className="text-xl font-semibold">3. Сравните результаты</h2>
        <p>Одна строка — один дубль. Время указано от остановки записи до результата движка.</p>
        {runs.length ? <div className="overflow-x-auto rounded-2xl border">
          <table className="w-full min-w-[560px] text-left text-sm">
            <thead className="bg-muted"><tr>
              {["Дубль", "Уровень записи", "Groq", "CAM++"].map(name =>
                <th key={name} scope="col" className="p-3">{name}</th>)}
            </tr></thead>
            <tbody>{runs.map((run, index) => <tr key={run.url} className="border-t align-top">
              <th scope="row" className="p-3 font-medium">
                <div>№{runs.length - index} · {run.label}</div>
                <details className="mt-2 font-normal">
                  <summary className="cursor-pointer">Запись · {run.seconds.toFixed(1)} с</summary>
                  {run.compare && <p className="mt-2 font-medium">Без RNNoise</p>}
                  <audio controls src={run.url} className="mt-2 w-44" />
                  <a className="underline" href={run.url} download="voice-lab.wav">Скачать WAV</a>
                  {run.filteredUrl && <>
                    <p className="mt-2 font-medium">С RNNoise</p>
                    <audio controls src={run.filteredUrl} className="mt-2 w-44" />
                    <a className="underline" href={run.filteredUrl} download="voice-lab-rnnoise.wav">Скачать WAV с RNNoise</a>
                  </>}
                  <p className="mt-2">{run.processing}</p>
                </details>
              </th>
              <td className="p-3 tabular-nums whitespace-nowrap">
                <div>{run.rms.toFixed(1)} dBFS</div><div>Пик {run.peak.toFixed(1)}</div>
              </td>
              {engines.map(engine => {
                const results = run.results.filter(item => item.engine === engine);
                return <td key={engine} className="p-3">
                  {results.length ? results.map(result => <div key={String(result.filtered)} className="mb-3 last:mb-0">
                    {run.compare && engine !== "camp" && <p className="mb-1 font-medium">{result.filtered ? "С RNNoise" : "Без RNNoise"}</p>}
                    {result.voice && <span className={`mb-1 inline-block rounded-full px-2 py-0.5 font-medium ${result.voice === "matched"
                      ? "bg-green-100 text-green-900" : "bg-amber-100 text-amber-950"}`}>
                      {result.voice === "matched" ? "Водитель подтверждён" : "Водитель не подтверждён"}
                    </span>}
                    <p>{result.text}</p>
                    {result.ms !== undefined && <p className="mt-1 tabular-nums text-muted-foreground">{result.ms} мс</p>}
                  </div>) : "—"}
                </td>;
              })}
            </tr>)}</tbody>
          </table>
        </div> : <p className="rounded-2xl border p-4">Запишите первый тест, чтобы увидеть сравнение.</p>}
      </section>
    </main>
  );
}
