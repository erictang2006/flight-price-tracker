const API_BASE = "http://localhost:8000";

async function getJson(path, params = {}) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== "") {
      query.set(key, value);
    }
  }
  const qs = query.toString();
  const response = await fetch(`${API_BASE}${path}${qs ? `?${qs}` : ""}`);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail || `Request failed (${response.status})`);
  }
  return response.json();
}

async function postJson(path, body) {
  const response = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const errorBody = await response.json().catch(() => null);
    throw new Error(errorBody?.detail || `Request failed (${response.status})`);
  }
  return response.json();
}

async function deleteJson(path) {
  const response = await fetch(`${API_BASE}${path}`, { method: "DELETE" });
  if (!response.ok) {
    const errorBody = await response.json().catch(() => null);
    throw new Error(errorBody?.detail || `Request failed (${response.status})`);
  }
  return response.json();
}

export const fetchTrips = () => getJson("/api/trips").then((r) => r.trips);
export const createTrip = (payload) => postJson("/api/trips", payload);
export const deleteTrip = (tripId) => deleteJson(`/api/trips/${tripId}`);
export const startCollection = (tripIds) => postJson("/api/collections", { trip_ids: tripIds });
export const fetchCollectionStatus = (jobId) => getJson(`/api/collections/${jobId}`);
export const fetchFlights = (params) => getJson("/api/flights", params);
export const fetchFlightHistory = (flightMatchId) =>
  getJson(`/api/flights/${flightMatchId}/history`);
export const fetchTripPriceHistory = (tripId, params) =>
  getJson(`/api/trips/${tripId}/price-history`, params);
export const fetchTripBatchFlights = (tripId, batchId, params) =>
  getJson(`/api/trips/${tripId}/batches/${batchId}/flights`, params);
