import { useState } from 'react';
import { useCreateVersion, useDocuments, useRevertVersion, useSaveDocument, useVersions } from '../../api/hooks';
import type { PlanDoc } from '../../api/types';
import { Empty, ErrorNote } from '../../components/ui';
import { relativeTime } from '../../lib/format';

const LABELS: Record<string, string> = { brief: 'Creative brief', outline: 'Outline', metadata: 'YouTube metadata', audio_plan: 'Audio plan' };

export default function PlanPanel({ projectId }: { projectId: string }) {
  const { data: docs } = useDocuments(projectId);
  const brief = docs?.find((d) => d.kind === 'brief');
  const outline = docs?.find((d) => d.kind === 'outline');
  return (
    <div className="grid-2 align-start">
      <div className="stack-lg">
        {brief ? <BriefEditor projectId={projectId} doc={brief} /> : <Empty title="No plan yet"><p>The creative brief and outline appear after planning starts.</p></Empty>}
        {outline && (
          <section className="panel">
            <h2 className="panel-title">{LABELS.outline}</h2>
            <ol className="outline">
              {(outline.content.chapters as { id: string; title: string; summary: string; target_duration_s: number }[] | undefined)?.map((c) => (
                <li key={c.id}><strong>{c.title}</strong> <span className="muted small">~{Math.round(c.target_duration_s)}s</span><p className="small">{c.summary}</p></li>
              ))}
            </ol>
            <p className="small muted">Music moods: {(outline.content.music_moods as string[] | undefined)?.join(' → ')}</p>
          </section>
        )}
      </div>
      <Versions projectId={projectId} />
    </div>
  );
}

function BriefEditor({ projectId, doc }: { projectId: string; doc: PlanDoc }) {
  const save = useSaveDocument(projectId);
  const [content, setContent] = useState<Record<string, unknown>>(doc.content);
  const dirty = JSON.stringify(content) !== JSON.stringify(doc.content);
  return (
    <section className="panel">
      <div className="row-between">
        <h2 className="panel-title">{LABELS.brief}</h2>
        <span className="small muted">rev {doc.revision}{doc.edited_by_user ? ' · edited' : ''} · {doc.provider}/{doc.model}</span>
      </div>
      <div className="stack">
        {Object.entries(content).map(([k, v]) => (
          <label key={k} className="field">
            <span className="field-label">{k.replaceAll('_', ' ')}</span>
            {Array.isArray(v) ? (
              <textarea rows={Math.min(6, v.length + 1)} value={v.join('\n')} onChange={(e) => setContent({ ...content, [k]: e.target.value.split('\n') })} />
            ) : (
              <textarea rows={String(v).length > 90 ? 3 : 1} value={String(v ?? '')} onChange={(e) => setContent({ ...content, [k]: e.target.value })} />
            )}
          </label>
        ))}
      </div>
      <p className="small muted">An edited brief is kept when planning re-runs (for example when extending the video).</p>
      <ErrorNote error={save.error} />
      <button className="btn btn-primary" disabled={!dirty || save.isPending} onClick={() => save.mutate({ kind: 'brief', content })}>Save brief</button>
    </section>
  );
}

function Versions({ projectId }: { projectId: string }) {
  const { data: versions } = useVersions(projectId);
  const create = useCreateVersion(projectId);
  const revert = useRevertVersion(projectId);
  const [label, setLabel] = useState('');
  return (
    <section className="panel">
      <h2 className="panel-title">Versions</h2>
      <p className="small muted">Snapshots record the selected take of every shot and every script line. Reverting never deletes media.</p>
      <form className="row gap-sm" onSubmit={(e) => { e.preventDefault(); create.mutate(label, { onSuccess: () => setLabel('') }); }}>
        <input className="grow" placeholder="Label, e.g. “Approved cut”" value={label} onChange={(e) => setLabel(e.target.value)} aria-label="Version label" />
        <button className="btn">Save version</button>
      </form>
      <ul className="version-list">
        {versions?.map((v) => (
          <li key={v.id}>
            <span><strong>v{v.number}</strong> {v.label} <span className="muted small">{relativeTime(v.created_at)}</span></span>
            <button className="btn btn-sm btn-ghost" onClick={() => { if (confirm(`Revert to v${v.number}? The current state is saved first.`)) revert.mutate(v.number); }}>Revert</button>
          </li>
        ))}
        {versions?.length === 0 && <li className="muted small">No versions saved.</li>}
      </ul>
      <ErrorNote error={create.error || revert.error} />
    </section>
  );
}
