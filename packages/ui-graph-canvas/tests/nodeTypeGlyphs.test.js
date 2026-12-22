// covers: packages/ui-graph-canvas/src/utils/nodeTypeGlyphs.js
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { URL as NodeURL } from 'node:url';
import { NODE_TYPE_GLYPHS, nodeTypeGlyph } from '../src/utils/nodeTypeGlyphs';

const defaultSchema = JSON.parse(
  readFileSync(new NodeURL('../../../config/default/schema_config.json', import.meta.url), 'utf8')
).schema;

describe('nodeTypeGlyph', () => {
  it("tells the default profile's node types apart by glyph alone", () => {
    const domain = Object.entries(defaultSchema.node_types).filter(
      ([, config]) => config.category === 'domain'
    );
    const glyphs = domain.map(([type, config]) => nodeTypeGlyph(type, config.icon));
    expect(domain.length).toBeGreaterThan(1);
    expect(new Set(glyphs).size).toBe(domain.length);
  });

  it('takes the configured icon over the type name', () => {
    expect(nodeTypeGlyph('Actor', 'ExclamationTriangleFill')).toBe('triangle');
    expect(nodeTypeGlyph('Actor', 'NoSuchIcon')).toBe('circle');
  });

  it.each(['Undersökning', 'toString', '', undefined])(
    'gives the unknown type %j the same known glyph every time',
    (type) => {
      const glyph = nodeTypeGlyph(type, 'constructor');
      expect(Object.keys(NODE_TYPE_GLYPHS)).toContain(glyph);
      expect(nodeTypeGlyph(type, 'constructor')).toBe(glyph);
    }
  );
});
