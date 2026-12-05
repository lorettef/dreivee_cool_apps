"use client";

import styles from "./scenarios.module.css";

export function IntroVideo({ nextSectionId }: { nextSectionId: string }) {
  return <video className={styles.introVideo} aria-label="Драйви · Квартал труда"
    src="/scenarios/kvartal-truda-faststart-v1.mp4" controls playsInline preload="metadata"
    onEnded={event => {
      const { top, bottom } = event.currentTarget.getBoundingClientRect();
      if (top >= window.innerHeight || bottom <= 0) return;
      document.getElementById(nextSectionId)?.scrollIntoView({ block: "start" });
    }} />;
}
