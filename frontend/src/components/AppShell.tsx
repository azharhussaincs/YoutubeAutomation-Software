import { NavLink, Outlet } from 'react-router-dom';
import { useAIOverview } from '../api/ai';
import { useAuth } from '../auth/AuthContext';

export default function AppShell() {
  const { user, logout } = useAuth();
  const { data: ai } = useAIOverview();
  const offline = ai?.system_policy.mode === 'offline';
  const localModels = ai?.providers.filter((p) => p.effective_location === 'local' && p.enabled)
    .flatMap((p) => p.models.filter((m) => m.enabled).map((m) => m.display_name)) ?? [];
  return (
    <div className={`shell ${offline ? 'is-offline' : ''}`}>
      {offline && (
        <div className="offline-banner" role="status">
          <strong>OFFLINE MODE</strong> — no external AI requests. Local models: {localModels.length ? localModels.join(', ') : 'none available'}.
          <NavLink to="/settings">Manage</NavLink>
        </div>
      )}
      <aside className="rail">
        <NavLink to="/" className="brand"><span className="brand-mark" aria-hidden />Studio</NavLink>
        <nav aria-label="Main">
          <NavLink to="/" end className="rail-link">Projects</NavLink>
          <NavLink to="/new" className="rail-link">New project</NavLink>
          <NavLink to="/settings" className="rail-link">AI providers</NavLink>
        </nav>
        <div className="rail-foot">
          <div className="avatar" aria-hidden>{user?.display_name.slice(0, 1).toUpperCase()}</div>
          <div className="rail-user">
            <strong>{user?.display_name}</strong>
            <button type="button" className="link-btn" onClick={logout}>Sign out</button>
          </div>
        </div>
      </aside>
      <main className="main">
        <Outlet />
      </main>
    </div>
  );
}
