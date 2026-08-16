import { formatDuration, formatStops, formatTime } from "../format";

const SOURCES = ["Expedia", "Priceline", "CheapOair", "Trip.com", "Hotwire"];

function getCheapestPrice(offersBySource) {
  let cheapest = null;
  for (const offers of Object.values(offersBySource)) {
    for (const offer of offers || []) {
      if (typeof offer.price === "number" && (cheapest === null || offer.price < cheapest)) {
        cheapest = offer.price;
      }
    }
  }
  return cheapest;
}

export default function FlightCard({ flight, onSelectFlight, isWatched, onToggleWatch }) {
  const cheapestPrice = getCheapestPrice(flight.offers);

  return (
    <div className="flight-card">
      <div className="flight-card-header">
        <div className="flight-card-airline">{flight.airline}</div>
        {onToggleWatch && (
          <button
            className={`watch-button${isWatched ? " watching" : ""}`}
            onClick={onToggleWatch}
          >
            {isWatched ? "★ Watching" : "☆ Watch"}
          </button>
        )}
      </div>
      <div className="flight-card-times">
        {formatTime(flight.departure_time)} → {formatTime(flight.arrival_time)}
      </div>
      <div className="flight-card-meta">
        {formatStops(flight.stops)} • {formatDuration(flight.duration_minutes)}
        {flight.stops > 0 && flight.layover_airport_codes
          ? ` • via ${flight.layover_airport_codes}`
          : ""}
      </div>

      <div className="flight-card-offers">
        {SOURCES.map((source) => {
          const offers = flight.offers[source];
          if (!offers || offers.length === 0) {
            return (
              <div className="offer-row" key={source}>
                <span className="offer-source">{source}</span>
                <span className="offer-price">—</span>
              </div>
            );
          }
          return offers.map((offer, index) => {
            const isCheapest = offer.price === cheapestPrice;
            return (
              <div
                className={`offer-row${isCheapest ? " offer-row--cheapest" : ""}`}
                key={`${source}-${index}`}
              >
                <span className="offer-source">{source}</span>
                <span className="offer-price" title="Displayed round-trip price">
                  ${offer.price}
                </span>
              </div>
            );
          });
        })}
      </div>

      {onSelectFlight && (
        <button
          className="view-history-link"
          onClick={() => onSelectFlight(flight.flight_match_id)}
        >
          View Price History
        </button>
      )}
    </div>
  );
}
