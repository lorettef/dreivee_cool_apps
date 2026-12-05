import { createLogEntry } from "./demo-log";
import type { CaptureTiming } from "./use-voice-input";

type Outcome = "playing" | "stt_error" | "answer_error" | "audio_error" | "audio_blocked" | "cancelled";
type CancelReason = "session_changed" | "playback_echo" | "empty_transcript" | "transcript_artifact" |
  "speaker_unverified" | "wake_word_required" | "answer_pending";

export function startVoiceTiming(apiOrigin: string, speechEnd: number, endSource: "vad" | "manual",
  upload = performance.now(), epochOffset = performance.timeOrigin, capture?: CaptureTiming) {
  const requestId = crypto.randomUUID();
  const log = createLogEntry(requestId, endSource === "vad" ? epochOffset + speechEnd : undefined, undefined, epochOffset);
  let transcript: number | undefined;
  let provider: number | undefined;
  let answer: number | undefined;
  let cue: number | undefined;
  let done = false;
  return {
    requestId,
    log,
    recognized(providerMs: number, received = performance.now()) {
      transcript = received;
      provider = Math.round(providerMs);
    },
    answerReady() { answer ??= performance.now(); },
    cueStarted() { cue ??= performance.now(); },
    cancel(reason: CancelReason) {
      this.finish("cancelled", undefined, undefined, performance.now(), reason);
    },
    finish(outcome: Outcome, audioSource?: "clip" | "tts", httpStatus?: number, end = performance.now(), cancelReason?: CancelReason) {
      if (done) return;
      done = true;
      const record = {
        request_id: requestId, outcome, end_source: endSource, http_status: httpStatus, cancel_reason: cancelReason,
        speech_end_at: endSource === "vad" ? new Date(epochOffset + speechEnd).toISOString() : null,
        manual_send_at: endSource === "manual" ? new Date(epochOffset + speechEnd).toISOString() : undefined,
        capture_ms: Math.round(upload - speechEnd),
        ...capture,
        stt_ms: transcript === undefined ? undefined : Math.round(transcript - upload),
        provider_stt_ms: provider,
        answer_ms: answer === undefined || transcript === undefined ? undefined : Math.round(answer - transcript),
        audio_start_ms: outcome === "playing" && answer !== undefined ? Math.round(end - answer) : undefined,
        cue_start_ms: cue === undefined ? undefined : Math.round(cue - speechEnd),
        audio_source: audioSource,
        elapsed_ms: Math.round(end - speechEnd),
      };
      console.info("voice_timing", record);
      log.timing(record);
      void fetch(apiOrigin + "/api/voice/timing/", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(record), keepalive: true,
      }).catch(() => {});
    },
  };
}

export type VoiceTiming = ReturnType<typeof startVoiceTiming>;
