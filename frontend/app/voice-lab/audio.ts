export function joinPcm(frames: Int16Array[]) {
  const samples = new Int16Array(frames.reduce((length, frame) => length + frame.length, 0));
  let offset = 0;
  for (const frame of frames) {
    samples.set(frame, offset);
    offset += frame.length;
  }
  return samples;
}

export function levels(samples: Int16Array) {
  let sum = 0;
  let peak = 0;
  for (const sample of samples) {
    sum += sample * sample;
    peak = Math.max(peak, Math.abs(sample));
  }
  const db = (value: number) => 20 * Math.log10(Math.max(0.0001, value / 32768));
  return { rms: db(Math.sqrt(sum / samples.length)), peak: db(peak) };
}

export function wav(samples: Int16Array) {
  const header = new ArrayBuffer(44);
  const view = new DataView(header);
  view.setUint32(0, 0x52494646);
  view.setUint32(4, 36 + samples.byteLength, true);
  view.setUint32(8, 0x57415645);
  view.setUint32(12, 0x666d7420);
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, 16000, true);
  view.setUint32(28, 32000, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  view.setUint32(36, 0x64617461);
  view.setUint32(40, samples.byteLength, true);
  return new Blob([header, new Uint8Array(samples.buffer, samples.byteOffset, samples.byteLength).slice()], { type: "audio/wav" });
}
