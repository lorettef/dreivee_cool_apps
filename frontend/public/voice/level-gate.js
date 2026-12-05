// A short RMS envelope avoids opening on a single click. Hold and release
// briefly keep trailing syllables audible when speech drops below the threshold.
class LevelGate extends AudioWorkletProcessor {
  static get parameterDescriptors() {
    return [{ name: "threshold", defaultValue: -46, minValue: -75, maxValue: -18, automationRate: "k-rate" }];
  }

  constructor({ processorOptions } = {}) {
    super();
    this.measure = processorOptions?.meter !== false;
    this.envelopeAlpha = 1 - Math.exp(-1 / (sampleRate * 0.012));
    this.attack = 1 - Math.exp(-1 / (sampleRate * 0.003));
    this.release = 1 - Math.exp(-1 / (sampleRate * 0.035));
    this.holdSamples = Math.round(sampleRate * 0.14);
    this.meterSamples = Math.round(sampleRate * 0.05);
    this.envelope = 0;
    this.gain = 0;
    this.hold = 0;
    this.count = 0;
    this.sum = 0;
    this.peak = 0;
  }

  process(inputs, outputs, parameters) {
    const input = inputs[0]?.[0];
    const output = outputs[0]?.[0];
    if (!input || !output) return true;
    const thresholdPower = 10 ** (parameters.threshold[0] / 10);
    for (let index = 0; index < input.length; index++) {
      const sample = input[index];
      const power = sample * sample;
      this.envelope += (power - this.envelope) * this.envelopeAlpha;
      if (this.envelope >= thresholdPower) this.hold = this.holdSamples;
      else if (this.hold) this.hold--;
      const open = this.hold > 0;
      this.gain += (Number(open) - this.gain) * (open ? this.attack : this.release);
      output[index] = sample * this.gain;

      if (!this.measure) continue;
      this.sum += power;
      this.peak = Math.max(this.peak, Math.abs(sample));
      if (++this.count === this.meterSamples) {
        this.port.postMessage({
          rms: 10 * Math.log10(Math.max(1e-8, this.sum / this.count)),
          peak: 20 * Math.log10(Math.max(1e-4, this.peak)),
          open,
        });
        this.count = 0;
        this.sum = 0;
        this.peak = 0;
      }
    }
    return true;
  }
}

registerProcessor("level-gate", LevelGate);
