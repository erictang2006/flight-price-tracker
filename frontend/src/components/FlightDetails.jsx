import { useEffect, useState } from "react";
import { fetchFlightHistory } from "../api";
import { formatDateRange, formatDuration, formatStops, formatTime } from "../format";
import { useWatchedFlights } from "../watchlist";
import HistoryList from "./HistoryList";
import PriceHistoryChart from "./PriceHistoryChart";
import PriceHistorySummary from "./PriceHistorySummary";

const SOURCES = ["Expedia", "Priceline", "CheapOair", "Trip.com", "Hotwire"];

export default function FlightDetails({ flightMatchId, tripId, onBack }) {
  const { watchedIds, toggleWatch } = useWatchedFlights(tripId);
  const isWatched = watchedIds.has(flightMatchId);
  const [status, setStatus] = useState("loading");
  const [data, setData] = useState(null);
  const [errorMessage, setErrorMessage] = useState("");

  useEffect(() => {
    setStatus("loading");
    fetchFlightHistory(flightMatchId)
      .then((result) => {
        setData(result);
        setStatus("success");
      })
      .catch((err) => {
        setErrorMessage(err.message);
        setStatus("error");
      });
  }, [flightMatchId]);

  const totalObservations =
    data && SOURCES.reduce((sum, source) => sum + (data.history[source] || []).length, 0);

  return (
    <div>
      <button className="back-link" onClick={onBack}>
        ← Back to Flights
      </button>

      {status === "loading" && <p>Loading price history...</p>}

      {status === "error" && (
        <p className="error-box">Could not load price history. {errorMessage}</p>
      )}

      {status === "success" && (
        <>
          <div className="flight-card-header">
            <h1>{data.flight.airline}</h1>
            <button
              className={`watch-button${isWatched ? " watching" : ""}`}
              onClick={() => toggleWatch(flightMatchId)}
            >
              {isWatched ? "★ Watching" : "☆ Watch"}
            </button>
          </div>
          <h2>
            {data.flight.origin} → {data.flight.destination}
          </h2>
          <div className="trip-dates">
            {formatDateRange(data.flight.departure_date, data.flight.return_date)}
          </div>
          <div className="flight-details-meta">
            {formatTime(data.flight.departure_time)} → {formatTime(data.flight.arrival_time)}
            <br />
            {formatStops(data.flight.stops)} • {formatDuration(data.flight.duration_minutes)}
            {data.flight.stops > 0 && data.flight.layover_airport_codes
              ? ` • via ${data.flight.layover_airport_codes}`
              : ""}
          </div>

          <h2>Price History</h2>

          {totalObservations === 0 ? (
            <p>No price history recorded for this flight yet.</p>
          ) : (
            <>
              <PriceHistorySummary history={data.history} />
              <PriceHistoryChart history={data.history} />
              <HistoryList history={data.history} />
            </>
          )}
        </>
      )}
    </div>
  );
}
