"use client";

import { Fragment, type ReactNode, useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState } from "react";
import { restartHomeDemo } from "./home-demo-reset";
import { createReplayClock, isCurrentSnapshot, type ReplayClock } from "./replay-clock";
import { afterDropoff, drivePosition, driveTo, isDistrict, positionAlong, routeFrom, travelDuration, type DistrictDrive, type EventId, type RelocationAdvice } from "./district-navigation";
import { driverStart, findRouteDestination, isOrderOnTheWay, orderRoute, rideRouteColors, type RidePoint, type RouteDestination } from "./ride-routes";
import type { YakutskDistrict } from "./yakutsk-map";
import { CityMapBackground } from "./city-map-background";
import { DemandView, ShiftPlanCard } from "./shift-maps";
import { MapSheet } from "./map-sheet";
import { useMobileAssistantIntro } from "./use-mobile-assistant-intro";
import shiftStyles from "./shift-insights.module.css";
import Image, { type StaticImageData } from "next/image";
import dynamic from "next/dynamic";
import { MapFallback } from "./map-fallback";
import { ArrowLeft, CarFront, ChevronRight, ClipboardList, MapPinned, MessageCircle, MessageSquareText, Mic, MicOff, Route, SendHorizontal, Star, X } from "lucide-react";
import { Check, EllipsisVertical, Gavel, MapPin, MessageCircleMore, Pencil, Phone } from "lucide-react";
import { Dialog } from "radix-ui";
import { Button } from "@/shared/ui/button";
import axios from "axios";
import type { DemoCommandRequestRequest, DemoReply, DemoSnapshot } from "@/shared/api/generated/types";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/shared/ui/tooltip";
import { AssistantAvatar, type AvatarState } from "./assistant-avatar";
import driverPhoto from "./portraits/driver.jpg";
import marketPassengerPhoto from "./portraits/market-passenger.jpg";
import theatrePassengerPhoto from "./portraits/theatre-passenger.jpg";
import supportPhotoOne from "./portraits/support-1.jpg";
import supportPhotoTwo from "./portraits/support-2.jpg";

const teamPhotos = [marketPassengerPhoto, theatrePassengerPhoto, supportPhotoOne, supportPhotoTwo, driverPhoto];

const RideMap = dynamic(() => import("./ride-map").then(module => module.RideMap), { ssr: false });

function Portrait({ photo, alt = "" }: { photo: StaticImageData; alt?: string }) {
  return <Image className="team-portrait" src={photo} alt={alt} width={36} height={36} unoptimized />;
}

export const demoOrders = [
  { id: "market", photo: marketPassengerPhoto, fare: 500, suggestedFare: 550, minutes: 4, tripMinutes: 9, tripKm: 3.1, pickup: "ТЦ «Туймаада»", destination: "Площадь Ленина",
    passenger: "Анна", distance: "1,2 км", meeting: "У главного входа в ТЦ «Туймаада»", reason: "Короткая подача", x: 36, y: 56, dropoff: { x: 62, y: 40 } },
  { id: "theatre", photo: theatrePassengerPhoto, fare: 620, suggestedFare: 650, minutes: 6, tripMinutes: 14, tripKm: 5.4, pickup: "Театр оперы и балета", destination: "Автовокзал",
    passenger: "Иван", distance: "2,4 км", meeting: "У главного входа в театр", reason: "Высокий спрос у финиша", x: 73, y: 30, dropoff: { x: 23, y: 22 } },
] as const;
type Order = {
  orderVersion?: string;
  on_way_zones?: number[];
  id: string; pausedAt?: number; noticeDeadline?: number; feedDeadline?: number; feedStartedAt?: number; photo: StaticImageData; fare: number; suggestedFare: number; counterLimit?: number; minutes: number; tripMinutes: number; tripKm: number;
  pickup: string; destination: string; passenger: string; distance: string; meeting: string; reason: string;
  x: number; y: number; dropoff: { x: number; y: number };
};
type ReplayOrder = {
  notification_terms?: Pick<ReplayOrder, "fare" | "suggested_fare" | "pickup_m" | "pickup_minutes" | "counter_limit">;
  on_way_zones?: number[];
  dropoff_area?: string | number | null; pickup_area?: string | number | null;
  counter_limit?: number;
  id: string; fare_paused_at_ms?: number; notification_expires_at_ms?: number; feed_expires_at_ms?: number; feed_started_at_ms?: number; fare: number; suggested_fare: number; pickup_m: number; pickup_minutes: number; trip_minutes: number;
  pickup: string; destination: string; passenger: string; meeting: string;
};
type ReplaySnapshot = Omit<DemoSnapshot, "route_destination"> & {
  route_destination?: RouteDestination | null;
  orders?: Record<string, ReplayOrder>;
  notification_ids?: string[];
  replay_ended?: boolean;
  shift_ended_at_ms?: number;
};
export type ReplaySession = { session: string; state: ReplaySnapshot };
export const replaySessionKey = "drive-case-session";
export type OrderStage = "offer" | "bidding" | "pickup" | "waiting" | "trip" | "completed";
export const arrivalCommand = "Сообщить пассажиру, что я на месте";
export type Ride = ReturnType<typeof useDemoRide>;
type RideCommand = Pick<DemoCommandRequestRequest, "order" | "value" | "notification_expires_at_ms" | "expected_fare" | "order_version" | "from_feed" | "text" | "district" | "period" | "weekday" | "hour"> & {
  action: DemoCommandRequestRequest["action"] | "route_set" | "route_clear" | "route_extract" | "route_lookup";
  route_name?: string; route_zone?: number; route_point?: RidePoint; route_osm?: boolean;
};

function matchesRouteFilter(filter: RouteDestination, origin: RidePoint,
  order: Pick<Order, "id" | "destination" | "on_way_zones"> & Pick<ReplayOrder, "dropoff_area">, homeDemo: boolean) {
  if ("zone" in filter) return order.on_way_zones?.includes(filter.zone) ?? (findRouteDestination(order.destination, true)?.name === filter.name);
  if (homeDemo && order.dropoff_area === filter.name) return true;
  return isOrderOnTheWay(origin, filter.point, orderRoute(order.id, homeDemo));
}

export function useDemoRide(apiOrigin: string, replaySession: ReplaySession | undefined, { smartEnabled, showFeed, enRouteDestination, setEnRouteDestination, replayClock }: {
  smartEnabled: boolean; showFeed: boolean; enRouteDestination: RouteDestination | null;
  setEnRouteDestination: (destination: RouteDestination | null) => void;
  replayClock?: ReplayClock;
}) {
  const [localClock] = useState(createReplayClock);
  const clock = replayClock ?? localClock;
  const [snapshot, setSnapshot] = useState<ReplaySnapshot & { legStartedAt: number }>(replaySession ? {
    ...replaySession.state, legStartedAt: replaySession.state.stage_started_at_ms ?? clock.now(),
  } : {
    revision: 0, stage: "offer", order: null, legStartedAt: 0, visible: [],
    price: 0, ratings: {}, messages: [], draft: null,
    earnings: { enabled: false, configuring: false, min_fare: null, max_pickup: null, offer: null },
  });
  const [error, setError] = useState("");
  const revision = useRef(snapshot.revision);
  const session = useRef(replaySession?.session ?? "");
  const resume = useRef<Promise<void> | null>(null);
  const [drive, setDrive] = useState<DistrictDrive | null>(null);
  const currentDrive = useRef<DistrictDrive | null>(null);
  const [position, setPosition] = useState<RidePoint>(driverStart);
  const [relocation, setRelocation] = useState<RelocationAdvice | null>(null);
  useEffect(() => {
    if (!relocation) return;
    const timer = window.setTimeout(() => setRelocation(null), 60000);
    return () => window.clearTimeout(timer);
  }, [relocation]);
  const [pickupPath, setPickupPath] = useState<RidePoint[] | null>(null);
  const [driveNotice, setDriveNotice] = useState("");
  const [dismissedNotices, setDismissedNotices] = useState<Record<string, number>>({});
  const shownNotice = useRef<{ id: string; deadline: number; fare: number } | null>(null);
  const openedFeedOrder = useRef<{ id: string; fare: number } | null>(null);
  useEffect(() => {
    if (!driveNotice) return;
    const timer = window.setTimeout(() => setDriveNotice(""), 4000);
    return () => window.clearTimeout(timer);
  }, [driveNotice, snapshot.stage]);
  const [showDemand, setShowDemand] = useState(false);
  const [mapInstruction, setMapInstruction] = useState<DemoSnapshot["demand"]>();
  const mapSelection = useRef<Pick<DemoCommandRequestRequest, "map_district" | "map_period" | "map_event_id">>({});
  const serverState = useRef<ReplaySnapshot>(snapshot);

  function updateDrive(next: DistrictDrive | null) {
    currentDrive.current = next;
    setDrive(next);
  }

  function startDrive(district: YakutskDistrict, eventId?: EventId) {
    if (serverState.current.stage !== "offer") return;
    setShowDemand(false);
    setDriveNotice("");
    const now = clock.now();
    const origin = currentDrive.current ? drivePosition(currentDrive.current, now) : position;
    updateDrive(driveTo(district, origin, now, undefined, eventId));
  }

  function stopDrive(arrived = false) {
    const active = currentDrive.current;
    if (!active) return;
    setPosition(drivePosition(active, clock.now()));
    setDriveNotice(arrived ? `Вы на месте · ${active.exitName ?? active.district}` : "");
    updateDrive(null);
  }

  function sync(state: ReplaySnapshot, sent?: number) {
    if (isCurrentSnapshot(serverState.current, state)) {
      revision.current = state.revision;
      clock.observe(state.snapshot_at_ms, sent);
      const observedAt = clock.now();
      const active = currentDrive.current;
      const instruction = state.demand;
      const previous = serverState.current;
      if (state.route_destination !== undefined &&
          (state.route_destination || previous.route_destination || state.revision !== previous.revision)) {
        setEnRouteDestination(state.route_destination);
      }
      if (state.stage !== "offer" || state.earnings?.offer || state.work_state || state.replay_ended || state.break_due ||
          active || instruction?.sequence !== previous.demand?.sequence || enRouteDestination) {
        setRelocation(null);
      } else if (previous.stage === "completed" && state.zone_advice) {
        setRelocation(state.zone_advice);
      } else if (previous.stage === "completed" && previous.order && state.replay?.shift_id === 0) {
        const area = previous.orders?.[previous.order]?.dropoff_area;
        if (typeof area === "string" && isDistrict(area)) {
          const dropoff = orderRoute(previous.order, true).trip.at(-1)!;
          const pickups = state.visible.map(id => state.orders?.[id]?.pickup_area);
          setRelocation(afterDropoff(dropoff, area, pickups, state.earnings?.work_area ?? state.earnings?.home_direction));
        }
      }
      if (state.earnings?.offer && !previous.earnings?.offer) setDriveNotice("Предложение отправлено");
      if (previous.stage === "completed" && previous.order && state.stage === "offer" && state.ratings[previous.order]) {
        setDriveNotice("Спасибо за оценку");
      }
      if (state.stage === "offer" && state.replay?.shift_id && instruction && instruction.sequence !== previous.demand?.sequence) {
        mapSelection.current = {};
        setMapInstruction(instruction);
        if (instruction.action === "demand_depart" || instruction.action === "demand_cancel_route") {
          setEnRouteDestination(instruction.action === "demand_depart" ? findRouteDestination(instruction.district, true) ?? null : null);
          setShowDemand(false);
        } else {
          setShowDemand(true);
        }
      } else if (state.stage === "offer" && instruction && instruction.sequence !== previous.demand?.sequence && isDistrict(instruction.district)) {
        mapSelection.current = { map_district: instruction.district, map_period: instruction.period === 30 ? 30 : 0,
          map_event_id: instruction.action === "demand_events" ? instruction.event_id : null };
        if (instruction.action === "demand_depart") {
          startDrive(instruction.district, instruction.event_id);
        } else if (instruction.action === "demand_cancel_route") {
          stopDrive();
        } else {
          setMapInstruction(instruction);
          setShowDemand(true);
        }
      } else if (state.stage === "offer" && instruction?.action === "demand_plan" && instruction.plan_text && instruction.sequence !== previous.demand?.sequence) {
        setMapInstruction(instruction);
        setShowDemand(true);
      }
      if (state.stage !== "offer") {
        setShowDemand(false);
        mapSelection.current = {};
      }
      if (state.stage === "pickup" && state.order && (serverState.current.stage !== "pickup" || serverState.current.order !== state.order)) {
        const origin = active ? drivePosition(active, observedAt) : position;
        setPickupPath(routeFrom(origin, orderRoute(state.order, state.replay?.shift_id === 0).pickup));
        setDriveNotice(serverState.current.earnings?.offer?.order === state.order ? "Пассажир подтвердил поездку" : "");
        updateDrive(null);
      } else if (state.replay && active && currentDrive.current === active && state.stage === "offer") {
        const orderId = state.earnings?.offer?.order ?? state.notification_ids?.[0];
        if (orderId !== active.orderId) updateDrive({ ...active, orderId, phase: orderId ? "offered" : "driving" });
      } else if (active && currentDrive.current === active && active.orderId && !state.visible.includes(active.orderId) && active.phase !== "skipped") {
        updateDrive({ ...active, phase: "skipped" });
      }
      if (state.stage === "completed" && state.order) {
        const trip = orderRoute(state.order, state.replay?.shift_id === 0).trip;
        setPosition(trip[trip.length - 1]);
      }
      if (state.stage !== "pickup" && serverState.current.stage === "pickup") setDriveNotice("");
      serverState.current = state;
      setSnapshot(previous => ({ ...state, legStartedAt: state.stage_started_at_ms ??
        (previous.stage === state.stage && previous.order === state.order ? previous.legStartedAt : observedAt) }));
      return true;
    }
    return false;
  }

  function context() {
    const route = currentDrive.current;
    const state = serverState.current;
    const enrouteOrder = route?.phase === "offered" ? route.orderId : undefined;
    const filter = !route && enRouteDestination && ("zone" in enRouteDestination) === Boolean(state.replay?.shift_id)
      ? enRouteDestination : null;
    function matches(item: ReplayOrder | undefined) {
      return Boolean(item && (!filter || item.fare_paused_at_ms !== undefined ||
        matchesRouteFilter(filter, position, item, state.replay?.shift_id === 0)));
    }
    const currentNotice = (smartEnabled || route) ? shownNotice.current : null;
    const notice = currentNotice && (!filter || matches(state.orders?.[currentNotice.id])) ? currentNotice : null;
    let feedOrderIds: string[] | undefined;
    if (state.replay && state.stage === "offer") {
      const notices = new Set(state.notification_ids);
      const now = clock.now();
      const active = state.visible.filter(id => {
        const item = state.orders?.[id];
        if (!item || !matches(item)) return false;
        if (!route && (state.replay?.shift_id === 0 || state.replay?.manual_feed_at !== undefined && state.feed_ids?.includes(id))) {
          return Boolean(item);
        }
        const deadline = state.replay?.shift_id || route
          ? notices.has(id) ? item?.notification_expires_at_ms : item?.feed_expires_at_ms
          : undefined;
        return item && (item.fare_paused_at_ms !== undefined || deadline === undefined || deadline > now);
      });
      const displayed = state.earnings?.offer ? [state.earnings.offer.order] :
        route ? active.filter(id => id === enrouteOrder) :
        [
          ...(showFeed && !showDemand ? (state.feed_ids ?? active.filter(id => !notices.has(id))).filter(id => active.includes(id)) : []),
          ...(notice && notice.deadline > now && active.includes(notice.id) ? [notice.id] : []),
        ];
      feedOrderIds = [...new Set(displayed)].slice(0, 2);
    }
    return { session: session.current, revision: revision.current, request_id: crypto.randomUUID(),
      ...mapSelection.current, district_drive: Boolean(route),
      map_zone: !showDemand && !route ? relocation?.zone : undefined,
      ...(relocation?.district && !showDemand && !route ? { map_district: relocation.district, map_event_id: null } : {}),
      driver_position: replaySession ? undefined : route ? drivePosition(route, clock.now()) : position,
      feed_order_ids: feedOrderIds, enroute_order: enrouteOrder, smart_enabled: smartEnabled,
      opened_feed_order: openedFeedOrder.current?.id, opened_feed_fare: openedFeedOrder.current?.fare,
      displayed_order_versions: serverState.current.order_versions,
      destination_zone: filter && "zone" in filter ? filter.zone : undefined,
      shown_notice: notice?.id, shown_notice_deadline: notice?.deadline, shown_notice_fare: notice?.fare };
  }

  useEffect(() => {
    if (session.current) return;
    const id = crypto.randomUUID();
    session.current = id;
    resume.current = openHomeFeed(id).then(state => { sync(state); })
      .catch(() => setError("Не удалось загрузить демо. Восстанавливаем соединение."));
  }, [apiOrigin]);

  async function openHomeFeed(id: string, signal?: AbortSignal) {
    const response = await fetch(`${apiOrigin}/api/demo/feed/${id}/`, { method: "PUT", signal, credentials: "include" });
    if (!response.ok) throw new Error("Не удалось загрузить демо.");
    return (await response.json() as ReplaySession).state;
  }

  async function readFeed(sessionId: string, signal?: AbortSignal, method: "GET" | "PUT" = "GET") {
    const response = await fetch(`${apiOrigin}/api/demo/replay/${sessionId}/`, { cache: "no-store", signal, method, credentials: "include" });
    if (!response.ok) throw new Error("Не удалось обновить заказы.");
    return (await response.json() as ReplaySession).state;
  }
  const pollFeed = useEffectEvent(readFeed);
  const recoverHomeFeed = useEffectEvent(async (id: string, signal: AbortSignal) => {
    await resume.current;
    if (serverState.current.replay) return pollFeed(id, signal);
    const state = await openHomeFeed(id, signal);
    if (!signal.aborted) setError("");
    return state;
  });
  const syncReplay = useEffectEvent(sync);
  useEffect(() => {
    if (replaySession?.state.replay?.started_at === null) return;
    if (replaySession) syncReplay(replaySession.state);
    const replaySessionId = session.current;
    let alive = true;
    let polling = false;
    let timer: number | undefined;
    const controller = new AbortController();
    async function poll() {
      polling = true;
      try {
        const sent = performance.now();
        const state = await (replaySession ? pollFeed(replaySessionId, controller.signal)
          : recoverHomeFeed(replaySessionId, controller.signal));
        if (!alive) return;
        syncReplay(state, sent);
        if (serverState.current.replay_ended) return;
      } catch {
        if (!alive) return;
      } finally {
        polling = false;
      }
      timer = window.setTimeout(poll, 1000);
    }
    function resumePolling() {
      if (document.hidden || polling || serverState.current.replay_ended) return;
      window.clearTimeout(timer);
      void poll();
    }
    timer = window.setTimeout(poll, 1000);
    document.addEventListener("visibilitychange", resumePolling);
    window.addEventListener("online", resumePolling);
    return () => {
      alive = false;
      controller.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", resumePolling);
      window.removeEventListener("online", resumePolling);
    };
  }, [apiOrigin, replaySession]);

  const openLinkedDrive = useEffectEvent((district: YakutskDistrict) => void command({ action: "demand_depart", district }));
  useEffect(() => {
    const url = new URL(window.location.href);
    const district = url.searchParams.get("district");
    if (!isDistrict(district)) return;
    let live = true;
    Promise.resolve(resume.current).then(() => {
      if (!live) return;
      url.searchParams.delete("district");
      window.history.replaceState(window.history.state, "", url);
      openLinkedDrive(district);
    });
    return () => { live = false; };
  }, []);

  function command(data: RideCommand) {
    // The next click needs the revision returned by the preceding action.
    const result = Promise.resolve(resume.current).then(() => applyCommand(data));
    resume.current = result.then(() => {}, () => {});
    return result;
  }

  async function applyCommand(data: RideCommand) {
    if (!serverState.current.replay) return;
    setError("");
    try {
      const sent = performance.now();
      const { data: result } = await axios.post<Omit<DemoReply, "state"> & { state: ReplaySnapshot }>(
        apiOrigin + "/api/demo/command/", { ...context(), ...data }, { withCredentials: true },
      );
      const resolvingOffer = data.action === "earnings_step" && serverState.current.earnings?.offer;
      const sendingOffer = data.action === "accept" || data.action === "bid";
      sync(result.state, sent);
      if ((resolvingOffer || sendingOffer) && (result.state.stage === "offer" || result.state.stage === "trip") && !result.state.earnings?.offer && result.answer) {
        setDriveNotice(result.answer);
      }
      return result;
    } catch {
      setError("Не удалось получить результат. Проверьте соединение и повторите действие.");
    }
  }

  function displayOrder(item: ReplayOrder): Order {
    const demo = demoOrders.find(order => order.id === item.id);
    return {
      ...item, suggestedFare: item.suggested_fare, counterLimit: item.counter_limit, minutes: item.pickup_minutes, tripMinutes: item.trip_minutes,
      pausedAt: item.fare_paused_at_ms,
      photo: demo?.photo ?? teamPhotos[Number(BigInt(item.id) % BigInt(teamPhotos.length))],
      distance: `${new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 }).format(item.pickup_m / 1000)} км`,
      orderVersion: snapshot.order_versions?.[item.id],
      noticeDeadline: snapshot.notification_ids?.includes(item.id) ? item.notification_expires_at_ms : undefined,
      feedDeadline: item.feed_expires_at_ms, feedStartedAt: item.feed_started_at_ms,
      reason: demo?.reason ?? (snapshot.notification_ids?.includes(item.id) ? "Смарт-уведомление" : "Лента заказов"),
      tripKm: demo?.tripKm ?? 0, x: demo?.x ?? 0, y: demo?.y ?? 0, dropoff: demo?.dropoff ?? { x: 0, y: 0 },
    };
  }
  const availableOrders = Object.values(snapshot.orders ?? {}).map(displayOrder);
  const noticeOrder = (item: Order) => {
    const raw = snapshot.orders?.[item.id];
    return raw?.notification_terms ? displayOrder({ ...raw, ...raw.notification_terms }) : item;
  };
  const order = availableOrders.find(item => item.id === snapshot.order) ?? availableOrders[0] ?? demoOrders[0];
  const { stage, messages, price } = snapshot;
  const arrival = `Здравствуйте! Я на месте. ${order.meeting}.`;
  const onRide = stage === "pickup" || stage === "waiting" || stage === "trip";
  const arriveInDistrict = useEffectEvent(() => stopDrive(true));
  useEffect(() => {
    if (!drive) return;
    const offerDue = drive.phase === "driving" && !!drive.orderId;
    const delay = drive.startedAt + (offerDue ? 4500 : travelDuration) - clock.now();
    const timer = window.setTimeout(() => {
      if (currentDrive.current !== drive) return;
      if (offerDue) updateDrive({ ...drive, phase: "offered" });
      else arriveInDistrict();
    }, Math.max(0, delay));
    return () => window.clearTimeout(timer);
  }, [drive]);
  return { stage, messages, price, order, arrival, onRide, error, draft: snapshot.draft, legStartedAt: snapshot.legStartedAt,
    clock,
    serverRoute: snapshot.route_destination,
    setRoute: (destination: RouteDestination | null) => command(destination
      ? { action: "route_set", route_name: destination.name,
          ...("zone" in destination ? { route_zone: destination.zone } :
            { route_point: destination.point, route_osm: destination.osmAddress }) }
      : { action: "route_clear" }),
    showDemand, demand: snapshot.demand, mapInstruction, tripPrompt: snapshot.trip_prompt,
    relocation,
    toggleDemand: () => {
      if (snapshot.replay?.shift_id && !showDemand) {
        void command({ action: "demand_forecast", period: 0 });
      } else {
        setRelocation(null); setMapInstruction(undefined); setShowDemand(current => !current);
      }
    },
    rememberDistrict: (district: YakutskDistrict, period: 0 | 30, eventId: EventId | null) => {
      mapSelection.current = { map_district: district, map_period: period, map_event_id: eventId };
    },
    earnings: snapshot.earnings, completedFares: snapshot.completed_fares, completedTrips: snapshot.completed_trips,
    revision: snapshot.revision, sessionId: session.current, command, replay: snapshot.replay,
    replayEnded: snapshot.replay_ended, shiftEndedAt: snapshot.shift_ended_at_ms,
    workState: snapshot.work_state, smartEnabled: snapshot.smart_enabled, breakDue: snapshot.break_due,
    feedIds: snapshot.feed_ids,
    dismissedNotices, shownNotice, openedFeedOrder, noticeOrder, smartOrderIds: snapshot.smart_order_ids ?? snapshot.notification_ids ?? [],
    dismissSmartOrder: (item: Order) => {
      if (item.noticeDeadline !== undefined) {
        const deadline = item.noticeDeadline;
        setDismissedNotices(previous => ({ ...previous, [item.id]: deadline }));
        if (snapshot.replay?.shift_id === -1) {
          void command({ action: "notice_skip", order: item.id, notification_expires_at_ms: deadline });
        }
      }
    },
    submittedOrder: availableOrders.find(item => item.id === snapshot.earnings?.offer?.order),
    drive, driveNotice, position, pickupPath, cancelDrive: () => command({ action: "demand_cancel_route" }),
    context: async () => { await resume.current; return context(); }, sync,
    refreshFeed: async () => {
      await resume.current;
      const method = serverState.current.replay?.manual_feed_at === undefined ? "GET" : "PUT";
      sync(await readFeed(session.current, undefined, method));
    },
    setFarePaused: async (item: Order, paused: boolean) => {
      try {
        const response = await fetch(`${apiOrigin}/api/demo/replay/${session.current}/`, {
          method: "POST", credentials: "include", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ order: item.id, deadline: item.noticeDeadline ?? item.feedDeadline,
            from_feed: item.noticeDeadline === undefined, paused, revision: revision.current }),
        });
        const data = await response.json();
        if (data.state) sync(data.state);
        setError(response.ok ? "" : data.answer ?? "Не удалось изменить таймер.");
        return response.ok;
      } catch {
        setError("Не удалось изменить таймер. Проверьте соединение.");
        return false;
      }
    },
    visibleOrders: snapshot.visible.flatMap(id => availableOrders.filter(item => item.id === id)),
    respond: (item: Order, amount?: number) => command({ action: amount === undefined ? "accept" : "bid",
      order: item.id, notification_expires_at_ms: item.noticeDeadline, order_version: item.orderVersion,
      from_feed: Boolean(snapshot.replay?.shift_id && !item.noticeDeadline && !drive && item.pausedAt === undefined),
      ...(amount !== undefined ? { value: amount } : { expected_fare: item.fare }) }),
    dismiss: (id: Order["id"], deadline?: number) => command({ action: "decline", order: id, notification_expires_at_ms: deadline }),
    advance: () => command({ action: stage === "trip" ? "finish" : stage === "waiting" ? "start" : "arrive", order: order.id }),
    returnToOrders: (stars?: number) => command({ action: stars ? "rate" : "skip_rating", order: order.id, value: stars }),
    restartDemo: replaySession ? undefined : restartHomeDemo,
    messagePassenger: (text: string) => command({ action: "send_passenger", order: order.id, text }),
    notified: messages.some(message => message.text === arrival) };
}

function OrderMap({ ride, preview, embedded }: { ride: Ride; preview?: Order; embedded?: boolean }) {
  const order = preview ?? ride.order;
  const previewId = preview?.id;
  const origin = useMemo(() => {
    if (previewId && ride.drive) return drivePosition(ride.drive, ride.clock.now());
    if (previewId && ride.stage === "trip") return orderRoute(ride.order.id, ride.replay?.shift_id === 0).trip.at(-1)!;
    return ride.position;
  }, [previewId, ride.drive, ride.stage, ride.order.id, ride.replay?.shift_id, ride.position]);
  const schematic = Boolean(ride.replay?.shift_id) || (ride.replay?.shift_id === 0 && /^\d+$/.test(order.id));
  return <><MapFallback fallback={<SchematicOrderMap ride={ride} preview={preview} origin={origin} />}><RideMap ride={ride} preview={preview} origin={origin} embedded={embedded} /></MapFallback>
    {schematic && (preview || ride.stage !== "offer") && <span className="replay-route-caption">Демонстрационный маршрут</span>}
  </>;
}

function NavigationSketch({ coordinates, startedAt, duration, label, fixedProgress, pickup, dropoff, pickupLeg, followingLeg = [], clock }: {
  coordinates: RidePoint[]; startedAt: number; duration: number; label: string;
  clock: ReplayClock;
  fixedProgress?: number; pickup?: RidePoint; dropoff?: RidePoint; pickupLeg?: boolean; followingLeg?: RidePoint[];
}) {
  const [now, setNow] = useState(clock.now);
  useEffect(() => {
    if (fixedProgress !== undefined || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const timer = window.setInterval(() => setNow(clock.now()), 400);
    return () => window.clearInterval(timer);
  }, [clock, fixedProgress]);
  const points = [...coordinates, ...followingLeg, ...(pickup ? [pickup] : []), ...(dropoff ? [dropoff] : [])];
  const lngs = points.map(p => p[0]), lats = points.map(p => p[1]);
  const west = Math.min(...lngs), north = Math.max(...lats);
  const width = Math.max(.0001, Math.max(...lngs) - west), height = Math.max(.0001, north - Math.min(...lats));
  const project = ([lng, lat]: RidePoint) => [12 + 58 * (lng - west) / width, 16 + 65 * (north - lat) / height];
  const car = project(positionAlong(coordinates, fixedProgress ?? (now - startedAt) / duration));
  const end = project(coordinates[coordinates.length - 1]);
  return <div className="order-map" data-ride-route role="group" aria-label={label}>
    <CityMapBackground />
    <svg className="map-streets" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
      <polyline points={coordinates.map(point => project(point).join(",")).join(" ")} fill="none"
        stroke={pickupLeg ? rideRouteColors.pickup : rideRouteColors.trip} strokeWidth="4" vectorEffect="non-scaling-stroke" />
      {followingLeg.length > 0 && <polyline points={followingLeg.map(point => project(point).join(",")).join(" ")}
        fill="none" stroke={rideRouteColors.trip} strokeWidth="4" vectorEffect="non-scaling-stroke" />}
    </svg>
    {pickup && dropoff ? [pickup, dropoff].map((point, i) => {
      const [x, y] = project(point);
      return <span key={i} className="ride-place-icon scheme-place" data-destination={i === 1}
        style={{ left: x + "%", top: y + "%" }}>{i === 0 ? "А" : "Б"}</span>;
    }) : <span className="ride-place-icon scheme-place" style={{ left: end[0] + "%", top: end[1] + "%" }} aria-label={label}><MapPinned size={16} /></span>}
    <span className="map-driver" style={{ left: car[0] + "%", top: car[1] + "%" }} role="img" aria-label="Ваш автомобиль"><CarFront size={17} /></span>
  </div>;
}

function SchematicOrderMap({ ride, preview, origin }: { ride: Ride; preview?: Order; origin: RidePoint }) {
  const stage = preview ? "offer" : ride.stage;
  if (ride.drive && !preview) return <NavigationSketch {...ride.drive} clock={ride.clock} duration={travelDuration} label={ride.drive.exitName ?? `Маршрут в район «${ride.drive.district}»`} />;
  if (ride.replay && (preview || stage !== "offer")) {
    const legs = orderRoute((preview ?? ride.order).id, ride.replay.shift_id === 0);
    const approach = stage === "pickup" && ride.pickupPath ? ride.pickupPath : routeFrom(origin, legs.pickup);
    const pickupLeg = Boolean(preview) || stage === "pickup";
    const path = pickupLeg ? approach : legs.trip;
    return <NavigationSketch clock={ride.clock} coordinates={path} pickup={legs.trip[0]} dropoff={legs.trip[legs.trip.length - 1]}
      pickupLeg={pickupLeg} followingLeg={pickupLeg ? legs.trip : undefined}
      label="Карта маршрута" startedAt={ride.legStartedAt} duration={stage === "pickup" ? ride.order.minutes * 60_000 : 26000}
      fixedProgress={preview || stage === "waiting" ? 0 : stage === "completed" ? 1 : undefined} />;
  }
  if (stage === "pickup" && ride.pickupPath) {
    const { trip } = orderRoute(ride.order.id, ride.replay?.shift_id === 0);
    return <NavigationSketch clock={ride.clock} coordinates={ride.pickupPath} pickup={trip[0]} dropoff={trip[trip.length - 1]} followingLeg={trip}
      startedAt={ride.legStartedAt} duration={ride.order.minutes * 60_000} label={`Подача: ${ride.order.pickup}`} pickupLeg />;
  }
  const order = preview ?? ride.order;
  const completed = stage === "completed";
  const showJourney = stage === "trip" || completed;
  const car = ride.replay ? { x: 50, y: 60 } : completed ? order.dropoff : stage === "waiting" || stage === "trip" ? order : { x: 54.4, y: 75.8 };
  if (!ride.replay && (ride.onRide || completed || preview)) {
    // Street intersections on the local demo map, in viewBox units.
    const approach = order.id === "market" ? "196,197 190,180 138,188 130,146" : "196,197 190,180 225,175 213,86 263,78";
    const journey = order.id === "market" ? "130,146 125,120 219,105 223,104" : "263,78 213,86 208,48 83,57";
    return <div className="order-map pickup-map" data-ride-route role="group" aria-label="Карта маршрута">
      <svg className="map-streets" viewBox="0 0 360 260" preserveAspectRatio="none" aria-hidden="true">
        <defs><pattern id="pickup-blocks" width="35" height="28" patternUnits="userSpaceOnUse" patternTransform="rotate(-9)">
          <rect width="35" height="28" fill="#e0e4e7" /><rect x="1.5" y="1.5" width="32" height="25" rx="2" fill="#faf9f5" />
          <path d="M5 6h11v6H5z M21 4h8v15h-8z M7 16h10v6H7z" fill="#eeede8" />
        </pattern></defs>
        <rect width="360" height="260" fill="url(#pickup-blocks)" />
        <path d="M0 15 54 6 64 61 0 73Z M275 170 360 157 360 210 286 221Z" fill="#cfe6d1" />
        <g fill="none" strokeLinejoin="round" strokeLinecap="round">
          <defs><path id="pickup-roads" d="M-8 66 83 57 208 48 370 21 M-8 143 125 120 219 105 370 86 M-8 209 138 188 190 180 225 175 370 151 M103 -8 125 120 130 146 138 188 157 272 M198 -8 208 48 213 86 225 175 239 270 M-6 119 213 86 263 78 370 61 M143 270 196 197 190 180" /></defs>
          <use href="#pickup-roads" stroke="#d4d9de" strokeWidth="7" />
          <use href="#pickup-roads" stroke="#fff" strokeWidth="4.5" />
          <polyline points={journey} stroke={rideRouteColors.trip} strokeWidth="3" vectorEffect="non-scaling-stroke" />
          {!showJourney && stage !== "waiting" && <polyline points={approach} stroke={rideRouteColors.pickup} strokeWidth="3" vectorEffect="non-scaling-stroke" />}
        </g>
      </svg>
      <>
        <span className="pickup-landmark pickup-market" aria-hidden="true">Туймаада</span>
        <span className="pickup-landmark pickup-theatre" aria-hidden="true">Театр оперы</span>
        <span className="map-city">Якутск</span>
        <span className="ride-place-icon scheme-place" style={{ left: `${order.x}%`, top: `${order.y}%` }} role="img" aria-label={`Подача: ${order.pickup}`}>А</span>
        <span className="ride-place-icon scheme-place" data-destination="true" style={{ left: `${order.dropoff.x}%`, top: `${order.dropoff.y}%` }} role="img" aria-label={`Назначение: ${order.destination}`}>Б</span>
        <span className="map-driver" style={{ left: `${car.x}%`, top: `${car.y}%` }} role="img" aria-label="Ваш автомобиль"><CarFront size={18} /></span>
      </>
    </div>;
  }
  return <div className="order-map" role="group" aria-label="Схема районов и заказов">
    <CityMapBackground />
    <span className="map-city">Якутск</span>
    <span className="map-driver" style={{ left: `${car.x}%`, top: `${car.y}%` }} role="img" aria-label="Ваш автомобиль"><CarFront size={17}/></span>
  </div>;
}

type MapVoiceControls = {
  expanded: boolean;
  expand: () => void;
  avatarState: AvatarState;
  voiceStatus: string;
  status: string;
  muted: boolean;
  toggleMic: () => void;
  manual: boolean;
  finishPhrase: () => void;
  earningsControl: ReactNode;
  modeChoice?: ReactNode;
};

type MapAssistantProps = {
  mapVoice: MapVoiceControls | null;
  startVoice: () => void;
  endVoice: (source?: "assistant-button") => void;
  openChat: () => void;
  wakePhrase: { available: boolean; enabled: boolean; status: "off" | "starting" | "listening" | "error"; toggle: () => void };
};

const wakeHintStorageKey = "drivee-wake-hint-shown";
let wakeHintShown = false;

function MapControlTooltip({ label, autoLabel, children }: {
  label: string;
  autoLabel?: string;
  children: ReactNode;
}) {
  const trigger = useRef<HTMLButtonElement>(null);
  const [phone, setPhone] = useState<HTMLElement | null>(null);
  const [hoverOpen, setHoverOpen] = useState(false);
  const [automaticOpen, setAutomaticOpen] = useState(false);
  const showAutomatic = Boolean(autoLabel && automaticOpen);

  useEffect(() => {
    if (!autoLabel) {
      setAutomaticOpen(false);
      return;
    }
    let hideTimeout: number | undefined;
    const showTimeout = window.setTimeout(() => {
      const container = trigger.current?.closest<HTMLElement>(".driver-phone");
      if (!container || wakeHintShown) return;
      try {
        if (sessionStorage.getItem(wakeHintStorageKey)) return;
        sessionStorage.setItem(wakeHintStorageKey, "1");
      } catch {
        // Remember the hint in memory if storage is unavailable.
      }
      wakeHintShown = true;
      setPhone(container);
      setAutomaticOpen(true);
      hideTimeout = window.setTimeout(() => setAutomaticOpen(false), 3000);
    }, 0);
    return () => {
      window.clearTimeout(showTimeout);
      window.clearTimeout(hideTimeout);
    };
  }, [autoLabel]);

  return <Tooltip open={hoverOpen || showAutomatic} onOpenChange={open => {
    if (open) setPhone(trigger.current?.closest<HTMLElement>(".driver-phone") ?? null);
    else setAutomaticOpen(false);
    setHoverOpen(open);
  }}>
    <TooltipTrigger ref={trigger} asChild>{children}</TooltipTrigger>
    {phone && <TooltipContent container={phone} collisionBoundary={phone} side="left" sideOffset={6} collisionPadding={12}>
      {showAutomatic ? <span role="status">{autoLabel}</span> : label}
    </TooltipContent>}
  </Tooltip>;
}

function MapAssistant({ mapVoice, startVoice, endVoice, openChat, wakePhrase, children }: MapAssistantProps & { children?: ReactNode }) {
  const assistantExpanded = mapVoice?.expanded ?? false;
  const compact = Boolean(mapVoice && !assistantExpanded);
  const lastTap = useRef<number | null>(null);
  const pendingStop = useRef<number | undefined>(undefined);
  const expandOnStart = useRef(false);
  useEffect(() => () => window.clearTimeout(pendingStop.current), [compact]);
  useEffect(() => {
    if (!mapVoice || !expandOnStart.current) return;
    expandOnStart.current = false;
    mapVoice.expand();
  }, [mapVoice]);
  const assistantToggle = useRef<HTMLButtonElement>(null);
  const wakeOn = wakePhrase.enabled && wakePhrase.status !== "error";
  const micOn = mapVoice ? !mapVoice.muted : wakeOn;
  useMobileAssistantIntro(assistantToggle, Boolean(mapVoice));
  return <div className="map-controls" data-expanded={assistantExpanded} data-voice={Boolean(mapVoice)} onKeyDown={event => {
    if (event.key === "Escape" && mapVoice) {
      window.clearTimeout(pendingStop.current);
      endVoice();
      assistantToggle.current?.focus();
    }
  }}>
    {assistantExpanded && mapVoice && <span className="map-assistant-orb"><AssistantAvatar state={mapVoice.avatarState} /></span>}
    {compact && mapVoice && mapVoice.avatarState !== "idle" &&
      <span className="map-compact-voice-status" role="status">{mapVoice.voiceStatus}</span>}
    <TooltipProvider delayDuration={250}>
      {(mapVoice || wakePhrase.available) ?
        <MapControlTooltip label={!mapVoice && wakePhrase.status === "error" ? "Разрешите доступ к микрофону" :
          micOn ? "Выключить микрофон" : "Включить микрофон"}
          autoLabel={!mapVoice && wakePhrase.status === "listening" ? "Скажите «Привет, Драйви»" : undefined}>
          <button type="button" className="map-wake-toggle" aria-label="Микрофон"
            aria-pressed={micOn} onClick={mapVoice ? mapVoice.toggleMic : wakePhrase.toggle}>
            {micOn ? <Mic size={19} aria-hidden="true" /> : <MicOff size={19} aria-hidden="true" />}
          </button>
        </MapControlTooltip> : <span className="map-wake-toggle" aria-hidden="true" style={{ display: "none" }} />
      }
      <MapControlTooltip label={compact ? "Нажмите, чтобы завершить. Дважды — для управления" : assistantExpanded ? "Завершить разговор" : "Говорить с помощником"}>
        <button ref={assistantToggle} type="button" className="assistant-entry" aria-expanded={assistantExpanded}
          aria-label={mapVoice ? "Завершить голосовой разговор" : "Начать голосовой разговор на карте"}
          aria-keyshortcuts={compact ? "ArrowDown" : undefined}
          onKeyDown={event => {
            if (event.key === "ArrowDown" && compact) {
              event.preventDefault();
              window.clearTimeout(pendingStop.current);
              mapVoice?.expand();
            }
          }}
          aria-controls="map-assistant-actions" onClick={event => {
            window.clearTimeout(pendingStop.current);
            if (assistantExpanded) {
              lastTap.current = null;
              if (event.detail <= 1) endVoice("assistant-button");
              return;
            }
            const now = event.timeStamp;
            const doubleTap = lastTap.current !== null && now - lastTap.current <= 400;
            if (!mapVoice) {
              if (doubleTap || event.detail > 1) {
                expandOnStart.current = true;
                lastTap.current = null;
                return;
              }
              startVoice();
            }
            else if (event.detail === 0) {
              lastTap.current = null;
              endVoice("assistant-button");
              return;
            } else if (doubleTap || event.detail > 1) {
              mapVoice.expand();
              lastTap.current = null;
              return;
            } else pendingStop.current = window.setTimeout(() => endVoice("assistant-button"), 400);
            lastTap.current = now;
          }}>
          {assistantExpanded ? <X size={18} aria-hidden="true" /> : <AssistantAvatar state={mapVoice?.avatarState} />}
        </button>
      </MapControlTooltip>
      {children}
    </TooltipProvider>
    {assistantExpanded && mapVoice?.modeChoice}
    <div id="map-assistant-actions" className="map-assistant-actions" hidden={!assistantExpanded}>
      {assistantExpanded && mapVoice && <span className="map-voice-status" role="status">{mapVoice.status}</span>}
      <button type="button" aria-label="Открыть чат" onClick={openChat}>
        <MessageCircle size={16} />
      </button>
      {mapVoice?.earningsControl}
      {mapVoice?.manual && <button className="manual-phrase" type="button" aria-label="Отправить запись" onClick={mapVoice.finishPhrase}><SendHorizontal size={16} /></button>}
    </div>
  </div>;
}

function StageTimer({ deadline, clock }: { deadline: number; clock: ReplayClock }) {
  const [now, setNow] = useState(clock.now);
  useEffect(() => {
    const tick = () => {
      const time = clock.now();
      setNow(time);
      if (time >= deadline) window.clearInterval(timer);
    };
    const timer = window.setInterval(tick, 250);
    tick();
    return () => window.clearInterval(timer);
  }, [clock, deadline]);
  const seconds = Math.max(0, Math.ceil((deadline - now) / 1000));
  return <strong role="timer">{Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}</strong>;
}

function TripStatus({ ride }: { ride: Ride }) {
  if (ride.stage === "waiting") return <div className="ride-stage-banner ride-wait-clock" aria-label="Ожидание пассажира">
    <StageTimer clock={ride.clock} deadline={ride.legStartedAt + 180_000} />
    <span role="img" aria-label="Ждём пассажира"><svg width="23" height="25" viewBox="0 0 24 26" fill="none" aria-hidden="true">
      <circle cx="14" cy="4" r="2.4" fill="currentColor" />
      <path d="m7 13 3-4 3-1 2 4 4 2m-6-6-2 8 4 4 1 4m-5-8-2 4-3 4" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg></span>
  </div>;
  return <div className="ride-stage-banner">
    {ride.stage === "trip" ? <b>Двигайтесь к месту назначения</b> : <>
      <b>Двигайтесь к пассажиру</b><StageTimer clock={ride.clock} deadline={ride.legStartedAt + ride.order.minutes * 60_000} />
      <small>Пожалуйста, не опаздывайте</small>
    </>}
  </div>;
}

function TripSummary({ ride, contact }: { ride: Ride; contact?: () => void }) {
  const { order } = ride;
  return <div className="active-trip-summary">
    <div className="demo-order-passenger"><Portrait photo={order.photo} />{order.passenger}</div>
    <div className="active-trip-addresses"><strong>{order.pickup}</strong><span>{order.destination}</span>
      <div><b>{ride.price} ₽</b> <span className="demo-payment-flag">Перевод</span></div>
    </div>
    {contact && <button type="button" className="ride-contact-icon" aria-label="Чат с пассажиром" onClick={contact}>
      <svg width="22" height="22" viewBox="0 0 28 28" aria-hidden="true">
        <Phone x="0" y="9" size={19} strokeWidth={2.5} />
        <MessageCircleMore x="11" y="0" size={17} strokeWidth={2.5} />
      </svg>
    </button>}
  </div>;
}

function FeedCountdown({ deadline, startedAt, clock }: { deadline: number; startedAt: number; clock: ReplayClock }) {
  const [elapsed] = useState(() => Math.max(0, clock.now() - startedAt));
  return <span aria-hidden="true" className="feed-countdown" style={{
    animationDuration: `${Math.max(0, deadline - startedAt)}ms`, animationDelay: `-${elapsed}ms`,
  }} />;
}

function OfferCard({ item, ride, sheetContainer, smart = false, smartVoice, openLocalDetails, closeLocalDetails, localDetailsOpen, covered }: {
  item: Order; ride: Ride; sheetContainer?: HTMLElement | null; smart?: boolean;
  smartVoice?: { avatarState?: AvatarState; toggle: () => void };
  openLocalDetails?: () => void; closeLocalDetails?: () => void; localDetailsOpen?: boolean; covered?: boolean;
}) {
  const waitingForPassenger = Boolean(ride.earnings?.offer);
  const deadline = item.noticeDeadline ?? item.feedDeadline;
  const canRespond = () => deadline === undefined || ride.clock.now() < deadline;
  const [fareInput, setFareInput] = useState<string | null>(null);
  const choosingFare = !covered && (item.pausedAt !== undefined || smart || Boolean(localDetailsOpen));
  const fareTrigger = useRef<HTMLButtonElement>(null);
  const workspace = sheetContainer ?? fareTrigger.current?.closest<HTMLElement>(".ride-workspace");
  const [sendingFare, setSendingFare] = useState(false);
  const csvOrder = Boolean(ride.replay?.shift_id);
  const fullscreen = fareInput === null;
  const dialogContainer = workspace?.closest<HTMLElement>(".demo-device-screen") ?? workspace;
  const [closing, setClosing] = useState(false);
  const opened = ride.openedFeedOrder;
  useLayoutEffect(() => {
    if (smart || !dialogContainer || !choosingFare || waitingForPassenger || closing) return;
    opened.current = { id: item.id, fare: item.fare };
    return () => { if (opened.current?.id === item.id) opened.current = null; };
  }, [opened, item.id, item.fare, dialogContainer, choosingFare, waitingForPassenger, closing, smart]);
  useEffect(() => {
    if (!choosingFare) setClosing(false);
    if (!smart || deadline === undefined) return;
    const timer = window.setTimeout(() => setClosing(true), Math.max(0, deadline - ride.clock.now()));
    return () => window.clearTimeout(timer);
  }, [choosingFare, deadline, ride.clock, smart]);
  const amount = Number(fareInput);
  const limit = item.counterLimit ?? 100000;
  const validFare = Number.isSafeInteger(amount) && amount >= item.fare && amount <= limit;
  function openFare() {
    if (!canRespond()) return;
    setFareInput(null);
    if (openLocalDetails) openLocalDetails();
    else void ride.setFarePaused(item, true);
  }
  async function sendOffer(price?: number) {
    if (sendingFare || !canRespond()) return;
    setSendingFare(true);
    try {
      await ride.respond(item, price);
    } finally {
      setSendingFare(false);
    }
  }
  let sheet: ReactNode = null;
  if (dialogContainer && choosingFare && !waitingForPassenger) {
    const first = item.suggestedFare > item.fare ? item.suggestedFare : Math.ceil(item.fare * 1.1 / 10) * 10;
    const step = Math.max(10, Math.round(item.fare / 100) * 10);
    const upperPrice = Math.floor(Math.min(first + step, limit) / 10) * 10;
    const lowerPrice = Math.min(Math.floor(first / 10) * 10, upperPrice - 10);
    const prices = [lowerPrice, upperPrice].filter(price => price > item.fare);
    const closeSheet = () => {
      if (sendingFare || closing) return;
      setClosing(true);
      window.setTimeout(async () => {
        if (closeLocalDetails) closeLocalDetails();
        else if (!await ride.setFarePaused(item, false)) setClosing(false);
      }, window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 200);
    };
    sheet = <Dialog.Root open={!closing} onOpenChange={open => { if (!open) closeSheet(); }}><Dialog.Portal container={dialogContainer}>
      <Dialog.Overlay className="fare-sheet-scrim" />
      <Dialog.Content asChild aria-describedby={undefined} onCloseAutoFocus={event => {
        if (fareTrigger.current) {
          event.preventDefault();
          fareTrigger.current.focus({ preventScroll: true });
        }
      }}><MapSheet className={`fare-picker demo-order-sheet ${fullscreen ? "demo-order-fullscreen" : ""} ${fareInput === null ? "" : "fare-manual"}`}>
      <Dialog.Title>{fareInput === null ? (smart ? "Новый заказ" : "Заказ") : "Своя цена"}</Dialog.Title>
      {smartVoice && fullscreen && <button type="button" className="smart-order-voice" aria-label="Голосовой помощник"
        aria-pressed={smartVoice.avatarState !== undefined} onClick={smartVoice.toggle}>
        <AssistantAvatar state={smartVoice.avatarState} />
      </button>}
      {fullscreen ? <>
        <div className="demo-order-sheet-map"><OrderMap ride={ride} preview={item} embedded /></div>
        <div className="demo-order-sheet-summary">
          <div className="demo-order-passenger"><Portrait photo={item.photo} />{!csvOrder && item.passenger}</div>
          <div className="demo-order-sheet-addresses">
            <p><span className="demo-order-address-marker" aria-label="Подача">А</span><strong>{item.pickup}</strong></p>
            <p><span className="demo-order-address-marker" data-destination aria-label="Назначение">Б</span>{item.destination}</p>
            <p className="demo-order-sheet-fare">{item.fare} ₽</p>
          </div>
        </div>
      </> : <strong>{item.pickup} → {item.destination}</strong>}
      {smart && deadline && <div className="demo-order-countdown"><FeedCountdown deadline={deadline} startedAt={deadline - (ride.replay?.shift_id === 0 && !ride.drive ? 20_000 : 15_000)} clock={ride.clock} /></div>}
      {fareInput === null ? <>
        <Button className={fullscreen ? "demo-order-accept" : undefined} disabled={sendingFare} onClick={() => void sendOffer()}>Принять за {item.fare} ₽</Button>
        <p className="fare-options-label">Предложите свою цену{fullscreen ? ":" : ""}</p>
        <div className="fare-options" role="group" aria-label="Предложить свою цену">
          {prices.map(price =>
            <button key={price} type="button" disabled={sendingFare} onClick={() => void sendOffer(price)}>{price} ₽</button>)}
          <button type="button" disabled={sendingFare} aria-label="Ввести свою сумму" onClick={() => setFareInput("")}><Pencil size={16} /></button>
        </div>
        <Button type="button" variant="secondary" disabled={sendingFare} onClick={closeSheet}>{smart ? "Пропустить" : "Закрыть"}</Button>
      </> : <form className="counter-fare-form" onSubmit={event => {
        event.preventDefault();
        if (validFare) void sendOffer(amount);
      }}>
        <label className="fare-amount"><span className="sr-only">Ваша цена в рублях</span>
          <input type="text" inputMode="numeric" autoFocus maxLength={6} pattern="[0-9]+" required
            style={{ width: `${Math.max(1, fareInput.length)}ch` }} value={fareInput} disabled={sendingFare}
            onChange={event => setFareInput(event.target.value.replace(/\D/g, ""))} />
          <span aria-hidden="true">₽</span>
        </label>
        <small>От {item.fare} до {limit} ₽</small>
        {fareInput === "" ? (
          <Button type="button" variant="secondary" disabled={sendingFare} onClick={closeSheet}>Закрыть</Button>
        ) : (
          <Button type="submit" disabled={!validFare || sendingFare}>Предложить</Button>
        )}
      </form>}
    </MapSheet></Dialog.Content></Dialog.Portal></Dialog.Root>;
  }
  if (smart) return sheet;
  return <article className="offer-card demo-order-row" data-csv-order={csvOrder || undefined}
    aria-label={`Заказ · ${item.passenger}`}>
    {sheet}
    <button ref={fareTrigger} type="button" className="demo-order-row-trigger"
      aria-haspopup="dialog" aria-expanded={choosingFare} disabled={waitingForPassenger || sendingFare} onClick={openFare}>
      <span className="demo-order-passenger"><Portrait photo={item.photo} />{!csvOrder && item.passenger}</span>
      <span className="demo-order-route">
        <strong>{item.pickup}</strong>
        <span>{item.destination}</span>
        <span className="demo-order-price">
          <strong>{item.fare} ₽</strong>
          {ride.earnings?.offer?.order === item.id && <span className="ride-bid-price"><Gavel size={12} aria-hidden="true" />{ride.earnings.offer.price}</span>}
          <small>≈ {item.distance}</small>
          <span className="demo-payment-flag"><span className="sr-only">Способ оплаты: </span>Перевод</span>
        </span>
      </span>
      <span className="demo-order-more"><EllipsisVertical size={17} aria-hidden="true" /></span>
    </button>
  </article>;
}

const noticeFadeMs = 220;

function SmartNotifications({ items, renderCard, clock }: {
  items: Order[]; renderCard: (item: Order) => ReactNode; clock: ReplayClock;
}) {
  const [cards, setCards] = useState(items);
  useEffect(() => {
    const now = clock.now();
    setCards(previous => [...items, ...previous.filter(old => old.noticeDeadline && old.noticeDeadline <= now &&
      now < old.noticeDeadline + noticeFadeMs && !items.some(item => item.id === old.id))]);
  }, [clock, items]);
  return cards.map(item => <Fragment key={item.id + ":" + item.noticeDeadline}>{renderCard(item)}</Fragment>);
}

export function DriverOrders({ ride, mapVoice, startVoice, startSmartVoice, endVoice, openChat, wakePhrase, smartEnabled, courierOnly, panel, statusToast, showEnRoute, onMapViewChange, enRouteDestination, assistantOpen }: MapAssistantProps & {
  assistantOpen: boolean;
  enRouteDestination: RouteDestination | null;
  ride: Ride; smartEnabled?: boolean; courierOnly?: boolean; panel?: ReactNode; statusToast?: string; showEnRoute?: boolean; onMapViewChange?: () => void;
  startSmartVoice: () => void;
}) {
  const [chat, setChat] = useState(false);
  const [draft, setDraft] = useState("");
  const { order, stage, messages } = ride;
  const rating = stage === "completed";
  const feedVisible = stage === "offer" || rating;
  const [reminder, setReminder] = useState(false);
  const prompt = ride.tripPrompt ?? (reminder && stage === "trip" ? "reminder" : null);
  const [customReason, setCustomReason] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [actionError, setActionError] = useState("");
  const pendingAction = useRef(false);
  const [expanded, setExpanded] = useState(false);
  const { showDemand } = ride;
  const [sheetContainer, setSheetContainer] = useState<HTMLDivElement | null>(null);
  const [localDetailsId, setLocalDetailsId] = useState<Order["id"] | null>(null);
  const [enRouteOpen, setEnRouteOpen] = useState(false);
  const [enRouteDraft, setEnRouteDraft] = useState("");
  const [enRouteError, setEnRouteError] = useState("");
  const byZone = Boolean(ride.replay?.shift_id);
  const [showSampleMap, setShowSampleMap] = useState(false);
  const selectedDestination = findRouteDestination(enRouteDraft, byZone);
  const enRouteTrigger = useRef<HTMLButtonElement>(null);
  const enRouteCancel = useRef<HTMLButtonElement>(null);
  const [refreshMessage, setRefreshMessage] = useState("");
  const pullStart = useRef<number | null>(null);
  const refreshing = useRef(false);
  const drive = ride.drive;
  const waitingForPassenger = Boolean(ride.earnings?.offer);
  const routeFilter = !drive && enRouteDestination && ("zone" in enRouteDestination) === byZone ? enRouteDestination : null;
  const placeMode = enRouteDestination && "mode" in enRouteDestination ? enRouteDestination.mode : undefined;
  const filterLabel = placeMode === "pickup" ? "Место посадки" : placeMode === "dropoff" ? "Место высадки" : "Заказы по пути";
  const offers = drive ? ride.visibleOrders.filter(item => item.id === drive.orderId && (drive.phase === "offered" || waitingForPassenger)) :
    routeFilter && !ride.serverRoute ? ride.visibleOrders.filter(item => item.pausedAt !== undefined ||
      matchesRouteFilter(routeFilter, ride.position, item, ride.replay?.shift_id === 0)) : ride.visibleOrders;
  const displayed = ride.replay && ride.submittedOrder
    ? [ride.submittedOrder, ...offers.filter(item => item.id !== ride.submittedOrder?.id)] : offers;
  const replaying = Boolean(ride.replay?.shift_id);
  const smartOrders = ride.smartOrderIds.flatMap(id => {
    const item = offers.find(offer => offer.id === id);
    return item?.noticeDeadline && !(ride.onRide && id === order.id) && ride.dismissedNotices[id] !== item.noticeDeadline ? [ride.noticeOrder(item)] : [];
  });
  const feedRank = new Map((ride.feedIds ?? []).map((id, index) => [id, index]));
  const feed = courierOnly ? [] : replaying && !drive ? displayed
    .filter(item => item.id === ride.submittedOrder?.id || item.pausedAt !== undefined || (ride.feedIds ? feedRank.has(item.id) : !item.noticeDeadline))
    .sort((first, second) => (feedRank.get(first.id) ?? -1) - (feedRank.get(second.id) ?? -1)) : displayed;
  const toast = ride.driveNotice || statusToast;
  const detailsOpen = offers.some(item => item.id === localDetailsId || item.pausedAt !== undefined);
  const showSmart = (Boolean(drive) || smartEnabled) && !assistantOpen && (stage === "offer" || stage === "trip") && !waitingForPassenger &&
    !enRouteOpen && !chat && !prompt && toast !== "Спасибо за оценку";
  const routeOrder = drive && offers.find(item => item.id === drive.orderId);
  const smartOrder = showSmart ? (routeOrder ? ride.noticeOrder(routeOrder) :
    smartOrders.find(item => item.id !== localDetailsId && item.pausedAt === undefined)) : undefined;
  const smartId = smartOrder?.id;
  const smartDeadline = smartOrder?.noticeDeadline;
  const smartFare = smartOrder?.fare;
  const shownNotice = ride.shownNotice;
  useLayoutEffect(() => {
    if (smartId && smartDeadline && smartFare !== undefined) shownNotice.current = { id: smartId, deadline: smartDeadline, fare: smartFare };
    else if (!assistantOpen || stage !== "trip" || !smartEnabled || waitingForPassenger) shownNotice.current = null;
  }, [shownNotice, smartId, smartDeadline, smartFare, assistantOpen, stage, smartEnabled, waitingForPassenger]);
  useLayoutEffect(() => () => { shownNotice.current = null; }, [shownNotice]);
  useEffect(() => {
    if (!refreshMessage || refreshMessage === "Обновляем заказы…") return;
    const timer = window.setTimeout(() => setRefreshMessage(""), 1800);
    return () => window.clearTimeout(timer);
  }, [refreshMessage]);
  async function refreshOrders() {
    if (refreshing.current) return;
    refreshing.current = true;
    setRefreshMessage("Обновляем заказы…");
    try {
      await ride.refreshFeed();
      setRefreshMessage("Заказы обновлены");
    } catch {
      setRefreshMessage("Не удалось обновить заказы");
    } finally {
      refreshing.current = false;
    }
  }
  function refreshAfterPull(scrollTop: number, y: number | undefined) {
    if (pullStart.current === null || y === undefined || scrollTop > 0 || y - pullStart.current < 64) return;
    pullStart.current = null;
    void refreshOrders();
  }
  const renderCard = (item: Order) => <OfferCard key={item.id} item={item} ride={ride}
    sheetContainer={sheetContainer} covered={Boolean(smartOrder)}
    smartVoice={{ avatarState: mapVoice?.avatarState, toggle: mapVoice ? endVoice : startVoice }}
    openLocalDetails={item.feedDeadline ? undefined : () => setLocalDetailsId(item.id)}
    closeLocalDetails={item.feedDeadline ? undefined : () => setLocalDetailsId(null)}
    localDetailsOpen={!item.feedDeadline && localDetailsId === item.id} />;
  const switchLabel = showDemand ? "Вернуться в ленту" : "Открыть карту спроса";
  const SwitchIcon = showDemand ? ClipboardList : MapPinned;
  const assistant = <MapAssistant mapVoice={mapVoice} startVoice={startVoice} endVoice={endVoice} openChat={openChat} wakePhrase={wakePhrase}>
    {!ride.onRide && !drive && stage !== "completed" && <MapControlTooltip label={switchLabel}>
      <button type="button" className="map-view-switch" aria-label={switchLabel} onClick={() => { onMapViewChange?.(); ride.toggleDemand(); }}>
        <SwitchIcon size={21} aria-hidden="true" />
      </button>
    </MapControlTooltip>}
  </MapAssistant>;
  function openPassengerChat() {
    if (mapVoice && !ride.earnings?.enabled) endVoice();
    setChat(true);
  }
  const history = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (chat && history.current) history.current.scrollTop = history.current.scrollHeight;
  }, [chat, messages.length]);
  const trip = stage === "trip";
  async function changePrompt(action: "request_cancel" | "request_finish" | "dismiss_trip_prompt", remind = false) {
    if (pendingAction.current) return;
    pendingAction.current = true;
    setSubmitting(true);
    setActionError("");
    setCustomReason(null);
    try {
      const result = await ride.command({ action, order: order.id });
      if (!result) setActionError("Не удалось изменить заказ. Попробуйте ещё раз.");
      else setReminder(remind && !result.state.trip_prompt);
    } finally {
      pendingAction.current = false;
      setSubmitting(false);
    }
  }
  const quickReplies = trip ? ["Скоро будем на месте", "Хорошо"] : ["Я на месте", "У какого входа вы ждёте?"];
  async function submitStage(action: "advance" | "rating" | { cancelReason: string }, stars?: number) {
    if (pendingAction.current) return;
    pendingAction.current = true;
    setSubmitting(true);
    setActionError("");
    try {
      const result = await (action === "rating" ? ride.returnToOrders(stars) :
        typeof action === "object" ? ride.command({ action: "cancel_trip", order: order.id, text: action.cancelReason }) : ride.advance());
      if (!result || result.state.stage === stage) {
        setActionError(result?.answer || "Не удалось сохранить. Попробуйте ещё раз.");
        return;
      }
      setReminder(false);
      setExpanded(false);
      setDraft("");
    } finally {
      pendingAction.current = false;
      setSubmitting(false);
    }
  }
  if (chat && ride.onRide) return <section className="driver-phone" aria-label="Чат с пассажиром">
    <header className="phone-header">
      <button className="ride-back" aria-label="Вернуться к заказу" onClick={() => setChat(false)}><ArrowLeft size={20} /></button>
      <Portrait photo={order.photo} />
      <div><h2>{order.passenger}</h2><p>Пассажир · демозаказ</p></div>
    </header>
    <div ref={history} className="passenger-history" role="log" aria-label="Сообщения пассажиру">
      {messages.length === 0 && <p className="passenger-empty">Начните переписку с пассажиром.</p>}
      {messages.map((message, index) => <p key={index} className="phone-message from-driver">{message.text}
        <time dateTime={new Date(message.time).toISOString()}>{new Date(message.time).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" })}</time></p>)}
    </div>
    <div className="phone-suggestions">{quickReplies.map(reply => <button key={reply} onClick={() => setDraft(reply === "Я на месте" ? ride.arrival : reply)}>{reply}</button>)}</div>
    <form className="phone-compose" onSubmit={event => {
      event.preventDefault(); ride.messagePassenger(draft); setDraft("");
    }}>
      <input aria-label="Сообщение пассажиру" placeholder="Сообщение пассажиру" value={draft} onChange={event => setDraft(event.target.value)} />
      <button type="submit" aria-label="Отправить пассажиру" disabled={!draft.trim()}><SendHorizontal size={18} /></button>
    </form>
  </section>;

  const title = trip ? "Активная поездка" : ride.onRide ? "Принятый заказ" : "Новые заказы";
  const enRouteVisible = showEnRoute && stage === "offer" && !drive && !showDemand && !ride.replayEnded;
  return <section className="driver-phone" aria-label={ride.onRide ? title : "Карта заказов"}>
    <h2 className="sr-only">{title}</h2>
    <div className="ride-workspace" data-stage={stage}
      data-advice-ready={stage === "offer" && !ride.replayEnded && !ride.workState && !showDemand && !drive &&
        !assistantOpen && !panel && !smartOrder && !detailsOpen && !enRouteOpen && !chat && !prompt || undefined}
      data-feed-view={feedVisible && !drive && !showDemand || undefined} ref={setSheetContainer}>
      {ride.onRide && <header className="ride-active-top">
        {trip && ride.earnings?.offer && <span className="ride-next-order" role="status">
          {ride.earnings.offer.confirmed ? "Следующий заказ подтверждён" : "Отклик отправлен. Ждём ответа пассажира"}
        </span>}
        <button type="button" disabled={submitting}
        onClick={() => void changePrompt("request_cancel")}>Отменить поездку</button></header>}
      <div className="ride-map-area">
        {showDemand && !drive && !ride.onRide ? <section className={shiftStyles.workingDemand} aria-label="Карта спроса и заработка">
          {byZone && showSampleMap ? <DemandView mapControls={assistant} instruction={undefined}
              onTarget={ride.rememberDistrict}
              onPlan={() => { setShowSampleMap(false); void ride.command({ action: "demand_plan" }); }}
              onBackToArchive={() => setShowSampleMap(false)} />
            : ride.mapInstruction?.action === "demand_plan" && !isDistrict(ride.mapInstruction.district)
            ? <>{byZone && <OrderMap ride={ride} />}<ShiftPlanCard instruction={ride.mapInstruction} controls={assistant}
                onBackToDemand={byZone ? () => void ride.command({ action: "demand_forecast", period: 0 }) : undefined}
                onPlan={(weekday, hour) => void ride.command({ action: "demand_plan", weekday, hour })} /></>
            : byZone ? <><OrderMap ride={ride} /><MapSheet className={shiftStyles.districtTip} aria-label="Спрос по зонам">
                <div className={shiftStyles.phoneMapTools}>{assistant}</div>
                <h3>Спрос по зонам</h3>
                <p role="status">{ride.mapInstruction?.plan_text}</p>
                <div className={shiftStyles.options} role="group" aria-label="Период спроса">
                  {([0, 30] as const).map(period => <button type="button" key={period}
                    aria-pressed={ride.mapInstruction?.period === period}
                    onClick={() => void ride.command({ action: "demand_forecast", period })}>
                    {period ? "Через полчаса" : "Сейчас"}
                  </button>)}
                </div>
                {ride.mapInstruction?.district && <Button onClick={() => void ride.command({ action: "demand_depart" })}>Искать заказы по пути</Button>}
                <Button variant="secondary" onClick={() => void ride.command({ action: "demand_plan" })}>Когда выйти на линию</Button>
                <Button variant="secondary" onClick={() => setShowSampleMap(true)}>Демокарта и мероприятия</Button>
              </MapSheet></> : <DemandView mapControls={assistant} instruction={ride.mapInstruction} onTarget={ride.rememberDistrict}
                onPlan={(weekday, hour) => void ride.command({ action: "demand_plan", weekday, hour })}
                onDepart={district => { void ride.command({ action: "demand_depart", district }); }} />}
        </section> : <>{(!feedVisible || drive) && <OrderMap ride={ride} />}
          {ride.onRide && <TripStatus ride={ride} />}{assistant}</>}
      </div>
      {showSmart && (
        <SmartNotifications clock={ride.clock} items={smartOrder ? [smartOrder] : []} renderCard={item => (
          <OfferCard smart item={item} ride={ride} sheetContainer={sheetContainer}
            smartVoice={{ avatarState: mapVoice?.avatarState, toggle: mapVoice ? endVoice : startSmartVoice }}
            closeLocalDetails={() => drive ? void ride.dismiss(item.id, item.noticeDeadline) : ride.dismissSmartOrder(item)} />
        )} />
      )}
      {drive && <MapSheet className="district-drive-sheet" aria-label="Маршрут в район"><div className="district-drive-bar">
        <div role="status"><strong>{drive.exitName ?? `В район «${drive.district}»`}</strong><small>{waitingForPassenger ? "Ждём подтверждения пассажира…" : "Поиск заказов включён"}</small></div>
        <Button variant="secondary" onClick={ride.cancelDrive}>Отменить маршрут</Button>
      </div></MapSheet>}
      {ride.onRide ? <MapSheet className="ride-sheet" aria-label="Демозаказ" toggle={{ expanded, onClick: () => setExpanded(!expanded) }}>
        <TripSummary ride={ride} contact={openPassengerChat} />
        {expanded && <div className="ride-details"><small>Место встречи</small><p>{order.meeting}</p>
          <button className="ride-note" onClick={() => { setDraft(trip ? "Где вам удобнее выйти?" : "У какого входа вы ждёте?"); openPassengerChat(); }}>
            <MessageSquareText size={16} />{trip ? "Уточнить место высадки" : "Уточнить место встречи"}<ChevronRight size={16} />
          </button></div>}
        {actionError && !prompt && <p role="alert">{actionError}</p>}
        <Button className="ride-next" disabled={submitting} onClick={() => trip ? void changePrompt("request_finish") : void submitStage("advance")}>
          {trip ? "Завершить поездку" : stage === "waiting" ? "Начать поездку" : "Я на месте"}
        </Button>
      </MapSheet> : !showDemand && !drive && <div className="order-feed"
        role="region" aria-label="Предложения пассажиров" tabIndex={feed.length > 2 ? 0 : undefined}
        onTouchStart={!drive ? event => {
          pullStart.current = event.currentTarget.scrollTop <= 0 && event.touches.length === 1 ? event.touches[0].clientY : null;
        } : undefined}
        onTouchMove={!drive ? event => {
          refreshAfterPull(event.currentTarget.scrollTop, event.touches[0]?.clientY);
        } : undefined}
        onTouchCancel={() => { pullStart.current = null; }}
        onTouchEnd={!drive ? event => {
          refreshAfterPull(event.currentTarget.scrollTop, event.changedTouches[0]?.clientY);
          pullStart.current = null;
        } : undefined}>
        {feed.map(item => renderCard(drive ? ride.noticeOrder(item) : { ...item, noticeDeadline: undefined }))}
        {!feed.length && !ride.error && <div className="demo-order-search" role="status">
          {!courierOnly && !ride.replayEnded && !routeFilter && <span className="demo-search-spinner" aria-hidden="true" />}
          {ride.replayEnded ? "Смена завершена" : courierOnly ? "Курьерских заказов пока нет" :
            routeFilter ? placeMode === "pickup" ? "Пока нет заказов с посадкой здесь" :
              placeMode === "dropoff" ? "Пока нет заказов с высадкой здесь" : "Пока нет заказов по пути" : "Поиск заказов"}
        </div>}
        {!feed.length && ride.error && <div className="offer-card empty-offers">
          {ride.restartDemo && <Button variant="secondary" onClick={ride.restartDemo}>Повторить демо</Button>}
        </div>}
      </div>}
      {enRouteVisible && sheetContainer && <Dialog.Root open={enRouteOpen} onOpenChange={setEnRouteOpen}>
        <div className="enroute-control" data-active={Boolean(enRouteDestination)}>
          {enRouteDestination ? <>
            <div role="status"><strong>{filterLabel}</strong><small>
              {"point" in enRouteDestination && enRouteDestination.osmAddress
                ? <a href={`https://www.openstreetmap.org/?mlat=${enRouteDestination.point[1]}&mlon=${enRouteDestination.point[0]}#map=18/${enRouteDestination.point[1]}/${enRouteDestination.point[0]}`}
                    target="_blank" rel="noreferrer" title="Открыть в OpenStreetMap">{enRouteDestination.name} · OSM</a>
                : enRouteDestination.name}
            </small></div>
            <button type="button" ref={enRouteCancel} aria-label={placeMode === "pickup" || placeMode === "dropoff" ? "Снять фильтр места" : "Выключить заказы по пути"} onClick={() => {
              void ride.setRoute(null).then(() =>
                requestAnimationFrame(() => enRouteTrigger.current?.focus({ preventScroll: true })));
            }}>
              <X size={12} aria-hidden="true" />
            </button>
          </> : <Dialog.Trigger ref={enRouteTrigger} type="button">
            <Route size={19} aria-hidden="true" /> Заказы по пути
          </Dialog.Trigger>}
        </div>
        <Dialog.Portal container={sheetContainer}>
          <Dialog.Overlay className="fare-sheet-scrim" />
          <Dialog.Content asChild aria-describedby={undefined} onCloseAutoFocus={event => {
            const target = enRouteCancel.current ?? enRouteTrigger.current;
            if (target) {
              event.preventDefault();
              target.focus({ preventScroll: true });
            }
          }}>
            <MapSheet className="fare-picker demo-order-sheet enroute-sheet">
              <Dialog.Title>Заказы по пути</Dialog.Title>
              <form onSubmit={async event => {
                event.preventDefault();
                if (!selectedDestination && byZone) {
                  setEnRouteError("Введите номер зоны.");
                  return;
                }
                setEnRouteError("");
                const response = selectedDestination ? await ride.setRoute(selectedDestination) :
                  await ride.command({ action: "route_lookup", text: enRouteDraft });
                if (response?.state.route_destination && response.answer === "Включила поиск заказов по пути.") setEnRouteOpen(false);
                else setEnRouteError(response?.answer || "Не удалось включить фильтр.");
              }}>
                <label className="enroute-address">
                  <span className="sr-only">{byZone ? "Зона назначения" : "Адрес назначения"}</span>
                  <MapPin size={18} aria-hidden="true" />
                  <input type="text" value={enRouteDraft} onChange={event => {
                    setEnRouteDraft(event.target.value);
                    setEnRouteError("");
                  }}
                    placeholder={byZone ? "Номер зоны" : "Куда едем?"}
                    aria-invalid={Boolean(enRouteError)} aria-describedby={enRouteError ? "enroute-error" : undefined}
                    inputMode={byZone ? "numeric" : "text"}
                    autoComplete="off" enterKeyHint="go" required />
                </label>
                {enRouteError && <p id="enroute-error" role="alert">{enRouteError}</p>}
                <Button type="submit" disabled={!enRouteDraft.trim()}>Поехать</Button>
              </form>
            </MapSheet>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>}
      {panel}
      {!assistantOpen && (rating || (ride.onRide && prompt)) && sheetContainer && <Dialog.Root open onOpenChange={open => {
        if (open || pendingAction.current) return;
        if (rating) void submitStage("rating");
        else if (ride.tripPrompt) void changePrompt("dismiss_trip_prompt");
        else setReminder(false);
      }}>
        <Dialog.Portal container={sheetContainer.closest<HTMLElement>(".demo-device-screen") ?? sheetContainer}>
          <Dialog.Overlay className="fare-sheet-scrim trip-scrim" />
          <Dialog.Content asChild aria-describedby={undefined}>
            <MapSheet className="trip-dialog" data-cancel={!rating && prompt === "cancel" || undefined}>
              {!rating && prompt === "finish" && <TripSummary ride={ride} />}
              <div className="trip-dialog-header">
                <Dialog.Title>{rating ? "Оцените заказ" : prompt === "finish" ? "Вы выполнили заказ?" :
                  prompt === "cancel" ? "Почему вы отменили заказ?" :
                  "Завершите заказ, когда довезёте пассажира"}</Dialog.Title>
                <button className="trip-dialog-assistant" type="button"
                  aria-label={mapVoice ? "Завершить голосовой разговор" : "Позвать Драйви"}
                  aria-pressed={Boolean(mapVoice)} onClick={() => mapVoice ? endVoice("assistant-button") : startVoice()}>
                  <AssistantAvatar state={mapVoice?.avatarState} />
                </button>
              </div>
              {rating ? <>
                <div className="ride-rating" role="group" aria-label="Оценка заказа">
                  {[1, 2, 3, 4, 5].map(value => <button key={value} type="button" disabled={submitting}
                    aria-label={`${value} из 5`} onClick={() => void submitStage("rating", value)}><Star fill="currentColor" /></button>)}
                </div>
                <Button variant="secondary" disabled={submitting} onClick={() => void submitStage("rating")}>Пропустить</Button>
              </> : prompt === "cancel" ? <>
                {customReason === null ? <>
                  {["Отказываюсь выполнить заказ", "Ложный вызов", "Сломалась машина", "Неверный адрес"].map(reason =>
                    <Button key={reason} disabled={submitting} onClick={() => void submitStage({ cancelReason: reason })}>{reason}</Button>)}
                  <Button onClick={() => setCustomReason("")} disabled={submitting}>Причина отмены</Button>
                </> : <form className="trip-reason-form" onSubmit={event => {
                  event.preventDefault();
                  if (customReason.trim()) void submitStage({ cancelReason: customReason.trim() });
                }}>
                  <label htmlFor="trip-reason">Причина отмены</label>
                  <textarea id="trip-reason" autoFocus required maxLength={500} value={customReason}
                    disabled={submitting} onChange={event => setCustomReason(event.target.value)} />
                  <Button type="submit" disabled={submitting || !customReason.trim()}>Отменить заказ</Button>
                </form>}
                <Button variant="secondary" disabled={submitting} onClick={() => void changePrompt("dismiss_trip_prompt")}>Отмена</Button>
              </> : prompt === "reminder" ? <Button variant="secondary" onClick={() => setReminder(false)}>Закрыть</Button> : <>
                <Button disabled={submitting} onClick={() => void submitStage("advance")}>Да</Button>
                <Button variant="secondary" disabled={submitting} onClick={() => void changePrompt("dismiss_trip_prompt", true)}>Нет</Button>
              </>}
              {actionError && <p role="alert">{actionError}</p>}
            </MapSheet>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>}
      {refreshMessage && <p className="demo-feed-refresh" role="status">{refreshMessage}</p>}
      {toast && <p key={toast} className="demo-driver-toast" data-driver-update={Boolean(statusToast)} data-sent={toast === "Предложение отправлено" || undefined} role="status">
        {toast === "Предложение отправлено" && <Check size={22} strokeWidth={3.5} aria-hidden="true" />}{toast}</p>}
    </div>
  </section>;
}
