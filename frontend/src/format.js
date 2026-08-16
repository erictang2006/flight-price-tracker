export function formatTime(hhmm) {
  if (!hhmm) return "—";
  const [hourStr, minute] = hhmm.split(":");
  const hour = parseInt(hourStr, 10);
  const period = hour >= 12 ? "PM" : "AM";
  const hour12 = hour % 12 === 0 ? 12 : hour % 12;
  return `${hour12}:${minute} ${period}`;
}

export function formatDuration(minutes) {
  if (minutes === null || minutes === undefined) return "—";
  const hours = Math.floor(minutes / 60);
  const mins = minutes % 60;
  return `${hours}h ${mins}m`;
}

export function formatStops(stops) {
  if (stops === 0) return "Nonstop";
  if (stops === 1) return "1 stop";
  return `${stops} stops`;
}

export function formatDateRange(departureDate, returnDate) {
  const options = { month: "short", day: "numeric", year: "numeric" };
  const depart = new Date(`${departureDate}T00:00:00`).toLocaleDateString("en-US", options);
  const ret = new Date(`${returnDate}T00:00:00`).toLocaleDateString("en-US", options);
  return `${depart} – ${ret}`;
}

export function formatObservedAt(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  const datePart = date.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  const timePart = date.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
  return `${datePart}, ${timePart}`;
}
