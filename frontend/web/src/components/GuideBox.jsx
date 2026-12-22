import { forwardRef, useEffect, useRef, useState } from 'react';
import useGraphStore from '../store/graphStore';
import { useI18n } from '../i18n';
import {
  GUIDE_BOX_WIDTH,
  guideBoxPlacement,
  guideTargetElement,
  guideTargetNodeId,
  isNodeTarget,
  rectInViewport,
} from '../utils/guideTargets';
import './GuideBox.css';

// Room between a node and the ring drawn around it.
const RING_GAP = 6;

// The canvas pans to a node in 800 ms (GraphCanvas focus effect).
const PAN_SETTLE_MS = 900;

/**
 * Where the box for `target` goes, and the rectangle of the node it points at
 * (null for fixed areas). An off-screen node is panned into view once per step.
 * `measureKey` changes whenever the target may have moved or appeared.
 */
export function useGuidePlacement(target, measureKey, active = true) {
  const nodes = useGraphStore((s) => s.nodes);
  const [placement, setPlacement] = useState({ placement: guideBoxPlacement(null), ring: null });
  const pannedRef = useRef(null);
  const targetNodeId = guideTargetNodeId(target, nodes);

  useEffect(() => {
    if (!active) {
      pannedRef.current = null;
      return undefined;
    }
    let timer;
    let observer;
    let moveObserver;
    const measure = () => {
      const el = guideTargetElement(target, useGraphStore.getState().nodes);
      const rect = el && isNodeTarget(target) ? el.getBoundingClientRect() : null;
      setPlacement({
        placement: guideBoxPlacement(el),
        ring: rect && rectInViewport(rect) ? rect : null,
      });
      return el;
    };
    const place = () => {
      const el = measure();
      if (!el) return false;
      // Panning records a visit on the node trail: once per step and node, not
      // on every later change to the canvas.
      const panKey = `${measureKey}|${targetNodeId}`;
      if (
        isNodeTarget(target) &&
        pannedRef.current !== panKey &&
        !rectInViewport(el.getBoundingClientRect())
      ) {
        pannedRef.current = panKey;
        useGraphStore.getState().setFocusNodeId(targetNodeId);
        timer = setTimeout(measure, PAN_SETTLE_MS);
      }
      // A pan or zoom only restyles the canvas viewport, a drag only the node:
      // neither reaches the store, so follow their transforms here.
      if (isNodeTarget(target) && !moveObserver) {
        moveObserver = new MutationObserver(measure);
        const viewport = el.closest('.react-flow__viewport');
        if (viewport)
          moveObserver.observe(viewport, { attributes: true, attributeFilter: ['style'] });
        moveObserver.observe(el, { attributes: true, attributeFilter: ['style'] });
      }
      return true;
    };
    // The canvas draws a node a render after it reaches the store: wait for it.
    if (!place() && targetNodeId) {
      observer = new MutationObserver(() => {
        if (place()) observer.disconnect();
      });
      observer.observe(document.body, { childList: true, subtree: true });
    }
    return () => {
      clearTimeout(timer);
      observer?.disconnect();
      moveObserver?.disconnect();
    };
    // nodes: a node target may have moved with the canvas.
  }, [target, measureKey, active, targetNodeId, nodes]);

  return placement;
}

/**
 * The one box every guide uses: a heading, the step text, an optional field,
 * Next and a way out that is always there, and how far along it is.
 */
const GuideBox = forwardRef(function GuideBox(
  {
    placement,
    ring,
    role = 'dialog',
    layerBelow = false,
    ariaLabel,
    title,
    busy = false,
    error,
    current,
    total,
    nextLabel,
    onNext,
    nextDisabled = false,
    exitLabel,
    onExit,
    onKeyDown,
    children,
  },
  ref
) {
  const { t } = useI18n();
  const layer = layerBelow ? ' guide-layer-below' : '';
  return (
    <>
      {ring && (
        <div
          className={`guide-node-ring${layer}`}
          aria-hidden="true"
          style={{
            top: ring.top - RING_GAP,
            left: ring.left - RING_GAP,
            width: ring.width + 2 * RING_GAP,
            height: ring.height + 2 * RING_GAP,
          }}
        />
      )}
      <div
        ref={ref}
        className={`guide-box guide-arrow-${placement.arrow}${layer}`}
        style={{ width: `min(${GUIDE_BOX_WIDTH}px, calc(100vw - 32px))`, ...placement.style }}
        role={role}
        aria-modal={role === 'dialog' ? 'false' : undefined}
        aria-label={ariaLabel}
        tabIndex={-1}
        onKeyDown={onKeyDown}
      >
        {title && <h2 className="guide-title">{title}</h2>}
        <div className="guide-body">
          {busy ? (
            <div className="guide-executing">
              <span className="guide-spinner" />
              <span>{t('guide.loading')}</span>
            </div>
          ) : (
            children
          )}
          {error && <p className="guide-error">{error}</p>}
        </div>
        <div className="guide-footer">
          <button
            type="button"
            className="guide-btn guide-btn-next"
            onClick={onNext}
            disabled={nextDisabled}
          >
            {nextLabel}
          </button>
          <button type="button" className="guide-btn guide-btn-exit" onClick={onExit}>
            {exitLabel}
          </button>
          <span className="guide-step-counter">{t('guide.step_counter', { current, total })}</span>
        </div>
      </div>
    </>
  );
});

export default GuideBox;
