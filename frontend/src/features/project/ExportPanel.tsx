import { useState } from 'react';
import { useCatalog, useCreateRender, useDocuments, useRenders } from '../../api/hooks';
import type { Project, Render, SubtitleMode } from '../../api/types';
import { DevBadge, Empty, ErrorNote, Field, StatusBadge } from '../../components/ui';
import { formatDuration, relativeTime } from '../../lib/format';

export default function ExportPanel({ project, languages }: { project: Project; languages: string[] }) {
  const { data: renders } = useRenders(project.id);
  const { data: catalog } = useCatalog();
  const { data: docs } = useDocuments(project.id);
  const create = useCreateRender(project.id);
  const [profile, setProfile] = useState('youtube-1080p');
  const [language, setLanguage] = useState(project.primary_language);
  const [subs, setSubs] = useState<SubtitleMode>('both');
  const [active, setActive] = useState<string | null>(null);
  const shown = renders?.find((r) => r.id === active) ?? renders?.find((r) => r.status === 'completed');
  const meta = docs?.find((d) => d.kind === 'metadata' && d.language === (shown?.language ?? project.primary_language));
  const langs = languages.length ? languages : [project.primary_language];

  return (
    <div className="export">
      <section className="panel export-player">
        {shown?.video_url ? (
          <>
            <video key={shown.video_url} src={shown.video_url} controls playsInline preload="metadata"
              className={`player aspect-${shown.profile_spec.aspect.replace(':', 'x')}`}>
              {shown.subtitles.filter((s) => s.format === 'vtt').map((s) => (
                <track key={s.url} kind="subtitles" src={s.url} srcLang={s.language} label={s.language} />
              ))}
            </video>
            <div className="row-between">
              <div className="row gap-sm">
                <strong>{shown.profile_spec.name}</strong>
                <span className="muted small">{shown.language} · {formatDuration(shown.duration_s)}</span>
                {shown.is_dev && <DevBadge />}
              </div>
              <div className="row gap-sm">
                <a className="btn btn-primary" href={`${shown.video_url}&download=true`}>Download MP4</a>
                {shown.subtitles.map((s) => <a key={s.url} className="btn" href={`${s.url}&download=true`}>{s.format.toUpperCase()}</a>)}
              </div>
            </div>
          </>
        ) : (
          <Empty title="No finished render yet"><p>Renders appear here after generation completes and quality control passes.</p></Empty>
        )}
      </section>

      <div className="grid-2">
        <section className="panel">
          <h2 className="panel-title">Renders</h2>
          <ul className="render-list">
            {renders?.map((r) => <RenderRow key={r.id} r={r} active={shown?.id === r.id} onPick={() => setActive(r.id)} />)}
            {renders?.length === 0 && <li className="muted small">No renders yet.</li>}
          </ul>
          <form className="render-form" onSubmit={(e) => { e.preventDefault(); create.mutate({ profile, language, subtitle_mode: subs }); }}>
            <Field label="Format">
              <select value={profile} onChange={(e) => setProfile(e.target.value)}>
                {catalog?.render_profiles.map((p) => <option key={p.slug} value={p.slug}>{p.name} — {p.width}×{p.height}</option>)}
              </select>
            </Field>
            <Field label="Language">
              <select value={language} onChange={(e) => setLanguage(e.target.value)}>
                {langs.map((l) => <option key={l} value={l}>{catalog?.languages.find((x) => x.code === l)?.name ?? l}</option>)}
              </select>
            </Field>
            <Field label="Subtitles">
              <select value={subs} onChange={(e) => setSubs(e.target.value as SubtitleMode)}>
                <option value="both">Burned + files</option><option value="burned">Burned only</option>
                <option value="file">Files only</option><option value="none">None</option>
              </select>
            </Field>
            <button className="btn btn-primary" disabled={create.isPending}>New render</button>
          </form>
          <ErrorNote error={create.error} />
        </section>

        <section className="panel">
          <h2 className="panel-title">YouTube metadata</h2>
          {meta ? <Metadata content={meta.content} /> : <p className="muted small">Generated after the first successful render, with chapters from the real timeline.</p>}
        </section>
      </div>
      {shown?.qc_report && (
        <section className="panel">
          <h2 className="panel-title">Quality control {shown.qc_report.passed ? <span className="badge badge-ok">passed</span> : <span className="badge badge-bad">failed</span>}</h2>
          <ul className="qc-grid">
            {shown.qc_report.checks.map((c) => (
              <li key={c.name} className={c.ok ? 'qc-ok' : c.severity === 'warning' ? 'qc-warn' : 'qc-bad'}>
                <span aria-hidden>{c.ok ? '✓' : '✕'}</span> <code>{c.name}</code> <span className="muted small">{c.detail}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function RenderRow({ r, active, onPick }: { r: Render; active: boolean; onPick: () => void }) {
  return (
    <li>
      <button type="button" className={`render-row ${active ? 'on' : ''}`} onClick={onPick} disabled={!r.video_url}>
        <span><strong>{r.profile_spec.name}</strong> <span className="muted small">{r.language} · {relativeTime(r.created_at)}</span></span>
        <StatusBadge status={r.status} />
      </button>
      {r.error && <p className="error-note small">{r.error}</p>}
    </li>
  );
}

function Metadata({ content }: { content: Record<string, unknown> }) {
  const c = content as { title?: string; description?: string; tags?: string[]; hashtags?: string[]; chapters_text?: string; thumbnail_prompt?: string };
  const copy = (t: string) => navigator.clipboard?.writeText(t);
  return (
    <div className="stack-sm meta-doc">
      <div className="row-between"><span className="field-label">Title</span><button className="link-btn" onClick={() => copy(c.title ?? '')}>Copy</button></div>
      <p><strong>{c.title}</strong></p>
      <div className="row-between"><span className="field-label">Description</span><button className="link-btn" onClick={() => copy(`${c.description ?? ''}\n\n${c.chapters_text ?? ''}`)}>Copy</button></div>
      <p className="pre">{c.description}</p>
      {c.chapters_text && (<><span className="field-label">Chapters</span><pre className="chapters">{c.chapters_text}</pre></>)}
      <span className="field-label">Tags</span>
      <div className="chips">{c.tags?.map((t) => <span key={t} className="chip">{t}</span>)}</div>
      <p className="small">{c.hashtags?.join(' ')}</p>
      <span className="field-label">Thumbnail prompt</span>
      <p className="small muted">{c.thumbnail_prompt}</p>
    </div>
  );
}
