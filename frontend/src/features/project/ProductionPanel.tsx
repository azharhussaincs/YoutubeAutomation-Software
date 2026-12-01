import { useState } from 'react';
import {
  useAddPrompt, useDeletePrompt, useEditPrompt, useEstimate, useJobs, useProgress, usePrompts, useReorderPrompts,
  useRetryJob,
} from '../../api/hooks';
import type { JobEvent, Project } from '../../api/types';
import { ErrorNote, ProgressBar, StatusBadge } from '../../components/ui';
import { STAGE_LABELS, formatDuration } from '../../lib/format';

export default function ProductionPanel({ project, feed }: { project: Project; feed: JobEvent[] }) {
  const { data: progress } = useProgress(project.id);
  const { data: jobs } = useJobs(project.id);
  const { data: estimate } = useEstimate(project.id);
  const retry = useRetryJob(project.id);
  const failed = jobs?.filter((j) => j.status === 'failed') ?? [];
  const running = jobs?.filter((j) => j.status === 'running' || j.status === 'retrying') ?? [];

  return (
    <div className="production">
      <section className="panel">
        <div className="row-between">
          <h2 className="panel-title">Production pipeline</h2>
          {progress && <span className="big-pct">{Math.round(progress.overall * 100)}%</span>}
        </div>
        {progress && progress.stages.length > 0 ? (
          <ol className="pipeline">
            {progress.stages.map((s) => (
              <li key={s.stage} className={`stage stage-${s.status}`}>
                <span className="stage-dot" aria-hidden>{s.status === 'completed' ? '✓' : s.status === 'failed' ? '!' : ''}</span>
                <div className="stage-body">
                  <div className="row-between">
                    <strong>{STAGE_LABELS[s.stage] ?? s.stage}</strong>
                    <span className="small muted">
                      {s.completed}/{s.total}
                      {s.running > 0 && ` · ${s.running} running`}
                      {s.failed > 0 && ` · ${s.failed} failed`}
                    </span>
                  </div>
                  <ProgressBar value={s.progress} label={STAGE_LABELS[s.stage] ?? s.stage} tone={s.status} />
                </div>
              </li>
            ))}
          </ol>
        ) : (
          <p className="muted">Nothing has been generated yet. Press <strong>Generate</strong> to plan and produce the video.</p>
        )}
      </section>

      {failed.length > 0 && (
        <section className="panel panel-danger">
          <h2 className="panel-title">Needs attention</h2>
          <p className="small muted">Completed work is kept. Retrying resumes from the failed step only.</p>
          <ul className="job-list">
            {failed.map((j) => (
              <li key={j.id}>
                <div>
                  <strong>{j.label}</strong> <span className="muted small">{j.kind} · attempt {j.attempts}/{j.max_attempts}</span>
                  <pre className="job-error">{j.error}</pre>
                </div>
                <button className="btn" disabled={retry.isPending} onClick={() => retry.mutate(j.id)}>Retry</button>
              </li>
            ))}
          </ul>
          <ErrorNote error={retry.error} />
        </section>
      )}

      <div className="grid-2">
        <section className="panel">
          <h2 className="panel-title">Now running</h2>
          {running.length === 0 && <p className="muted small">Idle.</p>}
          <ul className="job-list compact">
            {running.map((j) => (
              <li key={j.id}>
                <span>{j.label}</span>
                <span className="row gap-sm"><ProgressBar value={j.progress} label={j.label} /><StatusBadge status={j.status} /></span>
              </li>
            ))}
          </ul>
          <h3 className="sub-title">Activity</h3>
          <ul className="feed" aria-live="polite">
            {feed.slice(0, 14).map((e) => (
              <li key={e.id}>
                <span className={`feed-dot ev-${e.event}`} aria-hidden />
                <span className="feed-text"><strong>{e.label}</strong> {e.event}{e.message && e.event !== 'queued' ? ` — ${e.message}` : ''}</span>
              </li>
            ))}
            {feed.length === 0 && <li className="muted small">Live events appear here.</li>}
          </ul>
        </section>
        <section className="panel">
          <h2 className="panel-title">Estimate</h2>
          {estimate && (
            <dl className="stats">
              <div><dt>Duration</dt><dd>{formatDuration(estimate.duration_s)}</dd></div>
              <div><dt>Chapters</dt><dd>~{estimate.chapters}</dd></div>
              <div><dt>Scenes</dt><dd>~{estimate.scenes}</dd></div>
              <div><dt>Shots</dt><dd>~{estimate.shots}</dd></div>
              <div><dt>Narration</dt><dd>~{estimate.narration_words.toLocaleString()} words</dd></div>
              <div>
                <dt>Provider cost</dt>
                <dd>
                  {estimate.cost_usd.total_known == null ? 'Unknown' : `$${estimate.cost_usd.total_known.toFixed(2)}`}
                  {!estimate.cost_usd.complete && <span className="small muted"> (some providers publish no pricing)</span>}
                </dd>
              </div>
            </dl>
          )}
          <p className="small muted">Providers: {estimate && Object.entries(estimate.providers).map(([k, v]) => `${k}=${v}`).join(', ')}</p>
        </section>
      </div>
      <PromptsPanel projectId={project.id} />
    </div>
  );
}

function PromptsPanel({ projectId }: { projectId: string }) {
  const { data: prompts } = usePrompts(projectId);
  const add = useAddPrompt(projectId);
  const edit = useEditPrompt(projectId);
  const del = useDeletePrompt(projectId);
  const reorder = useReorderPrompts(projectId);
  const [draft, setDraft] = useState('');
  const [editing, setEditing] = useState<string | null>(null);
  const [editText, setEditText] = useState('');

  const move = (i: number, dir: -1 | 1) => {
    if (!prompts) return;
    const ids = prompts.map((p) => p.id);
    const j = i + dir;
    if (j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    reorder.mutate(ids);
  };

  return (
    <section className="panel">
      <h2 className="panel-title">Prompts</h2>
      <p className="small muted">All prompts describe one video, in order. Add sections before generating, or use <em>Extend</em> to continue a finished video.</p>
      <ol className="prompt-list">
        {prompts?.map((p, i) => (
          <li key={p.id}>
            <span className="prompt-num">{i + 1}</span>
            {editing === p.id ? (
              <div className="stack grow">
                <textarea rows={3} value={editText} onChange={(e) => setEditText(e.target.value)} aria-label="Edit prompt" />
                <div className="row gap-sm">
                  <button className="btn btn-sm" onClick={() => edit.mutate({ promptId: p.id, text: editText }, { onSuccess: () => setEditing(null) })}>Save</button>
                  <button className="btn btn-sm btn-ghost" onClick={() => setEditing(null)}>Cancel</button>
                </div>
              </div>
            ) : (
              <p className="grow">{p.text}<span className="muted small"> · {p.kind}</span></p>
            )}
            <span className="row gap-xs">
              <button className="icon-btn" aria-label="Move up" onClick={() => move(i, -1)} disabled={i === 0}>↑</button>
              <button className="icon-btn" aria-label="Move down" onClick={() => move(i, 1)} disabled={i === prompts.length - 1}>↓</button>
              <button className="icon-btn" aria-label="Edit prompt" onClick={() => { setEditing(p.id); setEditText(p.text); }}>✎</button>
              <button className="icon-btn" aria-label="Delete prompt" onClick={() => del.mutate(p.id)} disabled={prompts.length === 1}>✕</button>
            </span>
          </li>
        ))}
      </ol>
      <form className="row gap-sm" onSubmit={(e) => { e.preventDefault(); if (draft.trim().length >= 3) add.mutate({ text: draft }, { onSuccess: () => setDraft('') }); }}>
        <input className="grow" placeholder="Add a section: “Now explain how undersea cables work…”" value={draft} onChange={(e) => setDraft(e.target.value)} aria-label="New prompt" />
        <button className="btn">Add prompt</button>
      </form>
      <ErrorNote error={add.error || edit.error || del.error || reorder.error} />
    </section>
  );
}
