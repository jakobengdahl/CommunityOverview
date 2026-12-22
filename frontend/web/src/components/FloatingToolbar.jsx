import { useState, useRef, useCallback, useMemo } from 'react';
import { createPortal } from 'react-dom';
import { NODE_TYPE_GLYPHS, nodeTypeGlyph } from '@community-graph/ui-graph-canvas';
import {
  PersonFill,
  RocketTakeoffFill,
  LightningFill,
  FileEarmarkTextFill,
  ShieldFillCheck,
  TagsFill,
  TrophyFill,
  CalendarEventFill,
  DatabaseFill,
  ExclamationTriangleFill,
  CpuFill,
  BellFill,
  BookmarkFill,
  FolderFill,
  PinAngleFill,
  ClipboardDataFill,
  PeopleFill,
  Sliders,
  ListOl,
  Diagram3Fill,
  StarFill,
  QuestionCircleFill,
  CircleFill,
  CardChecklist,
  InputCursorText,
  ListCheck,
  LightbulbFill,
  GearFill,
  CollectionFill,
  FunnelFill,
  // Additional icons available for node type configuration (see docs/ICONS.md)
  GearWideConnected,
  GlobeEuropeAfricaFill,
  GeoAltFill,
  MapFill,
  BuildingFill,
  BuildingsFill,
  Bank,
  BarChartFill,
  PieChartFill,
  GraphUpArrow,
  FileEarmarkSpreadsheetFill,
  FileEarmarkBarGraphFill,
  FileEarmarkCodeFill,
  JournalBookmarkFill,
  BookFill,
  Bookshelf,
  ClipboardCheckFill,
  Clipboard2DataFill,
  ShieldLockFill,
  ShieldFillExclamation,
  LockFill,
  KeyFill,
  Robot,
  MotherboardFill,
  RouterFill,
  ChatFill,
  EnvelopeFill,
  MegaphoneFill,
  MortarboardFill,
  AwardFill,
  Bullseye,
  FlagFill,
  Diagram2Fill,
  KanbanFill,
  Boxes,
  LayersFill,
  GridFill,
  CompassFill,
  PuzzleFill,
  BinocularsFill,
  EyeFill,
  Translate,
  PersonLinesFill,
  ListNested,
  TagFill,
} from 'react-bootstrap-icons';
import useGraphStore from '../store/graphStore';
import { useI18n } from '../i18n';
import { useViewportMode } from '../hooks/useViewportMode';
import {
  getToolbarItemKeys,
  getToolbarOrder,
  getTypeLabel,
  runToolbarItem,
} from '../commands/appCommands';
import './FloatingToolbar.css';

// Registry of available icons, keyed by Bootstrap Icon name.
// The schema_config.json "icon" field references these keys.
// Null prototype: keys come from config, and a plain object literal would resolve
// "toString" or "constructor" to an inherited member that is not a component.
const ICON_REGISTRY = Object.assign(Object.create(null), {
  PersonFill,
  RocketTakeoffFill,
  LightningFill,
  FileEarmarkTextFill,
  ShieldFillCheck,
  TagsFill,
  TrophyFill,
  CalendarEventFill,
  DatabaseFill,
  ExclamationTriangleFill,
  CpuFill,
  BellFill,
  BookmarkFill,
  FolderFill,
  PinAngleFill,
  ClipboardDataFill,
  PeopleFill,
  Sliders,
  ListOl,
  Diagram3Fill,
  StarFill,
  QuestionCircleFill,
  CircleFill,
  CardChecklist,
  InputCursorText,
  ListCheck,
  LightbulbFill,
  GearFill,
  CollectionFill,
  FunnelFill,
  GearWideConnected,
  GlobeEuropeAfricaFill,
  GeoAltFill,
  MapFill,
  BuildingFill,
  BuildingsFill,
  Bank,
  BarChartFill,
  PieChartFill,
  GraphUpArrow,
  FileEarmarkSpreadsheetFill,
  FileEarmarkBarGraphFill,
  FileEarmarkCodeFill,
  JournalBookmarkFill,
  BookFill,
  Bookshelf,
  ClipboardCheckFill,
  Clipboard2DataFill,
  ShieldLockFill,
  ShieldFillExclamation,
  LockFill,
  KeyFill,
  Robot,
  MotherboardFill,
  RouterFill,
  ChatFill,
  EnvelopeFill,
  MegaphoneFill,
  MortarboardFill,
  AwardFill,
  Bullseye,
  FlagFill,
  Diagram2Fill,
  KanbanFill,
  Boxes,
  LayersFill,
  GridFill,
  CompassFill,
  PuzzleFill,
  BinocularsFill,
  EyeFill,
  Translate,
  PersonLinesFill,
  ListNested,
  TagFill,
});

// Legacy fallback: maps node type name -> icon name (used when schema has no icon field)
// Null prototype for the same reason as ICON_REGISTRY: node type names come from config.
const LEGACY_ICON_MAP = Object.assign(Object.create(null), {
  Actor: 'PersonFill',
  Initiative: 'RocketTakeoffFill',
  Capability: 'LightningFill',
  Resource: 'FileEarmarkTextFill',
  Legislation: 'ShieldFillCheck',
  Theme: 'TagsFill',
  Goal: 'TrophyFill',
  Event: 'CalendarEventFill',
  Data: 'DatabaseFill',
  Dataset: 'DatabaseFill',
  Risk: 'ExclamationTriangleFill',
  Hållpunkt: 'PinAngleFill',
  Undersökning: 'ClipboardDataFill',
  Värdemängd: 'ListOl',
  Variabel: 'Sliders',
  Population: 'PeopleFill',
  Klassifikation: 'Diagram3Fill',
  ActiveKnowledgeCollection: 'FunnelFill',
  Agent: 'CpuFill',
  EventSubscription: 'BellFill',
  SavedView: 'BookmarkFill',
  Group: 'FolderFill',
});

// Null prototype for the same reason as ICON_REGISTRY: node type names come from config.
const COLOR_MAP = Object.assign(Object.create(null), {
  Actor: '#3B82F6',
  Initiative: '#10B981',
  Capability: '#F97316',
  Resource: '#FBBF24',
  Legislation: '#EF4444',
  Theme: '#14B8A6',
  Goal: '#6366F1',
  Event: '#D946EF',
  Data: '#06B6D4',
  Dataset: '#06B6D4',
  Risk: '#DC2626',
  Hållpunkt: '#8B5CF6',
  Undersökning: '#F97316',
  Värdemängd: '#FBBF24',
  Variabel: '#14B8A6',
  Population: '#EF4444',
  Klassifikation: '#84CC16',
  ActiveKnowledgeCollection: '#F59E0B',
  Agent: '#EC4899',
  EventSubscription: '#8B5CF6',
  SavedView: '#6B7280',
  Group: '#646cff',
});

const DEFAULT_COLOR = '#9CA3AF';

// Neutral glyph for node types with no registered icon. A question mark here
// would read as a rendering error rather than as an unconfigured icon.
const DEFAULT_ICON = CircleFill;

/**
 * Resolve icon component for a node type.
 * Priority: schema icon field -> legacy fallback -> DEFAULT_ICON
 */
function resolveIcon(nodeType, schema) {
  // 1. Check schema icon field
  const schemaIcon = schema?.node_types?.[nodeType]?.icon;
  if (schemaIcon && ICON_REGISTRY[schemaIcon]) {
    return ICON_REGISTRY[schemaIcon];
  }
  // 2. Legacy fallback by node type name
  const legacyName = LEGACY_ICON_MAP[nodeType];
  if (legacyName && ICON_REGISTRY[legacyName]) {
    return ICON_REGISTRY[legacyName];
  }
  // 3. Default
  return DEFAULT_ICON;
}

/**
 * Resolve display color for a node type.
 * Priority: schema color field -> legacy COLOR_MAP -> DEFAULT_COLOR
 *
 * Same precedence order as resolveIcon, though a declared color is honoured
 * unconditionally where a declared icon name must also exist in ICON_REGISTRY.
 * The backend fills in a default color for every node type a profile declares
 * (config_loader.NodeTypeConfig.color), so COLOR_MAP covers only the names the
 * active profile does not declare: Group, any type disabled via
 * system.disabled_node_types, and any type that reaches this helper from the
 * data rather than the schema — nodes of a type the profile dropped, and
 * federated search results carrying a remote profile's types. It also covers
 * the window before the schema loads.
 */
function resolveColor(nodeType, schema) {
  return schema?.node_types?.[nodeType]?.color || COLOR_MAP[nodeType] || DEFAULT_COLOR;
}

function FloatingToolbar({
  onCreateNode,
  onCreateAgent,
  onCreateSubscription,
  onSaveView,
  onCreateGroup,
  onCreateActiveKnowledgeCollection,
  variant = 'floating',
  annotationContainerRef,
  showMarkupTab = false,
}) {
  const { t, language } = useI18n();
  const { isCoarsePointer } = useViewportMode();
  const [collapsed, setCollapsed] = useState(false);
  const [tab, setTab] = useState('nodes');
  const [dragging, setDragging] = useState(null);
  const [hoveredType, setHoveredType] = useState(null);
  const [tooltipPos, setTooltipPos] = useState(null);
  const buttonRefs = useRef({});
  const schema = useGraphStore((s) => s.schema);

  const toolbarOrder = useMemo(() => getToolbarOrder(schema), [schema]);

  const handleClick = (nodeType) =>
    runToolbarItem(nodeType, {
      onCreateNode,
      onCreateAgent,
      onCreateSubscription,
      onSaveView,
      onCreateGroup,
      onCreateActiveKnowledgeCollection,
    });

  const handleDragStart = (event, nodeType) => {
    if (nodeType === 'SavedView') {
      event.preventDefault();
      return;
    }
    setDragging(nodeType);
    event.dataTransfer.setData('application/reactflow-nodetype', nodeType);
    event.dataTransfer.effectAllowed = 'move';
  };

  // Hover and keyboard focus both show the tooltip, so its name is never
  // mouse-only.
  const showTooltip = useCallback((nodeType) => {
    setHoveredType(nodeType);
    const btn = buttonRefs.current[nodeType];
    if (btn) {
      const rect = btn.getBoundingClientRect();
      setTooltipPos({
        top: rect.top + rect.height / 2,
        left: rect.right + 12,
      });
    }
  }, []);

  const hideTooltip = useCallback(() => {
    setHoveredType(null);
    setTooltipPos(null);
  }, []);

  // The same "Create X" name its command carries, so an icon never reads as a
  // bare type name that could be mistaken for a filter or a legend.
  const getTooltipLabel = (nodeType) => {
    const { labelKey, labelParams } = getToolbarItemKeys(schema, nodeType, language);
    return t(labelKey, labelParams);
  };

  return (
    <>
      <div
        className={`floating-toolbar${variant === 'sheet' ? ' floating-toolbar--sheet' : ''}`}
        id="guide-target-toolbar"
        role="group"
        aria-label={t('toolbar.heading')}
      >
        {variant !== 'sheet' && (
          <div className="floating-toolbar-header">
            {showMarkupTab ? (
              <div
                role="tablist"
                aria-label={t('toolbar.heading')}
                className="floating-toolbar-tabs"
              >
                <button role="tab" aria-selected={tab === 'nodes'} onClick={() => setTab('nodes')}>
                  {t('toolbar.nodes')}
                </button>
                <button
                  role="tab"
                  aria-selected={tab === 'markup'}
                  onClick={() => setTab('markup')}
                >
                  {t('toolbar.markup')}
                </button>
              </div>
            ) : (
              <span className="floating-toolbar-heading">{t('toolbar.heading')}</span>
            )}
            <button
              type="button"
              className="floating-toolbar-fold"
              aria-label={t(collapsed ? 'toolbar.expand' : 'toolbar.fold')}
              aria-pressed={collapsed}
              onClick={() => setCollapsed(!collapsed)}
            >
              {collapsed ? '›' : '‹'}
            </button>
          </div>
        )}
        <div
          className={`floating-toolbar-list${collapsed ? ' floating-toolbar-list--collapsed' : ''}`}
          hidden={showMarkupTab && tab !== 'nodes'}
          style={{ '--toolbar-columns': Object.keys(schema?.node_types || {}).length > 12 ? 2 : 1 }}
        >
          {toolbarOrder.map((nodeType) => {
            if (nodeType === null) {
              return null;
            }

            const glyph = nodeTypeGlyph(nodeType, schema?.node_types?.[nodeType]?.icon);
            const color = resolveColor(nodeType, schema);
            // HTML5 dataTransfer drag never fires on a touch pointer, so a coarse
            // pointer only ever gets the tap path below — draggable stays true for
            // desktop's unchanged drag-to-canvas path (App.jsx's onDropCreateNode).
            const isDraggable = nodeType !== 'SavedView' && !isCoarsePointer;
            const label = getTooltipLabel(nodeType);
            const typeLabel = getTypeLabel(schema, nodeType, language);
            const { labelParams } = getToolbarItemKeys(schema, nodeType, language);

            return (
              <button
                key={nodeType}
                ref={(el) => {
                  buttonRefs.current[nodeType] = el;
                }}
                className={`floating-toolbar-item${dragging === nodeType ? ' floating-toolbar-item--dragging' : ''}`}
                onClick={() => handleClick(nodeType)}
                onMouseEnter={() => showTooltip(nodeType)}
                onMouseLeave={hideTooltip}
                onFocus={() => showTooltip(nodeType)}
                onBlur={hideTooltip}
                draggable={isDraggable}
                onDragStart={(e) => handleDragStart(e, nodeType)}
                onDragEnd={() => setDragging(null)}
                aria-label={label}
                style={{ '--toolbar-item-color': color }}
              >
                <svg
                  className="floating-toolbar-glyph"
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                  data-glyph={glyph}
                >
                  <path d={NODE_TYPE_GLYPHS[glyph]} />
                </svg>
                {/* Always rendered; CSS shows it whenever hover is unavailable
                  (@media (hover: none) or .app.is-touch) instead of relying on
                  the hover-only portal tooltip below. */}
                <span className="floating-toolbar-item-label">
                  {schema?.node_types?.[nodeType]?.labels?.[language] || labelParams
                    ? typeLabel
                    : label}
                </span>
              </button>
            );
          })}
        </div>
        {showMarkupTab && (
          <div
            ref={annotationContainerRef}
            className="floating-toolbar-markup"
            hidden={tab !== 'markup'}
          />
        )}
      </div>
      {hoveredType &&
        tooltipPos &&
        createPortal(
          <div
            role="tooltip"
            className="floating-toolbar-tooltip"
            style={{ top: tooltipPos.top, left: tooltipPos.left }}
          >
            {getTooltipLabel(hoveredType)}
          </div>,
          document.body
        )}
    </>
  );
}

export { resolveIcon, resolveColor, COLOR_MAP, ICON_REGISTRY, DEFAULT_ICON, DEFAULT_COLOR };
export default FloatingToolbar;
