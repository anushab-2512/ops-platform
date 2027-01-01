// @ts-check
import { EmptyState, ErrorState, LoadingState, formatTime } from '../components/StateViews.jsx';
import { StatusBadge } from '../components/StatusBadge.jsx';

/**
 * Live incoming event stream updated over SSE without page refresh.
 *
 * @param {{
 *   events: Array<Record<string, any>>,
 *   loading: boolean,
 *   error: string | null,
 *   onRefresh: () => void,
 * }} props
 */
export function LiveEventsPage({ events, loading, error, onRefresh }) {
  if (loading && events.length === 0) return <LoadingState label="Loading events..." />;

  return (
    <div>
      <div className="page-header">
        <h1>Live Events ({events.length})</h1>
        <button type="button" className="btn" onClick={onRefresh}>
          Refresh
        </button>
      </div>

      {error && <ErrorState message={error} onRetry={onRefresh} />}

      {events.length === 0 ? (
        <EmptyState message="No events ingested yet. Start the simulator or send a batch to POST /api/v1/events." />
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Received (Server)</th>
                <th>Occurred (Device)</th>
                <th>Device</th>
                <th>Type</th>
                <th>Status</th>
                <th>Payload</th>
              </tr>
            </thead>
            <tbody>
              {events.map((ev) => (
                <tr key={ev.event_id}>
                  <td style={{ whiteSpace: 'nowrap' }}>{formatTime(ev.received_at)}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>{formatTime(ev.occurred_at)}</td>
                  <td><span className="code-inline">{ev.device_id}</span></td>
                  <td>{ev.type}</td>
                  <td><StatusBadge value={ev.status} /></td>
                  <td>
                    <span className="code-inline">
                      {ev.payload ? JSON.stringify(ev.payload) : '{}'}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
