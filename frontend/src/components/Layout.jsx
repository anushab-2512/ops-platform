// @ts-check
import { useEffect, useState } from 'react';
import { OperatorSwitcher } from './OperatorSwitcher.jsx';
import { StatusBadge } from './StatusBadge.jsx';
import { formatTime } from '../utils/format.js';

const THEME_STORAGE_KEY = 'ops-platform-theme';

/**
 * Read the saved UI theme from localStorage, defaulting to light.
 * @returns {'light' | 'dark'}
 */
function getInitialTheme() {
  try {
    return window.localStorage.getItem(THEME_STORAGE_KEY) === 'dark' ? 'dark' : 'light';
  } catch {
    return 'light';
  }
}

/**
 * Sun or moon inline SVG icon for the theme toggle button.
 * @param {{ theme: 'light' | 'dark' }} props
 */
function ThemeIcon({ theme }) {
  const common = {
    width: 16,
    height: 16,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 2,
    strokeLinecap: /** @type {'round'} */ ('round'),
    strokeLinejoin: /** @type {'round'} */ ('round'),
    'aria-hidden': true,
  };

  if (theme === 'dark') {
    return (
      <svg {...common}>
        <circle cx="12" cy="12" r="4" />
        <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41" />
      </svg>
    );
  }

  return (
    <svg {...common}>
      <path d="M21 12.79A9 9 0 1 1 11.21 3a7 7 0 0 0 9.79 9.79z" />
    </svg>
  );
}

const NAV_ITEMS = [
  { id: 'overview', label: 'Overview' },
  { id: 'devices', label: 'Devices' },
  { id: 'events', label: 'Live Events' },
  { id: 'incidents', label: 'Incidents' },
  { id: 'rules', label: 'Rules' },
  { id: 'failures', label: 'Failures' },
];

/**
 * Small crisp inline SVG icon per sidebar section.
 * @param {{ id: string }} props
 */
function NavIcon({ id }) {
  const common = {
    width: 16,
    height: 16,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 2,
    strokeLinecap: /** @type {'round'} */ ('round'),
    strokeLinejoin: /** @type {'round'} */ ('round'),
    'aria-hidden': true,
    className: 'nav-icon',
  };

  switch (id) {
    case 'overview':
      return (
        <svg {...common}>
          <rect x="3" y="3" width="7" height="7" rx="1.5" />
          <rect x="14" y="3" width="7" height="7" rx="1.5" />
          <rect x="3" y="14" width="7" height="7" rx="1.5" />
          <rect x="14" y="14" width="7" height="7" rx="1.5" />
        </svg>
      );
    case 'devices':
      return (
        <svg {...common}>
          <rect x="7" y="7" width="10" height="10" rx="2" />
          <path d="M9 3v4M15 3v4M9 17v4M15 17v4M3 9h4M3 15h4M17 9h4M17 15h4" />
        </svg>
      );
    case 'events':
      return (
        <svg {...common}>
          <path d="M3 12h4l3-7 4 14 3-7h4" />
        </svg>
      );
    case 'incidents':
      return (
        <svg {...common}>
          <path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9" />
          <path d="M10 21a2 2 0 0 0 4 0" />
        </svg>
      );
    case 'rules':
      return (
        <svg {...common}>
          <path d="M4 6h16M4 12h16M4 18h16" />
          <circle cx="9" cy="6" r="2" fill="currentColor" stroke="none" />
          <circle cx="15" cy="12" r="2" fill="currentColor" stroke="none" />
          <circle cx="10" cy="18" r="2" fill="currentColor" stroke="none" />
        </svg>
      );
    case 'failures':
      return (
        <svg {...common}>
          <path d="M12 3L21 8v8l-9 5-9-5V8z" />
          <path d="M12 8v5" />
          <circle cx="12" cy="16.2" r="0.8" fill="currentColor" stroke="none" />
        </svg>
      );
    default:
      return null;
  }
}

/**
 * Inline SVG pulse/signal logo mark for Ops Platform.
 */
function BrandLogo() {
  return (
    <svg
      width="24"
      height="24"
      viewBox="0 0 24 24"
      fill="none"
      className="sidebar-brand-svg"
      aria-hidden="true"
    >
      <rect x="2" y="2" width="20" height="20" rx="5" fill="#2563eb" />
      <path
        d="M5 12h3l2.2-4.5L13.6 16l2.4-4h3"
        stroke="#ffffff"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/**
 * App shell with vertical left sidebar (collapsible on narrow screens, holding nav
 * and custom operator switcher), top bar holding main title and connection status.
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
  const [theme, setTheme] = useState(/** @type {'light' | 'dark'} */ (getInitialTheme));

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch {
      // ignore storage errors
    }
  }, [theme]);

  const toggleTheme = () => {
    setTheme((prev) => (prev === 'dark' ? 'light' : 'dark'));
  };

  /** @param {string} pageId */
  const handleSelect = (pageId) => {
    onSelectPage(pageId);
    setSidebarOpen(false);
  };

  return (
    <div className="app-shell" data-page={activePage}>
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
          <BrandLogo />
          <span>Ops Platform</span>
        </div>

        <nav className="sidebar-nav" aria-label="Dashboard sections">
          {NAV_ITEMS.map((item) => {
            const isActive = activePage === item.id;
            return (
              <button
                key={item.id}
                type="button"
                data-nav={item.id}
                aria-current={isActive ? 'page' : undefined}
                className={`nav-btn ${isActive ? 'active' : ''}`}
                onClick={() => handleSelect(item.id)}
              >
                <NavIcon id={item.id} />
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>

        <div className="sidebar-footer">
          <OperatorSwitcher
            operators={operators}
            selectedOperatorId={selectedOperatorId}
            onSelectOperator={onSelectOperator}
          />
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
            <div className="brand-group">
              <div className="brand">
                <span className="brand-accent">Real-Time</span>{' '}
                <span className="brand-main">Operations Platform</span>
              </div>
              <div className="brand-subtitle">Fleet monitoring and incident response</div>
            </div>
          </div>

          <div className="topbar-controls">
            <div className="stream-status">
              <StatusBadge value={streamState} />
              <span className="muted nowrap">
                {lastUpdateAt ? `Updated ${formatTime(lastUpdateAt)}` : 'Waiting for stream'}
              </span>
            </div>
            <button
              type="button"
              className="btn btn-icon theme-toggle"
              aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
              title={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
              onClick={toggleTheme}
            >
              <ThemeIcon theme={theme} />
            </button>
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
