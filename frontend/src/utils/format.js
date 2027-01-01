// @ts-check

/**
 * Format an ISO timestamp in readable local time.
 * @param {string | null | undefined} iso
 * @returns {string}
 */
export function formatTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

const KNOWN_LABELS = /** @type {Record<string, string>} */ ({
  temperature: 'Temp',
  humidity: 'Humidity',
  pressure: 'Pressure',
  voltage: 'Voltage',
  current: 'Current',
  battery: 'Battery',
  code: 'Code',
  message: 'Message',
  simulated: 'Simulated',
  burst_index: 'Burst #',
});

/**
 * Format a payload key as a short human-readable label.
 * @param {string} key
 * @returns {string}
 */
function formatFieldLabel(key) {
  if (KNOWN_LABELS[key]) return KNOWN_LABELS[key];
  const spaced = key.replace(/_/g, ' ').trim();
  if (!spaced) return key;
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

/**
 * Format a single payload value cleanly for display.
 * @param {any} value
 * @returns {string}
 */
function formatFieldValue(value) {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (typeof value === 'number') {
    return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(2)));
  }
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

/**
 * Format an event payload as "Temp 23.5 · Humidity 44" including any extra fields.
 * @param {Record<string, any> | null | undefined} payload
 * @returns {string}
 */
export function formatReadingSummary(payload) {
  if (!payload || typeof payload !== 'object') return '—';
  const keys = Object.keys(payload);
  if (keys.length === 0) return 'Empty payload';

  // Prefer temperature and humidity first for consistent scanning, then all remaining keys.
  const priority = ['temperature', 'humidity'];
  const ordered = [
    ...priority.filter((k) => keys.includes(k)),
    ...keys.filter((k) => !priority.includes(k)),
  ];

  return ordered
    .map((key) => `${formatFieldLabel(key)} ${formatFieldValue(payload[key])}`)
    .join(' · ');
}

const OPERATOR_SYMBOLS = /** @type {Record<string, string>} */ ({
  gt: '>',
  gte: '>=',
  lt: '<',
  lte: '<=',
  eq: '==',
});

/**
 * Format a rule comparison operator as its mathematical symbol.
 * @param {string | null | undefined} operator
 * @returns {string}
 */
export function formatOperator(operator) {
  if (!operator) return '';
  return OPERATOR_SYMBOLS[operator] || operator;
}
