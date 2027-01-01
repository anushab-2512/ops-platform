// @ts-check
import { useState } from 'react';
import { api } from '../api/client.js';
import { EmptyState, ErrorState, LoadingState } from '../components/StateViews.jsx';
import { StatusBadge } from '../components/StatusBadge.jsx';
import { formatTime } from '../utils/format.js';

/**
 * Failures page listing dead events, rejected events, and failed/dead notifications with retry.
 *
 * @param {{
 *   deadEvents: Array<Record<string, any>>,
 *   rejectedEvents: Array<Record<string, any>>,
 *   notifications: Array<Record<string, any>>,
 *   loading: boolean,
 *   error: string | null,
 *   onRefresh: () => void,
 * }} props
 */
export function FailuresPage({
  deadEvents,
  rejectedEvents,
  notifications,
  loading,
  error,
  onRefresh,
}) {
  const [tab, setTab] = useState(/** @type {'dead' | 'rejected' | 'notifications'} */ ('dead'));
  const [actionMsg, setActionMsg] = useState(
    /** @type {{ kind: 'error' | 'info', text: string } | null} */ (null)
  );

  const failedNotifs = notifications.filter((n) => n.status === 'failed' || n.status === 'dead');

  /** @param {number} eventPk */
  const handleRetryEvent = async (eventPk) => {
    setActionMsg(null);
    try {
      await api.retryDeadEvent(eventPk);
      setActionMsg({ kind: 'info', text: `Queued dead event #${eventPk} for retry.` });
      onRefresh();
    } catch (err) {
      setActionMsg({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Retry failed.',
      });
    }
  };

  /** @param {number} notifId */
  const handleRetryNotif = async (notifId) => {
    setActionMsg(null);
    try {
      await api.retryNotification(notifId);
      setActionMsg({ kind: 'info', text: `Queued notification #${notifId} for retry.` });
      onRefresh();
    } catch (err) {
      setActionMsg({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Retry failed.',
      });
    }
  };

  if (loading && deadEvents.length === 0 && rejectedEvents.length === 0) {
    return <LoadingState label="Loading failures..." />;
  }

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Failures</h1>
          <p className="page-subtitle">Inspect dead events, rejected payloads, and failed notifications.</p>
        </div>
        <button type="button" className="btn" onClick={onRefresh}>
          Refresh
        </button>
      </div>

      {error && <ErrorState message={error} onRetry={onRefresh} />}
      {actionMsg && (
        <div className={actionMsg.kind === 'error' ? 'alert-error' : 'alert-info'}>
          {actionMsg.text}
        </div>
      )}

      <div className="tabs">
        <button
          type="button"
          className={`btn ${tab === 'dead' ? 'btn-primary' : ''}`}
          onClick={() => setTab('dead')}
        >
          Dead Events ({deadEvents.length})
        </button>
        <button
          type="button"
          className={`btn ${tab === 'rejected' ? 'btn-primary' : ''}`}
          onClick={() => setTab('rejected')}
        >
          Rejected Events ({rejectedEvents.length})
        </button>
        <button
          type="button"
          className={`btn ${tab === 'notifications' ? 'btn-primary' : ''}`}
          onClick={() => setTab('notifications')}
        >
          Failed Notifications ({failedNotifs.length})
        </button>
      </div>

      {tab === 'dead' &&
        (deadEvents.length === 0 ? (
          <EmptyState message="No dead events." />
        ) : (
          <div className="table-wrap table-scroll">
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Device</th>
                  <th>Event ID</th>
                  <th>Attempts</th>
                  <th className="col-reason">Last Error</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {deadEvents.map((ev) => (
                  <tr key={ev.id}>
                    <td className="nowrap">#{ev.id}</td>
                    <td className="nowrap"><span className="code-inline">{ev.device_id}</span></td>
                    <td className="nowrap"><span className="code-inline">{ev.event_id}</span></td>
                    <td className="nowrap">{ev.attempt_count}</td>
                    <td className="col-reason">{ev.last_error || '—'}</td>
                    <td className="nowrap">
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        onClick={() => handleRetryEvent(ev.id)}
                      >
                        Retry
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}

      {tab === 'rejected' &&
        (rejectedEvents.length === 0 ? (
          <EmptyState message="No rejected events." />
        ) : (
          <div className="table-wrap table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Device</th>
                  <th>Event ID</th>
                  <th className="col-reason">Reason</th>
                  <th>Truncated</th>
                </tr>
              </thead>
              <tbody>
                {rejectedEvents.map((r) => (
                  <tr key={r.id}>
                    <td className="nowrap">{formatTime(r.received_at)}</td>
                    <td className="nowrap">
                      {r.device_id ? <span className="code-inline">{r.device_id}</span> : 'unauthenticated'}
                    </td>
                    <td className="nowrap">
                      {r.event_id ? <span className="code-inline">{r.event_id}</span> : '—'}
                    </td>
                    <td className="col-reason">{r.reason}</td>
                    <td className="nowrap">{r.is_truncated ? 'Yes' : 'No'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}

      {tab === 'notifications' &&
        (failedNotifs.length === 0 ? (
          <EmptyState message="No failed or dead notifications." />
        ) : (
          <div className="table-wrap table-scroll">
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Incident</th>
                  <th>Destination</th>
                  <th>Status</th>
                  <th>Attempts</th>
                  <th className="col-reason">Last Error</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {failedNotifs.map((n) => (
                  <tr key={n.id}>
                    <td className="nowrap">#{n.id}</td>
                    <td className="nowrap">#{n.incident_id}</td>
                    <td className="nowrap">{n.destination}</td>
                    <td className="nowrap"><StatusBadge value={n.status} /></td>
                    <td className="nowrap">{n.attempt_count}</td>
                    <td className="col-reason">{n.last_error || '—'}</td>
                    <td className="nowrap">
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        onClick={() => handleRetryNotif(n.id)}
                      >
                        Retry
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
    </div>
  );
}
