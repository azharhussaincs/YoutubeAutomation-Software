import { useCallback, useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import {
  useCancel, useCatalog, useExtend, useGenerate, useLocalize, useProgress, useProject, useProjectEvents,
  useRetryFailed, useStructure,
} from '../api/hooks';
import type { JobEvent } from '../api/types';
import { ErrorNote, Field, Modal, ProgressBar, StatusBadge } from '../components/ui';
import CastPanel from '../features/project/CastPanel';
import ExportPanel from '../features/project/ExportPanel';
import PlanPanel from '../features/project/PlanPanel';
import ProjectAIPanel from '../features/project/ProjectAIPanel';
import ProductionPanel from '../features/project/ProductionPanel';
import ShotInspector from '../features/project/ShotInspector';
import StoryboardPanel from '../features/project/StoryboardPanel';
import Timeline, { flatten } from '../features/project/Timeline';
import { durationLabel } from '../lib/format';

const TABS = [
  ['production', 'Production'], ['storyboard', 'Storyboard'], ['timeline', 'Timeline'], ['cast', 'Cast & world'],
  ['plan', 'Plan & versions'], ['ai', 'AI models'], ['export', 'Export'],
] as const;
type Tab = (typeof TABS)[number][0];

export default function ProjectPage() {
  const { projectId = '' } = useParams();
  const [params, setParams] = useSearchParams();
  const tab = (params.get('tab') as Tab) || 'production';
  const [language, setLanguage] = useState<string | undefined>(undefined);
  const { data: project, error } = useProject(projectId);
  const { data: structure } = useStructure(projectId, language);
  const { data: progress } = useProgress(projectId);
  const { data: catalog } = useCatalog();
  const generate = useGenerate(projectId);
  const cancel = useCancel(projectId);
  const retryFailed = useRetryFailed(projectId);
  const [selected, setSelected] = useState<string | null>(null);
  const [dialog, setDialog] = useState<'extend' | 'localize' | null>(null);
  const [feed, setFeed] = useState<JobEvent[]>([]);
  const onEvent = useCallback((e: JobEvent) => {
    if (e.event !== 'progress') setFeed((f) => [e, ...f].slice(0, 50));
  }, []);
  useProjectEvents(projectId, onEvent);

  const flat = useMemo(() => (structure ? flatten(structure) : []), [structure]);
  const sel = flat.find((f) => f.shot.id === selected);
  const hasShots = flat.length > 0;
  const failedCount = progress?.stages.reduce((a, s) => a + s.failed, 0) ?? 0;

  if (error) return <div className="page"><ErrorNote error={error} /><Link to="/">Back to projects</Link></div>;
  if (!project) return <div className="page" aria-busy="true" />;
  const style = catalog?.styles.find((s) => s.slug === project.visual_style)?.name ?? project.visual_style;

  return (
    <div className={`workspace ${sel ? 'with-inspector' : ''}`}>
      <header className="ws-head">
        <div className="ws-title">
          <Link to="/" className="muted small">← Projects</Link>
          <h1>{project.title}</h1>
          <div className="row gap-sm small muted">
            <StatusBadge status={project.status} />
            <span>{durationLabel(project.target_duration_s)}</span>·<span>{project.master_aspect}</span>·<span>{style}</span>·
            <span>{catalog?.languages.find((l) => l.code === project.primary_language)?.name}</span>
          </div>
        </div>
        <div className="ws-actions">
          {progress?.active && <div className="ws-progress"><ProgressBar value={progress.overall} label="Overall progress" /><span className="small">{Math.round(progress.overall * 100)}%</span></div>}
          {!hasShots && !progress?.active && failedCount === 0 && <button className="btn btn-primary" disabled={generate.isPending} onClick={() => generate.mutate()}>Generate video</button>}
          {progress?.active && <button className="btn btn-ghost" onClick={() => cancel.mutate()}>Cancel</button>}
          {failedCount > 0 && !progress?.active && <button className="btn" onClick={() => retryFailed.mutate()}>Retry failed ({failedCount})</button>}
          {hasShots && <button className="btn" onClick={() => setDialog('extend')}>Extend</button>}
          {hasShots && <button className="btn" onClick={() => setDialog('localize')}>Add language</button>}
          {structure && structure.languages.length > 1 && (
            <select aria-label="Timeline language" value={language ?? project.primary_language} onChange={(e) => setLanguage(e.target.value)}>
              {structure.languages.map((l) => <option key={l} value={l}>{l}</option>)}
            </select>
          )}
        </div>
      </header>
      <ErrorNote error={generate.error || cancel.error || retryFailed.error} />
      <nav className="tabs" aria-label="Project sections">
        {TABS.map(([k, label]) => (
          <button key={k} type="button" className={`tab ${tab === k ? 'on' : ''}`} aria-current={tab === k ? 'page' : undefined}
            onClick={() => setParams({ tab: k }, { replace: true })}>{label}</button>
        ))}
      </nav>
      <div className="ws-body">
        <div className="ws-content">
          {tab === 'production' && <ProductionPanel project={project} feed={feed} />}
          {tab === 'storyboard' && structure && <StoryboardPanel projectId={projectId} structure={structure} aspect={project.master_aspect} selected={selected} onSelect={setSelected} />}
          {tab === 'timeline' && structure && <Timeline structure={structure} selected={selected} onSelect={setSelected} />}
          {tab === 'cast' && structure && <CastPanel projectId={projectId} structure={structure} />}
          {tab === 'plan' && <PlanPanel projectId={projectId} />}
          {tab === 'ai' && <ProjectAIPanel projectId={projectId} />}
          {tab === 'export' && <ExportPanel project={project} languages={structure?.languages ?? []} />}
        </div>
        {sel && structure && (tab === 'storyboard' || tab === 'timeline') && (
          <ShotInspector key={sel.shot.id + (sel.shot.current_take_id ?? '')} projectId={projectId} shot={sel.shot} label={sel.label}
            characters={structure.characters} onClose={() => setSelected(null)} />
        )}
      </div>
      <Modal open={dialog === 'extend'} onClose={() => setDialog(null)} title="Extend the video">
        <ExtendForm projectId={projectId} onDone={() => setDialog(null)} />
      </Modal>
      <Modal open={dialog === 'localize'} onClose={() => setDialog(null)} title="Add a language version">
        <LocalizeForm projectId={projectId} existing={structure?.languages ?? []} onDone={() => setDialog(null)} />
      </Modal>
    </div>
  );
}

function ExtendForm({ projectId, onDone }: { projectId: string; onDone: () => void }) {
  const extend = useExtend(projectId);
  return (
    <form className="stack" onSubmit={(e) => {
      e.preventDefault();
      const f = new FormData(e.currentTarget);
      extend.mutate({ prompt: String(f.get('prompt')), duration_s: Number(f.get('minutes')) * 60 }, { onSuccess: onDone });
    }}>
      <p className="muted small">New chapters continue the story with the same characters, style, environments and narration. Existing scenes are untouched.</p>
      <Field label="What happens next?"><textarea name="prompt" required minLength={3} rows={4} autoFocus /></Field>
      <Field label="Additional minutes"><input name="minutes" type="number" min={0.5} max={120} step={0.5} defaultValue={5} required /></Field>
      <ErrorNote error={extend.error} />
      <button className="btn btn-primary" disabled={extend.isPending}>Continue video</button>
    </form>
  );
}

function LocalizeForm({ projectId, existing, onDone }: { projectId: string; existing: string[]; onDone: () => void }) {
  const { data: catalog } = useCatalog();
  const localize = useLocalize(projectId);
  return (
    <form className="stack" onSubmit={(e) => {
      e.preventDefault();
      localize.mutate({ language: String(new FormData(e.currentTarget).get('language')) }, { onSuccess: onDone });
    }}>
      <p className="muted small">The script is translated and re-voiced; all visuals, music and timing structure are reused. Renders use the project's formats.</p>
      <Field label="Language">
        <select name="language" required autoFocus>
          {catalog?.languages.filter((l) => !existing.includes(l.code)).map((l) => <option key={l.code} value={l.code}>{l.name} — {l.native_name}</option>)}
        </select>
      </Field>
      <ErrorNote error={localize.error} />
      <button className="btn btn-primary" disabled={localize.isPending}>Create version</button>
    </form>
  );
}
