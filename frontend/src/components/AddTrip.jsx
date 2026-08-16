import { useState } from "react";
import { createTrip } from "../api";

export default function AddTrip({ onSuccess, onCancel }) {
  const [name, setName] = useState("");
  const [origin, setOrigin] = useState("");
  const [destination, setDestination] = useState("");
  const [departureDate, setDepartureDate] = useState("");
  const [returnDate, setReturnDate] = useState("");
  const [status, setStatus] = useState("idle");
  const [errorMessage, setErrorMessage] = useState("");

  function handleSubmit() {
    setStatus("submitting");
    setErrorMessage("");
    createTrip({
      name,
      origin: origin.trim().toUpperCase(),
      destination: destination.trim().toUpperCase(),
      departure_date: departureDate,
      return_date: returnDate,
    })
      .then((trip) => {
        onSuccess(trip);
      })
      .catch((err) => {
        setErrorMessage(err.message);
        setStatus("error");
      });
  }

  return (
    <div>
      <h1>Add Trip</h1>

      <div className="add-trip-form">
        <label>
          Trip name
          <input type="text" value={name} onChange={(e) => setName(e.target.value)} />
        </label>

        <label>
          From
          <input
            type="text"
            value={origin}
            onChange={(e) => setOrigin(e.target.value.toUpperCase())}
            maxLength={3}
          />
        </label>

        <label>
          To
          <input
            type="text"
            value={destination}
            onChange={(e) => setDestination(e.target.value.toUpperCase())}
            maxLength={3}
          />
        </label>

        <label>
          Departure date
          <input
            type="date"
            value={departureDate}
            onChange={(e) => setDepartureDate(e.target.value)}
          />
        </label>

        <label>
          Return date
          <input type="date" value={returnDate} onChange={(e) => setReturnDate(e.target.value)} />
        </label>
      </div>

      {status === "error" && <p className="error-box">{errorMessage}</p>}

      <div className="add-trip-actions">
        <button onClick={onCancel} disabled={status === "submitting"}>
          Cancel
        </button>
        <button onClick={handleSubmit} disabled={status === "submitting"}>
          {status === "submitting" ? "Adding trip..." : "Add Trip"}
        </button>
      </div>
    </div>
  );
}
