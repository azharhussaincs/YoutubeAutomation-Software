import { Link } from 'react-router-dom';
import { useCatalog, useProjects } from '../api/hooks';
import { Empty, ErrorNote, StatusBadge } from '../components/ui';
import { durationLabel, relativeTime } from '../lib/format';

export default function DashboardPage() {
  const { data: projects, isLoading, error } = useProjects();
  const { data: catalog } = useCatalog();
  const styleName = (slug: string) => catalog?.styles.find((s) => s.slug === slug)?.name ?? slug;
  const langName = (code: string) => catalog?.languages.find((l) => l.code === code)?.name ?? code;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>Projects</h1>
          <p className="muted">Every video, from first prompt to final render.</p>
        </div>
        <Link to="/new" className="btn btn-primary">+ New project</Link>
      </header>
      <ErrorNote error={error} />
      {isLoading && <div className="skeleton-grid" aria-busy="true" />}
      {projects && projects.length === 0 && (
        <Empty title="No projects yet">
          <p>Describe a video and the studio plans, generates and renders it.</p>
          <Link to="/new" className="btn btn-primary">Create your first video</Link>
        </Empty>
      )}
      <ul className="project-grid">
        {projects?.map((p) => (
          <li key={p.id}>
            <Link to={`/projects/${p.id}`} className="project-card">
              <div className={`thumb aspect-${p.master_aspect.replace(':', 'x')}`}>
                {p.thumbnail_url ? <img src={p.thumbnail_url} alt="" loading="lazy" /> : <span className="thumb-ph">{p.master_aspect}</span>}
                <span className="thumb-duration">{durationLabel(p.target_duration_s)}</span>
              </div>
              <div className="project-card-body">
                <div className="row-between">
                  <h2>{p.title}</h2>
                  <StatusBadge status={p.status} />
                </div>
                <p className="muted small">
                  {styleName(p.visual_style)} · {langName(p.primary_language)} · {p.master_aspect}
                </p>
                <div className="row-between small muted">
                  <span>{p.shots_total ? `${p.shots_ready}/${p.shots_total} shots` : 'Not generated'}</span>
                  <span>{relativeTime(p.updated_at)}</span>
                </div>
              </div>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}
