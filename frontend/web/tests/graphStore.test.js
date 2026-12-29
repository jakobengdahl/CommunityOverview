// covers: frontend/web/src/store/graphStore.js
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import useGraphStore, { AI_ASSISTANT_COLLAPSED_STORAGE_KEY } from '../src/store/graphStore';

describe('graphStore', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
    // Reset store to initial state
    useGraphStore.setState({
      nodes: [],
      edges: [],
      schema: null,
      presentation: null,
      highlightedNodeIds: [],
      hiddenNodeIds: [],
      selectedNodeId: null,
      editingNode: null,
      clearGroupsFlag: false,
      searchQuery: '',
      searchResults: null,
      federationDepth: 1,
      stats: null,
      isLoading: false,
      configLoaded: false,
      error: null,
    });
  });

  it('stores special node and type identifiers as own properties', () => {
    useGraphStore.setState({ shapeOverrides: {}, typeShapes: {}, typeShapeClearNodes: {} });
    const selection = { builtin: true };
    useGraphStore.getState().setNodeShape('__proto__', selection);
    let state = useGraphStore.getState();
    expect(Object.hasOwn(state.shapeOverrides, '__proto__')).toBe(true);
    expect(JSON.parse(JSON.stringify(state.shapeOverrides))).toEqual({ ['__proto__']: selection });
    useGraphStore.getState().setTypeShape('__proto__', selection, '__proto__');
    state = useGraphStore.getState();
    expect(Object.hasOwn(state.typeShapes, '__proto__')).toBe(true);
    expect(state.typeShapes.__proto__).toEqual(selection);
    expect(Object.hasOwn(state.shapeOverrides, '__proto__')).toBe(false);
    expect(state.typeShapeClearNodes.__proto__).toEqual(['__proto__']);
    useGraphStore.getState().setTypeShape('__proto__', null);
    expect(Object.hasOwn(useGraphStore.getState().typeShapes, '__proto__')).toBe(false);
  });

  it('consumes only the clear intent captured by a completed sync', () => {
    useGraphStore.setState({ shapeOverrides: {}, typeShapes: {}, typeShapeClearNodes: {} });
    useGraphStore.getState().setTypeShape('Thing', null, 'a');
    const snapshot = useGraphStore.getState().typeShapeClearNodes;
    useGraphStore.getState().setTypeShape('Thing', null, 'b');
    useGraphStore.getState().consumeTypeShapeClearNodes(snapshot);
    expect(useGraphStore.getState().typeShapeClearNodes.Thing).toEqual(['a', 'b']);
    useGraphStore
      .getState()
      .consumeTypeShapeClearNodes(useGraphStore.getState().typeShapeClearNodes);
    expect(useGraphStore.getState().typeShapeClearNodes).toEqual({});
  });

  describe('AI assistant collapsed preference', () => {
    it('uses the configured default when no browser preference exists', () => {
      useGraphStore.getState().setConfig({}, { ui: { ai_assistant: { default_collapsed: true } } });
      expect(useGraphStore.getState().chatPanelOpen).toBe(false);
    });

    it('stays expanded when configuration is absent', () => {
      useGraphStore.getState().setConfig({}, {});
      expect(useGraphStore.getState().chatPanelOpen).toBe(true);
    });

    it('gives a valid browser preference precedence over configuration', () => {
      localStorage.setItem(AI_ASSISTANT_COLLAPSED_STORAGE_KEY, 'false');
      useGraphStore.getState().setConfig({}, { ui: { ai_assistant: { default_collapsed: true } } });
      expect(useGraphStore.getState().chatPanelOpen).toBe(true);
    });

    it('persists explicit expand and collapse choices', () => {
      useGraphStore.setState({ chatPanelOpen: true });
      useGraphStore.getState().toggleChatPanel();
      expect(localStorage.getItem(AI_ASSISTANT_COLLAPSED_STORAGE_KEY)).toBe('true');

      useGraphStore.getState().setChatPanelOpen(true);
      expect(localStorage.getItem(AI_ASSISTANT_COLLAPSED_STORAGE_KEY)).toBe('false');
    });

    it('does not persist guide-driven transient changes', () => {
      useGraphStore.setState({ chatPanelOpen: true });
      useGraphStore.getState().setChatPanelOpenTransient(false);
      useGraphStore.getState().toggleChatPanelTransient();
      expect(localStorage.getItem(AI_ASSISTANT_COLLAPSED_STORAGE_KEY)).toBeNull();
    });

    it('ignores malformed stored values', () => {
      localStorage.setItem(AI_ASSISTANT_COLLAPSED_STORAGE_KEY, '{broken');
      useGraphStore.getState().setConfig({}, { ui: { ai_assistant: { default_collapsed: true } } });
      expect(useGraphStore.getState().chatPanelOpen).toBe(false);
    });

    it('continues when localStorage reads and writes throw', () => {
      vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
        throw new Error('disabled');
      });
      vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
        throw new Error('disabled');
      });

      useGraphStore.getState().setConfig({}, { ui: { ai_assistant: { default_collapsed: true } } });
      expect(useGraphStore.getState().chatPanelOpen).toBe(false);
      expect(() => useGraphStore.getState().toggleChatPanel()).not.toThrow();
      expect(useGraphStore.getState().chatPanelOpen).toBe(true);
    });
  });

  describe('Schema and Presentation', () => {
    it('initializes with null schema and presentation', () => {
      const { schema, presentation, configLoaded } = useGraphStore.getState();

      expect(schema).toBeNull();
      expect(presentation).toBeNull();
      expect(configLoaded).toBe(false);
    });

    it('sets schema correctly', () => {
      const testSchema = {
        node_types: {
          Actor: { fields: ['name'], color: '#3B82F6', static: false },
          Initiative: { fields: ['name'], color: '#10B981', static: false },
        },
        relationship_types: {
          BELONGS_TO: { description: 'Belongs to' },
        },
      };

      useGraphStore.getState().setSchema(testSchema);

      const { schema } = useGraphStore.getState();
      expect(schema).toEqual(testSchema);
    });

    it('sets presentation and updates welcome message', () => {
      const testPresentation = {
        title: 'Test Graph',
        introduction: 'Welcome to the test graph!',
        colors: { Actor: '#FF0000' },
        prompt_prefix: 'Test prefix',
        prompt_suffix: 'Test suffix',
        default_language: 'en',
        language_policy: {
          mode: 'required',
          primary_language: 'en',
          allowed_languages: ['en'],
          description_en: 'Graph content must be written in English.',
          description_sv: 'Grafens innehåll ska skrivas på engelska.',
        },
      };

      useGraphStore.getState().setPresentation(testPresentation);

      const { presentation, configLoaded, chatMessages } = useGraphStore.getState();

      expect(presentation).toEqual(testPresentation);
      expect(configLoaded).toBe(true);
      // Welcome message should contain introduction and language policy guidance
      expect(chatMessages[0].content).toContain('Welcome to the test graph!');
      expect(chatMessages[0].content).toContain('Graph content must be written in English.');
    });

    it('welcomes by the configured product name, and by the default title without one', () => {
      const t = vi.fn((key) => (key === 'welcome.examples' ? [] : key));
      useGraphStore.getState().setConfig({}, { branding: { name: 'Coastal Atlas' } }, t);
      expect(t).toHaveBeenCalledWith('welcome.title_named', { name: 'Coastal Atlas' });

      t.mockClear();
      useGraphStore.getState().setConfig({}, {}, t);
      expect(t).toHaveBeenCalledWith('welcome.title');
      expect(t).not.toHaveBeenCalledWith('welcome.title_named', expect.anything());
    });

    it('sets both config at once with setConfig', () => {
      const testSchema = {
        node_types: { Actor: { fields: ['name'], color: '#3B82F6', static: false } },
        relationship_types: {},
      };
      const testPresentation = {
        title: 'Test',
        introduction: 'Test intro',
        colors: {},
        prompt_prefix: '',
        prompt_suffix: '',
        default_language: 'sv',
      };

      useGraphStore.getState().setConfig(testSchema, testPresentation);

      const { schema, presentation, configLoaded } = useGraphStore.getState();

      expect(schema).toEqual(testSchema);
      expect(presentation).toEqual(testPresentation);
      expect(configLoaded).toBe(true);
    });
  });

  describe('getNodeColor', () => {
    it('returns color from presentation if available', () => {
      useGraphStore.setState({
        presentation: {
          colors: { Actor: '#FF0000' },
        },
        schema: {
          node_types: {
            Actor: { color: '#3B82F6' },
          },
        },
      });

      const color = useGraphStore.getState().getNodeColor('Actor');
      expect(color).toBe('#FF0000');
    });

    it('falls back to schema color if not in presentation', () => {
      useGraphStore.setState({
        presentation: {
          colors: {},
        },
        schema: {
          node_types: {
            Actor: { color: '#3B82F6' },
          },
        },
      });

      const color = useGraphStore.getState().getNodeColor('Actor');
      expect(color).toBe('#3B82F6');
    });

    it('returns default color for unknown types', () => {
      useGraphStore.setState({
        presentation: { colors: {} },
        schema: { node_types: {} },
      });

      const color = useGraphStore.getState().getNodeColor('UnknownType');
      expect(color).toBe('#9CA3AF');
    });

    it('treats Object prototype member names as uncolored node types', () => {
      useGraphStore.setState({
        presentation: { colors: {} },
        schema: { node_types: {} },
      });

      for (const nodeType of ['toString', 'constructor', 'hasOwnProperty', '__proto__']) {
        expect(useGraphStore.getState().getNodeColor(nodeType)).toBe('#9CA3AF');
      }
    });

    it('still resolves a node type that a profile genuinely names after a prototype member', () => {
      useGraphStore.setState({
        presentation: { colors: {} },
        schema: { node_types: { toString: { color: '#123456' } } },
      });

      expect(useGraphStore.getState().getNodeColor('toString')).toBe('#123456');
    });
  });

  describe('getNodeTypes', () => {
    it('returns empty array when schema not loaded', () => {
      const nodeTypes = useGraphStore.getState().getNodeTypes();
      expect(nodeTypes).toEqual([]);
    });

    it('returns array of node types from schema', () => {
      useGraphStore.setState({
        schema: {
          node_types: {
            Actor: { fields: ['name'], description: 'Actors', color: '#3B82F6', static: false },
            Initiative: {
              fields: ['name', 'summary'],
              description: 'Initiatives',
              color: '#10B981',
              static: false,
            },
          },
        },
      });

      const nodeTypes = useGraphStore.getState().getNodeTypes();

      expect(nodeTypes).toHaveLength(2);
      expect(nodeTypes[0]).toMatchObject({
        type: 'Actor',
        description: 'Actors',
        color: '#3B82F6',
      });
    });
  });

  describe('getRelationshipTypes', () => {
    it('returns empty array when schema not loaded', () => {
      const relTypes = useGraphStore.getState().getRelationshipTypes();
      expect(relTypes).toEqual([]);
    });

    it('returns array of relationship types from schema', () => {
      useGraphStore.setState({
        schema: {
          relationship_types: {
            BELONGS_TO: { description: 'Belongs to' },
            IMPLEMENTS: { description: 'Implements' },
          },
        },
      });

      const relTypes = useGraphStore.getState().getRelationshipTypes();

      expect(relTypes).toHaveLength(2);
      expect(relTypes.map((r) => r.type)).toContain('BELONGS_TO');
      expect(relTypes.map((r) => r.type)).toContain('IMPLEMENTS');
    });

    it('filters relationship types by directed source and target applicability', () => {
      useGraphStore.setState({
        schema: {
          relationship_types: {
            RELATES_TO: { description: 'Global' },
            IMPLEMENTS: {
              description: 'Directed',
              source_types: ['Initiative'],
              target_types: ['Legislation'],
            },
            TAGS: {
              description: 'Wildcard source',
              source_types: ['*'],
              target_types: ['Theme'],
            },
          },
        },
      });

      const relTypes = useGraphStore
        .getState()
        .getRelationshipTypesForNodes('Initiative', 'Legislation');

      expect(relTypes.map((r) => r.type)).toEqual(['RELATES_TO', 'IMPLEMENTS']);
      expect(
        useGraphStore
          .getState()
          .isRelationshipTypeApplicable('IMPLEMENTS', 'Legislation', 'Initiative')
      ).toBe(false);
      expect(useGraphStore.getState().isRelationshipTypeApplicable('TAGS', 'Actor', 'Theme')).toBe(
        true
      );
    });
  });

  describe('edge actions', () => {
    it('removes an edge by id', () => {
      useGraphStore.setState({
        edges: [
          { id: 'edge-1', source: 'a', target: 'b', type: 'RELATES_TO' },
          { id: 'edge-2', source: 'b', target: 'c', type: 'RELATES_TO' },
        ],
      });

      useGraphStore.getState().removeEdge('edge-1');

      expect(useGraphStore.getState().edges).toEqual([
        { id: 'edge-2', source: 'b', target: 'c', type: 'RELATES_TO' },
      ]);
    });
  });

  describe('getNodeTypeConfig', () => {
    it('returns null when schema not loaded', () => {
      const config = useGraphStore.getState().getNodeTypeConfig('Actor');
      expect(config).toBeNull();
    });

    it('returns null for unknown type', () => {
      useGraphStore.setState({
        schema: {
          node_types: { Actor: { fields: ['name'] } },
        },
      });

      const config = useGraphStore.getState().getNodeTypeConfig('Unknown');
      expect(config).toBeNull();
    });

    it('returns null for Object prototype member names', () => {
      useGraphStore.setState({
        schema: { node_types: { Actor: { fields: ['name'] } } },
      });

      for (const nodeType of ['toString', 'constructor', 'hasOwnProperty', '__proto__']) {
        expect(useGraphStore.getState().getNodeTypeConfig(nodeType)).toBeNull();
      }
    });

    it('returns config for known type', () => {
      useGraphStore.setState({
        schema: {
          node_types: {
            Actor: {
              fields: ['name', 'description'],
              description: 'Actors',
              color: '#3B82F6',
              static: false,
            },
          },
        },
      });

      const config = useGraphStore.getState().getNodeTypeConfig('Actor');
      expect(config).toMatchObject({
        fields: ['name', 'description'],
        description: 'Actors',
        color: '#3B82F6',
      });
    });
  });

  describe('clearChatMessages', () => {
    it('resets to welcome message with presentation intro', () => {
      useGraphStore.setState({
        presentation: {
          introduction: 'Custom welcome!',
        },
        chatMessages: [
          { id: 1, role: 'user', content: 'Hello' },
          { id: 2, role: 'assistant', content: 'Hi' },
        ],
      });

      useGraphStore.getState().clearChatMessages();

      const { chatMessages } = useGraphStore.getState();
      expect(chatMessages).toHaveLength(1);
      expect(chatMessages[0].id).toBe('welcome');
      expect(chatMessages[0].content).toContain('Custom welcome!');
    });
  });

  describe('LLM availability', () => {
    it('initializes llmAvailable as null', () => {
      useGraphStore.setState({ llmAvailable: null });
      expect(useGraphStore.getState().llmAvailable).toBeNull();
    });

    it('setLlmAvailable sets llmAvailable to true', () => {
      useGraphStore.getState().setLlmAvailable(true);
      expect(useGraphStore.getState().llmAvailable).toBe(true);
    });

    it('setLlmAvailable sets llmAvailable to false', () => {
      useGraphStore.getState().setLlmAvailable(false);
      expect(useGraphStore.getState().llmAvailable).toBe(false);
    });
  });

  describe('Federation depth persistence', () => {
    it('persists federation depth to localStorage when updated', () => {
      const setItemSpy = vi.spyOn(window.localStorage.__proto__, 'setItem');

      useGraphStore.getState().setFederationDepth(3);

      expect(useGraphStore.getState().federationDepth).toBe(3);
      expect(setItemSpy).toHaveBeenCalledWith('federation_depth', '3');

      setItemSpy.mockRestore();
    });

    it('ignores invalid federation depth values', () => {
      useGraphStore.setState({ federationDepth: 2 });

      useGraphStore.getState().setFederationDepth(0);
      expect(useGraphStore.getState().federationDepth).toBe(2);

      useGraphStore.getState().setFederationDepth('abc');
      expect(useGraphStore.getState().federationDepth).toBe(2);
    });
  });

  describe('Chat panel default/collapsed persistence', () => {
    const CHAT_PANEL_KEY = 'chat_panel_open';

    afterEach(() => {
      window.localStorage.removeItem(CHAT_PANEL_KEY);
    });

    it('applies the configured application default when no explicit choice was made', () => {
      window.localStorage.removeItem(CHAT_PANEL_KEY);
      useGraphStore
        .getState()
        .setConfig(
          { node_types: {}, relationship_types: {} },
          { introduction: 'Hi', default_chat_collapsed: true },
          (k) => k,
          'en'
        );

      expect(useGraphStore.getState().chatPanelOpen).toBe(false);
    });

    it('applies an open default when the config omits default_chat_collapsed', () => {
      window.localStorage.removeItem(CHAT_PANEL_KEY);
      useGraphStore
        .getState()
        .setConfig(
          { node_types: {}, relationship_types: {} },
          { introduction: 'Hi' },
          (k) => k,
          'en'
        );

      expect(useGraphStore.getState().chatPanelOpen).toBe(true);
    });

    it('an explicit user choice persists to localStorage and survives a later setConfig call', () => {
      const setItemSpy = vi.spyOn(window.localStorage.__proto__, 'setItem');
      useGraphStore.setState({ chatPanelOpen: true });

      useGraphStore.getState().toggleChatPanel();

      expect(useGraphStore.getState().chatPanelOpen).toBe(false);
      expect(setItemSpy).toHaveBeenCalledWith(CHAT_PANEL_KEY, 'false');
      setItemSpy.mockRestore();

      // A later config load (e.g. a reload) must not override the explicit choice,
      // even when the application default disagrees with it.
      useGraphStore
        .getState()
        .setConfig(
          { node_types: {}, relationship_types: {} },
          { introduction: 'Hi', default_chat_collapsed: false },
          (k) => k,
          'en'
        );
      expect(useGraphStore.getState().chatPanelOpen).toBe(false);
    });

    it('transient chat-panel staging does not persist a preference', () => {
      window.localStorage.removeItem(CHAT_PANEL_KEY);
      const setItemSpy = vi.spyOn(window.localStorage.__proto__, 'setItem');

      useGraphStore.getState().setChatPanelOpenTransient(false);

      expect(useGraphStore.getState().chatPanelOpen).toBe(false);
      expect(setItemSpy).not.toHaveBeenCalledWith(CHAT_PANEL_KEY, expect.anything());
      setItemSpy.mockRestore();

      // Because nothing was persisted, the next config load still applies the
      // application default rather than "honoring" the guide's staged state.
      useGraphStore
        .getState()
        .setConfig(
          { node_types: {}, relationship_types: {} },
          { introduction: 'Hi', default_chat_collapsed: false },
          (k) => k,
          'en'
        );
      expect(useGraphStore.getState().chatPanelOpen).toBe(true);
    });

    it('resetChatPanelToDefault clears the stored choice and re-applies the application default', () => {
      useGraphStore.setState({
        presentation: { default_chat_collapsed: true },
      });
      useGraphStore.getState().toggleChatPanel(); // make an explicit (open) choice
      window.localStorage.setItem(CHAT_PANEL_KEY, 'true');
      useGraphStore.setState({ chatPanelOpen: true });

      useGraphStore.getState().resetChatPanelToDefault();

      expect(window.localStorage.getItem(CHAT_PANEL_KEY)).toBeNull();
      expect(useGraphStore.getState().chatPanelOpen).toBe(false);
    });
  });
});
