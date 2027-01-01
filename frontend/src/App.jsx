// @ts-check
import { useCallback, useEffect, useState } from 'react';
import { api } from './api/client.js';
import { Layout } from './components/Layout.jsx';
import { useChangeStream } from './hooks/useChangeStream.js';
import { DevicesPage } from './pages/DevicesPage.jsx';
import { FailuresPage } from './pages/FailuresPage.jsx';
import { IncidentsPage } from './pages/IncidentsPage.jsx';
import { LiveEventsPage } from './pages/LiveEventsPage.jsx';
import { OverviewPage } from './pages/OverviewPage.jsx';
import { RulesPage } from './pages/RulesPage.jsx';

export function App() {
  const [activePage, setActivePage] = useState('overview');
  const [operators, setOperators] = useState(/** @type {Array<{ id: number, name: string, email: string }>} */ ([]));
  const [locations, setLocations] = useState(/** @type {Array<{ id: number, code: string, name: string }>} */ ([]));
  const [selectedOperatorId, setSelectedOperatorId] = useState(/** @type {number | null} */ (null));

  const [overview, setOverview] = useState(/** @type {Record<string, any> | null} */ (null));
  const [activity, setActivity] = useState(/** @type {Array<Record<string, any>>} */ ([]));
  const [devices, setDevices] = useState(/** @type {Array<Record<string, any>>} */ ([]));
  const [events, setEvents] = useState(/** @type {Array<Record<string, any>>} */ ([]));
  const [incidents, setIncidents] = useState(/** @type {Array<Record<string, any>>} */ ([]));
  const [rules, setRules] = useState(/** @type {Array<Record<string, any>>} */ ([]));
  const [deadEvents, setDeadEvents] = useState(/** @type {Array<Record<string, any>>} */ ([]));
  const [rejectedEvents, setRejectedEvents] = useState(/** @type {Array<Record<string, any>>} */ ([]));
  const [notifications, setNotifications] = useState(/** @type {Array<Record<string, any>>} */ ([]));

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(/** @type {string | null} */ (null));

  const loadOverviewAndActivity = useCallback(async () => {
    const [ov, act] = await Promise.all([api.getOverview(), api.getActivity(40)]);
    setOverview(ov);
    setActivity(act);
  }, []);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [ov, act, devs, evts, incs, rls, ops, locs, dead, rej, notifs] = await Promise.all([
        api.getOverview(),
        api.getActivity(40),
        api.getDevices(),
        api.getRecentEvents(80),
        api.getIncidents(),
        api.getRules(),
        api.getOperators(),
        api.getLocations(),
        api.getDeadEvents(100),
        api.getRejectedEvents(100),
        api.getNotifications(),
      ]);
      setOverview(ov);
      setActivity(act);
      setDevices(devs);
      setEvents(evts);
      setIncidents(incs);
      setRules(rls);
      setOperators(ops);
      setLocations(locs);
      setDeadEvents(dead);
      setRejectedEvents(rej);
      setNotifications(notifs);
      setSelectedOperatorId((prev) => (prev === null && ops.length > 0 ? ops[0].id : prev));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load dashboard data.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const handleChange = useCallback(
    /** @param {import('./hooks/useChangeStream.js').ChangeFeedItem} item */
    (item) => {
      if (item.entity_type === 'event') {
        if (item.action === 'created') {
          const ev = item.payload;
          setEvents((prev) => {
            if (prev.some((row) => row.event_id === ev.event_id)) return prev;
            return [ev, ...prev].slice(0, 120);
          });
        } else if (item.action === 'processed' || item.action === 'dead' || item.action === 'retried') {
          setEvents((prev) =>
            prev.map((row) =>
              row.event_id === item.payload.event_id
                ? { ...row, status: item.payload.status, processed_at: item.payload.processed_at || row.processed_at }
                : row
            )
          );
          if (item.action === 'dead' || item.action === 'retried') {
            api.getDeadEvents(100).then(setDeadEvents).catch(() => {});
          }
        }
        loadOverviewAndActivity().catch(() => {});
      } else if (item.entity_type === 'device') {
        api.getDevices().then(setDevices).catch(() => {});
        loadOverviewAndActivity().catch(() => {});
      } else if (item.entity_type === 'incident') {
        api.getIncidents().then(setIncidents).catch(() => {});
        loadOverviewAndActivity().catch(() => {});
      } else if (item.entity_type === 'rule') {
        api.getRules().then(setRules).catch(() => {});
        loadOverviewAndActivity().catch(() => {});
      } else if (item.entity_type === 'notification') {
        api.getNotifications().then(setNotifications).catch(() => {});
        loadOverviewAndActivity().catch(() => {});
      }
    },
    [loadOverviewAndActivity]
  );

  const { streamState, lastUpdateAt } = useChangeStream({
    onChange: handleChange,
    onReconnect: loadAll,
  });

  return (
    <Layout
      activePage={activePage}
      onSelectPage={setActivePage}
      streamState={streamState}
      lastUpdateAt={lastUpdateAt}
      operators={operators}
      selectedOperatorId={selectedOperatorId}
      onSelectOperator={setSelectedOperatorId}
    >
      {activePage === 'overview' && (
        <OverviewPage
          overview={overview}
          activity={activity}
          loading={loading}
          error={error}
          onRefresh={loadAll}
        />
      )}
      {activePage === 'devices' && (
        <DevicesPage devices={devices} loading={loading} error={error} onRefresh={loadAll} />
      )}
      {activePage === 'events' && (
        <LiveEventsPage events={events} loading={loading} error={error} onRefresh={loadAll} />
      )}
      {activePage === 'incidents' && (
        <IncidentsPage
          incidents={incidents}
          selectedOperatorId={selectedOperatorId}
          loading={loading}
          error={error}
          onRefresh={loadAll}
        />
      )}
      {activePage === 'rules' && (
        <RulesPage
          rules={rules}
          locations={locations}
          loading={loading}
          error={error}
          onRefresh={loadAll}
        />
      )}
      {activePage === 'failures' && (
        <FailuresPage
          deadEvents={deadEvents}
          rejectedEvents={rejectedEvents}
          notifications={notifications}
          loading={loading}
          error={error}
          onRefresh={loadAll}
        />
      )}
    </Layout>
  );
}
