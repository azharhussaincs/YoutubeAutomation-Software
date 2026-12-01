import { useRegenerateScene } from '../../api/hooks';
import type { Structure } from '../../api/types';
import { Empty, StatusBadge } from '../../components/ui';
import { formatDuration } from '../../lib/format';

interface Props {
  projectId: string;
  structure: Structure;
  aspect: string;
  selected: string | null;
  onSelect: (id: string) => void;
}

export default function StoryboardPanel({ projectId, structure, aspect, selected, onSelect }: Props) {
  const regenScene = useRegenerateScene(projectId);
  if (structure.chapters.length === 0) return <Empty title="No storyboard yet"><p>Generate the project to plan chapters, scenes and shots.</p></Empty>;
  const envName = (id: string | null) => structure.environments.find((e) => e.id === id)?.name;
  return (
    <div className="storyboard">
      {structure.chapters.map((ch, ci) => (
        <section key={ch.id} className="chapter">
          <header className="chapter-head">
            <span className="eyebrow">Chapter {ci + 1}</span>
            <h2>{ch.title}</h2>
            <p className="muted small">{ch.summary}</p>
          </header>
          {ch.scenes.map((sc, si) => (
            <div key={sc.id} className="scene">
              <div className="scene-head">
                <div>
                  <strong>Scene {si + 1}: {sc.title}</strong>
                  <span className="muted small"> · {envName(sc.environment_id) ?? 'no environment'} · {sc.mood}</span>
                </div>
                <div className="row gap-sm">
                  <StatusBadge status={sc.status} />
                  <button className="btn btn-sm btn-ghost" disabled={regenScene.isPending} onClick={() => regenScene.mutate({ sceneId: sc.id })}>Regenerate scene</button>
                </div>
              </div>
              <ul className="shot-strip">
                {sc.shots.map((sh) => (
                  <li key={sh.id}>
                    <button type="button" className={`shot-card ${selected === sh.id ? 'selected' : ''}`} onClick={() => onSelect(sh.id)}>
                      <div className={`thumb aspect-${aspect.replace(':', 'x')}`}>
                        {sh.current_take?.keyframe_url ? <img src={sh.current_take.keyframe_url} alt="" loading="lazy" /> : <span className="thumb-ph">{sh.status}</span>}
                        <span className="thumb-duration">{formatDuration(sh.current_take?.duration_s ?? sh.target_duration_s)}</span>
                        {sh.status !== 'ready' && <span className="thumb-status"><StatusBadge status={sh.status} /></span>}
                      </div>
                      <p className="shot-card-text">{sh.lines[0]?.text ?? sh.action}</p>
                      <span className="small muted">{sh.camera.shot_type} · {sh.camera.movement}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </section>
      ))}
    </div>
  );
}
