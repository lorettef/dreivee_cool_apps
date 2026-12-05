export async function createRnnoiseNode(context: AudioContext) {
  if (context.sampleRate !== 48000) throw new Error("RNNoise требует аудиоконтекст 48 кГц.");
  const { loadRnnoise, RnnoiseWorkletNode } = await import("@sapphi-red/web-noise-suppressor");
  const [wasmBinary] = await Promise.all([
    loadRnnoise({ url: "/voice/rnnoise/rnnoise.wasm", simdUrl: "/voice/rnnoise/rnnoise_simd.wasm" }),
    context.audioWorklet.addModule("/voice/rnnoise/rnnoiseWorklet.js"),
  ]);
  return new RnnoiseWorkletNode(context, { wasmBinary, maxChannels: 1 });
}
