import type { Ride } from "./demo-order";

const dateFormat = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short", timeZone: "Asia/Yakutsk" });
const timeFormat = new Intl.DateTimeFormat("ru-RU", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Yakutsk" });
const moneyFormat = new Intl.NumberFormat("ru-RU");

export function DriverIncome({ completedFares, completedTrips, archivedEarnings }: Pick<Ride, "completedFares" | "completedTrips"> & { archivedEarnings?: number }) {
  const trips = Object.entries(completedFares ?? {}).map(([id, fare]) => ({
    id, fare, ...completedTrips?.[id],
  })).sort((first, second) => (second.completed_at ?? 0) - (first.completed_at ?? 0));
  const days = new Map<string, typeof trips>();
  for (const trip of trips) {
    const day = trip.completed_at ? dateFormat.format(trip.completed_at) : "Дата не сохранена";
    const group = days.get(day);
    if (group) group.push(trip);
    else days.set(day, [trip]);
  }
  if (!days.size) days.set(dateFormat.format(Date.now()), []);

  return <section className="demo-driver-tab-panel demo-driver-income" aria-label="Доходы">
    <h2 className="sr-only">Доходы</h2>
    {archivedEarnings !== undefined && <details>
      <summary className="demo-income-day">Архивный итог всей смены</summary>
      <p className="demo-income-day"><strong>{moneyFormat.format(archivedEarnings)} ₽</strong></p>
    </details>}
    {[...days].map(([day, rows]) => <section key={day} aria-label={day}>
      <header className="demo-income-day">
        <h3>{day}</h3>
        <strong>{moneyFormat.format(rows.reduce((sum, trip) => sum + trip.fare, 0))} ₽</strong>
      </header>
      {!rows.length ? <p className="demo-income-empty">Завершённых поездок пока нет</p> :
        <ul className="demo-income-trips">{rows.map(trip => <li key={trip.id} className="demo-income-trip">
          <div className="demo-income-trip-header">
            {trip.completed_at ? <time dateTime={new Date(trip.completed_at).toISOString()}>{timeFormat.format(trip.completed_at)}</time> : <span />}
            <span>Выполнен</span>
          </div>
          {trip.pickup && trip.destination ? <div className="demo-income-route">
            <p><span className="demo-order-address-marker" aria-label="Подача">А</span>{trip.pickup}</p>
            <p><span className="demo-order-address-marker" data-destination aria-label="Назначение">Б</span>{trip.destination}</p>
          </div> : <p>Адреса поездки не сохранены</p>}
          <strong>{moneyFormat.format(trip.fare)} ₽</strong>
        </li>)}</ul>}
    </section>)}
  </section>;
}
