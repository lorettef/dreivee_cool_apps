// Average input samples into 16 kHz mono PCM, preserving fractional sample
// boundaries between render quanta (including 44.1 kHz devices).
class PcmCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.remaining = this.ratio;
    this.sum = 0;
    this.frame = new Int16Array(800);
    this.index = 0;
  }

  process(inputs) {
    const samples = inputs[0]?.[0];
    if (!samples) return true;
    for (const sample of samples) {
      let weight = 1;
      while (weight > 1e-8) {
        const used = Math.min(this.remaining, weight);
        this.sum += sample * used;
        weight -= used;
        this.remaining -= used;
        if (this.remaining < 1e-8) {
          this.frame[this.index++] = Math.round(Math.max(-1, Math.min(1, this.sum / this.ratio)) * 32767);
          this.remaining = this.ratio;
          this.sum = 0;
          if (this.index === this.frame.length) {
            this.port.postMessage(this.frame.buffer, [this.frame.buffer]);
            this.frame = new Int16Array(800);
            this.index = 0;
          }
        }
      }
    }
    return true;
  }
}

registerProcessor("pcm-capture", PcmCapture);
