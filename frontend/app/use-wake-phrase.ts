"use client";

import { useEffect, useEffectEvent, useRef, useState } from "react";

const tokenEndpoint = "/api/voice/wake-token/";
const localOrigins = new Set(["http://localhost", "http://localhost:3000"]);

async function detect(frames: Int16Array[], signal: AbortSignal, csrfToken: string | null) {
  const response = await fetch(tokenEndpoint, {
    method: "POST", cache: "no-store", signal,
    headers: csrfToken ? { "X-CSRFToken": csrfToken } : undefined,
  });
  if (!response.ok) throw new Error("Wake token unavailable");
  const { ws_url, token } = await response.json();
  signal.throwIfAborted();
  return new Promise<boolean>((resolve, reject) => {
    const socket = new WebSocket(ws_url);
    const segment_id = crypto.randomUUID();
    const send = (type: string) => socket.send(JSON.stringify({ type, segment_id }));
    const cleanup = () => {
      window.clearTimeout(timer);
      signal.removeEventListener("abort", fail);
      socket.close();
    };
    const fail = () => {
      cleanup();
      reject(new Error("Wake connection unavailable"));
    };
    const timer = window.setTimeout(fail, 7000);
    let sent = false;
    signal.addEventListener("abort", fail, { once: true });
    socket.onopen = () => socket.send(JSON.stringify({ type: "auth", token }));
    socket.onclose = fail;
    socket.onerror = fail;
    socket.onmessage = ({ data }) => {
      try {
        const reply = JSON.parse(data);
        if (reply.type === "ready" && !sent) {
          sent = true;
          send("speech.start");
          for (let i = 0; i < frames.length; i += 5) {
            const batch = frames.slice(i, i + 5);
            const pcm = new DataView(new ArrayBuffer(batch.length * 640));
            batch.forEach((frame, block) => frame.forEach((sample, j) => pcm.setInt16(block * 640 + j * 2, sample, true)));
            socket.send(pcm);
          }
          send("speech.end");
        } else if (reply.segment_id === segment_id && sent &&
          (reply.type === "wake.detected" || reply.type === "wake.not_detected")) {
          cleanup();
          resolve(reply.type === "wake.detected");
        } else {
          fail();
        }
      } catch {
        fail();
      }
    };
  });
}

export function useWakePhrase(blocked: boolean, onWake: () => void, initiallyEnabled = true) {
  const [status, setStatus] = useState<"off" | "starting" | "listening" | "error">("off");
  const [available, setAvailable] = useState(false);
  const [enabled, setEnabled] = useState(initiallyEnabled);
  const release = useRef<(() => void) | null>(null);
  const csrfToken = useRef<string | null>(null);
  const wake = useRef(onWake);
  useEffect(() => { wake.current = onWake; }, [onWake]);
  const resume = useEffectEvent(() => {
    if (available && enabled && !document.hidden && !release.current) void start();
  });

  function stop() {
    release.current?.();
    setStatus("off");
  }

  useEffect(() => {
    const local = localOrigins.has(location.origin);
    const request = new AbortController();
    setAvailable(local);
    if (["https://drive-assist.ru", "https://prod2.drive-assist.ru"].includes(location.origin)) {
      void fetch(tokenEndpoint, { cache: "no-store", signal: request.signal })
        .then(response => response.ok ? response.json() : null)
        .then(config => {
          if (!request.signal.aborted && typeof config?.csrf_token === "string") {
            csrfToken.current = config.csrf_token;
            setAvailable(true);
          }
        })
        .catch(() => undefined);
    }
    const onVisibility = () => {
      if (document.hidden) stop();
      else resume();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      request.abort();
      release.current?.();
    };
  }, []);

  useEffect(() => {
    if (blocked) stop();
    else resume();
  }, [available, blocked]);

  async function toggle() {
    if (enabled && status !== "error") {
      setEnabled(false);
      stop();
      return;
    }
    setEnabled(true);
    await start();
  }

  async function start() {
    if (blocked || (!localOrigins.has(location.origin) && !csrfToken.current)) return;
    const controller = new AbortController();
    let context: AudioContext | undefined;
    let stream: MediaStream | undefined;
    let capture: AudioWorkletNode | undefined;
    let resumeTimer: number | undefined;
    const close = () => {
      controller.abort();
      release.current = null;
      window.clearTimeout(resumeTimer);
      capture?.disconnect();
      capture?.port.close();
      stream?.getTracks().forEach(track => track.stop());
      if (context) void context.close().catch(() => undefined);
    };
    release.current = close;
    setStatus("starting");
    try {
      context = new AudioContext({ sampleRate: 16000 });
      // Start resume during a click when one exists, but allow the browser to ask
      // for microphone access before waiting on its autoplay policy.
      const resumed = context.resume().then(() => true, () => false);
      stream = await navigator.mediaDevices.getUserMedia({ audio: {
        channelCount: 1, echoCancellation: true, noiseSuppression: true,
      } });
      if (controller.signal.aborted) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      if (!await Promise.race([
        resumed,
        new Promise<false>(resolve => { resumeTimer = window.setTimeout(() => resolve(false), 1500); }),
      ])) throw new Error("Audio context is suspended");
      window.clearTimeout(resumeTimer);
      controller.signal.throwIfAborted();
      const onError = () => {
        if (!controller.signal.aborted) {
          close();
          setStatus("error");
        }
      };
      stream.getAudioTracks().forEach(track => track.addEventListener("ended", onError, { once: true }));
      await context.audioWorklet.addModule("/voice/wake-capture.js");
      controller.signal.throwIfAborted();
      capture = new AudioWorkletNode(context, "wake-capture");
      const silentOutput = context.createGain();
      silentOutput.gain.value = 0;
      context.createMediaStreamSource(stream).connect(capture).connect(silentOutput).connect(context.destination);
      let preRoll: Int16Array[] = [];
      let speech: Int16Array[] = [];
      let consecutive = 0;
      let silence = 0;
      let pending = false;
      capture.port.onmessage = ({ data: frame }: MessageEvent<Int16Array>) => {
        if (pending || controller.signal.aborted) return;
        const loud = Math.sqrt(frame.reduce((sum, value) => sum + value * value, 0) / frame.length) > 400;
        if (!speech.length) {
          preRoll.push(frame);
          if (preRoll.length > 15) preRoll.shift();
          consecutive = loud ? consecutive + 1 : 0;
          if (consecutive >= 3) {
            speech = preRoll;
            preRoll = [];
            silence = 0;
          }
          return;
        }
        speech.push(frame);
        silence = loud ? 0 : silence + 1;
        if (silence < 22 && speech.length < 200) return;
        const segment = speech;
        speech = [];
        consecutive = 0;
        if (segment.length < 30) return;
        pending = true;
        const deadline = AbortSignal.any([controller.signal, AbortSignal.timeout(9000)]);
        void detect(segment, deadline, csrfToken.current).then(found => {
          if (found && !controller.signal.aborted) {
            close();
            setStatus("off");
            wake.current();
          }
        }).catch(onError).finally(() => { pending = false; });
      };
      setStatus("listening");
    } catch {
      if (!controller.signal.aborted) {
        close();
        setStatus("error");
      }
    }
  }

  return { available, enabled, status, toggle };
}
