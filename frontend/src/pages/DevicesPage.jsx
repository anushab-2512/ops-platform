// @ts-check
import { PayloadView } from '../components/PayloadView.jsx';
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
        <div>
          <h1>Devices ({devices.length})</h1>
          <p className="page-subtitle">Current device status, reachability, and latest readings.</p>
        </div>
        <button type="button" className="btn" onClick={onRefresh}>
          Refresh
        </button>
      </div>

      {error && <ErrorState message={error} onRetry={onRefresh} />}

      {devices.length === 0 ? (
        <EmptyState message="No devices registered yet." />
      ) : (
        <div className="table-wrap table-scroll">
          <table>
            <thead>
              <tr>
                <th>Device</th>
                <th>Location</th>
                <th>Type</th>
                <th>Status</th>
                <th>Last Seen (Server)</th>
                <th>Last Event (Device)</th>
                <th className="col-payload">Latest Reading</th>
              </tr>
            </thead>
            <tbody>
              {devices.map((dev) => (
                <tr key={dev.id}>
                  <td className="nowrap">
                    <div><strong>{dev.id}</strong></div>
                    <div className="muted">{dev.name}</div>
                  </td>
                  <td className="nowrap">
                    <div>{dev.location_name}</div>
                    <div className="muted">{dev.location_code}</div>
                  </td>
                  <td className="nowrap"><span className="code-inline">{dev.device_type}</span></td>
                  <td className="nowrap"><StatusBadge value={dev.status} /></td>
                  <td className="nowrap">{formatTime(dev.last_seen_at)}</td>
                  <td className="nowrap">{formatTime(dev.last_event_at)}</td>
                  <td className="col-payload">
                    <PayloadView payload={dev.last_payload} />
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
