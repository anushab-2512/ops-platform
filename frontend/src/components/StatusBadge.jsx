// @ts-check

/**
 * Map a status or severity string to a semantic badge class.
 * @param {string | null | undefined} value
 * @returns {string}
 */
function badgeVariant(value) {
  switch ((value || '').toLowerCase()) {
    case 'online':
    case 'done':
    case 'sent':
    case 'resolved':
    case 'connected':
    case 'matched':
    case 'enabled':
    case 'up':
      return 'badge-green';
    case 'offline':
    case 'open':
    case 'dead':
    case 'critical':
    case 'rejected':
    case 'down':
      return 'badge-red';
    case 'acknowledged':
    case 'failed':
    case 'high':
    case 'reconnecting':
    case 'stale':
    case 'suppressed':
    case 'sending':
      return 'badge-amber';
    case 'pending':
    case 'medium':
    case 'low':
    case 'info':
      return 'badge-blue';
    default:
      return 'badge-gray';
  }
}

/**
 * Compact colored status pill.
 * @param {{ value: string }} props
 */
export function StatusBadge({ value }) {
  return <span className={`badge ${badgeVariant(value)}`}>{value}</span>;
}
