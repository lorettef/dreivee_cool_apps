"use client";

import { ArrowDown } from "lucide-react";
import { useEffect, useState } from "react";
import styles from "./scenarios.module.css";

export function NextSection({ sections }: { sections: { id: string; title: string }[] }) {
  const [next, setNext] = useState(0);

  useEffect(() => {
    const update = () => {
      const boundary = Math.min(window.innerHeight / 3, 180);
      const index = sections.findIndex(({ id }) => {
        const section = document.getElementById(id);
        return section && section.getBoundingClientRect().top > boundary;
      });
      setNext(index);
    };
    update();
    window.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    return () => {
      window.removeEventListener("scroll", update);
      window.removeEventListener("resize", update);
    };
  }, [sections]);

  const section = sections[next];
  if (!section) return null;
  return <a className={styles.nextArrow} href={`#${section.id}`} aria-label={`Следующий раздел. ${section.title}`}>
    <ArrowDown size={26} aria-hidden="true" />
  </a>;
}
