// @ts-check
import { useState } from 'react';
import { formatReadingSummary } from '../utils/format.js';

/**
 * Displays an event payload as a readable summary (e.g. "Temp 23.5 · Humidity 44")
 * with a toggle button to inspect the raw formatted JSON inline.
 *
 * @param {{ payload: Record<string, any> | null | undefined }} props
 */
export function PayloadView({ payload }) {
  const [expanded, setExpanded] = useState(false);

  if (!payload || typeof payload !== 'object') {
    return <span className="muted">—</span>;
  }

  return (
    <div className="payload-view">
      <div className="payload-summary-row">
        <span className="payload-summary">{formatReadingSummary(payload)}</span>
        <button
          type="button"
          className="payload-toggle"
          aria-expanded={expanded}
          onClick={(e) => {
            e.stopPropagation();
            setExpanded((prev) => !prev);
          }}
        >
          {expanded ? 'Hide JSON' : 'JSON'}
        </button>
      </div>
      {expanded && (
        <pre
          className="payload-json"
          onClick={(e) => e.stopPropagation()}
        >
          {JSON.stringify(payload, null, 2)}
        </pre>
      )}
    </div>
  );
}
