// Driving geometry from OSRM / OpenStreetMap, stored locally for the simulator.
import demoGeography from "./shift/data/yakutsk-demo-routes.json";
import { roadPath } from "./road-network";

export type RidePoint = [longitude: number, latitude: number];
type Legs = { pickup: RidePoint[]; trip: RidePoint[]; addresses?: [RidePoint, RidePoint] };
export const rideRouteColors = { pickup: "#298fda", trip: "#79c522" };

export const rideRoutes: Record<"market" | "theatre", Legs> = {
  market: {
    pickup: [
      [129.742408, 62.033173], [129.742073, 62.03315], [129.74191, 62.033139],
      [129.741701, 62.033249], [129.741411, 62.0334], [129.741261, 62.0334],
      [129.740848, 62.033342], [129.740384, 62.033593], [129.73936, 62.03314],
      [129.738777, 62.032882], [129.738128, 62.032594], [129.737665, 62.032389],
      [129.737169, 62.032169], [129.736975, 62.032084], [129.736818, 62.032014],
      [129.73562, 62.031484], [129.734473, 62.030976], [129.734404, 62.030945],
      [129.734166, 62.03084], [129.73058, 62.029248], [129.730462, 62.029319],
      [129.730243, 62.029528], [129.730067, 62.029633], [129.729965, 62.029712],
      [129.729852, 62.029798], [129.729478, 62.029652], [129.729221, 62.029558],
      [129.728788, 62.029408],
    ],
    trip: [
      [129.728788, 62.029408], [129.728716, 62.029383], [129.727903, 62.029041],
      [129.728031, 62.028974], [129.728069, 62.028895], [129.728033, 62.028828],
      [129.728124, 62.028781], [129.727778, 62.028632], [129.728298, 62.028367],
      [129.728439, 62.028295], [129.728601, 62.028201], [129.729087, 62.027939],
      [129.72918, 62.027889], [129.729728, 62.027598], [129.729971, 62.027473],
      [129.730164, 62.027372], [129.730208, 62.027348], [129.730286, 62.02731],
      [129.730495, 62.027197], [129.73072, 62.027288], [129.730805, 62.027323],
      [129.731495, 62.027614],
    ],
  },
  theatre: {
    pickup: [
      [129.742408, 62.033173], [129.742429, 62.033174], [129.742986, 62.033212],
      [129.743096, 62.032843], [129.743153, 62.032654], [129.743181, 62.032559],
      [129.743033, 62.032496], [129.742835, 62.032413], [129.742136, 62.032117],
      [129.741348, 62.031784], [129.740653, 62.031491], [129.740313, 62.031347],
      [129.739969, 62.031201], [129.739613, 62.031051], [129.739445, 62.030975],
      [129.739161, 62.030856], [129.738823, 62.030717], [129.738154, 62.030433],
      [129.737754, 62.030265], [129.736938, 62.029919], [129.736865, 62.029888],
      [129.736657, 62.029801], [129.736454, 62.029715], [129.736358, 62.029674],
      [129.73507, 62.029128], [129.734248, 62.028779], [129.733932, 62.028645],
      [129.732908, 62.028211], [129.732823, 62.028174], [129.73261, 62.028083],
      [129.73236, 62.027977], [129.732289, 62.027948], [129.730805, 62.027323],
      [129.73072, 62.027288], [129.730495, 62.027197], [129.730286, 62.027107],
      [129.730207, 62.027074], [129.729899, 62.026942], [129.729542, 62.026789],
      [129.727867, 62.026083], [129.727788, 62.02605], [129.727675, 62.026002],
      [129.72731, 62.025847], [129.72588, 62.025245], [129.725808, 62.025214],
      [129.725549, 62.025105], [129.725301, 62.024991], [129.725214, 62.024955],
      [129.724229, 62.024525], [129.724074, 62.024457], [129.723835, 62.024353],
      [129.723665, 62.024279], [129.723406, 62.024167], [129.722678, 62.023851],
      [129.722222, 62.023653], [129.722109, 62.023604], [129.721781, 62.023459],
      [129.721726, 62.023391], [129.721664, 62.02328], [129.721639, 62.02323],
      [129.721497, 62.022984], [129.721381, 62.022779], [129.721119, 62.022815],
      [129.721054, 62.022824], [129.720294, 62.022849], [129.720237, 62.022861],
      [129.719428, 62.022896], [129.719275, 62.022909], [129.719122, 62.023015],
    ],
    trip: [
      [129.719122, 62.023015], [129.719122, 62.023015], [129.71838, 62.023148],
      [129.717965, 62.02318], [129.717995, 62.023337], [129.718003, 62.023387],
      [129.718018, 62.023476], [129.71804, 62.023602], [129.718056, 62.023703],
      [129.718061, 62.023726], [129.718068, 62.023822], [129.71802, 62.023825],
      [129.716614, 62.023888], [129.716486, 62.023894], [129.716356, 62.0239],
      [129.715954, 62.02392], [129.715699, 62.023935], [129.714743, 62.02398],
      [129.714628, 62.023986], [129.714094, 62.024022], [129.713701, 62.024055],
      [129.7135, 62.024084], [129.713278, 62.024131], [129.713184, 62.024153],
      [129.712807, 62.024242], [129.712337, 62.024386], [129.711831, 62.024541],
      [129.711733, 62.024571], [129.711618, 62.024605], [129.711225, 62.024732],
      [129.711434, 62.024872], [129.711491, 62.024907], [129.711636, 62.024996],
      [129.711822, 62.025111], [129.712201, 62.025352], [129.71288, 62.025781],
      [129.71364, 62.026263], [129.71414, 62.026583], [129.71418, 62.026608],
      [129.714239, 62.026646], [129.715053, 62.027163], [129.715858, 62.027674],
      [129.715949, 62.027732], [129.716344, 62.027984], [129.716412, 62.028027],
      [129.716629, 62.028166], [129.716368, 62.028259], [129.7163, 62.028284],
      [129.716222, 62.028313], [129.715622, 62.028533], [129.715142, 62.02871],
      [129.714952, 62.028786], [129.715152, 62.028907], [129.715757, 62.029358],
      [129.716183, 62.029232], [129.716563, 62.029113], [129.716624, 62.029094],
    ],
  },
};

export const driverStart = rideRoutes.market.pickup[0];

export type RouteDestination = {
  name: string; point: RidePoint; osmAddress?: boolean; mode?: "pickup" | "dropoff" | "along";
} | { name: string; zone: number };

// The backend resolves Yakutsk addresses for both voice commands and manual input.
export function findRouteDestination(text: string, byZone = false): RouteDestination | undefined {
  if (!byZone) return;
  const value = text.toLowerCase().replace(/[^а-я0-9]+/gu, " ").trim().replace(/^зон[аеуы]\s+/u, "");
  const zone = /^\d+$/u.test(value) ? Number(value) : spokenZone(value);
  if (zone && Number.isSafeInteger(zone)) return { name: `Зона ${zone}`, zone };
}

function spokenZone(value: string) {
  const units = "ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать".split(" ");
  const tens = "ноль десять двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто".split(" ");
  const words = value.split(" ");
  if (words.length === 1 && units.includes(value)) return units.indexOf(value);
  const ten = tens.indexOf(words[0]);
  const unit = words.length === 1 ? 0 : units.indexOf(words[1]);
  if (ten >= 2 && unit >= 0 && unit <= 9 && words.length <= 2) return ten * 10 + unit;
}

export function isOrderOnTheWay(origin: RidePoint, destination: RidePoint, order: Legs) {
  const [pickup, dropoff] = order.addresses ?? [order.trip[0], order.trip.at(-1)!];
  // Same local distance approximation and detour limit as backend voice/work_area.py.
  const distance = (a: RidePoint, b: RidePoint) => Math.hypot((a[0] - b[0]) * 52.2, (a[1] - b[1]) * 111.2);
  const direct = distance(origin, destination);
  const remaining = distance(dropoff, destination);
  const detour = distance(origin, pickup) + distance(pickup, dropoff) + remaining - direct;
  return remaining < Math.min(direct, distance(pickup, destination)) && detour <= 1.2;
}

// Replay CSVs contain zone IDs only. Reuse local road geometry for the map animation.
function earlierPickup(legs: Legs): Legs {
  const stop = Math.floor(legs.pickup.length / 2);
  return { pickup: legs.pickup.slice(0, stop + 1), trip: [...legs.pickup.slice(stop), ...legs.trip.slice(1)] };
}

const replayRoutes = [rideRoutes.market, rideRoutes.theatre, earlierPickup(rideRoutes.market), earlierPickup(rideRoutes.theatre)];
const places: Record<string, { point: number[] }> = demoGeography.places;
function demoRoute(from: string, to: string): Legs {
  return {
    pickup: roadPath("start", from), trip: roadPath(from, to),
    addresses: [places[from].point as RidePoint, places[to].point as RidePoint],
  };
}
const demoLegs = demoGeography.routes.map(([from, to]) => ({
  forward: demoRoute(from, to), reverse: demoRoute(to, from),
}));

export function orderRoute(id: string, homeDemo = false): Legs {
  if (id === "market" || id === "theatre") return rideRoutes[id];
  if (homeDemo) {
    const number = Number(id);
    if (number >= 201) return demoLegs[(number - 201) % demoLegs.length].reverse;
    const initial = demoLegs[number - 104];
    if (initial) return initial.forward;
  }
  return replayRoutes[Number(BigInt(id) % BigInt(replayRoutes.length))];
}
