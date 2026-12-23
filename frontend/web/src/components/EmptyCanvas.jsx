import { useState } from 'react';
import { useI18n } from '../i18n';
import useGraphStore from '../store/graphStore';
import * as api from '../services/api';
import FloatingSearch from './FloatingSearch';
import TemplateThumbnail from './TemplateThumbnail';
import './EmptyCanvas.css';

export default function EmptyCanvas({
  canvasEmpty,
  canWrite,
  llmAvailable,
  commandBoxOnly = false,
  onCreateNode,
  onTeleport,
  onSessions,
  onSelectSession,
  onInsertTemplate,
}) {
  const { t } = useI18n();
  const [sharedSessions, setSharedSessions] = useState(null);
  const [templates, setTemplates] = useState(null);
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState(false);
  const setChatPanelOpen = useGraphStore((state) => state.setChatPanelOpen);

  const showTemplates = async () => {
    setError(false);
    try {
      const result = await api.listTemplates();
      setTemplates(result.templates || []);
    } catch {
      setError(true);
    }
  };
  const showSessions = async () => {
    if (canWrite) {
      onSessions();
      return;
    }
    setError(false);
    try {
      const result = await api.listSessions();
      setSharedSessions(result.sessions || []);
    } catch {
      setError(true);
    }
  };
  const insert = async (template) => {
    setBusy(true);
    setError(false);
    try {
      await onInsertTemplate(template);
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  };

  if (!canvasEmpty) return null;

  return (
    <section className="empty-canvas" aria-labelledby="empty-canvas-title">
      <h1 id="empty-canvas-title">{t('empty_canvas.title')}</h1>
      {!commandBoxOnly && (
        <FloatingSearch
          variant="empty"
          onTeleport={onTeleport}
          onCreateNode={canWrite ? onCreateNode : undefined}
          allowAsk={canWrite}
          placeholder={t(canWrite ? 'empty_canvas.find_create' : 'floating_search.placeholder')}
        />
      )}
      <div className="empty-canvas-actions">
        {canWrite && llmAvailable && (
          <button type="button" onClick={() => setChatPanelOpen(true)}>
            {t('empty_canvas.ask')}
          </button>
        )}
        <button type="button" onClick={showSessions}>
          {t('empty_canvas.sessions')}
        </button>
        {canWrite && (
          <button type="button" onClick={showTemplates}>
            {t('empty_canvas.templates')}
          </button>
        )}
      </div>
      {sharedSessions && (
        <div className="empty-canvas-templates" aria-label={t('empty_canvas.sessions')}>
          {sharedSessions.length === 0 ? (
            <p>{t('empty_canvas.no_sessions')}</p>
          ) : (
            sharedSessions.map((session) => (
              <button type="button" key={session.id} onClick={() => onSelectSession(session.id)}>
                {session.name || session.id}
              </button>
            ))
          )}
        </div>
      )}
      {templates && (
        <div className="empty-canvas-templates" aria-label={t('empty_canvas.templates')}>
          {templates.length === 0 ? (
            <p>{t('empty_canvas.no_templates')}</p>
          ) : (
            templates.map((template) => (
              <button
                type="button"
                key={template.template_id}
                className="empty-canvas-template"
                disabled={busy}
                onClick={() => insert(template)}
              >
                <TemplateThumbnail template={template} />
                <span>{template.name}</span>
              </button>
            ))
          )}
        </div>
      )}
      {error && <p role="alert">{t('empty_canvas.error')}</p>}
    </section>
  );
}
