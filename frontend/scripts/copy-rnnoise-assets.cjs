const { copyFileSync, mkdirSync } = require("node:fs");
const { join } = require("node:path");

const destination = join(__dirname, "../public/voice/rnnoise");
mkdirSync(destination, { recursive: true });

for (const name of ["rnnoiseWorklet.js", "rnnoise.wasm", "rnnoise_simd.wasm"]) {
  copyFileSync(require.resolve(`@sapphi-red/web-noise-suppressor/${name}`), join(destination, name));
}
