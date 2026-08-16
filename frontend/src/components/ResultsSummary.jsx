export default function ResultsSummary({ count, collectionBatchId }) {
  return (
    <div className="results-summary">
      <div>{count} flights found</div>
      {collectionBatchId && <div className="batch-id">Data batch: {collectionBatchId}</div>}
    </div>
  );
}
