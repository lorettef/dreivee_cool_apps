import { AudioLines, CalendarDays, Check, Mic, Music2, Play, ShoppingCart, Thermometer } from "lucide-react";
import Image from "next/image";
import styles from "./scenarios.module.css";

const deployment = [
  { name: "GitHub Actions", logos: ["githubactions"] },
  { name: "GHCR", logos: ["github"] },
  { name: "Docker Compose", logos: ["docker"] },
  { name: "Caddy", logos: ["caddy"] },
  { name: "Next.js / Django", logos: ["nextdotjs", "django"] },
];

function Brand({ name }: { name: string }) {
  return <Image className={styles.roadmapBrand} width={24} height={24}
    src={`/scenarios/brands/${name}.svg`} alt="" unoptimized />;
}

export function ArchitectureRoadmap() {
  return <div className={styles.roadmap}>
    <h2 id="scenarios-architecture-title">Архитектура Драйви · от команды до ответа</h2>
    <div className={styles.roadmapInput}>
      <div><Mic />Водитель говорит</div>
      <div><AudioLines />Эхоподавление + RNNoise</div>
      <div><Brand name="groq" />Groq / Whisper</div>
      <div className={styles.roadmapStrong}><Brand name="django" />Django · Agent Harness</div>
    </div>
    <div className={styles.roadmapWarmRail}>
      <p className={styles.roadmapWarm}><Thermometer />Пока водитель говорит: прогрев Groq, OpenAI и Fish Audio</p>
    </div>
    <div className={styles.roadmapBranches}>
      <div className={styles.roadmapData}><span><Brand name="postgresql" />PostgreSQL · заказы и смены</span><span><Brand name="apacheparquet" />Parquet · снимки ленты</span></div>
      <div className={styles.roadmapRules}><ShoppingCart />Типовая команда → правила Django</div>
      <div className={styles.roadmapModel}>
        <span><Brand name="openai" />Свободная формулировка → OpenAI Responses API</span>
        <small>Контекст смены в JSON + схемы разрешённых инструментов</small>
      </div>
      <div className={styles.roadmapRag}><CalendarDays />Вопрос об афише → RAG</div>
      <div className={styles.roadmapChecks}>
        <strong>Серверные проверки</strong>
        <ul>{["Заказ и сумма", "Актуальность заявки", "Повтор запроса"].map(check => <li key={check}><Check />{check}</li>)}</ul>
      </div>
      <div className={styles.roadmapModelExit} aria-hidden="true" />
      <div className={styles.roadmapRagExit} aria-hidden="true" />
    </div>
    <div className={styles.roadmapOutput}>
      <div><Music2 />Готовый MP3</div><span>или</span>
      <div><Brand name="redis" />Аудио из Redis</div><span>или</span>
      <div><Brand name="fishaudio" />Fish Audio · новый синтез</div><span>→</span>
      <div><Play />Длинный ответ: первая фраза по SSE, остальные в очереди</div><span>→</span>
      <div className={styles.roadmapStrong}><Brand name="nextdotjs" /><span>Плеер Next.js<small>OpenAPI · Swagger UI · Kubb<br />TanStack Query · shadcn/ui · Tailwind CSS</small><span className={styles.roadmapBrandStrip}>
        {["openapiinitiative", "swagger", "tanstack", "shadcnui", "tailwindcss"].map(name => <Brand key={name} name={name} />)}
      </span></span></div>
    </div>
    <div className={styles.roadmapDeploy}>
      <strong className={styles.roadmapStrong}>ДЕПЛОЙ</strong>
      <ol>
        <li><a className={styles.roadmapRepository} href="https://github.com/NocarDvanSiegfried/dreivee_cool_apps">
          <Brand name="github" />GitHub проекта
        </a></li>
        {deployment.map(({ name, logos }) => <li key={name}>{logos.map(logo => <Brand key={logo} name={logo} />)}{name}</li>)}
      </ol>
      <p><Brand name="postgresql" /><Brand name="redis" />PostgreSQL и Redis во внутренней сети</p>
    </div>
  </div>;
}
