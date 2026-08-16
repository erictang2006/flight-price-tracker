import { useState } from "react";
import "./App.css";
import AddTrip from "./components/AddTrip";
import FlightDetails from "./components/FlightDetails";
import TripDetails from "./components/TripDetails";
import TripsList from "./components/TripsList";

const DEFAULT_TRIP_FILTERS = { departAfter: "", maxStops: "", sortBy: "departure" };

export default function App() {
  const [view, setView] = useState("trips");
  const [selectedTrip, setSelectedTrip] = useState(null);
  const [selectedFlightMatchId, setSelectedFlightMatchId] = useState(null);
  const [tripFilters, setTripFilters] = useState(DEFAULT_TRIP_FILTERS);
  const [tripsRefreshKey, setTripsRefreshKey] = useState(0);
  const [activeJobId, setActiveJobId] = useState(null);

  function handleSelectTrip(trip) {
    setSelectedTrip(trip);
    setTripFilters(DEFAULT_TRIP_FILTERS);
    setView("tripDetails");
  }

  function handleBackToTrips() {
    setView("trips");
    setSelectedTrip(null);
  }

  function handleSelectFlight(flightMatchId) {
    setSelectedFlightMatchId(flightMatchId);
    setView("flightDetails");
  }

  function handleBackToFlights() {
    setView("tripDetails");
    setSelectedFlightMatchId(null);
  }

  function handleAddTrip() {
    setView("addTrip");
  }

  function handleAddTripSuccess() {
    setTripsRefreshKey((k) => k + 1);
    setView("trips");
  }

  function handleCancelAddTrip() {
    setView("trips");
  }

  function handleCollectionStarted(jobId) {
    setActiveJobId(jobId);
  }

  // Called only when the user explicitly clicks "Back to Trips" on the
  // finished results screen - this is what returns to the normal trip
  // list. Collection completion never changes GET /api/trips (tracked
  // trip definitions are untouched by a collection run), so there's no
  // tripsRefreshKey bump here - see TripsList.jsx/CollectionStatus.jsx.
  function handleCollectionDone() {
    setActiveJobId(null);
  }

  return (
    <div className="app">
      {view === "trips" && (
        <TripsList
          key={tripsRefreshKey}
          onSelectTrip={handleSelectTrip}
          onAddTrip={handleAddTrip}
          activeJobId={activeJobId}
          onCollectionStarted={handleCollectionStarted}
          onCollectionDone={handleCollectionDone}
        />
      )}
      {view === "addTrip" && (
        <AddTrip onSuccess={handleAddTripSuccess} onCancel={handleCancelAddTrip} />
      )}
      {view === "tripDetails" && (
        <TripDetails
          trip={selectedTrip}
          onBack={handleBackToTrips}
          filters={tripFilters}
          setFilters={setTripFilters}
          onSelectFlight={handleSelectFlight}
        />
      )}
      {view === "flightDetails" && (
        <FlightDetails
          flightMatchId={selectedFlightMatchId}
          tripId={selectedTrip.id}
          onBack={handleBackToFlights}
        />
      )}
    </div>
  );
}
