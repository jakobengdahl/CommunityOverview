// The shape a node type shows in its coloured block, so the type reads
// without its colour. Each glyph is one filled path in a 24 x 24 box.
//
// Null prototypes: icon and type names come from profile config, and a plain
// object literal would resolve "toString" or "constructor" to an inherited
// member.
export const NODE_TYPE_GLYPHS = Object.freeze(
  Object.assign(Object.create(null), {
    circle: 'M12 4a8 8 0 1 0 0 16a8 8 0 1 0 0-16z',
    bars: 'M4 5h16v3.5H4zM4 10.25h16v3.5H4zM4 15.5h16V19H4z',
    tag: 'M4 5h10.5L20 12l-5.5 7H4z',
    target:
      'M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18zm0 3.5a5.5 5.5 0 1 1 0 11a5.5 5.5 0 1 1 0-11zM12 9.5a2.5 2.5 0 1 0 0 5a2.5 2.5 0 1 0 0-5z',
    triangle: 'M12 3.5L21.5 20h-19z',
    hexagon: 'M12 3l7.8 4.5v9L12 21l-7.8-4.5v-9z',
    shield: 'M12 3l8 3v5.5c0 4.6-3.3 8.3-8 9.5c-4.7-1.2-8-4.9-8-9.5V6z',
    clover:
      'M8.25 4.5a3.75 3.75 0 1 0 0 7.5a3.75 3.75 0 1 0 0-7.5zM15.75 4.5a3.75 3.75 0 1 0 0 7.5a3.75 3.75 0 1 0 0-7.5zM8.25 12a3.75 3.75 0 1 0 0 7.5a3.75 3.75 0 1 0 0-7.5zM15.75 12a3.75 3.75 0 1 0 0 7.5a3.75 3.75 0 1 0 0-7.5z',
    document: 'M6 3h8l5 5v13H6z',
    diamond: 'M12 3l9 9l-9 9l-9-9z',
    square: 'M5 5h14v14H5z',
    star: 'M12 3l2.6 5.8l6.4.6l-4.8 4.3l1.4 6.3L12 16.8L6.4 20l1.4-6.3L3 9.4l6.4-.6z',
  })
);

const GLYPH_NAMES = Object.keys(NODE_TYPE_GLYPHS);

// The icons profiles configure for their node types (schema `icon`), each on
// the glyph closest in meaning.
const ICON_GLYPHS = Object.assign(Object.create(null), {
  PersonFill: 'circle',
  PeopleFill: 'circle',
  PersonLinesFill: 'circle',
  DatabaseFill: 'bars',
  ListOl: 'bars',
  ListNested: 'bars',
  ListCheck: 'bars',
  Sliders: 'bars',
  RocketTakeoffFill: 'tag',
  TagFill: 'tag',
  FlagFill: 'tag',
  KanbanFill: 'tag',
  TrophyFill: 'target',
  ExclamationTriangleFill: 'triangle',
  LightningFill: 'hexagon',
  GearFill: 'hexagon',
  GearWideConnected: 'hexagon',
  ShieldFillCheck: 'shield',
  TagsFill: 'clover',
  LayersFill: 'clover',
  CollectionFill: 'clover',
  FileEarmarkTextFill: 'document',
  JournalBookmarkFill: 'document',
  ClipboardDataFill: 'document',
  ClipboardCheckFill: 'document',
  CardChecklist: 'document',
  CalendarEventFill: 'diamond',
  BellFill: 'diamond',
  PinAngleFill: 'diamond',
  LightbulbFill: 'star',
  GlobeEuropeAfricaFill: 'circle',
  InputCursorText: 'square',
});

// Types a canvas may draw without a schema at hand (the widget, a preview).
const TYPE_GLYPHS = Object.assign(Object.create(null), {
  Actor: 'circle',
  Initiative: 'tag',
  Capability: 'hexagon',
  Resource: 'document',
  Legislation: 'shield',
  Theme: 'clover',
  Goal: 'target',
  Event: 'diamond',
  Data: 'bars',
  Dataset: 'bars',
  Risk: 'triangle',
  Agent: 'square',
  Skill: 'star',
});

/**
 * The glyph name for a node type: from its configured icon, else from its
 * name, else one picked by the name so a type always gets the same glyph.
 * With more types than glyphs, two types share a glyph and differ in colour.
 */
export function nodeTypeGlyph(type, icon) {
  if (typeof icon === 'string' && ICON_GLYPHS[icon]) return ICON_GLYPHS[icon];
  const name = typeof type === 'string' ? type : '';
  if (TYPE_GLYPHS[name]) return TYPE_GLYPHS[name];
  let hash = 0;
  for (let i = 0; i < name.length; i++) hash = (hash * 31 + name.charCodeAt(i)) >>> 0;
  return GLYPH_NAMES[hash % GLYPH_NAMES.length];
}
