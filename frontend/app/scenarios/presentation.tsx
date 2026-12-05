import { CalendarDays, Upload } from "lucide-react";
import { ArchitectureRoadmap } from "./architecture-roadmap";
import { NextSection } from "./next-section";
import { getFrontendRouting } from "../api-origin";
import { IntroVideo } from "./intro-video";
import { AssistantIntro } from "./assistant-intro";
import { PresentationPhone } from "./presentation-phone";
import { PresentationAvatar } from "./presentation-avatar";
import Link from "next/link";
import Image from "next/image";
import styles from "./scenarios.module.css";

export const metadata = { title: "Драйви — помощник водителя" };

type Feature = { title: string; description: string; example?: string; limit?: string; illustration: string };

const revisedArt = new Set(["conversation", "on-the-way", "voice-trip", "next-order", "demand", "break", "shift-summary"]);

function illustrationUrl(name: string) {
  if (name === "cabin-noise") return "/scenarios/cabin-noise.jpg";
  if (name === "auto-bids") return "/scenarios/auto-bids-selection.png";
  return `/scenarios/${name}-${revisedArt.has(name) ? "v4" : "v2"}.png`;
}

const sections: { id: string; title: string; features: Feature[] }[] = [
  {
    id: "voice", title: "Разговор с Драйви", features: [
      { title: "Управляйте заказами голосом", illustration: "conversation", description: "Скажите «Привет, Драйви» и дайте команду. Можно перебить ответ и сразу перейти к следующему действию.",
        example: "«Драйви, какой заказ лучше?»" },
      { title: "Музыка и разговоры в салоне", illustration: "cabin-noise", description: "Драйви приглушает тихий фон. Если слышно несколько голосов, помощница может попросить повторить команду.",
        example: "Откройте настройки и выставьте порог между фоном и вашей речью." },
    ],
  },
  {
    id: "orders", title: "Начало смены", features: [
      { title: "Начните смену голосом", illustration: "choose-order", description: "Скажите «Начнём смену». Статус сменится на «Свободен», и Драйви начнёт советовать заказы из ленты и смарт-уведомлений.",
        example: "«Бери» — согласиться на цену пассажира. «Ставь 650 рублей» — предложить свою." },
      { title: "Поручите ставки Драйви", illustration: "auto-bids", description: "Скажите «Откликайся сама от 600 рублей». Драйви начнёт отправлять ставки по вашим условиям. Можно задать время подачи и район.",
        example: "«Не откликайся сама» — снова решайте по каждому заказу.",
        limit: "В демо ответ пассажира моделируется." },
      { title: "Берите заказы по пути", illustration: "on-the-way", description: "Укажите, куда едете. Драйви подберёт заявки в вашем направлении. В архивной смене можно выбрать зону.",
        example: "«Найди заказы по пути в Школу 21»" },
    ],
  },
  {
    id: "trip", title: "Поездка", features: [
      { title: "От подачи до оценки голосом", illustration: "voice-trip", description: "Сообщите о прибытии, начните и завершите поездку, поставьте оценку. Все эти действия доступны голосом.",
        example: "«Я на месте» → «Начни поездку» → «Заверши поездку»" },
      { title: "Откликайтесь ещё в пути", illustration: "next-order", description: "Когда появится следующая заявка, откликнитесь голосом, назовите свою цену или пропустите её. К новой подаче можно перейти после высадки.",
        example: "«Бери» или «Пропусти»" },
    ],
  },
  {
    id: "shift", title: "Спрос, перерыв и итоги", features: [
      { title: "Остаться или поехать дальше?", illustration: "demand", description: "После высадки Драйви сравнит ожидание на месте с дорогой и ожиданием в другом районе. Если переезд выгоднее по времени, она подскажет куда.",
        example: "«Где сейчас больше заказов?»",
        limit: "Советы опираются на данные демо или архивной смены. При нехватке данных Драйви сообщает об этом." },
      { title: "Сделайте паузу вовремя", illustration: "break", description: "Если вы устали, Драйви предложит безопасно остановиться. В статусе «Занят» лента остаётся доступной, а смарт-уведомления и самостоятельные ставки приостанавливаются.",
        example: "«Я устал»",
        limit: "Драйви также напомнит о перерыве между заказами." },
      { title: "Узнайте заработок голосом", illustration: "shift-summary", description: "Драйви назовёт заработок, число поездок и время без заказа по выбранной смене.",
        example: "«Сколько я заработал?»" },
    ],
  },
];

export default async function Presentation() {
  const { apiOrigin, homeUrl, qrSrc } = await getFrontendRouting();
  return <main className={styles.page}>
    <div className={styles.intro}>
      <h1 className="sr-only">Что умеет Драйви</h1>
      <IntroVideo nextSectionId="assistant-intro" />
    </div>
    <PresentationAvatar><div className={styles.wrap}>
      <AssistantIntro homeUrl={homeUrl} qrSrc={qrSrc} />
      <PresentationPhone apiOrigin={apiOrigin} />
      <div className={styles.presentation}>
      {sections.map((section, index) => {
        const [featured, ...details] = section.features;
        return <section key={section.id} id={section.id} className={styles.phase}
          data-compact={section.id === "orders" || section.id === "shift" || undefined}
          aria-labelledby={`${section.id}-title`}>
        <div className={styles.spotlight} data-theme={index % 2 ? "dark" : "lime"} data-full-height-art>
          <div className={styles.spotlightCopy}>
            <p className={styles.sectionLabel}>{section.title}</p>
            <h2 id={`${section.id}-title`}>{featured.title}</h2>
            <p>{featured.description}</p>
            {featured.example && <p className={styles.example}>{featured.example}</p>}
            {featured.limit && <p className={styles.spotlightNote}>{featured.limit}</p>}
          </div>
          <Image className={styles.spotlightImage}
            src={illustrationUrl(featured.illustration)}
            width={1254} height={1254}
            sizes="(max-width: 640px) 84vw, (max-width: 1560px) 45vw, 684px"
            alt="" />
        </div>
        <div className={styles.features}>
          {details.map(feature => <article className={styles.feature} key={feature.title}
            data-compact-art={feature.illustration === "cabin-noise" || undefined}
            data-art-left={feature.illustration === "next-order" || undefined}>
            <div className={styles.featureCopy}>
            <h3>{feature.title}</h3>
            <p>{feature.description}</p>
            {feature.example && <p className={styles.example}>{feature.example}</p>}
            {feature.limit && <p className={styles.limit}>{feature.limit}</p>}
            </div>
            <div className={styles.featureArt}>
              <Image className={styles.illustration} src={illustrationUrl(feature.illustration)}
                fill sizes={feature.illustration === "cabin-noise" ? "(max-width: 540px) 112px, (max-width: 880px) 152px, 208px" : "(max-width: 540px) 70vw, (max-width: 1040px) 40vw, 28vw"} alt="" />
            </div>
          </article>)}
        </div>
        {index === sections.length - 1 && <Link className={styles.next} href="/replay/"><CalendarDays size={18} aria-hidden="true" /> Попробовать на смене</Link>}
      </section>;
      })}
      </div>
    </div></PresentationAvatar>
    <section id="scenarios-architecture" className={`${styles.phase} ${styles.architecture}`} aria-labelledby="scenarios-architecture-title">
      <ArchitectureRoadmap />
    </section>
    <section id="live-check" className={styles.liveCheck} aria-labelledby="live-check-title">
      <div className={styles.liveCheckPanel}>
        <h2 id="live-check-title">Проверим Драйви на вашей смене</h2>
        <p>Загрузите фрагмент жюри и произнесите каждую из 10 команд один раз.</p>
        <p>После прогона откройте журнал смены. В нём будут команды, ответы и медиана от конца команды до начала озвучки. Для жюри можно скачать log.csv.</p>
        <div className={styles.liveCheckActions}>
          <Link className={`${styles.next} ${styles.uploadAction}`} href="/replay/"><Upload size={18} aria-hidden="true" /> Загрузить CSV жюри</Link>
        </div>
      </div>
    </section>
    <NextSection sections={[{ id: "assistant-intro", title: "Знакомство с Драйви" }, ...sections.map(({ id, title }) => ({ id, title })),
      { id: "scenarios-architecture", title: "Как устроена Драйви" },
      { id: "live-check", title: "Проверим Драйви на вашей смене" }]} />
  </main>;
}
