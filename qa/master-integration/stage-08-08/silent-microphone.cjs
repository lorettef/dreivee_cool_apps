async function installSilentMicrophone(page) {
  await page.addInitScript(() => {
    navigator.mediaDevices.getUserMedia = async constraints => {
      if (constraints.audio?.channelCount === 1) throw new DOMException("Wake test is separate", "NotAllowedError");
      const context = window.qaSilentContext ??= new AudioContext();
      await context.resume();
      const tone = context.createOscillator(), silence = context.createGain();
      const output = context.createMediaStreamDestination();
      silence.gain.value = 0;
      tone.connect(silence).connect(output);
      tone.start();
      return output.stream;
    };
  });
}
module.exports = { installSilentMicrophone };
