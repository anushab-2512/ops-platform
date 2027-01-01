// @ts-check
import { EmptyState, ErrorState, LoadingState } from '../components/StateViews.jsx';
import { StatusBadge } from '../components/StatusBadge.jsx';
import { formatTime } from '../utils/format.js';

/**
 * Registered devices and their current status.
 *
 * @param {{
 *   devices: Array<Record<string, any>>,
 *   loading: boolean,
 *   error: string | null,
 *   onRefresh: () => void,
 * }} props
 */
export function DevicesPage({ devices, loading, error, onRefresh }) {
  if (loading && devices.length === 0) return <LoadingState label="Loading devices..." />;

  return (
    <div>
      <div className="page-header">
        <h1>Devices ({devices.length})</h1>
        <button type="button" className="btn" onClick={onRefresh}>
          Refresh
        </button>
      </div>

      {error && <ErrorState message={error} onRetry={onRefresh} />}

      {devices.length === 0 ? (
        <EmptyState message="No devices registered yet." />
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Device</th>
                <th>Location</th>
                <th>Type</th>
                <th>Status</th>
                <th>Last Seen (Server)</th>
                <th>Last Event (Device)</th>
                <th>Latest Payload</th>
              </tr>
            </thead>
            <tbody>
              {devices.map((dev) => (
                <tr key={dev.id}>
                  <td>
                    <div><strong>{dev.id}</strong></div>
                    <div className="muted">{dev.name}</div>
                  </td>
                  <td>
                    <div>{dev.location_name}</div>
                    <div className="muted">{dev.location_code}</div>
                  </td>
                  <td><span className="code-inline">{dev.device_type}</span></td>
                  <td><StatusBadge value={dev.status} /></td>
                  <td>{formatTime(dev.last_seen_at)}</td>
                  <td>{formatTime(dev.last_event_at)}</td>
                  <td>
                    <span className="code-inline">
                      {dev.last_payload ? JSON.stringify(dev.last_payload) : '—'}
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
