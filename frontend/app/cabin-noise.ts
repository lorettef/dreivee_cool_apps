export function addressedCommand(transcript: string): string | undefined {
  const address = /^(?:привет[\s,!.—:-]+)?драйви(?=$|[\s\p{P}])[\s,!.?…:—–-]*/iu;
  const words = transcript.trim();
  const match = address.exec(words);
  if (!match) return;
  const command = words.slice(match[0].length).trim();
  return /[\p{L}\p{N}]/u.test(command) ? command : undefined;
}

export function repeatsPlayback(transcript: string, playback: string) {
  const words = (text: string) => text.toLowerCase().replaceAll("ё", "е").match(/[\p{L}\p{N}]+/gu)?.join(" ") ?? "";
  const heard = words(transcript);
  return Boolean(heard && (" " + words(playback) + " ").includes(" " + heard + " "));
}

// Use the quieter fifth of the last second to estimate background between syllables.
// The recorder still buffers the beginning of the phrase while onset is being checked.
export function createCabinSpeechGate() {
  const levels: number[] = [];
  let next = 0;
  return (db: number, speaking: boolean, threshold = -42) => {
    levels[next] = db;
    next = (next + 1) % 50;
    const sorted = levels.slice().sort((a, b) => a - b);
    const background = sorted[Math.floor((sorted.length - 1) * 0.2)];
    return db > Math.max(threshold, background + (speaking ? 5 : 9));
  };
}
