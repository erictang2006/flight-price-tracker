export default function FilterControls({
  departAfter,
  setDepartAfter,
  maxStops,
  setMaxStops,
  sortBy,
  setSortBy,
  onApply,
}) {
  return (
    <div className="filter-controls">
      <label>
        Departure after
        <input
          type="text"
          placeholder="e.g. 17:00"
          value={departAfter}
          onChange={(e) => setDepartAfter(e.target.value)}
        />
      </label>

      <label>
        Max stops
        <select value={maxStops} onChange={(e) => setMaxStops(e.target.value)}>
          <option value="">Any</option>
          <option value="0">Nonstop</option>
          <option value="1">Max 1 stop</option>
          <option value="2">Max 2 stops</option>
        </select>
      </label>

      <label>
        Sort by
        <select value={sortBy} onChange={(e) => setSortBy(e.target.value)}>
          <option value="departure">Departure</option>
          <option value="cheapest">Cheapest</option>
          <option value="duration">Duration</option>
        </select>
      </label>

      <button onClick={onApply}>Apply Filters</button>
    </div>
  );
}
