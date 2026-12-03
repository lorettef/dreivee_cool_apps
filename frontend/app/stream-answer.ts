import type { AnswerVoiceTranscriptMutationRequest, VoiceAnswerResponse } from "@/shared/api/generated/types";

export class VoiceConnectionLost extends Error {}

export async function streamAnswer(origin: string, request: AnswerVoiceTranscriptMutationRequest,
  onSpeech: (text: string) => void, onWorking?: () => void, canRetry = () => true): Promise<VoiceAnswerResponse> {
  for (let attempt = 0; ; attempt++) {
    try {
      return await readAnswer(origin, request, onSpeech, onWorking);
    } catch (error) {
      const connectionLost = error instanceof VoiceConnectionLost || error instanceof TypeError ||
        error instanceof DOMException && error.name === "TimeoutError";
      if (!connectionLost) throw error;
      if (attempt > 0 || !request.demo || !canRetry()) throw new VoiceConnectionLost();
      await new Promise(resolve => setTimeout(resolve, 500));
      if (!canRetry()) throw new VoiceConnectionLost();
    }
  }
}

async function readAnswer(origin: string, request: AnswerVoiceTranscriptMutationRequest,
  onSpeech: (text: string) => void, onWorking?: () => void): Promise<VoiceAnswerResponse> {
  const response = await fetch(origin + "/api/voice/answer/", {
    method: "POST", credentials: "include",
    headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream" },
    body: JSON.stringify(request),
    signal: typeof AbortSignal.timeout === "function" ? AbortSignal.timeout(15000) : undefined,
  });
  if ([502, 503, 504].includes(response.status)) throw new VoiceConnectionLost();
  if (!response.ok) throw new Error("Answer request failed");
  if (!response.headers.get("Content-Type")?.includes("text/event-stream")) return response.json();
  if (!response.body) throw new VoiceConnectionLost("Empty answer stream");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) throw new VoiceConnectionLost("Stream closed before final answer");
      buffer += value;
      let boundary;
      while ((boundary = /\r?\n\r?\n/.exec(buffer))) {
        const lines = buffer.slice(0, boundary.index).split(/\r?\n/);
        buffer = buffer.slice(boundary.index + boundary[0].length);
        const event = lines.find(line => line.startsWith("event:"))?.slice(6).trim();
        const data = lines.filter(line => line.startsWith("data:")).map(line => line.slice(5)).join("\n");
        if (event === "answer") return JSON.parse(data);
        if (event === "speech") onSpeech(JSON.parse(data).text);
        if (event === "working") onWorking?.();
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
