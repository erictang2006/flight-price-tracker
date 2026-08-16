import { useEffect, useState } from "react";
import { fetchTripBatchFlights, fetchTripPriceHistory } from "../api";
import { formatDateRange, formatObservedAt } from "../format";
import { useWatchedFlights } from "../watchlist";
import FilterControls from "./FilterControls";
import FlightCard from "./FlightCard";
import ResultsSummary from "./ResultsSummary";
import TripPriceHistoryChart from "./TripPriceHistoryChart";
import TripPriceHistorySummary from "./TripPriceHistorySummary";

export default function TripDetails({ trip, onBack, filters, setFilters, onSelectFlight }) {
  const { departAfter, maxStops, sortBy } = filters;
  const setDepartAfter = (value) => setFilters((f) => ({ ...f, departAfter: value }));
  const setMaxStops = (value) => setFilters((f) => ({ ...f, maxStops: value }));
  const setSortBy = (value) => setFilters((f) => ({ ...f, sortBy: value }));

  // Which historical batch (snapshot) is currently being browsed - the
  // single source of truth the main flight list, filters/sort, and the
  // All Flights/Watched tabs all read from. Defaults to the newest batch
  // once price history loads (see the history effect below); selecting a
  // row/chart-point below just reassigns this.
  const [selectedBatchId, setSelectedBatchId] = useState(null);
  const [selectedBatchObservedAt, setSelectedBatchObservedAt] = useState(null);

  const [status, setStatus] = useState("idle");
  const [flights, setFlights] = useState([]);
  const [collectionBatchId, setCollectionBatchId] = useState(null);
  const [errorMessage, setErrorMessage] = useState("");
  // The filters actually applied to the currently-displayed flight list -
  // captured at search time, not read live from the (possibly unapplied)
  // filter controls, so "Cheapest matching current filters" below always
  // matches what's on screen.
  const [appliedFilters, setAppliedFilters] = useState({ departAfter, maxStops, sortBy });

  const [viewMode, setViewMode] = useState("all");
  const { watchedIds, toggleWatch } = useWatchedFlights(trip.id);

  const [historyMode, setHistoryMode] = useState("overall");
  const [historyStatus, setHistoryStatus] = useState("loading");
  const [history, setHistory] = useState([]);
  const [historyErrorMessage, setHistoryErrorMessage] = useState("");

  // Fetches selectedBatchId's flights using an explicit filter snapshot -
  // never the live (possibly unapplied) filter controls. Two distinct
  // triggers call this: selecting a different batch (uses the
  // last-applied filters, so browsing snapshots never silently picks up
  // an edited-but-not-yet-Applied control) and clicking "Apply Filters"
  // (uses the live controls, then snapshots them into appliedFilters).
  function fetchBatchFlights(batchId, filterValues) {
    setStatus("loading");
    fetchTripBatchFlights(trip.id, batchId, {
      depart_after: filterValues.departAfter,
      max_stops: filterValues.maxStops,
      sort_by: filterValues.sortBy,
    })
      .then((data) => {
        setFlights(data.flights);
        setCollectionBatchId(data.collection_batch_id);
        setSelectedBatchObservedAt(data.observed_at);
        setStatus("success");
      })
      .catch((err) => {
        setErrorMessage(err.message);
        setStatus("error");
      });
  }

  function applyFilters() {
    const newApplied = { departAfter, maxStops, sortBy };
    setAppliedFilters(newApplied);
    if (selectedBatchId) {
      fetchBatchFlights(selectedBatchId, newApplied);
    }
  }

  // Reset selection when the trip itself changes (navigating to a
  // different trip) - the actual default batch id arrives via the price
  // history effect below, once it knows what the newest batch is.
  useEffect(() => {
    setSelectedBatchId(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trip]);

  useEffect(() => {
    if (selectedBatchId) {
      fetchBatchFlights(selectedBatchId, appliedFilters);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trip, selectedBatchId]);

  useEffect(() => {
    setHistoryStatus("loading");
    fetchTripPriceHistory(
      trip.id,
      historyMode === "filtered"
        ? { depart_after: appliedFilters.departAfter, max_stops: appliedFilters.maxStops }
        : {}
    )
      .then((data) => {
        setHistory(data.history);
        setHistoryStatus("success");
        // Only ever set the default once (first successful load) - never
        // override a batch the user has already explicitly selected.
        if (data.history.length > 0) {
          setSelectedBatchId((current) => current ?? data.history[data.history.length - 1].collection_batch_id);
        }
      })
      .catch((err) => {
        setHistoryErrorMessage(err.message);
        setHistoryStatus("error");
      });
  }, [trip, historyMode, appliedFilters]);

  const watchedFlights = flights.filter((f) => watchedIds.has(f.flight_match_id));
  const visibleFlights = viewMode === "all" ? flights : watchedFlights;

  const newestBatchId = history.length > 0 ? history[history.length - 1].collection_batch_id : null;
  const isViewingLatest = selectedBatchId === newestBatchId;

  return (
    <div>
      <button className="back-link" onClick={onBack}>
        ← Back to Trips
      </button>
      <h1>{trip.name}</h1>
      <h2>
        {trip.origin} → {trip.destination}
      </h2>
      <div className="trip-dates">
        {formatDateRange(trip.departure_date, trip.return_date)}
      </div>

      <h2>Price History</h2>
      <div className="history-mode-row">
        <label>
          History:
          <select value={historyMode} onChange={(e) => setHistoryMode(e.target.value)}>
            <option value="overall">Cheapest overall</option>
            <option value="filtered">Cheapest matching current filters</option>
          </select>
        </label>
      </div>

      {historyStatus === "loading" && <p>Loading price history...</p>}
      {historyStatus === "error" && (
        <p className="error-box">Could not load price history. {historyErrorMessage}</p>
      )}
      {historyStatus === "success" && history.length === 0 && (
        <p>No price history recorded yet.</p>
      )}
      {historyStatus === "success" && history.length > 0 && (
        <>
          <TripPriceHistorySummary history={history} />
          <TripPriceHistoryChart history={history} onSelectBatch={setSelectedBatchId} />

          <h3>Flights by Collection Time</h3>
          <div className="batch-list">
            {history.map((h) => (
              <button
                key={h.collection_batch_id}
                className={`batch-row-header${h.collection_batch_id === selectedBatchId ? " selected" : ""}`}
                onClick={() => setSelectedBatchId(h.collection_batch_id)}
              >
                <span>{formatObservedAt(h.observed_at)}</span>
                <span className="batch-row-price" title="Displayed round-trip price">
                  Cheapest: ${h.price}
                </span>
              </button>
            ))}
          </div>
        </>
      )}

      <FilterControls
        departAfter={departAfter}
        setDepartAfter={setDepartAfter}
        maxStops={maxStops}
        setMaxStops={setMaxStops}
        sortBy={sortBy}
        setSortBy={setSortBy}
        onApply={applyFilters}
      />

      {selectedBatchId && (
        <div className="viewing-indicator">
          Viewing: {formatObservedAt(selectedBatchObservedAt)}
          {!isViewingLatest && (
            <button className="jump-to-latest" onClick={() => setSelectedBatchId(newestBatchId)}>
              Jump to latest
            </button>
          )}
        </div>
      )}

      {status === "idle" && historyStatus === "success" && history.length === 0 && (
        <p>No flight data has been collected for this trip yet.</p>
      )}

      {status === "loading" && <p>Searching flights...</p>}

      {status === "error" && (
        <p className="error-box">Could not load flights. {errorMessage}</p>
      )}

      {status === "success" && (
        <>
          <div className="view-mode-tabs">
            <button
              className={viewMode === "all" ? "active" : ""}
              onClick={() => setViewMode("all")}
            >
              All Flights ({flights.length})
            </button>
            <button
              className={viewMode === "watched" ? "active" : ""}
              onClick={() => setViewMode("watched")}
            >
              Watched ({watchedIds.size})
            </button>
          </div>

          {viewMode === "all" && flights.length === 0 && (
            <p>No flights found for this search.</p>
          )}

          {viewMode === "watched" && visibleFlights.length === 0 && (
            <p>
              {watchedIds.size === 0
                ? "No watched flights yet. Star a flight to keep it here."
                : "No watched flights match the current filters."}
            </p>
          )}

          {visibleFlights.length > 0 && (
            <>
              {viewMode === "all" && (
                <ResultsSummary count={flights.length} collectionBatchId={collectionBatchId} />
              )}
              <div className="flight-list">
                {visibleFlights.map((flight) => (
                  <FlightCard
                    key={flight.flight_match_id}
                    flight={flight}
                    onSelectFlight={onSelectFlight}
                    isWatched={watchedIds.has(flight.flight_match_id)}
                    onToggleWatch={() => toggleWatch(flight.flight_match_id)}
                  />
                ))}
              </div>
            </>
          )}
        </>
      )}
    </div>
  );
}
