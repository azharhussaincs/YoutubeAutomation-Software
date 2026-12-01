import { CAPABILITY_LABELS, useAIOverview, useProjectAI, useSetProjectAI, type Capability } from '../../api/ai';
import { ErrorNote, Field } from '../../components/ui';
import { ChainView } from '../ai/AIBits';

const CORE: Capability[] = ['llm', 'image', 'video', 'tts', 'music', 'sfx'];

export default function ProjectAIPanel({ projectId }: { projectId: string }) {
  const { data } = useProjectAI(projectId);
  const { data: overview } = useAIOverview();
  const set = useSetProjectAI(projectId);
  if (!data) return <div aria-busy="true" />;
  const pol = data.policy;
  const eff = data.routing.policy;
  const models = overview?.providers.flatMap((p) => p.models.map((m) => ({ ...m, provider: p }))) ?? [];
  return (
    <div className="stack-lg">
      <section className="panel">
        <h2 className="panel-title">AI models for this project</h2>
        <p className="small muted">Overrides the system defaults for this project only. A system-wide Offline mode always applies.</p>
        {eff.system_offline && <p className="notice notice-offline">OFFLINE MODE is enabled system-wide.</p>}
        <div className="grid-3">
          <Field label="Mode" hint={`Effective: ${eff.mode} (from ${eff.sources.mode})`}>
            <select value={pol.mode} onChange={(e) => set.mutate({ mode: e.target.value })}>
              {['inherit', 'cloud', 'local', 'hybrid', 'offline'].map((m) => <option key={m} value={m}>{m === 'inherit' ? 'System default' : m}</option>)}
            </select>
          </Field>
          <Field label="Profile" hint={`Effective: ${eff.profile.replace('_', ' ')}`}>
            <select value={pol.profile} onChange={(e) => set.mutate({ profile: e.target.value })}>
              {['inherit', 'high_quality', 'balanced', 'fast', 'local', 'offline', 'custom'].map((m) => (
                <option key={m} value={m}>{m === 'inherit' ? 'System default' : m.replace('_', ' ')}</option>))}
            </select>
          </Field>
        </div>
      </section>
      <section className="panel">
        <h2 className="panel-title">Per capability</h2>
        <table className="table routing-table">
          <thead><tr><th>Capability</th><th>Will use</th><th>Project override</th></tr></thead>
          <tbody>
            {CORE.map((cap) => {
              const cp = pol.capabilities[cap];
              const r = data.routing.capabilities[cap];
              return (
                <tr key={cap}>
                  <td><strong>{CAPABILITY_LABELS[cap]}</strong></td>
                  <td><ChainView chain={r.chain} empty={eff.mode === 'offline' ? 'Unavailable offline — no local model' : 'No eligible model'} /></td>
                  <td>
                    <select aria-label={`${cap} override`} value={cp && !cp.inherit ? cp.models?.[0] ?? '' : '__inherit'}
                      onChange={(e) => set.mutate({ capabilities: { [cap]: e.target.value === '__inherit'
                        ? { inherit: true } : { models: e.target.value ? [e.target.value] : [], inherit: false } } })}>
                      <option value="__inherit">System default</option>
                      <option value="">Automatic</option>
                      {models.filter((m) => m.capability === cap && m.enabled).map((m) => (
                        <option key={m.id} value={m.id}>{m.display_name} — {m.provider.slug}</option>))}
                    </select>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        <ErrorNote error={set.error} />
      </section>
    </div>
  );
}
