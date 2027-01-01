// @ts-check
import { useCallback, useEffect, useState } from 'react';
import { ApiError, api } from '../api/client.js';
import { PayloadView } from '../components/PayloadView.jsx';
import { EmptyState, ErrorState, LoadingState } from '../components/StateViews.jsx';
import { StatusBadge } from '../components/StatusBadge.jsx';
import { formatTime } from '../utils/format.js';

/**
 * Incidents list, detail view (linked events, rule evaluations, notifications), and ack/resolve actions.
 *
 * @param {{
 *   incidents: Array<Record<string, any>>,
 *   selectedOperatorId: number | null,
 *   loading: boolean,
 *   error: string | null,
 *   onRefresh: () => void,
 * }} props
 */
export function IncidentsPage({ incidents, selectedOperatorId, loading, error, onRefresh }) {
  const [statusFilter, setStatusFilter] = useState('');
  const [selectedId, setSelectedId] = useState(/** @type {number | null} */ (null));
  const [detail, setDetail] = useState(/** @type {Record<string, any> | null} */ (null));
  const [detailLoading, setDetailLoading] = useState(false);
  const [actionMessage, setActionMessage] = useState(
    /** @type {{ kind: 'error' | 'info', text: string } | null} */ (null)
  );
  const [busy, setBusy] = useState(false);

  const loadDetail = useCallback(async (id) => {
    setDetailLoading(true);
    try {
      const data = await api.getIncidentDetail(id);
      setDetail(data);
    } catch (err) {
      setActionMessage({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Failed to load incident details.',
      });
    } finally {
      setDetailLoading(false);
    }
  }, []);

  useEffect(() => {
    if (selectedId !== null) {
      loadDetail(selectedId);
    }
  }, [selectedId, incidents, loadDetail]);

  /**
   * @param {'ack' | 'resolve'} action
   * @param {number} id
   */
  const handleAction = async (action, id) => {
    setBusy(true);
    setActionMessage(null);
    try {
      if (action === 'ack') {
        await api.acknowledgeIncident(id, selectedOperatorId);
        setActionMessage({ kind: 'info', text: `Incident #${id} acknowledged.` });
      } else {
        await api.resolveIncident(id, selectedOperatorId);
        setActionMessage({ kind: 'info', text: `Incident #${id} resolved.` });
      }
      onRefresh();
      await loadDetail(id);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setActionMessage({
          kind: 'error',
          text: `Conflict (409): Another operator already updated incident #${id}. Refreshed current state.`,
        });
        onRefresh();
        await loadDetail(id);
      } else {
        setActionMessage({
          kind: 'error',
          text: err instanceof Error ? err.message : 'Action failed.',
        });
      }
    } finally {
      setBusy(false);
    }
  };

  const filtered = statusFilter
    ? incidents.filter((inc) => inc.status === statusFilter)
    : incidents;

  if (loading && incidents.length === 0) return <LoadingState label="Loading incidents..." />;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Incidents ({filtered.length})</h1>
          <p className="page-subtitle">Click an incident to inspect linked events, rule evaluations, and notifications.</p>
        </div>
        <div className="btn-row">
          <select
            aria-label="Filter incidents by status"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">All statuses</option>
            <option value="open">Open</option>
            <option value="acknowledged">Acknowledged</option>
            <option value="resolved">Resolved</option>
          </select>
          <button type="button" className="btn" onClick={onRefresh}>
            Refresh
          </button>
        </div>
      </div>

      {error && <ErrorState message={error} onRetry={onRefresh} />}
      {actionMessage && (
        <div className={actionMessage.kind === 'error' ? 'alert-error' : 'alert-info'}>
          {actionMessage.text}
        </div>
      )}

      {filtered.length === 0 ? (
        <EmptyState message="No incidents match the current filter." />
      ) : (
        <div className="split">
          <div className="table-wrap table-scroll">
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Title</th>
                  <th>Severity</th>
                  <th>Status</th>
                  <th>Count</th>
                  <th>Opened</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((inc) => (
                  <tr
                    key={inc.id}
                    className={`clickable ${selectedId === inc.id ? 'selected' : ''}`}
                    onClick={() => {
                      setSelectedId(inc.id);
                      setActionMessage(null);
                    }}
                  >
                    <td className="nowrap">#{inc.id}</td>
                    <td>
                      <div><strong>{inc.title}</strong></div>
                      <div className="muted nowrap">{inc.device_id}</div>
                    </td>
                    <td className="nowrap"><StatusBadge value={inc.severity} /></td>
                    <td className="nowrap"><StatusBadge value={inc.status} /></td>
                    <td className="nowrap">{inc.occurrence_count}</td>
                    <td className="nowrap">{formatTime(inc.opened_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="card detail-card">
            {selectedId === null ? (
              <div className="muted">Select an incident to inspect linked events, rule evaluations, and notifications.</div>
            ) : detailLoading && !detail ? (
              <LoadingState label="Loading details..." />
            ) : detail ? (
              <div>
                <div className="detail-header">
                  <div>
                    <h2 className="detail-title">#{detail.id} — {detail.title}</h2>
                    <div className="btn-row">
                      <StatusBadge value={detail.status} />
                      <StatusBadge value={detail.severity} />
                    </div>
                  </div>
                  <div className="btn-row">
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={busy || detail.status !== 'open'}
                      onClick={() => handleAction('ack', detail.id)}
                    >
                      Acknowledge
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      disabled={busy || detail.status === 'resolved'}
                      onClick={() => handleAction('resolve', detail.id)}
                    >
                      Resolve
                    </button>
                  </div>
                </div>

                <p style={{ margin: '12px 0 6px' }}>{detail.summary}</p>
                <div className="detail-meta">
                  <span>Opened: {formatTime(detail.opened_at)}</span>
                  <span>Acknowledged: {formatTime(detail.acknowledged_at)}</span>
                  <span>Resolved: {formatTime(detail.resolved_at)}</span>
                  <span>Recovered: {formatTime(detail.recovered_at)}</span>
                </div>

                <h3 className="section-title">Linked Events ({detail.events.length})</h3>
                {detail.events.length === 0 ? (
                  <div className="muted">No events linked (offline silence incident).</div>
                ) : (
                  <div className="table-wrap table-scroll">
                    <table>
                      <thead>
                        <tr>
                          <th>Reason</th>
                          <th>Occurred</th>
                          <th className="col-payload">Reading</th>
                        </tr>
                      </thead>
                      <tbody>
                        {detail.events.map((ev) => (
                          <tr key={ev.id}>
                            <td className="nowrap"><StatusBadge value={ev.link_reason} /></td>
                            <td className="nowrap">{formatTime(ev.occurred_at)}</td>
                            <td className="col-payload">
                              <PayloadView payload={ev.payload} />
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                <h3 className="section-title">Rule Evaluations ({detail.evaluations.length})</h3>
                {detail.evaluations.length === 0 ? (
                  <div className="muted">No evaluations recorded.</div>
                ) : (
                  <div className="table-wrap table-scroll">
                    <table>
                      <thead>
                        <tr>
                          <th>Outcome</th>
                          <th className="col-reason">Reason</th>
                          <th>Time</th>
                        </tr>
                      </thead>
                      <tbody>
                        {detail.evaluations.map((ev) => (
                          <tr key={ev.id}>
                            <td className="nowrap"><StatusBadge value={ev.outcome} /></td>
                            <td className="col-reason">{ev.reason}</td>
                            <td className="nowrap">{formatTime(ev.evaluated_at)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                <h3 className="section-title">
                  Notifications ({(detail.notifications || []).length})
                </h3>
                {(detail.notifications || []).length === 0 ? (
                  <div className="muted">
                    No notifications queued (location may have no assigned operator or incident is historical).
                  </div>
                ) : (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Operator</th>
                          <th>Status</th>
                          <th>Attempts</th>
                          <th className="col-reason">Sent / Error</th>
                        </tr>
                      </thead>
                      <tbody>
                        {detail.notifications.map((n) => (
                          <tr key={n.id}>
                            <td className="nowrap">
                              <div><strong>{n.operator_name}</strong></div>
                              <div className="muted">{n.destination}</div>
                            </td>
                            <td className="nowrap"><StatusBadge value={n.status} /></td>
                            <td className="nowrap">{n.attempt_count}</td>
                            <td className="col-reason">
                              {n.sent_at ? formatTime(n.sent_at) : n.last_error || '—'}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            ) : null}
          </div>
        </div>
      )}
    </div>
  );
}
