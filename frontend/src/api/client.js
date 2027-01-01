// @ts-check

// Access import.meta.env.VITE_API_URL directly (no optional chaining) so Vite
// statically replaces it when building with VITE_API_URL="" for same-origin hosting.
const rawApiUrl = import.meta.env.VITE_API_URL;
const API_BASE = (rawApiUrl !== undefined ? rawApiUrl : 'http://127.0.0.1:8000').replace(/\/$/, '');

/**
 * Error raised when an API request fails with a non-2xx status.
 */
export class ApiError extends Error {
  /**
   * @param {number} status
   * @param {string} message
   */
  constructor(status, message) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

/**
 * Return the configured backend base URL.
 * @returns {string}
 */
export function getApiBaseUrl() {
  return API_BASE;
}

/**
 * Perform a JSON request against the backend API.
 * @param {string} path
 * @param {RequestInit} [options]
 * @returns {Promise<any>}
 */
async function request(path, options = {}) {
  const resp = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(options.headers || {}),
    },
  });

  if (!resp.ok) {
    let detail = `Request failed (${resp.status})`;
    try {
      const data = await resp.json();
      if (data && typeof data.detail === 'string') {
        detail = data.detail;
      }
    } catch {
      // keep fallback message
    }
    throw new ApiError(resp.status, detail);
  }

  return resp.json();
}

export const api = {
  getOverview: () => request('/api/v1/overview'),
  /** @param {number} [limit] */
  getActivity: (limit = 40) => request(`/api/v1/activity?limit=${limit}`),
  getOperators: () => request('/api/v1/operators'),
  getLocations: () => request('/api/v1/locations'),
  getDevices: () => request('/api/v1/devices'),
  /** @param {number} [limit] */
  getRecentEvents: (limit = 80) => request(`/api/v1/events/recent?limit=${limit}`),
  /** @param {number} [limit] */
  getDeadEvents: (limit = 100) => request(`/api/v1/events/dead?limit=${limit}`),
  /** @param {number} eventPk */
  retryDeadEvent: (eventPk) => request(`/api/v1/events/${eventPk}/retry`, { method: 'POST' }),
  /** @param {number} [limit] */
  getRejectedEvents: (limit = 100) => request(`/api/v1/events/rejected?limit=${limit}`),
  /** @param {string} [status] */
  getIncidents: (status) => {
    const qs = status ? `?status=${encodeURIComponent(status)}` : '';
    return request(`/api/v1/incidents${qs}`);
  },
  /** @param {number} incidentId */
  getIncidentDetail: (incidentId) => request(`/api/v1/incidents/${incidentId}`),
  /**
   * @param {number} incidentId
   * @param {number | null} operatorId
   */
  acknowledgeIncident: (incidentId, operatorId) =>
    request(`/api/v1/incidents/${incidentId}/acknowledge`, {
      method: 'POST',
      body: JSON.stringify({ operator_id: operatorId }),
    }),
  /**
   * @param {number} incidentId
   * @param {number | null} operatorId
   */
  resolveIncident: (incidentId, operatorId) =>
    request(`/api/v1/incidents/${incidentId}/resolve`, {
      method: 'POST',
      body: JSON.stringify({ operator_id: operatorId }),
    }),
  getRules: () => request('/api/v1/rules'),
  /**
   * @param {{ event_id?: number, rule_id?: number, device_id?: string, outcome?: string, limit?: number }} [params]
   */
  getRuleEvaluations: (params = {}) => {
    const search = new URLSearchParams();
    if (params.event_id !== undefined) search.set('event_id', String(params.event_id));
    if (params.rule_id !== undefined) search.set('rule_id', String(params.rule_id));
    if (params.device_id) search.set('device_id', params.device_id);
    if (params.outcome) search.set('outcome', params.outcome);
    if (params.limit !== undefined) search.set('limit', String(params.limit));
    const qs = search.toString();
    return request(`/api/v1/rules/evaluations${qs ? `?${qs}` : ''}`);
  },
  /** @param {Record<string, any>} payload */
  createRule: (payload) =>
    request('/api/v1/rules', { method: 'POST', body: JSON.stringify(payload) }),
  /**
   * @param {number} ruleId
   * @param {Record<string, any>} payload
   */
  updateRule: (ruleId, payload) =>
    request(`/api/v1/rules/${ruleId}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  /** @param {number} ruleId */
  disableRule: (ruleId) => request(`/api/v1/rules/${ruleId}/disable`, { method: 'POST' }),
  /** @param {number} ruleId */
  enableRule: (ruleId) => request(`/api/v1/rules/${ruleId}/enable`, { method: 'POST' }),
  /** @param {string} [status] */
  getNotifications: (status) => {
    const qs = status ? `?status=${encodeURIComponent(status)}` : '';
    return request(`/api/v1/notifications${qs}`);
  },
  /** @param {number} notificationId */
  retryNotification: (notificationId) =>
    request(`/api/v1/notifications/${notificationId}/retry`, { method: 'POST' }),
};
