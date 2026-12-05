"use client";

import { useEffect, useEffectEvent, useRef } from "react";
import Image from "next/image";
import { AssistantAvatar } from "../assistant-avatar";
import { useAvatarArrival } from "./presentation-avatar";
import styles from "./scenarios.module.css";

export function AssistantIntro({ homeUrl, qrSrc }: { homeUrl: string; qrSrc: string }) {
  const orb = useRef<HTMLSpanElement>(null);
  const { landed, land } = useAvatarArrival();
  const arrive = useEffectEvent(land);

  useEffect(() => {
    const source = orb.current;
    if (landed || !source) return;
    let flight: Animation | undefined;
    let delay: number | undefined;
    const skipToSection = () => {
      if (location.hash && location.hash !== "#assistant-intro") arrive();
    };
    const launch = () => {
      const target = document.querySelector("#demo .assistant-entry .voice-orb");
      if (!target?.getClientRects().length ||
        !window.matchMedia("(min-width: 1000px) and (prefers-reduced-motion: no-preference)").matches) {
        arrive();
        return;
      }
      const from = source.getBoundingClientRect();
      const to = target.getBoundingClientRect();
      const x = to.left + (to.width - from.width) / 2 - from.left;
      const y = to.top + (to.height - from.height) / 2 - from.top;
      flight = source.animate([
        { transform: "none" },
        { offset: .28, transform: `translate(${x * .2}px, ${y * .2 - 30}px) rotate(-10deg)` },
        { transform: `translate(${x}px, ${y}px) scale(${to.width / from.width})` },
      ], { duration: 850, easing: "ease-in-out", fill: "forwards" });
      flight.onfinish = () => arrive();
    };
    const observer = new IntersectionObserver(([entry]) => {
      window.clearTimeout(delay);
      if (entry.intersectionRatio < .6) {
        if (flight || entry.boundingClientRect.bottom <= 0) arrive();
        return;
      }
      if (!flight) delay = window.setTimeout(launch, 2000);
    }, { threshold: .6 });
    const finishOnResize = () => { if (flight) arrive(); };
    observer.observe(source);
    skipToSection();
    window.addEventListener("hashchange", skipToSection);
    window.addEventListener("resize", finishOnResize);
    return () => {
      observer.disconnect();
      window.clearTimeout(delay);
      window.removeEventListener("hashchange", skipToSection);
      window.removeEventListener("resize", finishOnResize);
      flight?.cancel();
    };
  }, [landed]);

  return <section id="assistant-intro" className={`${styles.phase} ${styles.assistantIntro}`} aria-labelledby="assistant-intro-title">
    <div className={styles.introPanel}>
    <div className={styles.assistantIntroCopy}>
      <h2 id="assistant-intro-title">Знакомьтесь, Драйви</h2>
      <p>Подбирает заказы, принимает голосовые команды и помогает до конца смены.</p>
      <div className={styles.introQrGroup} role="group" aria-labelledby="intro-qr-title">
        <span id="intro-qr-title">Попробуйте на телефоне</span>
        <div className={styles.introQrLinks}>
          <a className={styles.introQr} href={homeUrl} target="_blank" rel="noopener noreferrer">
            <Image src={qrSrc} width={165} height={165} unoptimized alt="" />
            <span>Открыть демо</span>
          </a>
          <a className={styles.introQr} href="https://drive-assist.ru/" target="_blank" rel="noopener noreferrer">
            <Image src="/drive-assist-qr.png" width={165} height={165} unoptimized alt="" />
            <span>Резервный адрес</span>
          </a>
        </div>
      </div>
      <a className={`${styles.next} ${styles.mobileDemoLink}`} href="#demo">Открыть демо</a>
    </div>
    <div className={styles.introStage} aria-hidden="true">
      <span className={styles.introOrb} ref={orb}>
        {!landed && <AssistantAvatar large paused />}
      </span>
    </div>
    </div>
  </section>;
}
