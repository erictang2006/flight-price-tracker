import { useEffect, useState } from "react";
import { deleteTrip, fetchTrips, startCollection } from "../api";
import CollectionStatus from "./CollectionStatus";
import TripCard from "./TripCard";

export default function TripsList({
  onSelectTrip,
  onAddTrip,
  activeJobId,
  onCollectionStarted,
  onCollectionDone,
}) {
  const [status, setStatus] = useState("loading");
  const [trips, setTrips] = useState([]);
  const [errorMessage, setErrorMessage] = useState("");
  const [selectedIds, setSelectedIds] = useState(new Set());
  const [collectStatus, setCollectStatus] = useState("idle"); // idle | starting | error
  const [collectError, setCollectError] = useState("");

  useEffect(() => {
    setStatus("loading");
    fetchTrips()
      .then((data) => {
        setTrips(data);
        setStatus("success");
      })
      .catch((err) => {
        setErrorMessage(err.message);
        setStatus("error");
      });
  }, []);

  function handleRemoveTrip(tripId) {
    return deleteTrip(tripId).then(() => {
      setTrips((prev) => prev.filter((t) => t.id !== tripId));
      setSelectedIds((prev) => {
        const next = new Set(prev);
        next.delete(tripId);
        return next;
      });
    });
  }

  function toggleSelect(tripId) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(tripId)) {
        next.delete(tripId);
      } else {
        next.add(tripId);
      }
      return next;
    });
  }

  function selectAll() {
    setSelectedIds(new Set(trips.map((t) => t.id)));
  }

  function clearSelection() {
    setSelectedIds(new Set());
  }

  function handleCollect() {
    setCollectStatus("starting");
    setCollectError("");
    startCollection([...selectedIds])
      .then((r) => {
        setCollectStatus("idle");
        setSelectedIds(new Set());
        onCollectionStarted(r.job_id);
      })
      .catch((err) => {
        setCollectStatus("error");
        setCollectError(err.message);
      });
  }

  if (activeJobId) {
    return <CollectionStatus jobId={activeJobId} onDone={onCollectionDone} />;
  }

  return (
    <div>
      <h1>Flight Price Tracker</h1>
      <div className="trips-header-row">
        <h2>Tracked Trips</h2>
        <button className="add-trip-button" onClick={onAddTrip}>
          + Add Trip
        </button>
      </div>

      {status === "loading" && <p>Loading tracked trips...</p>}

      {status === "error" && (
        <p className="error-box">Could not load tracked trips. {errorMessage}</p>
      )}

      {status === "success" && trips.length === 0 && <p>No tracked trips yet.</p>}

      {status === "success" && trips.length > 0 && (
        <>
          <div className="selection-bar">
            <button onClick={selectAll} disabled={trips.length === 0}>
              Select All
            </button>
            <button onClick={clearSelection} disabled={selectedIds.size === 0}>
              Clear
            </button>
            <button
              className="collect-button"
              onClick={handleCollect}
              disabled={selectedIds.size === 0 || collectStatus === "starting"}
            >
              {collectStatus === "starting"
                ? "Starting..."
                : `Collect Prices for ${selectedIds.size} Trip${selectedIds.size === 1 ? "" : "s"}`}
            </button>
          </div>
          {collectStatus === "error" && <p className="error-box">{collectError}</p>}

          <div className="trip-list">
            {trips.map((trip) => (
              <TripCard
                key={trip.id}
                trip={trip}
                onSelectTrip={onSelectTrip}
                onRemoveTrip={handleRemoveTrip}
                isSelected={selectedIds.has(trip.id)}
                onToggleSelect={() => toggleSelect(trip.id)}
              />
            ))}
          </div>
        </>
      )}
    </div>
  );
}
