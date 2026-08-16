import { formatObservedAt } from "../format";

const SOURCES = ["Expedia", "Priceline", "CheapOair", "Trip.com", "Hotwire"];

function allObservations(history) {
  const rows = [];
  for (const source of SOURCES) {
    for (const offer of history[source] || []) {
      rows.push({ source, ...offer });
    }
  }
  return rows;
}

export default function PriceHistorySummary({ history }) {
  const observations = allObservations(history);

  const latest = observations.reduce((best, o) =>
    !best || new Date(o.observed_at) > new Date(best.observed_at) ? o : best
  , null);
  const lowest = observations.reduce((best, o) => (!best || o.price < best.price ? o : best), null);
  const highest = observations.reduce((best, o) => (!best || o.price > best.price ? o : best), null);

  // Among each source's own most recent observation, which source's latest is cheapest.
  const latestPerSource = SOURCES.map((source) => {
    const sourceObs = history[source] || [];
    if (sourceObs.length === 0) return null;
    return sourceObs.reduce((best, o) =>
      new Date(o.observed_at) > new Date(best.observed_at) ? o : best
    , { ...sourceObs[0], source });
  }).filter(Boolean);
  const cheapestLatest = latestPerSource.reduce(
    (best, o) => (!best || o.price < best.price ? o : best),
    null
  );

  return (
    <div className="price-history-summary">
      <div className="summary-stat">
        <span className="summary-label">Latest observed price</span>
        <span className="summary-value" title="Displayed round-trip price">
          ${latest.price} <span className="summary-source">({latest.source}, {formatObservedAt(latest.observed_at)})</span>
        </span>
      </div>
      <div className="summary-stat">
        <span className="summary-label">Lowest observed price</span>
        <span className="summary-value" title="Displayed round-trip price">
          ${lowest.price} <span className="summary-source">({lowest.source})</span>
        </span>
      </div>
      <div className="summary-stat">
        <span className="summary-label">Highest observed price</span>
        <span className="summary-value" title="Displayed round-trip price">
          ${highest.price} <span className="summary-source">({highest.source})</span>
        </span>
      </div>
      {cheapestLatest && (
        <div className="summary-note">
          {cheapestLatest.source} currently has the lowest latest observed price (${cheapestLatest.price}).
        </div>
      )}
    </div>
  );
}
