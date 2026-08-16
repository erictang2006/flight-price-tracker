import { useEffect, useState } from "react";
import { fetchCollectionStatus } from "../api";

const TERMINAL = new Set(["success", "partial", "failed"]);

export default function CollectionStatus({ jobId, onDone }) {
  const [job, setJob] = useState(null);
  const [pollError, setPollError] = useState("");

  useEffect(() => {
    let cancelled = false;
    let intervalId = null;

    function poll() {
      fetchCollectionStatus(jobId)
        .then((data) => {
          if (cancelled) return;
          setJob(data);
          setPollError("");
          if (TERMINAL.has(data.status)) {
            clearInterval(intervalId);
          }
        })
        .catch((err) => {
          // A 404 (job vanished - e.g. the backend restarted mid-poll)
          // or a network error must not leave this screen stuck on
          // "Starting collection..." forever with no way out.
          if (cancelled) return;
          clearInterval(intervalId);
          setPollError(err.message);
        });
    }

    poll();
    intervalId = setInterval(poll, 1500);
    return () => {
      cancelled = true;
      clearInterval(intervalId);
    };
  }, [jobId]);

  // No job fetched yet AND polling already failed (e.g. immediate network
  // error, or the job_id was invalid from the start) - show the error with
  // a way back rather than an infinite "Starting collection..." spinner.
  if (!job && pollError) {
    return (
      <div className="collection-status">
        <p className="error-box">Could not load collection status. {pollError}</p>
        <button className="collection-done-button" onClick={onDone}>
          Back to Trips
        </button>
      </div>
    );
  }

  if (!job) return <p>Starting collection...</p>;

  const isTerminal = TERMINAL.has(job.status);

  return (
    <div className="collection-status">
      <h2>
        {isTerminal ? "Collection finished" : "Collecting prices..."} ({job.status})
      </h2>
      {/* pollError here means we HAD a job snapshot but polling later
          failed (e.g. the backend restarted mid-poll) - keep showing the
          last-known state instead of discarding it, plus an explanation
          and a way out. */}
      {pollError && (
        <p className="error-box">Lost connection to the collection job. {pollError}</p>
      )}
      {job.trips.map((trip) => (
        <div key={trip.trip_id} className="collection-status-trip">
          <div className="collection-status-trip-header">
            {trip.trip_name} — {trip.status}
          </div>
          <ul className="collection-status-sources">
            {trip.sources.map((s) => (
              <li key={s.source} className={`source-status source-status-${s.status}`}>
                {s.source}: {s.status}
                {s.status === "success" && ` (${s.row_count} rows)`}
                {(s.status === "failed" || s.status === "empty") && ` — ${s.error}`}
              </li>
            ))}
          </ul>
        </div>
      ))}
      {(isTerminal || pollError) && (
        <button className="collection-done-button" onClick={onDone}>
          Back to Trips
        </button>
      )}
    </div>
  );
}
