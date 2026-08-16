import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { formatObservedAt } from "../format";

const SOURCE_COLORS = {
  Expedia: "#1a73e8",
  Priceline: "#e8871a",
  CheapOair: "#1aa864",
  "Trip.com": "#a81ae8",
  Hotwire: "#d81a4a",
};

const SOURCES = ["Expedia", "Priceline", "CheapOair", "Trip.com", "Hotwire"];

function CustomTooltip({ active, payload }) {
  if (!active || !payload || payload.length === 0) return null;
  const point = payload[0].payload;
  return (
    <div className="chart-tooltip">
      <div>{point.source}</div>
      <div>${point.price}</div>
      <div>{formatObservedAt(point.observed_at)}</div>
    </div>
  );
}

// Same reasoning as TripPriceHistoryChart: points sit at their real
// timestamp on a continuous axis, so closely-clustered observations get
// crammed together at a fixed 100% width. Sizing the chart's width off
// the busiest source's point count (inside a horizontally-scrollable
// wrapper) instead gives every point real, distinguishable separation.
const MIN_CHART_WIDTH = 640;
const WIDTH_PER_POINT = 70;

export default function PriceHistoryChart({ history }) {
  const seriesBySource = SOURCES.map((source) => ({
    source,
    data: (history[source] || []).map((offer) => ({
      ...offer,
      source,
      timestamp: new Date(offer.observed_at).getTime(),
    })),
  })).filter((s) => s.data.length > 0);

  if (seriesBySource.length === 0) {
    return null;
  }

  const busiestSeriesLength = Math.max(...seriesBySource.map((s) => s.data.length));
  const chartWidth = Math.max(MIN_CHART_WIDTH, busiestSeriesLength * WIDTH_PER_POINT);

  return (
    <div className="price-history-chart">
      <div className="price-history-chart-scroll">
        <ResponsiveContainer width={chartWidth} height={400}>
          <LineChart margin={{ top: 8, right: 24, bottom: 8, left: 8 }}>
            <CartesianGrid strokeDasharray="3 3" />
            <XAxis
              dataKey="timestamp"
              type="number"
              domain={["auto", "auto"]}
              tickFormatter={(t) => formatObservedAt(new Date(t).toISOString())}
            />
            <YAxis dataKey="price" tickFormatter={(p) => `$${p}`} />
            <Tooltip content={<CustomTooltip />} />
            <Legend />
            {seriesBySource.map(({ source, data }) => (
              <Line
                key={source}
                name={source}
                data={data}
                dataKey="price"
                stroke={SOURCE_COLORS[source]}
                connectNulls={false}
                dot={{ r: 5 }}
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
