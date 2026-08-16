import { formatObservedAt } from "../format";

const SOURCES = ["Expedia", "Priceline", "CheapOair", "Trip.com", "Hotwire"];

export default function HistoryList({ history }) {
  return (
    <div className="history-list">
      {SOURCES.map((source) => (
        <div className="history-list-source" key={source}>
          <div className="history-list-source-name">{source}</div>
          {(history[source] || []).length === 0 ? (
            <div className="history-list-empty">No observations</div>
          ) : (
            history[source].map((offer, index) => (
              <div className="history-list-row" key={`${source}-${index}`}>
                <span>{formatObservedAt(offer.observed_at)}</span>
                <span title="Displayed round-trip price">${offer.price}</span>
              </div>
            ))
          )}
        </div>
      ))}
    </div>
  );
}
