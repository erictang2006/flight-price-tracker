import { useState } from "react";
import { formatDateRange } from "../format";

export default function TripCard({ trip, onSelectTrip, onRemoveTrip, isSelected, onToggleSelect }) {
  const [confirming, setConfirming] = useState(false);
  const [status, setStatus] = useState("idle"); // idle | removing | error
  const [errorMessage, setErrorMessage] = useState("");

  function handleConfirmRemove() {
    setStatus("removing");
    onRemoveTrip(trip.id).catch((err) => {
      setErrorMessage(err.message);
      setStatus("error");
    });
    // No success handling needed here - a successful removal updates
    // TripsList's trips array, which unmounts this card entirely.
  }

  return (
    <div className="trip-card">
      <input
        type="checkbox"
        className="trip-card-checkbox"
        checked={isSelected}
        onChange={onToggleSelect}
      />
      <div className="trip-card-name">{trip.name}</div>
      <div className="trip-card-route">
        {trip.origin} → {trip.destination}
      </div>
      <div className="trip-card-dates">
        {formatDateRange(trip.departure_date, trip.return_date)}
      </div>

      {!confirming && (
        <div className="trip-card-actions">
          <button onClick={() => onSelectTrip(trip)}>View Flights</button>
          <button className="remove-trip-button" onClick={() => setConfirming(true)}>
            Remove
          </button>
        </div>
      )}

      {confirming && (
        <div className="trip-card-confirm">
          <p>Remove &ldquo;{trip.name}&rdquo; from tracked trips?</p>
          <p>Historical flight and price data for this trip is not deleted, and you can re-add it later.</p>
          {status === "error" && <p className="error-box">{errorMessage}</p>}
          <div className="trip-card-actions">
            <button
              onClick={() => {
                setConfirming(false);
                setStatus("idle");
              }}
              disabled={status === "removing"}
            >
              Cancel
            </button>
            <button
              className="remove-trip-button"
              onClick={handleConfirmRemove}
              disabled={status === "removing"}
            >
              {status === "removing" ? "Removing..." : "Remove Trip"}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
