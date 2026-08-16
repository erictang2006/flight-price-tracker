export default function TripPriceHistorySummary({ history }) {
  const latest = history[history.length - 1];
  const lowest = history.reduce((best, h) => (!best || h.price < best.price ? h : best), null);
  const highest = history.reduce((best, h) => (!best || h.price > best.price ? h : best), null);

  return (
    <div className="price-history-summary">
      <div className="summary-stat">
        <span className="summary-label">Current/latest best</span>
        <span className="summary-value" title="Displayed round-trip price">
          ${latest.price} <span className="summary-source">({latest.source})</span>
        </span>
      </div>
      <div className="summary-stat">
        <span className="summary-label">Lowest recorded</span>
        <span className="summary-value" title="Displayed round-trip price">
          ${lowest.price} <span className="summary-source">({lowest.source})</span>
        </span>
      </div>
      <div className="summary-stat">
        <span className="summary-label">Highest recorded</span>
        <span className="summary-value" title="Displayed round-trip price">
          ${highest.price} <span className="summary-source">({highest.source})</span>
        </span>
      </div>
    </div>
  );
}
