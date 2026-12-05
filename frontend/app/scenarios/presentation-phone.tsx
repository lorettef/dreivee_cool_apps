"use client";

import { VoiceRecorder } from "../voice-recorder";
import { useAvatarArrival } from "./presentation-avatar";
import styles from "./scenarios.module.css";

export function PresentationPhone({ apiOrigin }: { apiOrigin: string }) {
  const { landed } = useAvatarArrival();

  return <aside id="demo" aria-label="Интерактивное демо Драйви" className={styles.phoneRail}
    data-avatar-pending={!landed || undefined}>
    <VoiceRecorder apiOrigin={apiOrigin} embedded />
  </aside>;
}
