// @ts-check
import { useCallback, useEffect, useState } from 'react';
import { api } from '../api/client.js';
import { PayloadView } from '../components/PayloadView.jsx';
import { EmptyState, ErrorState, LoadingState } from '../components/StateViews.jsx';
import { StatusBadge } from '../components/StatusBadge.jsx';
import { formatTime } from '../utils/format.js';

/**
 * Live incoming event stream updated over SSE without page refresh.
 * Clicking an event row shows all rule evaluations (matched, not_matched, suppressed).
 *
 * @param {{
 *   events: Array<Record<string, any>>,
 *   loading: boolean,
 *   error: string | null,
 *   onRefresh: () => void,
 * }} props
 */
export function LiveEventsPage({ events, loading, error, onRefresh }) {
  const [selectedEvent, setSelectedEvent] = useState(
    /** @type {Record<string, any> | null} */ (null)
  );
  const [evals, setEvals] = useState(/** @type {Array<Record<string, any>>} */ ([]));
  const [evalsLoading, setEvalsLoading] = useState(false);
  const [evalsError, setEvalsError] = useState(/** @type {string | null} */ (null));

  const loadEvaluations = useCallback(async (eventPk) => {
    setEvalsLoading(true);
    setEvalsError(null);
    try {
      const rows = await api.getRuleEvaluations({ event_id: eventPk, limit: 100 });
      setEvals(rows);
    } catch (err) {
      setEvalsError(err instanceof Error ? err.message : 'Failed to load rule evaluations.');
    } finally {
      setEvalsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (selectedEvent && typeof selectedEvent.id === 'number') {
      loadEvaluations(selectedEvent.id);
    }
  }, [selectedEvent, events, loadEvaluations]);

  if (loading && events.length === 0) return <LoadingState label="Loading events..." />;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Live Events ({events.length})</h1>
          <p className="page-subtitle">
            Showing the latest 120 events. Click any row to inspect its rule evaluations.
          </p>
        </div>
        <button type="button" className="btn" onClick={onRefresh}>
          Refresh
        </button>
      </div>

      {error && <ErrorState message={error} onRetry={onRefresh} />}

      {events.length === 0 ? (
        <EmptyState message="No events ingested yet. Start the simulator or send a batch to POST /api/v1/events." />
      ) : (
        <div className="split">
          <div className="table-wrap table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Received</th>
                  <th>Device</th>
                  <th>Type</th>
                  <th>Status</th>
                  <th className="col-payload">Reading</th>
                </tr>
              </thead>
              <tbody>
                {events.map((ev) => (
                  <tr
                    key={ev.event_id}
                    className={`clickable ${selectedEvent?.event_id === ev.event_id ? 'selected' : ''}`}
                    onClick={() => setSelectedEvent(ev)}
                  >
                    <td className="nowrap">{formatTime(ev.received_at)}</td>
                    <td className="nowrap"><span className="code-inline">{ev.device_id}</span></td>
                    <td className="nowrap">{ev.type}</td>
                    <td className="nowrap"><StatusBadge value={ev.status} /></td>
                    <td className="col-payload">
                      <PayloadView payload={ev.payload} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="card detail-card">
            <h2 className="card-title">Rule Evaluations</h2>
            {!selectedEvent ? (
              <div className="muted">
                Select any event row to see why an incident was or was not created (matched, not matched, or suppressed).
              </div>
            ) : (
              <div>
                <div className="muted" style={{ marginBottom: 12 }}>
                  <span className="code-inline">{selectedEvent.device_id}</span> ·{' '}
                  <span className="code-inline">{selectedEvent.event_id}</span>
                  <div>Occurred {formatTime(selectedEvent.occurred_at)}</div>
                </div>
                {evalsError && <ErrorState message={evalsError} />}
                {evalsLoading && evals.length === 0 ? (
                  <LoadingState label="Loading rule evaluations..." />
                ) : evals.length === 0 ? (
                  <div className="muted">
                    No evaluations recorded yet (event may still be pending processing or no rules target this device).
                  </div>
                ) : (
                  <div className="table-wrap table-scroll">
                    <table>
                      <thead>
                        <tr>
                          <th>Rule</th>
                          <th>Outcome</th>
                          <th>Incident</th>
                          <th className="col-reason">Reason</th>
                        </tr>
                      </thead>
                      <tbody>
                        {evals.map((row) => (
                          <tr key={row.id}>
                            <td className="nowrap">#{row.rule_id}</td>
                            <td className="nowrap"><StatusBadge value={row.outcome} /></td>
                            <td className="nowrap">{row.incident_id ? `#${row.incident_id}` : '—'}</td>
                            <td className="col-reason">{row.reason}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
