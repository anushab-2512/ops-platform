// @ts-check
import { useCallback, useEffect, useState } from 'react';
import { api } from '../api/client.js';
import { EmptyState, ErrorState, LoadingState } from '../components/StateViews.jsx';
import { StatusBadge } from '../components/StatusBadge.jsx';
import { formatOperator, formatTime } from '../utils/format.js';

const EMPTY_FORM = {
  name: '',
  description: '',
  rule_type: 'threshold',
  severity: 'high',
  location_id: '',
  device_type: '',
  device_id: '',
  metric_key: 'temperature',
  operator: 'gt',
  threshold_value: '75',
  event_type: 'error',
  offline_after_seconds: '120',
};

/**
 * Rules management page: create, edit, enable, disable rules, and inspect recent evaluations.
 *
 * @param {{
 *   rules: Array<Record<string, any>>,
 *   locations: Array<{ id: number, code: string, name: string }>,
 *   loading: boolean,
 *   error: string | null,
 *   onRefresh: () => void,
 * }} props
 */
export function RulesPage({ rules, locations, loading, error, onRefresh }) {
  const [form, setForm] = useState(EMPTY_FORM);
  const [editingId, setEditingId] = useState(/** @type {number | null} */ (null));
  const [formError, setFormError] = useState(/** @type {string | null} */ (null));
  const [busy, setBusy] = useState(false);
  const [outcomeFilter, setOutcomeFilter] = useState('');
  const [recentEvals, setRecentEvals] = useState(/** @type {Array<Record<string, any>>} */ ([]));
  const [evalsError, setEvalsError] = useState(/** @type {string | null} */ (null));

  const loadRecentEvals = useCallback(async () => {
    setEvalsError(null);
    try {
      const rows = await api.getRuleEvaluations({
        outcome: outcomeFilter || undefined,
        limit: 50,
      });
      setRecentEvals(rows);
    } catch (err) {
      setEvalsError(err instanceof Error ? err.message : 'Failed to load evaluations.');
    }
  }, [outcomeFilter]);

  useEffect(() => {
    loadRecentEvals();
  }, [loadRecentEvals, rules]);

  const resetForm = () => {
    setForm(EMPTY_FORM);
    setEditingId(null);
    setFormError(null);
  };

  /** @param {Record<string, any>} rule */
  const startEdit = (rule) => {
    setEditingId(rule.id);
    setFormError(null);
    setForm({
      name: rule.name || '',
      description: rule.description || '',
      rule_type: rule.rule_type || 'threshold',
      severity: rule.severity || 'medium',
      location_id: rule.location_id ? String(rule.location_id) : '',
      device_type: rule.device_type || '',
      device_id: rule.device_id || '',
      metric_key: rule.metric_key || 'temperature',
      operator: rule.operator || 'gt',
      threshold_value:
        rule.threshold_value !== null && rule.threshold_value !== undefined
          ? String(rule.threshold_value)
          : '75',
      event_type: rule.event_type || 'error',
      offline_after_seconds: rule.offline_after_seconds ? String(rule.offline_after_seconds) : '120',
    });
  };

  /** @param {import('react').FormEvent} evt */
  const handleSubmit = async (evt) => {
    evt.preventDefault();
    setBusy(true);
    setFormError(null);
    try {
      /** @type {Record<string, any>} */
      const payload = {
        name: form.name.trim(),
        description: form.description.trim() || null,
        severity: form.severity,
        location_id: form.location_id ? Number(form.location_id) : null,
        device_type: form.device_type.trim() || null,
        device_id: form.device_id.trim() || null,
      };
      if (editingId === null) {
        payload.rule_type = form.rule_type;
      }
      if (form.rule_type === 'threshold') {
        payload.metric_key = form.metric_key.trim();
        payload.operator = form.operator;
        payload.threshold_value = Number(form.threshold_value);
      } else if (form.rule_type === 'event_type') {
        payload.event_type = form.event_type.trim();
      } else if (form.rule_type === 'offline') {
        payload.offline_after_seconds = Number(form.offline_after_seconds);
      }

      if (editingId !== null) {
        await api.updateRule(editingId, payload);
      } else {
        await api.createRule(payload);
      }
      resetForm();
      onRefresh();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Failed to save rule.');
    } finally {
      setBusy(false);
    }
  };

  /** @param {Record<string, any>} rule */
  const handleToggle = async (rule) => {
    setBusy(true);
    setFormError(null);
    try {
      if (rule.enabled) {
        await api.disableRule(rule.id);
      } else {
        await api.enableRule(rule.id);
      }
      onRefresh();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Failed to toggle rule.');
    } finally {
      setBusy(false);
    }
  };

  if (loading && rules.length === 0) return <LoadingState label="Loading rules..." />;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Rules ({rules.length})</h1>
          <p className="page-subtitle">Define threshold, event type, and offline silence rules.</p>
        </div>
        <button type="button" className="btn" onClick={onRefresh}>
          Refresh
        </button>
      </div>

      {error && <ErrorState message={error} onRetry={onRefresh} />}

      <form className="card" style={{ marginBottom: 20 }} onSubmit={handleSubmit}>
        <h2 className="card-title">
          {editingId !== null ? `Edit Rule #${editingId}` : 'Create Rule'}
        </h2>
        {formError && <div className="alert-error">{formError}</div>}
        <div className="form-grid">
          <div className="field">
            <label htmlFor="rule-name">Rule name</label>
            <input
              id="rule-name"
              required
              placeholder="e.g. High Temperature"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
            />
          </div>
          <div className="field">
            <label htmlFor="rule-type">Rule type</label>
            <select
              id="rule-type"
              disabled={editingId !== null}
              value={form.rule_type}
              onChange={(e) => setForm({ ...form, rule_type: e.target.value })}
            >
              <option value="threshold">threshold</option>
              <option value="event_type">event_type</option>
              <option value="offline">offline</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="rule-severity">Severity</label>
            <select
              id="rule-severity"
              value={form.severity}
              onChange={(e) => setForm({ ...form, severity: e.target.value })}
            >
              <option value="low">low</option>
              <option value="medium">medium</option>
              <option value="high">high</option>
              <option value="critical">critical</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="rule-location">Location filter (optional)</label>
            <select
              id="rule-location"
              value={form.location_id}
              onChange={(e) => setForm({ ...form, location_id: e.target.value })}
            >
              <option value="">All locations</option>
              {locations.map((loc) => (
                <option key={loc.id} value={loc.id}>
                  {loc.name}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="rule-device">Device ID filter (optional)</label>
            <input
              id="rule-device"
              placeholder="All devices"
              value={form.device_id}
              onChange={(e) => setForm({ ...form, device_id: e.target.value })}
            />
          </div>

          {form.rule_type === 'threshold' && (
            <>
              <div className="field">
                <label htmlFor="rule-metric">Metric key</label>
                <input
                  id="rule-metric"
                  required
                  placeholder="e.g. temperature"
                  value={form.metric_key}
                  onChange={(e) => setForm({ ...form, metric_key: e.target.value })}
                />
              </div>
              <div className="field">
                <label htmlFor="rule-op">Operator</label>
                <select
                  id="rule-op"
                  value={form.operator}
                  onChange={(e) => setForm({ ...form, operator: e.target.value })}
                >
                  <option value="gt">&gt;</option>
                  <option value="gte">&gt;=</option>
                  <option value="lt">&lt;</option>
                  <option value="lte">&lt;=</option>
                  <option value="eq">==</option>
                </select>
              </div>
              <div className="field">
                <label htmlFor="rule-thresh">Threshold value</label>
                <input
                  id="rule-thresh"
                  type="number"
                  step="any"
                  required
                  value={form.threshold_value}
                  onChange={(e) => setForm({ ...form, threshold_value: e.target.value })}
                />
              </div>
            </>
          )}

          {form.rule_type === 'event_type' && (
            <div className="field">
              <label htmlFor="rule-event-type">Event type</label>
              <input
                id="rule-event-type"
                required
                placeholder="e.g. error"
                value={form.event_type}
                onChange={(e) => setForm({ ...form, event_type: e.target.value })}
              />
            </div>
          )}

          {form.rule_type === 'offline' && (
            <div className="field">
              <label htmlFor="rule-offline-secs">Offline after (seconds)</label>
              <input
                id="rule-offline-secs"
                type="number"
                min="5"
                required
                value={form.offline_after_seconds}
                onChange={(e) => setForm({ ...form, offline_after_seconds: e.target.value })}
              />
            </div>
          )}
        </div>
        <div className="btn-row">
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {editingId !== null ? 'Save Changes' : 'Create Rule'}
          </button>
          {editingId !== null && (
            <button type="button" className="btn" onClick={resetForm}>
              Cancel Edit
            </button>
          )}
        </div>
      </form>

      {rules.length === 0 ? (
        <EmptyState message="No rules defined yet." />
      ) : (
        <div className="table-wrap table-scroll">
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Type</th>
                <th>Condition</th>
                <th>Severity</th>
                <th>Status</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {rules.map((r) => (
                <tr key={r.id}>
                  <td className="nowrap">#{r.id}</td>
                  <td>
                    <div><strong>{r.name}</strong></div>
                    {r.description && <div className="muted">{r.description}</div>}
                  </td>
                  <td className="nowrap"><span className="code-inline">{r.rule_type}</span></td>
                  <td className="nowrap">
                    {r.rule_type === 'threshold' && (
                      <span className="code-inline">
                        {r.metric_key} {formatOperator(r.operator)} {r.threshold_value}
                      </span>
                    )}
                    {r.rule_type === 'event_type' && (
                      <span className="code-inline">type == {r.event_type}</span>
                    )}
                    {r.rule_type === 'offline' && (
                      <span className="code-inline">silent &gt;= {r.offline_after_seconds}s</span>
                    )}
                  </td>
                  <td className="nowrap"><StatusBadge value={r.severity} /></td>
                  <td className="nowrap"><StatusBadge value={r.enabled ? 'enabled' : 'disabled'} /></td>
                  <td className="nowrap">
                    <div className="btn-row">
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => startEdit(r)}
                      >
                        Edit
                      </button>
                      <button
                        type="button"
                        className={`btn btn-sm ${r.enabled ? 'btn-danger' : ''}`}
                        disabled={busy}
                        onClick={() => handleToggle(r)}
                      >
                        {r.enabled ? 'Disable' : 'Enable'}
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="section-header">
        <h2 className="section-title">Recent Rule Evaluations ({recentEvals.length})</h2>
        <div className="btn-row">
          <select
            aria-label="Filter evaluations by outcome"
            value={outcomeFilter}
            onChange={(e) => setOutcomeFilter(e.target.value)}
          >
            <option value="">All outcomes</option>
            <option value="matched">matched</option>
            <option value="not_matched">not_matched</option>
            <option value="suppressed">suppressed</option>
          </select>
          <button type="button" className="btn btn-sm" onClick={loadRecentEvals}>
            Refresh Evaluations
          </button>
        </div>
      </div>
      {evalsError && <ErrorState message={evalsError} onRetry={loadRecentEvals} />}
      {recentEvals.length === 0 ? (
        <EmptyState message="No rule evaluations recorded for this filter." />
      ) : (
        <div className="table-wrap table-scroll">
          <table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Rule</th>
                <th>Device</th>
                <th>Event</th>
                <th>Outcome</th>
                <th>Incident</th>
                <th className="col-reason">Reason</th>
              </tr>
            </thead>
            <tbody>
              {recentEvals.map((ev) => (
                <tr key={ev.id}>
                  <td className="nowrap">{formatTime(ev.evaluated_at)}</td>
                  <td className="nowrap">#{ev.rule_id}</td>
                  <td className="nowrap"><span className="code-inline">{ev.device_id}</span></td>
                  <td className="nowrap">{ev.event_id ? `#${ev.event_id}` : 'offline check'}</td>
                  <td className="nowrap"><StatusBadge value={ev.outcome} /></td>
                  <td className="nowrap">{ev.incident_id ? `#${ev.incident_id}` : '—'}</td>
                  <td className="col-reason">{ev.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
