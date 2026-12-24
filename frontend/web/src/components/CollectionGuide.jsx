import { useId, useState } from 'react';
import { useI18n } from '../i18n';
import { getTypeLabel } from '../commands/appCommands';

// The guide's examples name these node types; each shows only when the
// installation's schema has the type, so no example promises a type it lacks.
const IDEA_NODES = {
  flood: 'Event',
  club: 'Actor',
  sandbags: 'Risk',
};

const QUESTIONS = [
  { key: 'power', types: ['Event', 'Actor'] },
  { key: 'missing', types: ['Risk'] },
  { key: 'pumps', types: ['Actor'] },
  { key: 'score', types: [] },
];

const TABS = ['idea', 'questions', 'preview'];

function TypeChip({ schema, type }) {
  const { language } = useI18n();
  const color = schema.node_types[type].color;
  return (
    <span className="akc-type-chip" data-node-type={type}>
      <span className="akc-type-dot" style={color ? { background: color } : undefined} />
      {getTypeLabel(schema, type, language)}
    </span>
  );
}

function IdeaNode({ schema, id, existing }) {
  const { t } = useI18n();
  const type = IDEA_NODES[id];
  const known = !!schema?.node_types?.[type];
  const color = known ? schema.node_types[type].color : undefined;
  return (
    <div className="akc-idea-node-wrap">
      <div
        className="akc-idea-node"
        style={color ? { borderColor: color } : undefined}
        data-testid={`idea-node-${id}`}
      >
        <span className="akc-idea-node-name">{t(`active_data_collection.idea_node_${id}`)}</span>
        <span className="akc-idea-node-detail">
          {t(`active_data_collection.idea_node_${id}_detail`)}
        </span>
        {known && <TypeChip schema={schema} type={type} />}
      </div>
      {!existing && <span className="akc-tag">{t('active_data_collection.idea_tag')}</span>}
    </div>
  );
}

/**
 * The create view's guide: what a collection gathers, how to think about
 * questions one already has, and a live preview of the start page. Static
 * content; it does not call the assistant.
 */
export default function CollectionGuide({ schema, name, introductionText, senderName }) {
  const { t } = useI18n();
  const baseId = useId();
  const [tab, setTab] = useState('idea');
  const [open, setOpen] = useState(true);
  const hasType = (type) => !!schema?.node_types?.[type];

  return (
    <aside className="akc-guide" aria-label={t('active_data_collection.guide_label')}>
      <button
        type="button"
        className="akc-guide-toggle"
        aria-expanded={open}
        aria-controls={`${baseId}-body`}
        onClick={() => setOpen((v) => !v)}
      >
        {open ? t('active_data_collection.guide_hide') : t('active_data_collection.guide_show')}
      </button>
      <div id={`${baseId}-body`} className={`akc-guide-body${open ? '' : ' is-folded'}`}>
        <div className="akc-guide-tabs" role="tablist">
          {TABS.map((key) => (
            <button
              key={key}
              type="button"
              role="tab"
              id={`${baseId}-tab-${key}`}
              aria-selected={tab === key}
              aria-controls={`${baseId}-panel`}
              className={`akc-guide-tab${tab === key ? ' is-active' : ''}`}
              onClick={() => setTab(key)}
            >
              {t(`active_data_collection.guide_tab_${key}`)}
            </button>
          ))}
        </div>

        <div
          id={`${baseId}-panel`}
          role="tabpanel"
          aria-labelledby={`${baseId}-tab-${tab}`}
          className="akc-guide-panel"
        >
          {tab === 'idea' && (
            <>
              <h3>{t('active_data_collection.idea_title')}</h3>
              <p className="akc-guide-lead">{t('active_data_collection.idea_text')}</p>
              <blockquote className="akc-idea-story">
                {t('active_data_collection.idea_story')}
              </blockquote>
              <div className="akc-idea-graph">
                <IdeaNode schema={schema} id="flood" />
                <div className="akc-idea-edges" aria-hidden="true">
                  <span>{t('active_data_collection.idea_edge_helped')}</span>
                  <span>{t('active_data_collection.idea_edge_worse')}</span>
                </div>
                <div className="akc-idea-row">
                  <IdeaNode schema={schema} id="club" existing />
                  <IdeaNode schema={schema} id="sandbags" />
                </div>
              </div>
              <p className="akc-guide-lead">{t('active_data_collection.idea_caption')}</p>
              <p className="akc-guide-footer">{t('active_data_collection.idea_footer')}</p>
            </>
          )}

          {tab === 'questions' && (
            <>
              <h3>{t('active_data_collection.questions_title')}</h3>
              <p className="akc-guide-lead">{t('active_data_collection.questions_text')}</p>
              <ul className="akc-question-list">
                {QUESTIONS.map(({ key, types }) => {
                  const shown = types.filter(hasType);
                  return (
                    <li key={key} className="akc-question-card" data-testid={`question-${key}`}>
                      <div className="akc-question-head">
                        <strong>{t(`active_data_collection.q_${key}`)}</strong>
                        <span className="akc-question-kind">
                          {t(`active_data_collection.q_${key}_kind`)}
                        </span>
                      </div>
                      <p>{t(`active_data_collection.q_${key}_then`)}</p>
                      {shown.length > 0 && (
                        <div className="akc-question-gather">
                          <span>{t('active_data_collection.questions_gather')}</span>
                          {shown.map((type) => (
                            <TypeChip key={type} schema={schema} type={type} />
                          ))}
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
              <p className="akc-guide-footer">{t('active_data_collection.questions_footer')}</p>
            </>
          )}

          {tab === 'preview' && (
            <>
              <p className="akc-guide-lead">{t('active_data_collection.preview_help')}</p>
              <figure
                className="akc-preview"
                aria-label={t('active_data_collection.preview_label')}
              >
                {senderName && <span className="akc-preview-sender">{senderName}</span>}
                <span className="akc-preview-title">
                  {name.trim() || t('active_data_collection.preview_name_placeholder')}
                </span>
                <span className="akc-preview-intro">
                  {introductionText.trim() || t('active_data_collection.intro_suggestion')}
                </span>
                <span className="akc-preview-start">{t('collect_kiosk.start')}</span>
              </figure>
            </>
          )}
        </div>
      </div>
    </aside>
  );
}
