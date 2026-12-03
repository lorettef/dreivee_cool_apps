"use client";

import { type ReactNode, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from "react";
import type { DemoSnapshot } from "@/shared/api/generated/types";
import dynamic from "next/dynamic";
import Image from "next/image";
import { ChevronDown, CircleHelp, MapPin, Music2, Navigation, TrendingUp, Trophy, X } from "lucide-react";
import { demoEvents, endsInWindow, type DemoEvent } from "./shift/demo-events";
import type { MapRef } from "@/shared/ui/map";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/select";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/shared/ui/tooltip";
import type { YakutskDistrict } from "./yakutsk-map";
import boundaries from "./shift/data/yakutsk-districts.json";
import historyData from "./shift/data/earnings-history.json";
import { districtWaitMinutes } from "./district-navigation";
import { CityMapBackground } from "./city-map-background";
import { MapFallback } from "./map-fallback";
import { MapCredits } from "./map-credits";
import { MapSheet } from "./map-sheet";
import styles from "./shift-insights.module.css";

const YakutskMap = dynamic(() => import("./yakutsk-map").then(module => module.YakutskMap), { ssr: false });

const districts = (Object.keys(historyData.districts) as YakutskDistrict[]).map(name => ({
  name, ...historyData.districts[name],
}));

const districtLocations: Record<YakutskDistrict, string> = {
  Центр: "Центре", Аэропорт: "Аэропорту", Строительный: "Строительном",
  Сайсары: "Сайсарах", Автодорожный: "Автодорожном", Октябрьский: "Октябрьском",
  Губинский: "Губинском", Промышленный: "Промышленном",
};

// Project the same geographic boundaries into the offline diagram, with north at the top.
function schematicPoint([longitude, latitude]: number[]) {
  return [(longitude - 129.57) / 0.28 * 360, (62.116 - latitude) / 0.157 * 260];
}
const shapes = districts.map(({ name }) => ({
  points: boundaries[name].ring.map(point => schematicPoint(point).join(",")).join(" "),
  anchor: schematicPoint(boundaries[name].anchor),
}));
const demandBands = districtWaitMinutes.map((range, i) => ({
  label: range.join("–"), color: ["#d5e6cb", "#96da42", "#24793b"][i],
}));
const weekdays = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"];
const shortDays = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
const incomeBands = [
  { min: 0, label: "<450", color: "#d5e6cb" },
  { min: 450, label: "450–549", color: "#96da42" },
  { min: 550, label: "550–649", color: "#54a442" },
  { min: 650, label: "650+", color: "#186332" },
];
function MapLegend({ caption, bands, help }: { caption: string; bands: { label: string; color: string }[]; help?: ReactNode }) {
  return <figure className={styles.mapLegend} aria-label={caption}>
    <figcaption>{caption}{help}</figcaption>
    <div className={styles.bandScale}>{bands.map(band =>
      <span key={band.label}><i aria-hidden="true" style={{ backgroundColor: band.color }} />{band.label}</span>
    )}</div>
  </figure>;
}
const firstHour = historyData.firstHour;
const hourLabel = (i: number) => (firstHour + i) + ":00";

function InlineSelect({ label, display, value, options, onChange }: {
  label: string; display: string; value: number; options: string[]; onChange: (index: number) => void;
}) {
  return <Select value={String(value)} onValueChange={next => onChange(Number(next))}>
    <SelectTrigger size="sm" aria-label={label} className={styles.periodTrigger}>
      <SelectValue>{display}</SelectValue>
    </SelectTrigger>
    <SelectContent position="popper" align="start" collisionPadding={8} className={styles.periodMenu}>
      {options.map((option, index) => <SelectItem key={option} value={String(index)}>{option}</SelectItem>)}
    </SelectContent>
  </Select>;
}

function EarningsHelp() {
  const [expanded, setExpanded] = useState(false);
  return <TooltipProvider delayDuration={150}>
          <Tooltip open={expanded} onOpenChange={setExpanded}>
            <TooltipTrigger asChild>
              <button type="button" aria-label="Как рассчитан заработок"
                onClick={event => { event.preventDefault(); setExpanded(!expanded); }}>
                <CircleHelp size={16} />
              </button>
            </TooltipTrigger>
            <TooltipContent side="bottom" sideOffset={6} collisionPadding={12} className="max-w-64 leading-relaxed">
              Типичный заработок в выбранный день недели и час по демоданным за четыре недели.
            </TooltipContent>
          </Tooltip>
        </TooltipProvider>;
}

const modes = ["Сейчас", "Через 30 мин", "Когда и где выгоднее"] as const;
type MapMode = typeof modes[number];
type DistrictTip = { index: number; heading: string; reason: string };

type Depart = (district: YakutskDistrict) => void;

function DistrictMap({ selected, select, target, focusRequest, labels, colors, title, badges, tip, demandPeriod, modePicker, mapControls, children, selectedEvent, onSelectEvent, onDepart }: {
  target: number; focusRequest?: number;
  onDepart?: Depart;
  selectedEvent: DemoEvent | null; onSelectEvent: (event: DemoEvent | null) => void;
  children?: ReactNode;
  modePicker: ReactNode;
  mapControls?: ReactNode;
  demandPeriod?: 0 | 1;
  selected: number; select: (index: number) => void; labels: string[]; colors: string[]; title: string; badges?: string[];
  tip: DistrictTip;
}) {
  const [map, setMap] = useState<MapRef | null>(null);
  const tipRef = useRef<HTMLElement>(null);
  const destination = districts[target].name;
  function centerDistrict() {
    const [lng, lat] = selectedEvent?.exitCoordinates ?? boundaries[destination].anchor;
    if (!map) return;
    const coveredHeight = tipRef.current ? map.getContainer().getBoundingClientRect().bottom - tipRef.current.getBoundingClientRect().top : 0;
    map.easeTo({ center: [lng, lat], offset: [0, -coveredHeight / 2], zoom: Math.max(map.getZoom(), demandPeriod === undefined ? 12.5 : 13.2),
      duration: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 400 });
  }
  const focusFromVoice = useEffectEvent(centerDistrict);
  useEffect(() => {
    if (!map || focusRequest === undefined) return;
    focusFromVoice();
  }, [map, focusRequest]);
  const eventPoint = selectedEvent ? schematicPoint(selectedEvent.exitCoordinates) : null;
  const schematic = <div className={styles.map} role="group" aria-label={title + " · схема"}>
    <CityMapBackground />
    <svg viewBox="0 0 360 260" preserveAspectRatio="none" aria-hidden="true" className={styles.areas}>
      {districts.map((zone, i) => <polygon key={zone.name} className={styles.territory}
        points={shapes[i].points} fill={colors[i]} onClick={() => select(i)} />)}
      <polygon className={styles.activeTerritory} points={shapes[selected].points} />
    </svg>
    {districts.map((zone, i) => <button key={zone.name} type="button" className={styles.zone}
      style={{ left: shapes[i].anchor[0] / 360 * 100 + "%", top: shapes[i].anchor[1] / 260 * 100 + "%" }} aria-pressed={i === selected}
      aria-label={zone.name + ", " + labels[i]} onClick={() => select(i)}>
      <span className={badges ? styles.badgeDistrict : undefined}>{zone.name} {badges && <small aria-hidden="true">{badges[i]}</small>}</span><strong><i aria-hidden="true" style={{ backgroundColor: colors[i] }} />{labels[i]}</strong></button>)}
    {eventPoint && selectedEvent && <span role="img" className={`${styles.eventPin} ${styles.schematicEvent}`} aria-label={selectedEvent.title}
      style={{ left: eventPoint[0] / 360 * 100 + "%", top: eventPoint[1] / 260 * 100 + "%" }}>
      {selectedEvent.id === "concert" ? <Music2 size={17} /> : <Trophy size={17} />}
    </span>}
    <MapCredits belowZoom carto={false} />
  </div>;
  return <div className={styles.advisedMap}>
    <MapFallback fallback={schematic}><YakutskMap mapRef={setMap} selected={selected} select={select} title={title} demandPeriod={demandPeriod}
      selectedEvent={selectedEvent} onSelectEvent={onSelectEvent}
      earnings={Boolean(badges)} zones={districts.map((zone, i) => ({ name: zone.name, color: colors[i], label: labels[i], badge: badges?.[i] }))} /></MapFallback>
    <div className={styles.legendOverlay}>
      {demandPeriod !== undefined
        ? <MapLegend caption="До заказа, мин" bands={demandBands} />
        : <MapLegend caption="Заработок, ₽/ч" bands={incomeBands} help={<EarningsHelp />} />}
    </div>
    <MapSheet as="aside" ref={tipRef} className={styles.districtTip} aria-label="Рекомендация по району">
      {mapControls && <div className={styles.phoneMapTools}>{mapControls}</div>}
      {modePicker}
      {selectedEvent && demandPeriod !== undefined ? <div className={styles.eventCard} aria-live="polite">
        <Image src={selectedEvent.photo} width={128} height={96} alt="" unoptimized />
        <div><h3>{selectedEvent.title}</h3>
          <p>Окончание в {Math.floor(selectedEvent.endsAt / 60)}:{String(selectedEvent.endsAt % 60).padStart(2, "0")}.
            {" "}{endsInWindow(selectedEvent, demandPeriod)
              ? `Ожидаем больше заказов ${selectedEvent.exit}.`
              : `После окончания зрители будут искать машину ${selectedEvent.exit}.`}</p>
        </div>
        <button type="button" aria-label="Закрыть карточку события" onClick={() => onSelectEvent(null)}><X size={18} /></button>
      </div> : <>
      <div className={styles.tipBody} tabIndex={0} role="region" aria-label="Подробности рекомендации">
        <TrendingUp size={20} aria-hidden="true" />
        <div aria-live="polite"><h3>{tip.heading}</h3><p>{tip.reason}</p></div>
        {children}
      </div>
      <div className={styles.tipActions} data-demand={demandPeriod !== undefined}>
        <button type="button" onClick={() => { select(target); centerDistrict(); }}><MapPin size={15} aria-hidden="true" />{demandPeriod === undefined ? "Показать район" : "На карте"}</button>
        {onDepart && <button type="button" onClick={() => onDepart(destination)}>
          <Navigation size={15} aria-hidden="true" />Поехать в {destination}
        </button>}
      </div>
      </>}
    </MapSheet>
  </div>;
}

function demandMapData(period: 0 | 1, selected: number | null) {
  const levels = districts.map(zone => zone.demand[period]);
  // Both demand windows fall in the 18:00–19:00 earnings sample.
  const rateHour = 18 - firstHour;
  const best = levels.reduce((winner, level, i) => {
    if (level !== levels[winner]) return level > levels[winner] ? i : winner;
    return districts[i].rates[rateHour] > districts[winner].rates[rateHour] ? i : winner;
  }, 0);
  const index = selected ?? best;
  const location = districtLocations[districts[index].name];
  const wait = demandBands[levels[index]].label;
  const heading = `В ${location} — ${wait} мин до заказа`;
  const comparison = index === best ? "" : `В ${districtLocations[districts[best].name]} — ${demandBands[levels[best]].label} мин. `;
  return {
    title: "Ожидание по районам Якутска", demandPeriod: period,
    tip: { index, heading, reason: `Здесь обычно ${districts[index].rates[rateHour]} ₽/ч. ${comparison}`.trim() },
    colors: levels.map(level => demandBands[level].color),
    labels: levels.map(level => demandBands[level].label + " мин"),
  };
}

type PlanRequest = (weekday?: number, hour?: number) => void;

export function ShiftPlanCard({ instruction, controls, onPlan, onBackToDemand }: {
  instruction: NonNullable<DemoSnapshot["demand"]>; controls: ReactNode; onPlan: PlanRequest;
  onBackToDemand?: () => void;
}) {
  return <MapSheet className={styles.districtTip} aria-label="План выхода на линию">
    <div className={styles.phoneMapTools}>{controls}</div>
    <h3>Когда выйти на линию</h3>
    <p role="status">{instruction.plan_text}</p>
    <div className={styles.periodPicker}>
      <InlineSelect label="День недели" display={weekdays[instruction.weekday ?? -1] ?? "Любой день"}
        value={(instruction.weekday ?? -1) + 1} options={["Любой день", ...weekdays]}
        onChange={v => onPlan(v ? v - 1 : undefined, instruction.hour)} />
      <InlineSelect label="Время" display={instruction.hour == null ? "Любой час" : `${instruction.hour}:00`}
        value={(instruction.hour ?? -1) + 1} options={["Любой час", ...Array.from({ length: 24 }, (_, i) => `${i}:00`)]}
        onChange={v => onPlan(instruction.weekday, v ? v - 1 : undefined)} />
    </div>
    {onBackToDemand && <button type="button" className="docs-link" onClick={onBackToDemand}>К карте спроса</button>}
  </MapSheet>;
}

export function DemandView({ mapControls, onDepart, instruction, onTarget, onPlan, onBackToArchive }: {
  onPlan: PlanRequest;
  mapControls: ReactNode; onDepart?: Depart; instruction: DemoSnapshot["demand"];
  onBackToArchive?: () => void;
  onTarget: (district: YakutskDistrict, period: 0 | 30, eventId: DemoEvent["id"] | null) => void;
}) {
  const [mode, setMode] = useState<MapMode>("Сейчас");
  const [day, setDay] = useState(1);
  const [hour, setHour] = useState(1);
  const [chosen, setChosen] = useState<number | null>(null);
  const [focusRequest, setFocusRequest] = useState<number>();
  const [selectedEvent, setSelectedEvent] = useState<DemoEvent | null>(null);
  useLayoutEffect(() => {
    if (!instruction || instruction.action === "demand_depart") return;
    const index = districts.findIndex(zone => zone.name === instruction.district);
    if (index < 0) return;
    const planning = instruction.action === "demand_plan";
    if (planning && instruction.weekday != null && instruction.hour != null) {
      setDay(instruction.weekday);
      setHour(instruction.hour - firstHour);
      setMode("Когда и где выгоднее");
    } else {
      setMode(instruction.period === 30 ? "Через 30 мин" : "Сейчас");
    }
    setChosen(index);
    const event = instruction.action === "demand_events" ? demoEvents.find(item => item.id === instruction.event_id) : null;
    setSelectedEvent(event ?? null);
    setFocusRequest(planning || event || instruction.action === "demand_show" ? instruction.sequence : undefined);
  }, [instruction?.sequence]);
  const rates = districts.map(zone => zone.rates.map(rate => Math.round(rate * historyData.weekdayPercent[day] / 1000) * 10));
  const levels = rates.map(row => incomeBands.filter(band => row[hour] >= band.min).length);
  const planned = instruction?.action === "demand_plan" && instruction.weekday === day &&
    instruction.hour === hour + firstHour ? districts.findIndex(zone => zone.name === instruction.district) : -1;
  const best = planned >= 0 ? planned : rates.reduce((winner, row, i) => row[hour] > rates[winner][hour] ? i : winner, 0);
  const selected = chosen ?? best;
  const hourly = rates[selected];
  const earnings = mode === "Когда и где выгоднее";
  const mapData = earnings ? {
    title: "Типичный заработок по районам Якутска",
    tip: { index: best, heading: `Где выгоднее · ${districts[best].name}`, reason: (planned >= 0 && instruction?.plan_text) || `${weekdays[day]}, ${hourLabel(hour)}–${hourLabel(hour + 1)} · ${rates[best][hour]} ₽/ч по данным за 4 недели.` },
    labels: rates.map(row => row[hour] + " ₽/ч"),
    badges: levels.map(level => "₽".repeat(level)),
    colors: levels.map(level => incomeBands[level - 1].color),
  } : demandMapData(mode === "Через 30 мин" ? 1 : 0, chosen);
  const target = selectedEvent ? districts.findIndex(zone => zone.name === selectedEvent.district) : chosen ?? mapData.tip.index;
  useLayoutEffect(() => {
    onTarget(districts[target].name, mode === "Через 30 мин" ? 30 : 0, selectedEvent?.id ?? null);
  }, [target, mode, selectedEvent, onTarget]);
  const modePicker = <>{onBackToArchive && <button type="button" className="docs-link" onClick={onBackToArchive}>
    Демокарта · к данным смены
  </button>}<div className={styles.options} aria-label="Режим карты" role="group">
    {modes.map(label => <button type="button" key={label} aria-pressed={mode === label} onClick={() => {
      if (label === "Когда и где выгоднее") {
        setSelectedEvent(null);
        onPlan();
        return;
      }
      if (label !== mode) { setChosen(null); setFocusRequest(undefined); }
      setMode(label);
    }}>{label}</button>)}
  </div></>;
  return <DistrictMap {...mapData} selected={target} target={target} focusRequest={focusRequest}
    select={index => { setChosen(index); setSelectedEvent(null); setFocusRequest(undefined); }} modePicker={modePicker}
    mapControls={mapControls} selectedEvent={selectedEvent} onSelectEvent={setSelectedEvent} onDepart={onDepart}>
    {earnings && <details className={styles.earningsDetail}>
    <summary>Заработок по часам <ChevronDown size={16} aria-hidden="true" /></summary>
    <div className={styles.earningsSummary}>
      <h3>{districts[selected].name}</h3>
      <div className={styles.periodPicker} role="group" aria-label="Период заработка">
        <InlineSelect label="День недели" display={shortDays[day]} value={day} options={weekdays} onChange={v => onPlan(v, hour + firstHour)} />
        <InlineSelect label="Время" display={hourLabel(hour)} value={hour}
          options={hourly.map((_, i) => hourLabel(i) + "–" + hourLabel(i + 1))} onChange={v => onPlan(day, v + firstHour)} />
      </div>
      <strong aria-live="polite">{hourly[hour]} <small>₽/ч</small></strong>
    </div>
    <div className={styles.bars} role="group" aria-label="Типичный заработок по часам">
      {hourly.map((rate, i) => <button key={i} aria-pressed={hour === i} onClick={() => onPlan(day, i + firstHour)}
        aria-label={hourLabel(i) + ", " + rate + " ₽/ч"}><i style={{ height: `calc(var(--chart-height, 72px) * ${rate / 1000})` }} />{firstHour + i}</button>)}
    </div>
    </details>}
  </DistrictMap>;
}
