"use client";

import styles from "./scenarios.module.css";

export function IntroVideo({ nextSectionId }: { nextSectionId: string }) {
  return <video className={styles.introVideo} aria-label="Видео о Драйви" controls playsInline preload="metadata"
    onEnded={event => {
      const { top, bottom } = event.currentTarget.getBoundingClientRect();
      if (top >= window.innerHeight || bottom <= 0) return;
      document.getElementById(nextSectionId)?.scrollIntoView({ block: "start" });
    }}>
    <source src="/scenarios/21school-faststart-v1.mp4" type="video/mp4" />
  </video>;
}
