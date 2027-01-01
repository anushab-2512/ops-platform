// @ts-check
import { EmptyState, ErrorState, LoadingState } from '../components/StateViews.jsx';
import { StatusBadge } from '../components/StatusBadge.jsx';
import { formatTime } from '../utils/format.js';

/**
 * Operational overview showing summary statistics, component heartbeats, and recent activity.
 *
 * @param {{
 *   overview: Record<string, any> | null,
 *   activity: Array<Record<string, any>>,
 *   loading: boolean,
 *   error: string | null,
 *   onRefresh: () => void,
 * }} props
 */
export function OverviewPage({ overview, activity, loading, error, onRefresh }) {
  if (loading && !overview) return <LoadingState label="Loading overview..." />;

  return (
    <div>
      <div className="page-header">
        <h1>Overview</h1>
        <button type="button" className="btn" onClick={onRefresh}>
          Refresh
        </button>
      </div>

      {error && <ErrorState message={error} onRetry={onRefresh} />}

      {overview && (
        <>
          <div className="stats-grid">
            <div className="card">
              <div className="stat-label">Devices</div>
              <div className="stat-value">{overview.devices.total}</div>
              <div className="stat-sub">
                Online {overview.devices.online} · Offline {overview.devices.offline} · Unknown{' '}
                {overview.devices.unknown}
              </div>
            </div>
            <div className="card">
              <div className="stat-label">Incidents</div>
              <div className="stat-value">{overview.incidents.open}</div>
              <div className="stat-sub">
                Open {overview.incidents.open} · Ack {overview.incidents.acknowledged} · Resolved{' '}
                {overview.incidents.resolved}
              </div>
            </div>
            <div className="card">
              <div className="stat-label">Event Queue</div>
              <div className="stat-value">{overview.events.pending}</div>
              <div className="stat-sub">
                Done {overview.events.done} · Dead {overview.events.dead} · Rejected{' '}
                {overview.events.rejected}
                {overview.events.oldest_pending_age_seconds !== null && (
                  <> · Oldest {overview.events.oldest_pending_age_seconds}s</>
                )}
              </div>
            </div>
            <div className="card">
              <div className="stat-label">Notifications</div>
              <div className="stat-value">{overview.notifications.sent}</div>
              <div className="stat-sub">
                Pending {overview.notifications.pending} · Failed {overview.notifications.failed} ·
                Dead {overview.notifications.dead}
              </div>
            </div>
          </div>

          <h2 className="section-title">Component Heartbeats</h2>
          {overview.heartbeats.length === 0 ? (
            <EmptyState message="No heartbeats recorded yet." />
          ) : (
            <div className="table-wrap" style={{ marginBottom: 20 }}>
              <table>
                <thead>
                  <tr>
                    <th>Component</th>
                    <th>Instance</th>
                    <th>Status</th>
                    <th>Age</th>
                    <th>Last Heartbeat</th>
                    <th>Continuous Uptime Since</th>
                  </tr>
                </thead>
                <tbody>
                  {overview.heartbeats.map((hb) => (
                    <tr key={`${hb.component}:${hb.instance_id}`}>
                      <td><span className="code-inline">{hb.component}</span></td>
                      <td>{hb.instance_id}</td>
                      <td><StatusBadge value={hb.status} /></td>
                      <td>{typeof hb.age_seconds === 'number' ? `${hb.age_seconds}s` : '—'}</td>
                      <td>{formatTime(hb.last_heartbeat_at)}</td>
                      <td>{formatTime(hb.uptime_since)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      <h2 className="section-title">Recent Activity</h2>
      {activity.length === 0 ? (
        <EmptyState message="No recent activity recorded yet." />
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Category</th>
                <th>Action</th>
                <th>Summary</th>
              </tr>
            </thead>
            <tbody>
              {activity.map((item) => (
                <tr key={item.id}>
                  <td style={{ whiteSpace: 'nowrap' }}>{formatTime(item.created_at)}</td>
                  <td><StatusBadge value={item.category} /></td>
                  <td><span className="code-inline">{item.action}</span></td>
                  <td>{item.summary}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
