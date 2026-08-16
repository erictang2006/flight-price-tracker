import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { formatObservedAt, formatTime } from "../format";

function CustomTooltip({ active, payload }) {
  if (!active || !payload || payload.length === 0) return null;
  const point = payload[0].payload;
  return (
    <div className="chart-tooltip">
      <div>{formatObservedAt(point.observed_at)}</div>
      <div>${point.price}</div>
      <div>{point.source}</div>
      <div>{point.airline}</div>
      <div>
        {formatTime(point.departure_time)} → {formatTime(point.arrival_time)}
      </div>
    </div>
  );
}

// Points on a continuous time axis land wherever their real timestamp
// falls - if many batches were collected close together, a fixed 100%
// width crams them on top of each other. Growing the chart's own width
// with the point count (inside a horizontally-scrollable wrapper) instead
// gives every point real, clickable separation regardless of how tightly
// clustered the underlying timestamps are.
const MIN_CHART_WIDTH = 640;
const WIDTH_PER_POINT = 70;

export default function TripPriceHistoryChart({ history, onSelectBatch }) {
  const data = history.map((h) => ({
    ...h,
    timestamp: new Date(h.observed_at).getTime(),
  }));
  const chartWidth = Math.max(MIN_CHART_WIDTH, data.length * WIDTH_PER_POINT);

  function ClickableDot(props) {
    const { cx, cy, payload } = props;
    return (
      <circle
        cx={cx}
        cy={cy}
        r={6}
        fill="#1a73e8"
        stroke="#fff"
        strokeWidth={1}
        style={{ cursor: onSelectBatch ? "pointer" : "default" }}
        onClick={() => onSelectBatch?.(payload.collection_batch_id)}
      />
    );
  }

  return (
    <div className="price-history-chart">
      <div className="price-history-chart-scroll">
        <ResponsiveContainer width={chartWidth} height={380}>
          <LineChart data={data} margin={{ top: 8, right: 24, bottom: 8, left: 8 }}>
            <CartesianGrid strokeDasharray="3 3" />
            <XAxis
              dataKey="timestamp"
              type="number"
              domain={["auto", "auto"]}
              tickFormatter={(t) => formatObservedAt(new Date(t).toISOString())}
            />
            <YAxis dataKey="price" tickFormatter={(p) => `$${p}`} />
            <Tooltip content={<CustomTooltip />} />
            <Line dataKey="price" stroke="#1a73e8" dot={<ClickableDot />} activeDot={<ClickableDot />} />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
