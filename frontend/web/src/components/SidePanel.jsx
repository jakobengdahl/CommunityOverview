import { useLayoutEffect, useRef } from 'react';
import './SidePanel.css';

// A non-modal panel leaves the canvas available to pointer and keyboard users.
export default function SidePanel({ children, labelledBy, className = '', onKeyDown }) {
  const panelRef = useRef(null);

  useLayoutEffect(() => {
    const previous = document.activeElement;
    const panel = panelRef.current;
    panel?.focus();
    return () => {
      if (
        panel?.contains(document.activeElement) &&
        previous?.isConnected &&
        typeof previous.focus === 'function'
      )
        previous.focus();
    };
  }, []);

  return (
    <aside
      ref={panelRef}
      className={`side-panel ${className}`}
      aria-labelledby={labelledBy}
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      {children}
    </aside>
  );
}
