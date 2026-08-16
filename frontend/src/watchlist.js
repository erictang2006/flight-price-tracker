import { useState } from "react";

const STORAGE_KEY = "watchedFlights"; // { [tripId]: string[] of flight_match_id }
// Isolated behind these functions so a future move to backend-persisted
// watchlists only touches this file, not the components that use it.

function readAll() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function writeAll(data) {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(data));
}

export function getWatchedFlightIds(tripId) {
  return readAll()[tripId] || [];
}

export function toggleWatchedFlight(tripId, flightMatchId) {
  const all = readAll();
  const current = all[tripId] || [];
  const next = current.includes(flightMatchId)
    ? current.filter((id) => id !== flightMatchId)
    : [...current, flightMatchId];
  all[tripId] = next;
  writeAll(all);
  return next;
}

export function useWatchedFlights(tripId) {
  const [watchedIds, setWatchedIds] = useState(() => new Set(getWatchedFlightIds(tripId)));

  function toggleWatch(flightMatchId) {
    const next = toggleWatchedFlight(tripId, flightMatchId);
    setWatchedIds(new Set(next));
  }

  return { watchedIds, toggleWatch };
}
