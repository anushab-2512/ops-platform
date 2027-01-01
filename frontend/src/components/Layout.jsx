// @ts-check
import { StatusBadge } from './StatusBadge.jsx';
import { formatTime } from '../utils/format.js';

const NAV_ITEMS = [
  { id: 'overview', label: 'Overview' },
  { id: 'devices', label: 'Devices' },
  { id: 'events', label: 'Live Events' },
  { id: 'incidents', label: 'Incidents' },
  { id: 'rules', label: 'Rules' },
  { id: 'failures', label: 'Failures' },
];

/**
 * Shared top bar, navigation tabs, operator switcher, and stale-data banner.
 *
 * @param {{
 *   activePage: string,
 *   onSelectPage: (page: string) => void,
 *   streamState: 'connected' | 'reconnecting' | 'stale',
 *   lastUpdateAt: string | null,
 *   operators: Array<{ id: number, name: string, email: string }>,
 *   selectedOperatorId: number | null,
 *   onSelectOperator: (id: number | null) => void,
 *   children: import('react').ReactNode,
 * }} props
 */
export function Layout({
  activePage,
  onSelectPage,
  streamState,
  lastUpdateAt,
  operators,
  selectedOperatorId,
  onSelectOperator,
  children,
}) {
  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">Real-Time Operations Platform</div>
        <div className="topbar-controls">
          <div className="operator-picker">
            <label htmlFor="operator-select">Operator:</label>
            <select
              id="operator-select"
              value={selectedOperatorId ?? ''}
              onChange={(e) => {
                const val = e.target.value;
                onSelectOperator(val ? Number(val) : null);
              }}
            >
              <option value="">Unassigned</option>
              {operators.map((op) => (
                <option key={op.id} value={op.id}>
                  {op.name} ({op.email})
                </option>
              ))}
            </select>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <StatusBadge value={streamState} />
            <span className="muted">
              {lastUpdateAt ? `Updated ${formatTime(lastUpdateAt)}` : 'Waiting for stream'}
            </span>
          </div>
        </div>
      </header>

      <nav className="nav" aria-label="Dashboard sections">
        {NAV_ITEMS.map((item) => (
          <button
            key={item.id}
            type="button"
            className={`nav-btn ${activePage === item.id ? 'active' : ''}`}
            onClick={() => onSelectPage(item.id)}
          >
            {item.label}
          </button>
        ))}
      </nav>

      <main className="main">
        {streamState !== 'connected' && (
          <div className="stale-banner">
            {streamState === 'reconnecting'
              ? 'Live stream disconnected — reconnecting. Displayed data may be temporarily behind.'
              : 'Live stream is stale — backend may be unreachable. Showing last known data until reconnected.'}
          </div>
        )}
        {children}
      </main>
    </div>
  );
}
