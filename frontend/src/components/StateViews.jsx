// @ts-check

/**
 * Centered loading indicator.
 * @param {{ label?: string }} props
 */
export function LoadingState({ label = 'Loading...' }) {
  return <div className="state-box">{label}</div>;
}

/**
 * Centered empty state message.
 * @param {{ message: string }} props
 */
export function EmptyState({ message }) {
  return <div className="state-box">{message}</div>;
}

/**
 * Error banner with optional retry button.
 * @param {{ message: string, onRetry?: () => void }} props
 */
export function ErrorState({ message, onRetry }) {
  return (
    <div
      className="alert-error"
      style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}
    >
      <span>{message}</span>
      {onRetry && (
        <button type="button" className="btn" onClick={onRetry}>
          Retry
        </button>
      )}
    </div>
  );
}
