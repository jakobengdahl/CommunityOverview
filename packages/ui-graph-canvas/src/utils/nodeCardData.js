import { nodeTypeGlyph } from './nodeTypeGlyphs';

/**
 * The card fields CustomNode reads from a graph node, shared by the canvas
 * and editor previews so both draw the same text, colour and type glyph.
 * `icon` is the type's configured icon (schema `node_types.<type>.icon`).
 */
export function nodeCardData(node, color, icon) {
  return {
    ...node,
    label: node.name,
    summary: node.summary || node.description?.slice(0, 100),
    nodeType: node.type,
    color,
    typeGlyph: nodeTypeGlyph(node.type, icon),
  };
}
