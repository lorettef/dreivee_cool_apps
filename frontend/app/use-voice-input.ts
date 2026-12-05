"use client";

import { type RefObject, useEffect, useEffectEvent, useRef, useState } from "react";
import type { VoiceTranscript } from "@/shared/api/generated/types";
import { createEarlyTranscription, earlyPauseMs } from "./early-transcription";
import { endsConversation } from "./conversation-end";
import { withWebmDuration } from "./webm-duration";
import { createCabinSpeechGate } from "./cabin-noise";
import { drawMicrophoneLevel } from "./microphone-settings";
import { createRnnoiseNode } from "./rnnoise";

const formats = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg;codecs=opus"];
const vadPollMs = 20;
const speechOnsetMs = 80;
type EarlyResult = { reply: VoiceTranscript; upload: number; received: number; filePrepareMs: number };
type Interruption = { text: string; done?: Promise<void> };
export type CaptureTiming = { silence_ms: number; recorder_ms: number; file_prepare_ms: number; early_stt: boolean };

export function useVoiceInput(enabled: boolean, waiting: boolean, workspaceRef: RefObject<HTMLDivElement | null>,
  onAudio: (audio: File, speechEnd: number, source: "vad" | "manual", sentManually: boolean,
    early: EarlyResult | undefined, interruption: Interruption | undefined, capture: CaptureTiming) => void,
  onFailure: (message: string) => void,
  onEarlyAudio: (audio: File, signal: AbortSignal) => Promise<VoiceTranscript>,
  sharedAudioContext: RefObject<AudioContext | null>, microphone: {
    threshold: number; preview: boolean; calibrating: boolean; meter: RefObject<HTMLCanvasElement | null>;
  },
  playingText: RefObject<string>, onInterrupt: () => Promise<void> | undefined, onSpeechStart: () => void) {
  const [capture, setCapture] = useState<{ microphone: MediaStream; audio: MediaStream } | null>(null);
  const [previewAboveThreshold, setPreviewAboveThreshold] = useState(false);
  const calibrating = microphone.calibrating;
  const gateParameter = useRef<AudioParam | null>(null);
  const threshold = useEffectEvent(() => microphone.threshold);
  const meterCanvas = microphone.meter;
  const deviceEnabled = enabled || microphone.preview;
  const [manual, setManual] = useState(false);
  const [recording, setRecording] = useState(false);
  const [recordingCycle, setRecordingCycle] = useState(0);
  const [visible, setVisible] = useState(true);
  const finish = useRef<(() => void) | null>(null);
  const capturingSpeech = useRef(false);
  const fail = useEffectEvent(onFailure);
  const submit = useEffectEvent(onAudio);
  const requestEarly = useEffectEvent(onEarlyAudio);
  const interrupt = useEffectEvent(onInterrupt);
  const startUtterance = useEffectEvent(onSpeechStart);
  const [interrupting, setInterrupting] = useState(false);
  const suspended = waiting && !interrupting;

  useEffect(() => {
    if (gateParameter.current) gateParameter.current.value = microphone.threshold;
  }, [microphone.threshold]);

  useEffect(() => {
    const update = () => setVisible(!document.hidden);
    update();
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);

  // Own the device for the session. Each utterance gets a recorder on the same track.
  useEffect(() => {
    if (!deviceEnabled || !visible || document.hidden) return;
    let closed = false;
    let acquired: MediaStream | undefined;
    let context: AudioContext | undefined;
    let filter: Awaited<ReturnType<typeof createRnnoiseNode>> | undefined;
    let gate: AudioWorkletNode | undefined;
    let output: MediaStreamAudioDestinationNode | undefined;
    let meterTimer: number | undefined;
    let resumeTimer: number | undefined;
    const disconnected = () => fail("Микрофон отключён. Подключите его и включите запись.");
    let retryTimer: number | undefined;
    function releaseProcessing() {
      gateParameter.current = null;
      gate?.disconnect();
      filter?.disconnect();
      filter?.destroy();
      filter = undefined;
      output?.stream.getTracks().forEach(track => track.stop());
      output = undefined;
    }
    async function processMicrophone(microphoneStream: MediaStream) {
      try {
        context = new AudioContext({ sampleRate: 48000 });
        const audioContext = context;
        await Promise.race([audioContext.resume(), new Promise<void>((_, reject) => {
          resumeTimer = window.setTimeout(() => reject(new Error("Microphone audio context is suspended")), 1000);
        })]);
        if (closed) return;
        const source = audioContext.createMediaStreamSource(microphoneStream);
        const analyser = audioContext.createAnalyser();
        analyser.fftSize = 1024;
        const samples = new Float32Array(analyser.fftSize);
        const levels: number[] = [];
        source.connect(analyser);
        meterTimer = window.setInterval(() => {
          const canvas = meterCanvas.current;
          if (!canvas) return;
          analyser.getFloatTimeDomainData(samples);
          const db = signalLevel(samples);
          setPreviewAboveThreshold(db > threshold());
          levels.push(db);
          if (levels.length > 120) levels.shift();
          drawMicrophoneLevel(canvas, levels);
        }, 50);

        await audioContext.audioWorklet.addModule("/voice/level-gate.js");
        if (closed) return;
        gate = new AudioWorkletNode(audioContext, "level-gate", {
          channelCount: 1, channelCountMode: "explicit", outputChannelCount: [1],
          parameterData: { threshold: threshold() },
          processorOptions: { meter: false },
        });
        gateParameter.current = gate.parameters.get("threshold") ?? null;
        source.connect(gate);
        try {
          const node = await createRnnoiseNode(audioContext);
          if (closed) { node.destroy(); return; }
          filter = node;
        } catch {
          if (closed) return;
        }
        output = audioContext.createMediaStreamDestination();
        output.channelCount = 1;
        if (filter) {
          gate.connect(filter).connect(output);
          filter.onprocessorerror = () => {
            filter?.disconnect();
            filter?.destroy();
            filter = undefined;
            if (!closed && gate && output) gate.connect(output);
          };
        } else gate.connect(output);
      } catch {
        if (!closed) releaseProcessing();
      } finally {
        window.clearTimeout(resumeTimer);
      }
      if (!closed) setCapture({ microphone: microphoneStream, audio: output?.stream ?? microphoneStream });
    }
    async function connect(retried = false) {
      if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
        fail("Запись недоступна. Откройте демо по HTTPS или используйте текст.");
        return;
      }
      try {
        acquired = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
        if (closed) {
          acquired.getTracks().forEach(track => track.stop());
          return;
        }
        acquired.getAudioTracks().forEach(track => track.addEventListener("ended", disconnected));
        await processMicrophone(acquired);
      } catch (error) {
        if (closed) return;
        if (!retried && error instanceof DOMException && error.name === "NotReadableError") {
          retryTimer = window.setTimeout(() => { void connect(true); }, 250);
          return;
        }
        fail("Проверьте доступ к микрофону и включите его ещё раз.");
      }
    }
    // Avoid opening the device twice during React's development mount check.
    const timer = window.setTimeout(connect, 0);
    return () => {
      closed = true;
      window.clearTimeout(timer);
      window.clearTimeout(retryTimer);
      window.clearTimeout(resumeTimer);
      window.clearInterval(meterTimer);
      releaseProcessing();
      acquired?.getTracks().forEach(track => {
        track.removeEventListener("ended", disconnected);
        track.stop();
      });
      if (context && context.state !== "closed") void context.close().catch(() => {});
      setCapture(null);
    };
  }, [deviceEnabled, visible, meterCanvas]);

  useEffect(() => {
    if (!enabled || !visible || !capture?.audio.active || suspended) return;
    const mimeType = formats.find(format => MediaRecorder.isTypeSupported(format));
    if (!mimeType) {
      fail("Браузер не поддерживает формат записи. Попробуйте другой браузер.");
      return;
    }
    const workspace = workspaceRef.current;
    let recorder: MediaRecorder;
    let chunks: Blob[] = [];
    let hasSpeech = false;
    let interruption: Interruption | undefined;
    let loudSince: number | undefined;
    let lastVoice = 0;
    let manualEnd: number | undefined;
    let stopRequestedAt = 0;
    let started = performance.now();
    const manualQA = new URLSearchParams(location.search).get("qa_manual_voice") === "1";
    const earlyDelay = calibrating || manualQA ? undefined : earlyPauseMs(mimeType, window.location.search);
    const early = createEarlyTranscription<EarlyResult>();
    let requestedEarly = false;
    let flushAt: number | undefined;
    let disposed = false;
    const extension = mimeType.includes("mp4") ? "m4a" : mimeType.includes("ogg") ? "ogg" : "webm";
    const recording = () => new File(chunks, `recording.${extension}`, { type: mimeType });
    const isComplete = ({ reply }: EarlyResult) => reply.fast_end === true || endsConversation(reply.transcript);
    const stopRecorder = () => {
      stopRequestedAt = performance.now();
      recorder.stop();
    };
    try {
      recorder = new MediaRecorder(capture.audio, { mimeType });
      recorder.ondataavailable = event => {
        if (event.data.size) chunks.push(event.data);
        if (flushAt === undefined) return;
        const send = flushAt === lastVoice && recorder.state === "recording" && event.data.size > 0;
        flushAt = undefined;
        if (send) {
          const audio = recording();
          const duration = performance.now() - started;
          early.start(async signal => {
            const prepareAt = performance.now();
            const uploadable = await withWebmDuration(audio, duration);
            signal.throwIfAborted();
            const upload = performance.now();
            const reply = await requestEarly(uploadable, signal);
            return { reply, upload, received: performance.now(), filePrepareMs: Math.round(upload - prepareAt) };
          });
        }
      };
      recorder.onstop = async () => {
        setRecording(false);
        if (hasSpeech) {
          const audio = recording();
          if (audio.size) {
            const readyAt = performance.now();
            const earlyResult = early.takeReady(isComplete);
            const uploadable = earlyResult ? audio : await withWebmDuration(audio, readyAt - started);
            if (!disposed) {
              const speechEnd = lastVoice || manualEnd || started;
              submit(uploadable, speechEnd, lastVoice ? "vad" : "manual", manualEnd !== undefined, earlyResult, interruption, {
                silence_ms: Math.round(Math.max(0, stopRequestedAt - speechEnd)),
                recorder_ms: Math.round(readyAt - stopRequestedAt),
                file_prepare_ms: earlyResult?.filePrepareMs ?? Math.round(performance.now() - readyAt),
                early_stt: Boolean(earlyResult),
              });
              setInterrupting(false);
            }
          }
          else fail("Запись пуста. Включите микрофон и попробуйте ещё раз.");
        } else {
          // Bound silent buffers without releasing the device or posting silence.
          chunks = [];
          loudSince = undefined;
          lastVoice = 0;
          capturingSpeech.current = false;
          started = performance.now();
          recorder.start();
          setRecording(recorder.state === "recording");
        }
      };
      recorder.onerror = () => fail("Запись прервалась. Включите микрофон ещё раз.");
      recorder.start();
      setRecording(recorder.state === "recording");
    } catch {
      fail("Не удалось начать запись. Проверьте микрофон.");
      return;
    }
    finish.current = () => {
      if (recorder.state !== "recording") return;
      if (!hasSpeech) startUtterance();
      hasSpeech = true;
      manualEnd = performance.now();
      early.cancel();
      stopRecorder();
    };
    let context: AudioContext | undefined;
    let source: MediaStreamAudioSourceNode | undefined;
    let analyser: AnalyserNode | undefined;
    let onAudioState: (() => void) | undefined;
    let timer: number | undefined;
    setManual(true);
    try {
      const audioContext = sharedAudioContext?.current ?? new AudioContext();
      context = audioContext;
      const meter = audioContext.createAnalyser();
      analyser = meter;
      meter.fftSize = 1024;
      source = audioContext.createMediaStreamSource(capture.microphone);
      source.connect(meter);
      const samples = new Float32Array(meter.fftSize);
      const updateDetection = () => setManual(manualQA || audioContext.state !== "running");
      onAudioState = updateDetection;
      audioContext.addEventListener("statechange", updateDetection);
      updateDetection();
      void audioContext.resume().catch(() => {});
      let lastMeterPaint = 0;
      const aboveBackground = createCabinSpeechGate();
      timer = window.setInterval(() => {
        if (recorder.state !== "recording" || audioContext.state !== "running") return;
        meter.getFloatTimeDomainData(samples);
        const db = signalLevel(samples);
        const now = performance.now();
        if (now - lastMeterPaint >= 80) {
          workspace?.style.setProperty("--voice-level", String(Math.min(1, Math.max(0, (db + 60) / 54))));
          lastMeterPaint = now;
        }
        const playback = calibrating ? "" : playingText.current;
        const levelThreshold = threshold();
        const exceedsBackground = aboveBackground(db, hasSpeech, levelThreshold);
        const loud = playback ? exceedsBackground : db > levelThreshold;
        loudSince = loud ? loudSince ?? now : undefined;
        capturingSpeech.current = hasSpeech || loudSince !== undefined;
        if (loudSince !== undefined && (hasSpeech || now - loudSince >= (playback ? 160 : speechOnsetMs))) {
          if (!hasSpeech) startUtterance();
          if (playback && !interruption) {
            setInterrupting(true);
            interruption = { text: playback, done: interrupt() };
          }
          hasSpeech = true;
          lastVoice = now;
          if (requestedEarly) {
            early.cancel();
            requestedEarly = false;
          }
        }
        if (manualQA) {
          if (now - started >= 15_000) {
            hasSpeech = false;
            recorder.stop();
          }
          return;
        }
        const silence = now - lastVoice;
        if (hasSpeech ? silence >= early.silenceMs(isComplete) ||
          now - started >= 45000 : now - started >= 30000) {
          stopRecorder();
        } else if (earlyDelay !== undefined && hasSpeech && !requestedEarly && flushAt === undefined && silence >= earlyDelay) {
          requestedEarly = true;
          flushAt = lastVoice;
          recorder.requestData();
        }
      }, vadPollMs);
    } catch {
      // The explicit send action remains available without Web Audio.
    }
    return () => {
      disposed = true;
      setInterrupting(false);
      setRecording(false);
      recorder.onstop = null;
      early.cancel();
      recorder.onerror = null;
      if (recorder.state !== "inactive") recorder.stop();
      finish.current = null;
      capturingSpeech.current = false;
      window.clearInterval(timer);
      workspace?.style.removeProperty("--voice-level");
      source?.disconnect();
      analyser?.disconnect();
      if (context) {
        if (onAudioState) context.removeEventListener("statechange", onAudioState);
        if (context !== sharedAudioContext?.current) void context.close().catch(() => {});
      }
    };
  }, [enabled, visible, capture, suspended, workspaceRef, sharedAudioContext, recordingCycle, playingText, calibrating]);

  const ready = recording && enabled && !waiting && visible && Boolean(capture?.audio.active);
  return { connected: Boolean(capture?.audio.active), ready, capturingSpeech, previewAboveThreshold, manual: manual && ready,
    listenAgain: () => setRecordingCycle(cycle => cycle + 1), finishPhrase: () => finish.current?.() };
}

function signalLevel(samples: Float32Array) {
  let energy = 0;
  for (const sample of samples) energy += sample * sample;
  return 10 * Math.log10(Math.max(energy / samples.length, 1e-8));
}
