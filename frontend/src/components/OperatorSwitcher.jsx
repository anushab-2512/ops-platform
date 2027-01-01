// @ts-check
import { useEffect, useRef, useState } from 'react';

/**
 * @param {string} name
 * @returns {string}
 */
function getInitial(name) {
  const trimmed = (name || '').trim();
  return trimmed ? trimmed.charAt(0).toUpperCase() : '?';
}

/**
 * Accessible custom operator switcher placed at the bottom of the left sidebar.
 * Closed state shows only avatar + name (no email). Opening reveals each operator's
 * name and email on separate lines, with full keyboard navigation.
 *
 * @param {{
 *   operators: Array<{ id: number, name: string, email: string }>,
 *   selectedOperatorId: number | null,
 *   onSelectOperator: (id: number | null) => void,
 * }} props
 */
export function OperatorSwitcher({ operators, selectedOperatorId, onSelectOperator }) {
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const containerRef = useRef(/** @type {HTMLDivElement | null} */ (null));
  const triggerRef = useRef(/** @type {HTMLButtonElement | null} */ (null));

  /** @type {Array<{ id: number | null, name: string, subtitle: string }>} */
  const options = [
    ...operators.map((op) => ({ id: op.id, name: op.name, subtitle: op.email })),
    { id: null, name: 'Unassigned', subtitle: 'No operator recorded' },
  ];

  const selected =
    options.find((opt) => opt.id === selectedOperatorId) || options[options.length - 1];

  useEffect(() => {
    if (!open) return undefined;
    /** @param {MouseEvent} evt */
    const handleOutside = (evt) => {
      if (containerRef.current && !containerRef.current.contains(/** @type {Node} */ (evt.target))) {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', handleOutside);
    return () => document.removeEventListener('mousedown', handleOutside);
  }, [open]);

  const openMenu = () => {
    const idx = Math.max(0, options.findIndex((o) => o.id === selectedOperatorId));
    setActiveIndex(idx);
    setOpen(true);
  };

  /** @param {number | null} id */
  const choose = (id) => {
    onSelectOperator(id);
    setOpen(false);
    triggerRef.current?.focus();
  };

  /** @param {import('react').KeyboardEvent} evt */
  const handleKeyDown = (evt) => {
    if (!open) {
      if (evt.key === 'ArrowDown' || evt.key === 'ArrowUp' || evt.key === 'Enter' || evt.key === ' ') {
        evt.preventDefault();
        openMenu();
      }
      return;
    }

    if (evt.key === 'Escape') {
      evt.preventDefault();
      setOpen(false);
      triggerRef.current?.focus();
    } else if (evt.key === 'ArrowDown') {
      evt.preventDefault();
      setActiveIndex((prev) => (prev + 1) % options.length);
    } else if (evt.key === 'ArrowUp') {
      evt.preventDefault();
      setActiveIndex((prev) => (prev - 1 + options.length) % options.length);
    } else if (evt.key === 'Home') {
      evt.preventDefault();
      setActiveIndex(0);
    } else if (evt.key === 'End') {
      evt.preventDefault();
      setActiveIndex(options.length - 1);
    } else if (evt.key === 'Enter' || evt.key === ' ') {
      evt.preventDefault();
      const target = options[activeIndex];
      if (target) choose(target.id);
    }
  };

  return (
    <div className="operator-switcher" ref={containerRef} onKeyDown={handleKeyDown}>
      <span className="operator-label" id="operator-switcher-label">
        Operator
      </span>

      <button
        ref={triggerRef}
        type="button"
        className="operator-trigger"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-labelledby="operator-switcher-label operator-switcher-value"
        onClick={() => (open ? setOpen(false) : openMenu())}
      >
        <span className="operator-avatar" aria-hidden="true">
          {getInitial(selected.name)}
        </span>
        <span id="operator-switcher-value" className="operator-name">
          {selected.name}
        </span>
        <svg
          className={`operator-chevron ${open ? 'rotated' : ''}`}
          width="14"
          height="14"
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
        >
          <path
            d="M4 10L8 6L12 10"
            stroke="currentColor"
            strokeWidth="1.8"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      </button>

      {open && (
        <ul
          className="operator-menu"
          role="listbox"
          aria-labelledby="operator-switcher-label"
        >
          {options.map((opt, idx) => {
            const isSelected = opt.id === selectedOperatorId;
            const isActive = idx === activeIndex;
            return (
              <li
                key={opt.id === null ? 'unassigned' : String(opt.id)}
                role="option"
                aria-selected={isSelected}
                className={`operator-option ${isSelected ? 'selected' : ''} ${isActive ? 'highlighted' : ''}`}
                onMouseEnter={() => setActiveIndex(idx)}
                onClick={() => choose(opt.id)}
              >
                <span className="operator-avatar" aria-hidden="true">
                  {getInitial(opt.name)}
                </span>
                <span className="operator-option-text">
                  <span className="operator-option-name">{opt.name}</span>
                  <span className="operator-option-email">{opt.subtitle}</span>
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
