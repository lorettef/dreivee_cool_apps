"use client";

import { useEffect, useMemo, useState } from "react";
import { CarFront, Flag } from "lucide-react";
import { routeFrom, travelDuration } from "./district-navigation";
import { Map, MapMarker, MapRoute, MarkerContent, RouteMarker, RouteProgress, useMap } from "@/shared/ui/map";
import type { Ride } from "./demo-order";
import { MapCredits } from "./map-credits";
import { driverStart, orderRoute, rideRouteColors, type RidePoint } from "./ride-routes";

function CarMarker() {
  return <span className="ride-car-icon" role="img" aria-label="Ваш автомобиль"><CarFront size={18} aria-hidden="true" /></span>;
}

function PlaceMarker({ point, label, caption, distance, destination = false }: {
  point: RidePoint; label: string; caption?: string; distance?: string; destination?: boolean;
}) {
  return <MapMarker longitude={point[0]} latitude={point[1]} anchor={caption ? "center" : destination ? "bottom-left" : "bottom-right"}
    offset={caption ? undefined : [destination ? 3 : -3, -12]}>
    <MarkerContent><span className="ride-place-icon" data-destination={destination} title={label} role="img" aria-label={label}>
      {destination ? "Б" : "А"}{caption && <small className="demo-route-caption" aria-hidden="true">
        <span>{caption}</span>{distance && <span>{distance}</span>}
      </small>}
    </span></MarkerContent>
  </MapMarker>;
}

function MovingCar({ coordinates, startedAt, duration, clock, leg = "trip" }: {
  coordinates: RidePoint[]; startedAt: number; duration: number; leg?: keyof typeof rideRouteColors;
  clock: Ride["clock"];
}) {
  const [progress, setProgress] = useState(0);
  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const update = () => {
      const fraction = Math.min(1, Math.max(0, (clock.now() - startedAt) / duration));
      setProgress(fraction);
      if (fraction === 1) window.clearInterval(timer);
    };
    const timer = window.setInterval(update, 120);
    update();
    return () => window.clearInterval(timer);
  }, [clock, startedAt, duration]);
  return <MapRoute coordinates={coordinates} width={5} color={rideRouteColors[leg]} opacity={1} interactive={false} progress={progress}>
    <RouteProgress color={leg === "pickup" ? "#9ec9e7" : "#b6d88d"} />
    <RouteMarker at="progress"><MarkerContent><CarMarker /></MarkerContent></RouteMarker>
  </MapRoute>;
}

function RideCamera({ coordinates, accountForFeed, embedded }: { coordinates: RidePoint[]; accountForFeed: boolean; embedded: boolean }) {
  const { map } = useMap();
  useEffect(() => {
    if (!map) return;
    const feed = accountForFeed ? map.getContainer().closest(".ride-workspace")?.querySelector(".order-feed") : null;
    const frame = () => {
      const { clientHeight: height, clientWidth: width } = map.getContainer();
      if (!height || !width) return;
      const overlap = feed ? Math.max(0, feed.getBoundingClientRect().bottom - map.getContainer().getBoundingClientRect().top) : 0;
      if (coordinates.length === 1) {
        map.jumpTo({ center: coordinates[0], zoom: 14, padding: { top: Math.round(overlap), bottom: 0, left: 0, right: 0 } });
        return;
      }
      const bounds = coordinates.reduce<[RidePoint, RidePoint]>(([[west, south], [east, north]], [lng, lat]) =>
        [[Math.min(west, lng), Math.min(south, lat)], [Math.max(east, lng), Math.max(north, lat)]],
        [coordinates[0], coordinates[0]]);
      map.fitBounds(bounds, { duration: 0, maxZoom: 16, padding: {
        top: embedded ? Math.min(144, height * 0.42) : Math.min(52 + overlap, height * 0.76),
        bottom: Math.min(48, height * 0.19),
        left: Math.min(44, width * 0.2), right: Math.min(116, width * 0.36),
      } });
    };
    frame();
    map.on("resize", frame);
    const observer = feed ? new ResizeObserver(frame) : null;
    if (feed) observer?.observe(feed);
    return () => { observer?.disconnect(); map.off("resize", frame); };
  }, [map, coordinates, accountForFeed, embedded]);
  return null;
}

export function RideMap({ ride, preview, origin, embedded = false }: { ride: Ride; preview?: Ride["order"]; origin: RidePoint; embedded?: boolean }) {
  const stage = preview ? "offer" : ride.stage;
  const order = preview ?? ride.order;
  const legs = orderRoute(order.id, ride.replay?.shift_id === 0);
  const pickup = legs.trip[0];
  const dropoff = legs.trip[legs.trip.length - 1];
  const journey = stage === "trip" || stage === "completed";
  const approach = useMemo(() => routeFrom(origin, legs.pickup), [origin, legs]);
  const pickupPath = stage === "pickup" && ride.pickupPath ? ride.pickupPath : approach;
  const coordinates = journey ? legs.trip : pickupPath;
  const offers = stage === "offer";
  const moving = stage === "pickup" || stage === "trip";
  const stationaryCar = offers ? origin : journey ? dropoff : pickup;
  const drive = offers && !preview ? ride.drive : null;
  const hasRoute = !offers || Boolean(preview);
  const includeApproach = offers || stage === "pickup";
  const framePoints = useMemo(() => {
    if (drive) return drive.coordinates;
    if (!hasRoute) return [stationaryCar];
    return includeApproach ? [...pickupPath, ...legs.trip] : legs.trip;
  }, [drive?.coordinates, hasRoute, includeApproach, legs, pickupPath, stationaryCar]);
  const districtTarget = drive?.coordinates[drive.coordinates.length - 1];
  return <div className="order-map ride-live-map" data-ride-route={hasRoute || drive ? true : undefined} role="group" aria-label={offers ? "Карта заказов Якутска" : "Карта маршрута"}>
    <Map theme="light" center={driverStart} zoom={14} attributionControl={false} scrollZoom={false} dragRotate={false}
      touchPitch={false} maxPitch={0} interactive={stage !== "completed"}>
      <RideCamera coordinates={framePoints} embedded={embedded} accountForFeed={!embedded && Boolean(preview || (ride.replay?.shift_id && offers && !drive))} />
      {drive && districtTarget ? <>
        <MovingCar clock={ride.clock} coordinates={drive.coordinates} startedAt={drive.startedAt} duration={travelDuration} />
        <MapMarker longitude={districtTarget[0]} latitude={districtTarget[1]} anchor="bottom">
          <MarkerContent><span className="ride-place-icon" role="img" aria-label={drive.exitName ?? drive.district} title={drive.exitName ?? drive.district}><Flag size={16} /></span></MarkerContent>
        </MapMarker>
      </> : <>
      {hasRoute && <>
        {!journey && <MapRoute coordinates={legs.trip} width={4} color={rideRouteColors.trip} opacity={0.85} interactive={false} />}
        {offers && <MapRoute coordinates={approach} width={4} color={rideRouteColors.pickup} interactive={false} />}
        <PlaceMarker point={pickup} label={`Подача: ${order.pickup}`}
          caption={`${order.minutes} мин`} distance={order.distance} />
        <PlaceMarker point={dropoff} label={`Назначение: ${order.destination}`}
          caption={`${order.tripMinutes} мин`}
          distance={order.tripKm ? `${new Intl.NumberFormat("ru-RU").format(order.tripKm)} км` : undefined} destination />
      </>}
      {moving ? <MovingCar key={stage + order.id} clock={ride.clock} coordinates={coordinates} startedAt={ride.legStartedAt}
        duration={stage === "pickup" ? order.minutes * 60_000 : 26000} leg={stage === "pickup" ? "pickup" : "trip"} /> : <>
        {stage === "completed" && <MapRoute coordinates={coordinates} width={4} color={rideRouteColors.trip} interactive={false} />}
        <MapMarker longitude={stationaryCar[0]} latitude={stationaryCar[1]} offset={offers ? undefined : [-27, 0]}>
          <MarkerContent><CarMarker /></MarkerContent>
        </MapMarker>
      </>}
      </>}
    </Map>
    <MapCredits />
  </div>;
}
