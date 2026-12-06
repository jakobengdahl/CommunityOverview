import { describe, it, expect } from 'vitest';
import {
  annotationDocumentToLegacyMetadata,
  annotationsToGroups,
  annotationsToOverlays,
  groupsToAnnotations,
  legacyMetadataToAnnotationDocument,
  overlaysToAnnotations,
} from './sessionAnnotations';

describe('version/field_versions survive the server <-> overlay round trip', () => {
  it.each([
    { type: 'note', kind: 'note', extra: { text: 'hi' } },
    { type: 'label', kind: 'label', extra: { text: 'L' } },
    { type: 'line', kind: 'arrow', extra: { from: { x: 0, y: 0 }, to: { x: 10, y: 0 } } },
    { type: 'shape', kind: 'shape', extra: { shape: 'rectangle' } },
    { type: 'text', kind: 'text', extra: { text: 'hi' } },
    { type: 'icon', kind: 'icon', extra: { icon: 'flag' } },
    {
      type: 'freehand',
      kind: 'freehand',
      extra: {
        points: [
          { x: 0, y: 0 },
          { x: 5, y: 5 },
        ],
      },
    },
  ])(
    'carries version through annotationsToOverlays for a $type annotation',
    ({ type, kind, extra }) => {
      const serverAnnotation = {
        id: `${type}-1`,
        type,
        kind: type,
        position: { x: 0, y: 0 },
        geometry: { x: 0, y: 0, w: 10, h: 10, rotation: 0 },
        version: 7,
        field_versions: { text: 7 },
        created_by: 'author',
        updated_by: 'editor',
        ...extra,
      };
      const [overlay] = annotationsToOverlays([serverAnnotation]);
      expect(overlay).toBeTruthy();
      expect(overlay.kind).toBe(kind);
      expect(overlay.created_by).toBe('author');
      expect(overlay.updated_by).toBe('editor');
      expect(overlaysToAnnotations([overlay])[0].updated_by).toBe('editor');
      expect(overlay.version).toBe(7);
      expect(overlay.field_versions).toEqual({ text: 7 });
    }
  );

  it('round-trips version through annotationsToOverlays then back through overlaysToAnnotations (the exact hydration pipeline)', () => {
    const serverAnnotation = {
      id: 'shape-1',
      type: 'shape',
      kind: 'shape',
      shape: 'rectangle',
      position: { x: 0, y: 0 },
      geometry: { x: 0, y: 0, w: 160, h: 96, rotation: 0 },
      style: {},
      z: 0,
      locked: false,
      version: 7,
      field_versions: { shape: 5 },
    };
    const overlays = annotationsToOverlays([serverAnnotation]);
    const annotations = overlaysToAnnotations(overlays);
    expect(annotations).toHaveLength(1);
    expect(annotations[0].version).toBe(7);
    expect(annotations[0].field_versions).toEqual({ shape: 5 });
  });

  it('round-trips version through the group translators (annotationsToGroups / groupsToAnnotations)', () => {
    const { groups, parentIds } = annotationsToGroups([
      { id: 'g1', kind: 'group', label: 'Team', position: { x: 0, y: 0 }, version: 3 },
    ]);
    expect(groups[0].version).toBe(3);
    const [ann] = groupsToAnnotations(groups, parentIds);
    expect(ann.version).toBe(3);
  });

  it('does not invent a version for a brand-new, never-synced overlay', () => {
    const overlay = { id: 'note-new', kind: 'note', position: { x: 0, y: 0 }, text: 'new' };
    const [annotation] = overlaysToAnnotations([overlay]);
    expect(annotation.version).toBeUndefined();
    expect(annotation.field_versions).toBeUndefined();
  });
});

describe('group description round-trip (R12)', () => {
  it.each([
    [
      'a description',
      { description: 'Drag nodes here to group them' },
      'Drag nodes here to group them',
    ],
    ['no description', {}, ''],
  ])('converts a canvas group with %s to an annotation', (_case, fields, expected) => {
    const [ann] = groupsToAnnotations(
      [{ id: 'g1', label: 'Team', position: { x: 0, y: 0 }, ...fields }],
      {}
    );
    expect(ann.description).toBe(expected);
  });

  it.each([
    ['a description', { description: 'Hi there' }, 'Hi there'],
    ['no description', {}, ''],
  ])('converts a server group with %s to a canvas group', (_case, fields, expected) => {
    const { groups } = annotationsToGroups([
      { id: 'g1', kind: 'group', label: 'Team', position: { x: 0, y: 0 }, ...fields },
    ]);
    expect(groups[0].description).toBe(expected);
  });

  it('round-trips a description through both directions unchanged', () => {
    const { groups, parentIds } = annotationsToGroups([
      {
        id: 'g1',
        kind: 'group',
        label: 'Team',
        description: 'Round trip',
        position: { x: 1, y: 2 },
      },
    ]);
    const [ann] = groupsToAnnotations(groups, parentIds);
    expect(ann.description).toBe('Round trip');
  });

  it('migrates legacy saved-view metadata into a v1 annotation document', () => {
    const document = legacyMetadataToAnnotationDocument({
      groups: [{ id: 'g1', label: 'Team', position: { x: 0, y: 0 } }],
      parentIds: { n1: 'g1' },
      annotations: [{ id: 'note-1', kind: 'note', position: { x: 1, y: 2 }, text: 'hello' }],
    });
    expect(document.schema_version).toBe(1);
    expect(document.annotations.map((a) => a.type).sort()).toEqual(['group', 'note']);
    expect(document.annotations.find((a) => a.id === 'g1').member_node_ids).toEqual(['n1']);
  });

  it('exports a v1 document as backward-compatible saved-view metadata', () => {
    const metadata = annotationDocumentToLegacyMetadata([
      { id: 'g1', type: 'group', label: 'Team', member_node_ids: ['n1'], position: { x: 0, y: 0 } },
      { id: 'label-1', type: 'label', text: 'L', position: { x: 1, y: 1 } },
    ]);
    expect(metadata.annotation_schema_version).toBe(1);
    expect(metadata.groups).toHaveLength(1);
    expect(metadata.annotations).toEqual([
      expect.objectContaining({ id: 'label-1', kind: 'label', text: 'L' }),
    ]);
  });
});

describe('shape caption round-trip', () => {
  it('carries a caption through legacyMetadataToAnnotationDocument -> annotationDocumentToLegacyMetadata', () => {
    const overlay = {
      id: 'shape-1',
      kind: 'shape',
      position: { x: 0, y: 0 },
      shape: 'hexagon',
      text: 'Step 1',
    };
    const document = legacyMetadataToAnnotationDocument({ annotations: [overlay] });
    const stored = document.annotations.find((a) => a.id === overlay.id);
    expect(stored.text).toBe('Step 1');

    const metadata = annotationDocumentToLegacyMetadata(document);
    const roundTripped = metadata.annotations.find((a) => a.id === overlay.id);
    expect(roundTripped.text).toBe('Step 1');
  });

  it('defaults to an empty caption when the shape overlay has none', () => {
    const document = legacyMetadataToAnnotationDocument({
      annotations: [{ id: 'shape-2', kind: 'shape', position: { x: 0, y: 0 }, shape: 'circle' }],
    });
    expect(document.annotations[0].text).toBe('');
  });
});

describe('attachment round-trip through the server annotation document', () => {
  const attachment = { target_id: 'node-1', target_type: 'node', offset: { x: 4, y: -6 } };

  it.each(['label', 'text', 'icon'])(
    'carries an attachment through legacyMetadataToAnnotationDocument -> annotationDocumentToLegacyMetadata for %s',
    (kind) => {
      const overlay = {
        id: `${kind}-1`,
        kind,
        position: { x: 0, y: 0 },
        text: kind === 'text' || kind === 'label' ? 'hi' : undefined,
        icon: kind === 'icon' ? 'flag' : undefined,
        attachment,
      };
      const document = legacyMetadataToAnnotationDocument({ annotations: [overlay] });
      const stored = document.annotations.find((a) => a.id === overlay.id);
      expect(stored.attachment).toEqual(attachment);

      const metadata = annotationDocumentToLegacyMetadata(document);
      const roundTripped = metadata.annotations.find((a) => a.id === overlay.id);
      expect(roundTripped.attachment).toEqual(attachment);
    }
  );

  it('leaves attachment unset when the overlay has none', () => {
    const document = legacyMetadataToAnnotationDocument({
      annotations: [{ id: 'label-2', kind: 'label', position: { x: 0, y: 0 }, text: 'no attach' }],
    });
    expect(document.annotations[0].attachment).toBeUndefined();
  });

  it('drops a vote_dot attachment on both legs of the round trip, not just one', () => {
    const overlay = {
      id: 'vote-dot-1',
      kind: 'vote_dot',
      position: { x: 0, y: 0 },
      color: '#3b82f6',
      attachment,
    };
    const document = legacyMetadataToAnnotationDocument({ annotations: [overlay] });
    const stored = document.annotations.find((a) => a.id === overlay.id);
    expect(stored.attachment).toBeUndefined();

    const metadata = annotationDocumentToLegacyMetadata(document);
    const roundTripped = metadata.annotations.find((a) => a.id === overlay.id);
    expect(roundTripped.attachment).toBeUndefined();
    expect(roundTripped.color).toBe('#3b82f6');
  });
});

describe('geometry w/h round-trip for generic overlay kinds', () => {
  const overlayFor = (kind) => ({
    id: `${kind}-1`,
    kind,
    position: { x: 0, y: 0 },
    text: kind === 'text' ? 'hi' : undefined,
    shape: kind === 'shape' ? 'circle' : undefined,
    icon: kind === 'icon' ? 'flag' : undefined,
    image: kind === 'image' ? { url: 'https://example.test/x.png' } : undefined,
    size: { w: 32, h: 41 },
  });

  it.each(['icon', 'vote_dot', 'text', 'shape', 'image'])(
    'preserves an explicit non-default size for %s through overlay -> document -> overlay',
    (kind) => {
      const overlay = overlayFor(kind);
      const document = legacyMetadataToAnnotationDocument({ annotations: [overlay] });
      const stored = document.annotations.find((a) => a.id === overlay.id);
      expect(stored.geometry.w).toBe(32);
      expect(stored.geometry.h).toBe(41);

      const metadata = annotationDocumentToLegacyMetadata(document);
      const roundTripped = metadata.annotations.find((a) => a.id === overlay.id);
      expect(roundTripped.size).toEqual({ w: 32, h: 41 });
      if (['icon', 'vote_dot', 'text'].includes(kind)) {
        expect(roundTripped.size).not.toEqual({ w: 160, h: 96 });
      }
    }
  );
});

describe('geometry w/h round-trip for label/line/freehand', () => {
  const serverAnnotationFor = (type, w, h, extra) => ({
    id: `${type}-1`,
    type,
    kind: type,
    position: { x: 0, y: 0 },
    geometry: { x: 0, y: 0, w, h, rotation: 0 },
    ...extra,
  });

  const CASES = [
    ['label', { text: 'hi' }],
    ['line', { from: { x: 0, y: 0 }, to: { x: 160, y: 0 } }],
    [
      'freehand',
      {
        points: [
          { x: 0, y: 0 },
          { x: 10, y: 10 },
        ],
      },
    ],
  ];

  it.each(CASES)(
    'does not clobber an unsized %s annotation (geometry w/h 0) into the 160x96 default on a browser touch',
    (type, extra) => {
      const server = [serverAnnotationFor(type, 0, 0, extra)];
      const overlays = annotationsToOverlays(server);
      const roundTripped = overlaysToAnnotations(overlays);
      expect(roundTripped[0].geometry.w).toBe(0);
      expect(roundTripped[0].geometry.h).toBe(0);
    }
  );

  it.each(CASES)(
    'preserves an agent-set, non-default %s size (200x100) across a browser touch',
    (type, extra) => {
      const server = [serverAnnotationFor(type, 200, 100, extra)];
      const overlays = annotationsToOverlays(server);
      const roundTripped = overlaysToAnnotations(overlays);
      expect(roundTripped[0].geometry.w).toBe(200);
      expect(roundTripped[0].geometry.h).toBe(100);
    }
  );

  it.each(CASES)(
    'rotation and other envelope fields are unaffected by the %s geometry fix',
    (type, extra) => {
      const server = [{ ...serverAnnotationFor(type, 0, 0, extra), z: 3, locked: true }];
      server[0].geometry.rotation = 45;
      const overlays = annotationsToOverlays(server);
      expect(overlays[0].rotation).toBe(45);
      expect(overlays[0].z).toBe(3);
      expect(overlays[0].locked).toBe(true);
      const roundTripped = overlaysToAnnotations(overlays);
      expect(roundTripped[0].geometry.rotation).toBe(45);
      expect(roundTripped[0].z).toBe(3);
      expect(roundTripped[0].locked).toBe(true);
    }
  );

  const overlayFor = (kind) => {
    if (kind === 'label') {
      return {
        id: 'label-sized',
        kind: 'label',
        position: { x: 0, y: 0 },
        text: 'hi',
        size: { w: 220, h: 60 },
      };
    }
    if (kind === 'arrow') {
      return {
        id: 'arrow-sized',
        kind: 'arrow',
        position: { x: 0, y: 0 },
        dx: 160,
        dy: 0,
        size: { w: 0, h: 0 },
      };
    }
    return {
      id: 'freehand-sized',
      kind: 'freehand',
      position: { x: 0, y: 0 },
      points: [
        { x: 0, y: 0 },
        { x: 10, y: 10 },
      ],
      size: { w: 32, h: 41 },
    };
  };

  it.each(['label', 'arrow', 'freehand'])(
    'preserves an explicit non-default size for %s through the saved-view legacy metadata path',
    (kind) => {
      const overlay = overlayFor(kind);
      const document = legacyMetadataToAnnotationDocument({ annotations: [overlay] });
      const stored = document.annotations.find((a) => a.id === overlay.id);
      expect(stored.geometry.w).toBe(overlay.size.w);
      expect(stored.geometry.h).toBe(overlay.size.h);

      const metadata = annotationDocumentToLegacyMetadata(document);
      const roundTripped = metadata.annotations.find((a) => a.id === overlay.id);
      expect(roundTripped.size).toEqual(overlay.size);
    }
  );
});

describe('group envelope round-trip (locked, z, rotation)', () => {
  it('carries locked, z and rotation from the server annotation onto the canvas group', () => {
    const { groups } = annotationsToGroups([
      {
        id: 'g1',
        kind: 'group',
        label: 'Team',
        position: { x: 0, y: 0 },
        geometry: { x: 0, y: 0, w: 300, h: 200, rotation: 30 },
        locked: true,
        z: 3,
      },
    ]);
    expect(groups[0].locked).toBe(true);
    expect(groups[0].z).toBe(3);
    expect(groups[0].rotation).toBe(30);
  });

  it('defaults an unlocked group at the base layer with no rotation when the server omits them', () => {
    const { groups } = annotationsToGroups([
      { id: 'g1', kind: 'group', label: 'Team', position: { x: 0, y: 0 } },
    ]);
    expect(groups[0].locked).toBe(false);
    expect(groups[0].z).toBe(0);
    expect(groups[0].rotation).toBe(0);
  });

  it('carries locked, z and rotation back from the canvas group to the annotation', () => {
    const [ann] = groupsToAnnotations(
      [{ id: 'g1', label: 'Team', position: { x: 0, y: 0 }, locked: true, z: 2, rotation: 45 }],
      {}
    );
    expect(ann.locked).toBe(true);
    expect(ann.z).toBe(2);
    expect(ann.geometry.rotation).toBe(45);
  });

  it('survives the save/restore round trip instead of reverting to defaults', () => {
    const { groups, parentIds } = annotationsToGroups([
      {
        id: 'g1',
        kind: 'group',
        label: 'Team',
        position: { x: 1, y: 2 },
        geometry: { x: 1, y: 2, w: 300, h: 200, rotation: 15 },
        locked: true,
        z: 5,
        textColor: '#FDE047',
      },
    ]);
    const [ann] = groupsToAnnotations(groups, parentIds);
    expect(ann.locked).toBe(true);
    expect(ann.z).toBe(5);
    expect(ann.geometry.rotation).toBe(15);
    expect(ann.textColor).toBe('#FDE047');
  });

  it('keeps the envelope fields through the legacy saved-view metadata leg', () => {
    const metadata = annotationDocumentToLegacyMetadata([
      {
        id: 'g1',
        type: 'group',
        label: 'Team',
        position: { x: 0, y: 0 },
        geometry: { x: 0, y: 0, w: 300, h: 200, rotation: 60 },
        locked: true,
        z: 4,
      },
    ]);
    expect(metadata.groups[0]).toEqual(
      expect.objectContaining({ locked: true, z: 4, rotation: 60 })
    );
    const document = legacyMetadataToAnnotationDocument({
      groups: metadata.groups,
      parentIds: {},
      annotations: [],
    });
    expect(document.annotations[0]).toEqual(expect.objectContaining({ locked: true, z: 4 }));
    expect(document.annotations[0].geometry.rotation).toBe(60);
  });
});

describe('opacity round-trip through the server annotation document', () => {
  it('carries opacity into a note/label/line annotation as style.opacity', () => {
    const [note, label, line] = overlaysToAnnotations([
      { id: 'n1', kind: 'note', position: { x: 0, y: 0 }, text: 'x', opacity: 0.5 },
      { id: 'l1', kind: 'label', position: { x: 0, y: 0 }, text: 'x', opacity: 0.75 },
      { id: 'a1', kind: 'arrow', position: { x: 0, y: 0 }, dx: 160, dy: 0, opacity: 0.3 },
    ]);
    expect(note.style.opacity).toBe(0.5);
    expect(label.style.opacity).toBe(0.75);
    expect(line.style.opacity).toBe(0.3);
  });

  it('carries opacity into a generic (text/shape/icon/vote_dot/image) annotation as style.opacity', () => {
    for (const kind of ['text', 'shape', 'icon', 'vote_dot', 'image']) {
      const [ann] = overlaysToAnnotations([
        { id: `${kind}-1`, kind, position: { x: 0, y: 0 }, opacity: 0.4 },
      ]);
      expect(ann.style.opacity).toBe(0.4);
    }
  });

  it('reads opacity back out of style.opacity for every kind (the inverse leg)', () => {
    const overlays = annotationsToOverlays([
      { id: 'n1', type: 'note', position: { x: 0, y: 0 }, text: 'x', style: { opacity: 0.6 } },
      { id: 'l1', type: 'label', position: { x: 0, y: 0 }, text: 'x', style: { opacity: 0.6 } },
      {
        id: 'a1',
        type: 'line',
        from: { x: 0, y: 0 },
        to: { x: 160, y: 0 },
        style: { opacity: 0.6 },
      },
      { id: 't1', type: 'text', position: { x: 0, y: 0 }, style: { opacity: 0.6 } },
    ]);
    for (const overlay of overlays) {
      expect(overlay.opacity).toBe(0.6);
    }
  });

  it('leaves opacity absent by default, not forced to a value', () => {
    const [note] = overlaysToAnnotations([
      { id: 'n1', kind: 'note', position: { x: 0, y: 0 }, text: 'x' },
    ]);
    expect(note.style.opacity).toBeUndefined();
  });
});

describe('label/line style keys the canvas has no control for', () => {
  const label = {
    id: 'l1',
    type: 'label',
    position: { x: 0, y: 0 },
    text: 'x',
    style: { color: 'red', fontSize: 18, opacity: 0.5, dash: 'dotted', weight: 700 },
  };
  const line = {
    id: 'a1',
    type: 'line',
    from: { x: 0, y: 0 },
    to: { x: 160, y: 0 },
    style: { color: 'red', opacity: 0.5, dash: 'dotted', strokeWidth: 3 },
  };

  it('survive an untouched label/line round trip', () => {
    const [labelBack, lineBack] = overlaysToAnnotations(annotationsToOverlays([label, line]));
    expect(labelBack.style).toEqual(label.style);
    expect(lineBack.style).toEqual(line.style);
  });

  it("keep a line's fontSize, which the line overlay has no field for", () => {
    const withFontSize = { ...line, style: { ...line.style, fontSize: 18 } };
    const [back] = overlaysToAnnotations(annotationsToOverlays([withFontSize]));
    expect(back.style).toEqual(withFontSize.style);
  });

  it('survive a GUI edit of a named style key, which still wins', () => {
    const overlays = annotationsToOverlays([label, line]).map((o) => ({
      ...o,
      color: 'blue',
      opacity: 0.9,
      ...(o.kind === 'label' ? { fontSize: 24 } : {}),
    }));
    const [labelBack, lineBack] = overlaysToAnnotations(overlays);
    expect(labelBack.style).toEqual({ ...label.style, color: 'blue', opacity: 0.9, fontSize: 24 });
    expect(lineBack.style).toEqual({ ...line.style, color: 'blue', opacity: 0.9 });
  });

  it('never override a named key, even one left in extraStyle', () => {
    const [labelBack, lineBack] = overlaysToAnnotations([
      {
        id: 'l1',
        kind: 'label',
        position: { x: 0, y: 0 },
        text: 'x',
        color: 'blue',
        fontSize: 24,
        opacity: 0.9,
        extraStyle: { color: 'stale', fontSize: 99, opacity: 0.1, dash: 'dotted' },
      },
      {
        id: 'a1',
        kind: 'arrow',
        position: { x: 0, y: 0 },
        dx: 160,
        dy: 0,
        color: 'blue',
        opacity: 0.9,
        extraStyle: { color: 'stale', opacity: 0.1, dash: 'dotted' },
      },
    ]);
    expect(labelBack.style).toEqual({ color: 'blue', fontSize: 24, opacity: 0.9, dash: 'dotted' });
    expect(lineBack.style).toEqual({ color: 'blue', opacity: 0.9, dash: 'dotted' });
  });

  it('are not duplicated as the named overlay fields', () => {
    const [labelOverlay, lineOverlay] = annotationsToOverlays([label, line]);
    expect(labelOverlay.extraStyle).toEqual({ dash: 'dotted', weight: 700 });
    expect(lineOverlay.extraStyle).toEqual({ dash: 'dotted', strokeWidth: 3 });
  });

  it('add no extraStyle field when there is nothing beyond the named keys', () => {
    const overlays = annotationsToOverlays([
      { ...label, style: { color: 'red', fontSize: 18, opacity: 0.5 } },
      { ...line, style: { color: 'red', opacity: 0.5 } },
    ]);
    for (const overlay of overlays) {
      expect(Object.prototype.hasOwnProperty.call(overlay, 'extraStyle')).toBe(false);
    }
  });
});

describe('heat-map annotations survive the server <-> overlay round trip', () => {
  it.each([0, 7, 10])('keeps intensity %i and the circle size', (intensity) => {
    const server = {
      id: 'heat-1',
      type: 'heatmap',
      position: { x: 5, y: 6 },
      geometry: { x: 5, y: 6, w: 240, h: 240, rotation: 0 },
      intensity,
      z: 0,
      locked: false,
    };
    const overlays = annotationsToOverlays([server]);
    expect(overlays).toHaveLength(1);
    expect(overlays[0].kind).toBe('heatmap');
    expect(overlays[0].intensity).toBe(intensity);
    const [back] = overlaysToAnnotations(overlays);
    expect(back.type).toBe('heatmap');
    expect(back.intensity).toBe(intensity);
    expect(back.geometry.w).toBe(240);
    expect(back.geometry.h).toBe(240);
  });

  it('reads an out-of-range stored intensity as a clamped whole level', () => {
    const [overlay] = annotationsToOverlays([
      { id: 'heat-2', type: 'heatmap', position: { x: 0, y: 0 }, intensity: 14.2 },
    ]);
    expect(overlay.intensity).toBe(10);
  });

  it('reads a stored string intensity as its whole level', () => {
    const [overlay] = annotationsToOverlays([
      { id: 'heat-3', type: 'heatmap', position: { x: 0, y: 0 }, intensity: '7' },
    ]);
    expect(overlay.intensity).toBe(7);
    const [back] = overlaysToAnnotations([overlay]);
    expect(back.intensity).toBe(7);
  });
});

describe('reference annotations survive the server <-> overlay round trip', () => {
  it.each([
    ['session', '8244-1742-3391-0057'],
    ['url', 'https://example.org/handbook'],
    ['resource', 'resource-method-guide'],
  ])('keeps a %s target and the rest of the payload', (targetKind, target) => {
    const server = {
      id: 'ref-1',
      type: 'reference',
      position: { x: 5, y: 6 },
      geometry: { x: 5, y: 6, w: 240, h: 80, rotation: 0 },
      target_kind: targetKind,
      target,
      label: 'Overview',
      icon: 'flag',
      preview: { title: 'Overview', site: 'example.org' },
      z: 0,
      locked: false,
    };
    const overlays = annotationsToOverlays([server]);
    expect(overlays).toHaveLength(1);
    expect(overlays[0].kind).toBe('reference');
    expect(overlays[0].target_kind).toBe(targetKind);
    expect(overlays[0].target).toBe(target);
    expect(overlays[0].label).toBe('Overview');
    expect(overlays[0].icon).toBe('flag');
    expect(overlays[0].preview).toEqual({ title: 'Overview', site: 'example.org' });

    const [back] = overlaysToAnnotations(overlays);
    expect(back.type).toBe('reference');
    expect(back.target_kind).toBe(targetKind);
    expect(back.target).toBe(target);
    expect(back.label).toBe('Overview');
    expect(back.icon).toBe('flag');
    expect(back.preview).toEqual({ title: 'Overview', site: 'example.org' });
    expect(back.geometry.w).toBe(240);
    expect(back.geometry.h).toBe(80);
  });

  it('keeps a reference with no label, icon or preview', () => {
    const [overlay] = annotationsToOverlays([
      {
        id: 'ref-2',
        type: 'reference',
        position: { x: 0, y: 0 },
        target_kind: 'url',
        target: 'https://example.org',
      },
    ]);
    expect(overlay.label).toBe('');
    expect(overlay.preview).toBeUndefined();
    const [back] = overlaysToAnnotations([overlay]);
    expect(back.target).toBe('https://example.org');
    expect(back.label).toBe('');
  });

  it('carries an unrecognised target kind through verbatim', () => {
    const [overlay] = annotationsToOverlays([
      {
        id: 'ref-3',
        type: 'reference',
        position: { x: 0, y: 0 },
        target_kind: 'graph_node',
        target: 'x',
      },
    ]);
    expect(overlay.target_kind).toBe('graph_node');
    const [back] = overlaysToAnnotations([overlay]);
    expect(back.target_kind).toBe('graph_node');
  });

  it('does not invent a target kind for a reference stored without one', () => {
    const [overlay] = annotationsToOverlays([
      { id: 'ref-4', type: 'reference', position: { x: 0, y: 0 }, target: 'x' },
    ]);
    expect(overlay.target_kind).toBe(null);
    const [back] = overlaysToAnnotations([overlay]);
    expect(back.target_kind).toBe(null);
  });

  it('round-trips a move without touching the payload', () => {
    const [overlay] = annotationsToOverlays([
      {
        id: 'ref-5',
        type: 'reference',
        position: { x: 0, y: 0 },
        geometry: { x: 0, y: 0, w: 220, h: 72, rotation: 0 },
        target_kind: 'url',
        target: 'https://example.org',
        label: 'Handbook',
      },
    ]);
    const moved = { ...overlay, position: { x: 400, y: 500 } };
    const [back] = overlaysToAnnotations([moved]);
    expect(back.position).toEqual({ x: 400, y: 500 });
    expect(back.target).toBe('https://example.org');
    expect(back.label).toBe('Handbook');
    expect(back.geometry.w).toBe(220);
    expect(back.geometry.h).toBe(72);
  });
});
