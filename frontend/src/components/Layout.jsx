// @ts-check
import { useState } from 'react';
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
 * App shell with vertical left sidebar (collapsible on narrow screens, holding nav
 * and operator switcher), top bar holding connection status, and stale-data banner.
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
  const [sidebarOpen, setSidebarOpen] = useState(false);

  /** @param {string} pageId */
  const handleSelect = (pageId) => {
    onSelectPage(pageId);
    setSidebarOpen(false);
  };

  return (
    <div className="app-shell">
      {sidebarOpen && (
        <div
          className="sidebar-backdrop"
          aria-hidden="true"
          onClick={() => setSidebarOpen(false)}
        />
      )}

      <aside
        className={`sidebar ${sidebarOpen ? 'open' : ''}`}
        aria-label="Primary navigation"
      >
        <div className="sidebar-brand">
          <span className="sidebar-brand-mark" aria-hidden="true" />
          <span>Ops Platform</span>
        </div>

        <nav className="sidebar-nav" aria-label="Dashboard sections">
          {NAV_ITEMS.map((item) => {
            const isActive = activePage === item.id;
            return (
              <button
                key={item.id}
                type="button"
                aria-current={isActive ? 'page' : undefined}
                className={`nav-btn ${isActive ? 'active' : ''}`}
                onClick={() => handleSelect(item.id)}
              >
                {item.label}
              </button>
            );
          })}
        </nav>

        <div className="sidebar-footer">
          <div className="operator-picker">
            <label htmlFor="operator-select">Operator</label>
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
          <div className="muted" style={{ marginTop: 10 }}>
            Local Operations Console
          </div>
        </div>
      </aside>

      <div className="content-area">
        <header className="topbar">
          <div className="topbar-left">
            <button
              type="button"
              className="btn menu-btn"
              aria-label="Toggle navigation menu"
              aria-expanded={sidebarOpen}
              onClick={() => setSidebarOpen((prev) => !prev)}
            >
              Menu
            </button>
            <div className="brand">Real-Time Operations Platform</div>
          </div>

          <div className="topbar-controls">
            <div className="stream-status">
              <StatusBadge value={streamState} />
              <span className="muted nowrap">
                {lastUpdateAt ? `Updated ${formatTime(lastUpdateAt)}` : 'Waiting for stream'}
              </span>
            </div>
          </div>
        </header>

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
    </div>
  );
}
