import { useEffect, useRef } from 'react';
import './SidePanel.css';

// A non-modal panel leaves the canvas available to pointer and keyboard users.
export default function SidePanel({ children, labelledBy, className = '' }) {
  const panelRef = useRef(null);

  useEffect(() => {
    const previous = document.activeElement;
    panelRef.current?.focus();
    return () => {
      if (previous?.isConnected && typeof previous.focus === 'function') previous.focus();
    };
  }, []);

  return (
    <aside
      ref={panelRef}
      className={`side-panel ${className}`}
      aria-labelledby={labelledBy}
      tabIndex={-1}
    >
      {children}
    </aside>
  );
}
