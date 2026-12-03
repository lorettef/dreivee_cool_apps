"use client";

import { useEffect, useState } from "react";
import { VoiceRecorder } from "../voice-recorder";
import { useAvatarArrival } from "./presentation-avatar";
import styles from "./scenarios.module.css";

export function PresentationPhone({ apiOrigin }: { apiOrigin: string }) {
  const [centered, setCentered] = useState(false);
  const { landed } = useAvatarArrival();

  useEffect(() => {
    const section = document.getElementById("scenarios-architecture");
    if (!section) return;
    // Move once the architecture section enters the upper part of the viewport.
    const observer = new IntersectionObserver(([entry]) => setCentered(entry.isIntersecting), {
      rootMargin: "0px 0px -60% 0px",
    });
    observer.observe(section);
    return () => observer.disconnect();
  }, []);

  return <aside id="demo" aria-label="Интерактивное демо Драйви" className={styles.phoneRail}
    data-centered={centered || undefined} data-avatar-pending={!landed || undefined}>
    <VoiceRecorder apiOrigin={apiOrigin} embedded />
  </aside>;
}
