// @ts-check
import { useEffect, useRef, useState } from 'react';
import { getApiBaseUrl } from '../api/client.js';

/**
 * @typedef {'connected' | 'reconnecting' | 'stale'} StreamState
 */

/**
 * @typedef {Object} ChangeFeedItem
 * @property {number} id
 * @property {string} entity_type
 * @property {string} entity_id
 * @property {string} action
 * @property {Record<string, any>} payload
 * @property {string} created_at
 */

/**
 * Subscribe to the backend SSE change feed with deduplication and reconnect reload.
 *
 * @param {{
 *   onChange: (item: ChangeFeedItem) => void,
 *   onReconnect: () => void,
 * }} options
 * @returns {{ streamState: StreamState, lastUpdateAt: string | null }}
 */
export function useChangeStream({ onChange, onReconnect }) {
  const [streamState, setStreamState] = useState(/** @type {StreamState} */ ('reconnecting'));
  const [lastUpdateAt, setLastUpdateAt] = useState(/** @type {string | null} */ (null));

  const onChangeRef = useRef(onChange);
  const onReconnectRef = useRef(onReconnect);
  onChangeRef.current = onChange;
  onReconnectRef.current = onReconnect;

  useEffect(() => {
    let cursor = 0;
    let hasConnectedOnce = false;
    let disposed = false;
    /** @type {Set<number>} */
    const seenIds = new Set();
    /** @type {number[]} */
    const seenOrder = [];
    /** @type {EventSource | null} */
    let source = null;
    /** @type {number | null} */
    let staleTimer = null;
    /** @type {number | null} */
    let reconnectTimer = null;

    const resetStaleTimer = () => {
      if (staleTimer !== null) window.clearTimeout(staleTimer);
      staleTimer = window.setTimeout(() => {
        if (!disposed) setStreamState('stale');
      }, 10000);
    };

    const connect = () => {
      if (disposed) return;
      const base = getApiBaseUrl();
      const url = cursor > 0 ? `${base}/api/v1/stream?last_event_id=${cursor}` : `${base}/api/v1/stream`;
      source = new EventSource(url);

      source.addEventListener('ready', (evt) => {
        if (disposed) return;
        try {
          const data = JSON.parse(/** @type {MessageEvent} */ (evt).data);
          if (typeof data.cursor === 'number' && data.cursor > cursor) {
            cursor = data.cursor;
          }
        } catch {
          // ignore malformed ready payload
        }
        setStreamState('connected');
        setLastUpdateAt(new Date().toISOString());
        resetStaleTimer();
        if (hasConnectedOnce) {
          onReconnectRef.current();
        }
        hasConnectedOnce = true;
      });

      source.addEventListener('change', (evt) => {
        if (disposed) return;
        try {
          /** @type {ChangeFeedItem} */
          const item = JSON.parse(/** @type {MessageEvent} */ (evt).data);
          if (typeof item.id !== 'number') return;
          if (seenIds.has(item.id)) return;
          seenIds.add(item.id);
          seenOrder.push(item.id);
          if (seenOrder.length > 2000) {
            const oldest = seenOrder.shift();
            if (oldest !== undefined) seenIds.delete(oldest);
          }
          if (item.id > cursor) cursor = item.id;
          setStreamState('connected');
          setLastUpdateAt(new Date().toISOString());
          resetStaleTimer();
          onChangeRef.current(item);
        } catch {
          // ignore malformed message
        }
      });

      source.addEventListener('stream_error', () => {
        if (!disposed) setStreamState('stale');
      });

      source.onerror = () => {
        if (disposed) return;
        setStreamState((prev) => (prev === 'stale' ? 'stale' : 'reconnecting'));
        if (source) {
          source.close();
          source = null;
        }
        if (staleTimer !== null) {
          window.clearTimeout(staleTimer);
        }
        staleTimer = window.setTimeout(() => {
          if (!disposed) setStreamState('stale');
        }, 5000);
        if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
        reconnectTimer = window.setTimeout(() => {
          if (!disposed) connect();
        }, 2000);
      };
    };

    connect();

    return () => {
      disposed = true;
      if (source) source.close();
      if (staleTimer !== null) window.clearTimeout(staleTimer);
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
    };
  }, []);

  return { streamState, lastUpdateAt };
}
