/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, vi } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import CreateActiveKnowledgeCollectionDialog from './CreateActiveKnowledgeCollectionDialog';
import en from '../i18n/en.json';

const akc = en.active_data_collection;

const mockUseGraphStore = vi.fn();

vi.mock('../store/graphStore', () => ({
  default: (selector) => mockUseGraphStore(selector),
}));

function useSchema(nodeTypes) {
  const state = { schema: { node_types: nodeTypes } };
  mockUseGraphStore.mockImplementation((selector) => selector(state));
}

function chooseType(type) {
  fireEvent.change(screen.getByRole('combobox', { name: akc.gather_add_label }), {
    target: { value: type },
  });
}

function createButton() {
  return screen.getByRole('button', { name: akc.create_and_copy });
}

describe('CreateActiveKnowledgeCollectionDialog', () => {
  it('excludes system types including Skill from the permissions table', () => {
    const state = {
      schema: {
        node_types: {
          Actor: {},
          Skill: {},
          CollectionResponse: {},
          ActiveKnowledgeCollection: {},
        },
      },
    };

    mockUseGraphStore.mockImplementation((selector) => selector(state));

    render(<CreateActiveKnowledgeCollectionDialog onClose={vi.fn()} onSave={vi.fn()} />);

    const table = screen.getByRole('table');
    expect(within(table).getByText('Actor')).toBeDefined();
    expect(screen.queryByText('Skill')).toBeNull();
    expect(screen.queryByText('CollectionResponse')).toBeNull();
    expect(screen.queryByText('ActiveKnowledgeCollection')).toBeNull();
  });

  it('drops excluded types from saved permissions in edit mode', () => {
    const onSave = vi.fn();
    const onClose = vi.fn();
    const state = {
      schema: {
        node_types: {
          Actor: {},
          Skill: {},
          CollectionResponse: {},
          ActiveKnowledgeCollection: {},
        },
      },
    };

    mockUseGraphStore.mockImplementation((selector) => selector(state));

    render(
      <CreateActiveKnowledgeCollectionDialog
        onClose={onClose}
        onSave={onSave}
        initialData={{
          node: {
            id: 'akc-1',
            name: 'Existing collection',
            description: 'Existing description',
            aliases: [],
            metadata: {
              short_name: 'existing-collection',
              introduction_text: 'Intro',
              prompt: 'Prompt',
              node_type_permissions: {
                Actor: { create: true, update: true, delete: false },
                Skill: { create: false, update: false, delete: false },
                CollectionResponse: { create: false, update: false, delete: false },
              },
            },
          },
        }}
      />
    );

    expect(screen.queryByText('Skill')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));

    expect(onSave).toHaveBeenCalledTimes(1);
    expect(onSave.mock.calls[0][0].metadata.node_type_permissions).toEqual({
      Actor: { create: true, update: true, delete: false },
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('defaults link_results to true and saves it (create mode)', () => {
    const onSave = vi.fn();
    const state = { schema: { node_types: { Actor: {} } } };
    mockUseGraphStore.mockImplementation((selector) => selector(state));

    render(<CreateActiveKnowledgeCollectionDialog onClose={vi.fn()} onSave={onSave} />);

    const checkbox = screen.getByRole('checkbox', {
      name: 'Link created and updated nodes to the response',
    });
    expect(checkbox.checked).toBe(true);

    fireEvent.change(screen.getByPlaceholderText("e.g. 'Q1 Partner Feedback'"), {
      target: { value: 'My collection' },
    });
    chooseType('Actor');
    fireEvent.click(createButton());

    expect(onSave).toHaveBeenCalledTimes(1);
    expect(onSave.mock.calls[0][0].metadata.link_results).toBe(true);
  });

  it('reflects link_results=false from initialData and saves the toggled value', () => {
    const onSave = vi.fn();
    const state = { schema: { node_types: { Actor: {} } } };
    mockUseGraphStore.mockImplementation((selector) => selector(state));

    render(
      <CreateActiveKnowledgeCollectionDialog
        onClose={vi.fn()}
        onSave={onSave}
        initialData={{
          node: {
            id: 'akc-1',
            name: 'Existing collection',
            metadata: {
              short_name: 'existing-collection',
              link_results: false,
              node_type_permissions: {},
            },
          },
        }}
      />
    );

    const checkbox = screen.getByRole('checkbox', {
      name: 'Link created and updated nodes to the response',
    });
    expect(checkbox.checked).toBe(false);

    fireEvent.click(checkbox);
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));

    expect(onSave).toHaveBeenCalledTimes(1);
    expect(onSave.mock.calls[0][0].metadata.link_results).toBe(true);
  });

  it('saves an empty tool_allowlist (unrestricted) by default', () => {
    const onSave = vi.fn();
    const state = { schema: { node_types: { Actor: {} } } };
    mockUseGraphStore.mockImplementation((selector) => selector(state));

    render(<CreateActiveKnowledgeCollectionDialog onClose={vi.fn()} onSave={onSave} />);

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'My collection' } });
    chooseType('Actor');
    fireEvent.click(createButton());

    expect(onSave).toHaveBeenCalledTimes(1);
    expect(onSave.mock.calls[0][0].metadata.tool_allowlist).toEqual([]);
  });

  it('saves only the checked tools when restriction is enabled', () => {
    const onSave = vi.fn();
    const state = { schema: { node_types: { Actor: {} } } };
    mockUseGraphStore.mockImplementation((selector) => selector(state));

    render(<CreateActiveKnowledgeCollectionDialog onClose={vi.fn()} onSave={onSave} />);

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'My collection' } });
    chooseType('Actor');

    // Enable restriction — the tool checklist appears (all checked by default)
    fireEvent.click(screen.getByRole('checkbox', { name: /Restrict which tools/ }));
    // Uncheck one tool
    fireEvent.click(screen.getByRole('checkbox', { name: 'Add nodes' }));

    fireEvent.click(createButton());

    const saved = onSave.mock.calls[0][0].metadata.tool_allowlist;
    expect(saved).toContain('search_graph');
    expect(saved).not.toContain('add_nodes');
  });

  it('blocks saving a restricted allowlist with no tools selected', () => {
    const onSave = vi.fn();
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {});
    const state = { schema: { node_types: { Actor: {} } } };
    mockUseGraphStore.mockImplementation((selector) => selector(state));

    render(<CreateActiveKnowledgeCollectionDialog onClose={vi.fn()} onSave={onSave} />);

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'My collection' } });
    chooseType('Actor');
    fireEvent.click(screen.getByRole('checkbox', { name: /Restrict which tools/ }));

    // Uncheck every tool in the Assistant Tools section (the first checkbox in
    // the section is the restrict toggle — leave it on).
    const section = screen.getByText('Assistant Tools').closest('.form-section');
    within(section)
      .getAllByRole('checkbox')
      .slice(1)
      .forEach((cb) => fireEvent.click(cb));

    fireEvent.click(createButton());

    expect(onSave).not.toHaveBeenCalled();
    expect(alertSpy).toHaveBeenCalled();
    alertSpy.mockRestore();
  });

  it('loads an existing tool_allowlist in edit mode', () => {
    const onSave = vi.fn();
    const state = { schema: { node_types: { Actor: {} } } };
    mockUseGraphStore.mockImplementation((selector) => selector(state));

    render(
      <CreateActiveKnowledgeCollectionDialog
        onClose={vi.fn()}
        onSave={onSave}
        initialData={{
          node: {
            id: 'akc-1',
            name: 'Existing',
            metadata: {
              short_name: 'existing',
              tool_allowlist: ['search_graph', 'present_form'],
            },
          },
        }}
      />
    );

    // Restriction is on and reflects the stored selection
    expect(screen.getByRole('checkbox', { name: /Restrict which tools/ }).checked).toBe(true);
    expect(screen.getByRole('checkbox', { name: 'Search the graph' }).checked).toBe(true);
    expect(screen.getByRole('checkbox', { name: 'Add nodes' }).checked).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    expect(onSave.mock.calls[0][0].metadata.tool_allowlist).toEqual([
      'search_graph',
      'present_form',
    ]);
  });

  it('a new collection starts with no type and cannot be saved until one is chosen', () => {
    const onSave = vi.fn();
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {});
    useSchema({ Actor: {}, Risk: {} });

    render(<CreateActiveKnowledgeCollectionDialog onClose={vi.fn()} onSave={onSave} />);
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Storm' } });
    fireEvent.click(createButton());

    expect(onSave).not.toHaveBeenCalled();
    expect(alertSpy).toHaveBeenCalledWith(akc.alert_no_types);
    alertSpy.mockRestore();

    chooseType('Actor');
    fireEvent.click(createButton());
    expect(onSave.mock.calls[0][0].metadata.node_type_permissions).toEqual({
      Actor: { create: true, update: false, delete: false },
      Risk: { create: false, update: false, delete: false },
    });
  });

  it('only a new collection is prefilled with the starting instructions', () => {
    useSchema({ Actor: {} });
    const { unmount } = render(
      <CreateActiveKnowledgeCollectionDialog onClose={vi.fn()} onSave={vi.fn()} />
    );
    expect(screen.getByLabelText(akc.instructions_label).value).toBe(akc.instructions_starter);
    unmount();

    render(
      <CreateActiveKnowledgeCollectionDialog
        onClose={vi.fn()}
        onSave={vi.fn()}
        initialData={{ node: { id: 'akc-1', name: 'Old', metadata: { short_name: 'old' } } }}
      />
    );
    expect(screen.getByLabelText(akc.instructions_label).value).toBe('');
  });

  it('shortcuts only append a sentence to the instructions', () => {
    vi.useFakeTimers();
    const onSave = vi.fn();
    useSchema({ Actor: {} });
    render(<CreateActiveKnowledgeCollectionDialog onClose={vi.fn()} onSave={onSave} />);
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Storm' } });
    chooseType('Actor');
    fireEvent.click(createButton());

    fireEvent.click(screen.getByRole('button', { name: akc.shortcut_tag }));
    fireEvent.click(screen.getByRole('button', { name: akc.shortcut_connect }));
    fireEvent.click(screen.getByRole('button', { name: akc.shortcut_ask }));
    act(() => vi.runAllTimers());
    vi.useRealTimers();
    fireEvent.click(createButton());

    const [before, after] = onSave.mock.calls.map((call) => call[0]);
    expect(after.metadata.prompt).toBe(
      [
        akc.instructions_starter,
        akc.shortcut_tag_text,
        akc.shortcut_connect_text,
        akc.shortcut_ask_text,
      ]
        .map((part) => part.trim())
        .join('\n\n')
    );
    expect({ ...after, metadata: { ...after.metadata, prompt: '' } }).toEqual({
      ...before,
      metadata: { ...before.metadata, prompt: '' },
    });
  });

  it('editing an existing collection shows and saves back exactly what is stored', () => {
    const onSave = vi.fn();
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {});
    useSchema({ Actor: {}, Risk: {} });
    const metadata = {
      short_name: 'old',
      introduction_text: 'Welcome',
      prompt: 'Stored prompt',
      link_results: true,
      node_type_permissions: { Actor: { create: false, update: true, delete: true } },
      tool_allowlist: [],
    };

    render(
      <CreateActiveKnowledgeCollectionDialog
        onClose={vi.fn()}
        onSave={onSave}
        initialData={{ node: { id: 'akc-1', name: 'Old', metadata } }}
      />
    );

    expect(screen.getByLabelText(akc.instructions_label).value).toBe('Stored prompt');
    expect(screen.getByLabelText(akc.intro_text_label).value).toBe('Welcome');
    expect(screen.getByRole('checkbox', { name: `Risk: ${akc.col_can_add}` }).checked).toBe(false);
    expect(screen.getByRole('checkbox', { name: `Actor: ${akc.col_can_delete}` }).checked).toBe(
      true
    );

    fireEvent.click(screen.getByRole('button', { name: akc.save_changes }));

    expect(alertSpy).not.toHaveBeenCalled();
    alertSpy.mockRestore();
    expect(onSave.mock.calls[0][0].metadata).toEqual(metadata);
  });

  it('keeps every earlier setting reachable under the folded sections', () => {
    useSchema({ Actor: {} });
    render(<CreateActiveKnowledgeCollectionDialog onClose={vi.fn()} onSave={vi.fn()} />);

    for (const label of [
      akc.description_label,
      akc.aliases_label,
      akc.intro_text_label,
      new RegExp(akc.short_name_label),
    ]) {
      expect(screen.getByLabelText(label)).toBeDefined();
    }
    for (const op of [akc.col_can_add, akc.col_can_update, akc.col_can_delete]) {
      expect(screen.getByRole('checkbox', { name: `Actor: ${op}` })).toBeDefined();
    }
    expect(screen.getByRole('checkbox', { name: akc.link_results_label })).toBeDefined();
    expect(screen.getByRole('checkbox', { name: akc.restrict_tools_label })).toBeDefined();
    expect(screen.getByTitle(akc.copy_kiosk_title)).toBeDefined();
    expect(screen.getByTitle(akc.copy_full_title)).toBeDefined();
  });

  it('shares kiosk and full-app links below the path root', () => {
    window.history.replaceState({}, '', '/g/abc/web/');
    useSchema({ Actor: {} });
    render(<CreateActiveKnowledgeCollectionDialog onClose={vi.fn()} onSave={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(new RegExp(akc.short_name_label)), {
      target: { value: 'survey' },
    });
    window.history.replaceState({}, '', '/');

    const root = `${window.location.origin}/g/abc`;
    expect(screen.getByText(`${root}/collect/survey`)).toBeDefined();
    expect(screen.getByText(`${root}/web/?akc=survey`)).toBeDefined();
  });

  it('the guide shows only node types the schema has', () => {
    useSchema({ Actor: { color: '#3B82F6' } });
    render(<CreateActiveKnowledgeCollectionDialog onClose={vi.fn()} onSave={vi.fn()} />);

    const flood = screen.getByTestId('idea-node-flood');
    expect(flood.querySelector('[data-node-type]')).toBeNull();
    expect(
      screen.getByTestId('idea-node-club').querySelector('[data-node-type]').dataset.nodeType
    ).toBe('Actor');

    fireEvent.click(screen.getByRole('tab', { name: akc.guide_tab_questions }));
    const types = (key) =>
      [...screen.getByTestId(`question-${key}`).querySelectorAll('[data-node-type]')].map(
        (el) => el.dataset.nodeType
      );
    expect(types('power')).toEqual(['Actor']);
    expect(types('missing')).toEqual([]);
    expect(within(screen.getByTestId('question-missing')).queryByText(akc.questions_gather)).toBe(
      null
    );
  });

  it('the start page preview follows the name and introduction as they are typed', () => {
    useSchema({ Actor: {} });
    render(<CreateActiveKnowledgeCollectionDialog onClose={vi.fn()} onSave={vi.fn()} />);
    fireEvent.click(screen.getByRole('tab', { name: akc.guide_tab_preview }));
    const preview = screen.getByRole('figure', { name: akc.preview_label });

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Storm experiences' } });
    fireEvent.change(screen.getByLabelText(akc.intro_text_label), {
      target: { value: 'Tell us about the storm.' },
    });

    expect(within(preview).getByText('Storm experiences')).toBeDefined();
    expect(within(preview).getByText('Tell us about the storm.')).toBeDefined();
  });
});
