// @ts-check
import { useState } from 'react';
import { EmptyState, ErrorState, LoadingState } from '../components/StateViews.jsx';
import { StatusBadge } from '../components/StatusBadge.jsx';
import { formatTime } from '../utils/format.js';

/**
 * Operational overview showing summary statistics, recent activity, and component heartbeats.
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
  const [showAllHeartbeats, setShowAllHeartbeats] = useState(false);

  if (loading && !overview) return <LoadingState label="Loading overview..." />;

  const allHeartbeats = overview?.heartbeats || [];
  const activeHeartbeats = allHeartbeats.filter((hb) => hb.status !== 'down');
  const stoppedCount = allHeartbeats.length - activeHeartbeats.length;
  const visibleHeartbeats = showAllHeartbeats ? allHeartbeats : activeHeartbeats;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Overview</h1>
          <p className="page-subtitle">Fleet summary, recent activity, and process heartbeats.</p>
        </div>
        <button type="button" className="btn" onClick={onRefresh}>
          Refresh
        </button>
      </div>

      {error && <ErrorState message={error} onRetry={onRefresh} />}

      {overview && (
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
            <div className="stat-label">Active incidents</div>
            <div className="stat-value">
              {overview.incidents.open + overview.incidents.acknowledged}
            </div>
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
      )}

      <div className="section-header">
        <h2 className="section-title">Recent Activity</h2>
      </div>
      {activity.length === 0 ? (
        <EmptyState message="No recent activity recorded yet." />
      ) : (
        <div className="table-wrap table-scroll">
          <table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Category</th>
                <th>Action</th>
                <th className="col-reason">Summary</th>
              </tr>
            </thead>
            <tbody>
              {activity.map((item) => (
                <tr key={item.id}>
                  <td className="nowrap">{formatTime(item.created_at)}</td>
                  <td className="nowrap"><StatusBadge value={item.category} /></td>
                  <td className="nowrap"><span className="code-inline">{item.action}</span></td>
                  <td className="col-reason">{item.summary}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {overview && (
        <>
          <div className="section-header">
            <h2 className="section-title">Component Heartbeats</h2>
            {stoppedCount > 0 && (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setShowAllHeartbeats((prev) => !prev)}
              >
                {showAllHeartbeats ? 'Hide stopped' : `Show all (${stoppedCount} stopped)`}
              </button>
            )}
          </div>
          {allHeartbeats.length === 0 ? (
            <EmptyState message="No heartbeats recorded yet." />
          ) : visibleHeartbeats.length === 0 ? (
            <EmptyState message="No active instances. Click Show all to view stopped instances." />
          ) : (
            <div className="table-wrap table-scroll">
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
                  {visibleHeartbeats.map((hb) => (
                    <tr key={`${hb.component}:${hb.instance_id}`}>
                      <td className="nowrap"><span className="code-inline">{hb.component}</span></td>
                      <td className="nowrap">{hb.instance_id}</td>
                      <td className="nowrap"><StatusBadge value={hb.status} /></td>
                      <td className="nowrap">
                        {typeof hb.age_seconds === 'number' ? `${hb.age_seconds}s` : '—'}
                      </td>
                      <td className="nowrap">{formatTime(hb.last_heartbeat_at)}</td>
                      <td className="nowrap">{formatTime(hb.uptime_since)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </div>
  );
}
