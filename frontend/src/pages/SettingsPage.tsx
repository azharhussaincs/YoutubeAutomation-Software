import { useState, type FormEvent } from 'react';
import {
  CAPABILITY_LABELS, useAIOverview, useCreateProvider, useDeleteProvider, useDiscover, useRegisterModel,
  useTestModel, useTestProvider, useUpdateModel, useUpdateProvider, useUpdateSystemPolicy,
  type AIOverview, type AIProviderRow, type Capability,
} from '../api/ai';
import { useAuth } from '../auth/AuthContext';
import { ErrorNote, Field, Modal } from '../components/ui';
import { ChainView, HealthDot, LocationTag } from '../features/ai/AIBits';

const MODE_HELP: Record<string, string> = {
  cloud: 'Use API providers only.',
  local: 'Use local/self-hosted models only.',
  hybrid: 'Choose per capability: e.g. local LLM, cloud video.',
  offline: 'No external AI requests at all. Enforced on every call.',
};
const PROFILE_HELP: Record<string, string> = {
  high_quality: 'Best available model for every task.',
  balanced: 'Quality for planning, speed for small tasks, cost-aware.',
  fast: 'Fastest available model.',
  local: 'Only local models.',
  offline: 'Same as Offline mode.',
  custom: 'Only the models you pin per capability.',
};

export default function SettingsPage() {
  const { user } = useAuth();
  const { data, error, isLoading } = useAIOverview();
  const isAdmin = user?.role === 'admin';
  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>AI providers & models</h1>
          <p className="muted">Models are replaceable components. Secrets stay in the server environment and are never shown here.</p>
        </div>
      </header>
      <ErrorNote error={error} />
      {isLoading && <div className="skeleton-grid" aria-busy="true" />}
      {data && (
        <div className="stack-lg">
          {!isAdmin && <p className="notice">Only administrators can change providers and the system policy.</p>}
          <PolicyPanel data={data} disabled={!isAdmin} />
          <RoutingPanel data={data} disabled={!isAdmin} />
          <ProvidersPanel data={data} disabled={!isAdmin} />
          <HardwarePanel data={data} />
        </div>
      )}
    </div>
  );
}

function PolicyPanel({ data, disabled }: { data: AIOverview; disabled: boolean }) {
  const update = useUpdateSystemPolicy();
  const pol = data.system_policy;
  const locks = data.env_locks;
  return (
    <section className="panel">
      <h2 className="panel-title">AI mode</h2>
      <div className="segmented" role="radiogroup" aria-label="AI mode">
        {(['cloud', 'local', 'hybrid', 'offline'] as const).map((m) => (
          <button key={m} type="button" role="radio" aria-checked={pol.mode === m} disabled={disabled || locks.mode}
            className={`seg ${pol.mode === m ? 'on' : ''} ${m === 'offline' ? 'seg-offline' : ''}`}
            onClick={() => update.mutate({ mode: m })}>
            <strong>{m[0].toUpperCase() + m.slice(1)}</strong>
            <span className="small muted">{MODE_HELP[m]}</span>
          </button>
        ))}
      </div>
      {locks.mode && <p className="small muted">Mode is set by <code>AI_MODE</code> in the environment.</p>}
      <div className="grid-3">
        <Field label="Profile" hint={PROFILE_HELP[pol.profile]}>
          <select value={pol.profile} disabled={disabled || locks.profile} onChange={(e) => update.mutate({ profile: e.target.value })}>
            {data.options.profiles.map((p) => <option key={p} value={p}>{p.replace('_', ' ')}</option>)}
          </select>
        </Field>
        <Field label="Fallback" hint="Try the next model only when a provider is unavailable — never on content errors.">
          <select value={pol.fallback} disabled={disabled || locks.fallback} onChange={(e) => update.mutate({ fallback: e.target.value })}>
            <option value="chain">Fallback chain</option>
            <option value="none">No fallback</option>
          </select>
        </Field>
        <Field label="Development providers" hint="FFmpeg placeholders for testing. Never presented as AI.">
          <select value={pol.allow_dev === false ? 'no' : 'yes'} disabled={disabled || locks.allow_dev}
            onChange={(e) => update.mutate({ allow_dev: e.target.value === 'yes' })}>
            <option value="yes">Allowed (used last)</option>
            <option value="no">Disabled</option>
          </select>
        </Field>
      </div>
      <ErrorNote error={update.error} />
    </section>
  );
}

function RoutingPanel({ data, disabled }: { data: AIOverview; disabled: boolean }) {
  const update = useUpdateSystemPolicy();
  const routing = data.routing;
  const hybrid = routing.policy.mode === 'hybrid';
  const models = data.providers.flatMap((p) => p.models.map((m) => ({ ...m, provider: p })));
  return (
    <section className="panel">
      <h2 className="panel-title">Routing per capability</h2>
      <p className="small muted">The pipeline asks for a capability, never a vendor. Pin models to define an exact chain, or leave on Automatic to rank by profile, health, language, context and hardware.</p>
      <table className="table routing-table">
        <thead><tr><th>Capability</th><th>Serves now</th><th>Model selection</th>{hybrid && <th>Location</th>}</tr></thead>
        <tbody>
          {data.options.capabilities.map((cap: Capability) => {
            const r = routing.capabilities[cap];
            const cp = data.system_policy.capabilities[cap] ?? {};
            const locked = data.env_locks.capabilities.includes(cap);
            const options = models.filter((m) => m.capability === cap);
            return (
              <tr key={cap}>
                <td><strong>{CAPABILITY_LABELS[cap]}</strong></td>
                <td><ChainView chain={r.chain} empty={options.length ? 'No eligible model' : 'No model registered'} /></td>
                <td>
                  <select aria-label={`${cap} model`} disabled={disabled || locked} value={cp.models?.[0] ?? ''}
                    onChange={(e) => update.mutate({ capabilities: { [cap]: { ...cp, models: e.target.value ? [e.target.value] : [] } } })}>
                    <option value="">Automatic</option>
                    {options.map((m) => (
                      <option key={m.id} value={m.id}>{m.display_name} — {m.provider.slug}{m.provider.is_dev ? ' (dev)' : ''}</option>
                    ))}
                  </select>
                  {locked && <span className="small muted"> set in env</span>}
                </td>
                {hybrid && (
                  <td>
                    <select aria-label={`${cap} location`} disabled={disabled} value={cp.location ?? 'any'}
                      onChange={(e) => update.mutate({ capabilities: { [cap]: { ...cp, location: e.target.value as 'any' } } })}>
                      <option value="any">Any</option><option value="local">Local</option><option value="cloud">Cloud</option>
                    </select>
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
      <ErrorNote error={update.error} />
    </section>
  );
}

function ProvidersPanel({ data, disabled }: { data: AIOverview; disabled: boolean }) {
  const [adding, setAdding] = useState(false);
  return (
    <section className="panel">
      <div className="row-between">
        <h2 className="panel-title">Providers</h2>
        <button className="btn btn-primary" disabled={disabled} onClick={() => setAdding(true)}>+ Add provider</button>
      </div>
      <div className="stack">
        {data.providers.map((p) => <ProviderCard key={p.id} p={p} disabled={disabled} />)}
      </div>
      <Modal open={adding} onClose={() => setAdding(false)} title="Add provider" wide>
        <AddProviderForm data={data} onDone={() => setAdding(false)} />
      </Modal>
    </section>
  );
}

function ProviderCard({ p, disabled }: { p: AIProviderRow; disabled: boolean }) {
  const test = useTestProvider();
  const discover = useDiscover();
  const update = useUpdateProvider();
  const del = useDeleteProvider();
  const [addingModel, setAddingModel] = useState(false);
  return (
    <article className={`provider-card ${p.enabled ? '' : 'is-disabled'}`}>
      <header className="row-between wrap">
        <div className="stack-sm">
          <div className="row gap-sm wrap">
            <strong>{p.display_name}</strong>
            <code>{p.slug}</code>
            <LocationTag location={p.effective_location} />
            <HealthDot status={p.health.status} detail={p.health.detail} />
          </div>
          <span className="small muted">
            {p.adapter} v{p.adapter_version}{p.base_url ? ` · ${p.base_url}` : ''}
            {p.secret_ref && <> · secret <code>{p.secret_ref}</code> {p.secret_configured ? '✓ set' : '✕ not set'}</>}
            {p.health.detail && ` · ${p.health.detail}`}
          </span>
        </div>
        <div className="row gap-sm">
          <button className="btn btn-sm" disabled={disabled || test.isPending} onClick={() => test.mutate(p.id)}>
            {test.isPending ? 'Testing…' : 'Test connection'}
          </button>
          {!p.is_dev && <button className="btn btn-sm" disabled={disabled || discover.isPending} onClick={() => discover.mutate(p.id)}>Discover models</button>}
          {!p.is_dev && <button className="btn btn-sm btn-ghost" disabled={disabled} onClick={() => setAddingModel(true)}>+ Model</button>}
          <label className="check small"><input type="checkbox" checked={p.enabled} disabled={disabled}
            onChange={(e) => update.mutate({ id: p.id, patch: { enabled: e.target.checked } })} /> Enabled</label>
          {!p.is_dev && <button className="icon-btn" aria-label={`Delete ${p.slug}`} disabled={disabled}
            onClick={() => { if (confirm(`Delete provider ${p.slug}? Generation history is kept.`)) del.mutate(p.id); }}>✕</button>}
        </div>
      </header>
      {discover.data && <p className="small muted">Discovered {discover.data.found.length} model(s), {discover.data.found.filter((f) => f.new).length} new.</p>}
      <ErrorNote error={test.error || discover.error || update.error || del.error} />
      {p.models.length > 0 && (
        <table className="table models-table">
          <thead><tr><th>Capability</th><th>Model</th><th>Quality</th><th>Speed</th><th>Context</th><th>Enabled</th><th /></tr></thead>
          <tbody>{p.models.map((m) => <ModelRow key={m.id} m={m} disabled={disabled} />)}</tbody>
        </table>
      )}
      <Modal open={addingModel} onClose={() => setAddingModel(false)} title={`Register model on ${p.slug}`}>
        <AddModelForm provider={p} onDone={() => setAddingModel(false)} />
      </Modal>
    </article>
  );
}

function ModelRow({ m, disabled }: { m: AIProviderRow['models'][number]; disabled: boolean }) {
  const update = useUpdateModel();
  const test = useTestModel();
  const tier = (field: 'quality_tier' | 'speed_tier') => (
    <select aria-label={field} value={m[field]} disabled={disabled} className="input-xs"
      onChange={(e) => update.mutate({ id: m.id, patch: { [field]: Number(e.target.value) } })}>
      {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}
    </select>
  );
  return (
    <tr>
      <td>{m.capability}</td>
      <td><strong>{m.display_name}</strong>{m.display_name !== m.model_name && <span className="muted small"> {m.model_name}</span>}
        {Object.keys(m.requirements).length > 0 && <div className="small muted">needs {JSON.stringify(m.requirements)}</div>}
        {test.data && <div className={`small ${test.data.ok ? 'ok-note' : 'error-note'}`}>{test.data.ok ? `✓ ${test.data.output}` : test.data.error}</div>}
      </td>
      <td>{tier('quality_tier')}</td>
      <td>{tier('speed_tier')}</td>
      <td className="small">{m.context_window?.toLocaleString() ?? '—'}</td>
      <td><input type="checkbox" aria-label="Enabled" checked={m.enabled} disabled={disabled}
        onChange={(e) => update.mutate({ id: m.id, patch: { enabled: e.target.checked } })} /></td>
      <td><button className="btn btn-sm btn-ghost" disabled={disabled || test.isPending} onClick={() => test.mutate(m.id)}>
        {test.isPending ? 'Running…' : 'Test'}</button></td>
    </tr>
  );
}

function AddProviderForm({ data, onDone }: { data: AIOverview; onDone: () => void }) {
  const create = useCreateProvider();
  const [adapter, setAdapter] = useState(data.adapters[0]?.key ?? 'ollama');
  const spec = data.adapters.find((a) => a.key === adapter);
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    let config = {};
    const raw = String(f.get('config') || '').trim();
    if (raw) config = JSON.parse(raw);
    await create.mutateAsync({
      slug: f.get('slug'), display_name: f.get('display_name'), adapter, base_url: f.get('base_url') || null,
      secret_ref: f.get('secret_ref') || null, location: f.get('location'), config,
    });
    onDone();
  }
  return (
    <form className="stack" onSubmit={(e) => submit(e).catch(() => undefined)}>
      <Field label="Adapter" hint={spec?.description}>
        <select value={adapter} onChange={(e) => setAdapter(e.target.value)}>
          {data.adapters.map((a) => <option key={a.key} value={a.key}>{a.display_name} — {a.capabilities.join(', ')}</option>)}
        </select>
      </Field>
      <div className="grid-2">
        <Field label="Slug"><input name="slug" required pattern="[a-z0-9][a-z0-9-]{1,62}" placeholder="ollama-gpu-box" /></Field>
        <Field label="Display name"><input name="display_name" required placeholder="Ollama (GPU box)" /></Field>
      </div>
      <Field label="Base URL" hint="Local endpoints (localhost / private network) are classified as Local; anything else as Cloud.">
        <input name="base_url" key={adapter} defaultValue={spec?.default_base_url ?? ''} placeholder="http://localhost:11434" />
      </Field>
      <div className="grid-2">
        <Field label="Secret variable name" hint={spec?.secret === 'none' ? 'Not used by this adapter.' : 'NAME of a server env var ending in _API_KEY or _TOKEN. The value is never entered here.'}>
          <input name="secret_ref" placeholder="MY_SERVER_API_KEY" disabled={spec?.secret === 'none'} />
        </Field>
        <Field label="Location">
          <select name="location" defaultValue="auto">
            <option value="auto">Detect from URL</option><option value="local">Local</option><option value="cloud">Cloud</option>
          </select>
        </Field>
      </div>
      <Field label="Provider config (JSON, optional)" hint={spec?.config_keys.length ? `Keys: ${spec.config_keys.join(', ')}` : undefined}>
        <textarea name="config" rows={3} placeholder='{"structured_mode": "json_schema"}' />
      </Field>
      <ErrorNote error={create.error} />
      <button className="btn btn-primary" disabled={create.isPending}>Add provider</button>
    </form>
  );
}

function AddModelForm({ provider, onDone }: { provider: AIProviderRow; onDone: () => void }) {
  const reg = useRegisterModel();
  return (
    <form className="stack" onSubmit={(e) => {
      e.preventDefault();
      const f = new FormData(e.currentTarget);
      reg.mutate({ providerId: provider.id, body: {
        capability: f.get('capability'), model_name: f.get('model_name'), display_name: f.get('display_name') || null,
        quality_tier: Number(f.get('quality_tier')), speed_tier: Number(f.get('speed_tier')),
        context_window: f.get('context_window') ? Number(f.get('context_window')) : null,
      } }, { onSuccess: onDone });
    }}>
      <div className="grid-2">
        <Field label="Capability">
          <select name="capability">{provider.capabilities.map((c) => <option key={c} value={c}>{c}</option>)}</select>
        </Field>
        <Field label="Model id (as the provider names it)"><input name="model_name" required autoFocus /></Field>
      </div>
      <Field label="Display name"><input name="display_name" /></Field>
      <div className="grid-3">
        <Field label="Quality 1–5"><input name="quality_tier" type="number" min={1} max={5} defaultValue={3} /></Field>
        <Field label="Speed 1–5"><input name="speed_tier" type="number" min={1} max={5} defaultValue={3} /></Field>
        <Field label="Context window"><input name="context_window" type="number" min={1} /></Field>
      </div>
      <ErrorNote error={reg.error} />
      <button className="btn btn-primary" disabled={reg.isPending}>Register model</button>
    </form>
  );
}

function HardwarePanel({ data }: { data: AIOverview }) {
  const hw = data.hardware;
  return (
    <section className="panel">
      <h2 className="panel-title">This machine</h2>
      <dl className="stats">
        <div><dt>CPU cores</dt><dd>{hw.cpu_count ?? '—'}</dd></div>
        <div><dt>RAM</dt><dd>{hw.ram_total_gb ?? '—'} GB</dd></div>
        <div><dt>GPU</dt><dd>{hw.gpus.length ? hw.gpus.map((g) => `${g.name} (${g.vram_total_gb} GB)`).join(', ') : 'None detected'}</dd></div>
        <div><dt>CUDA</dt><dd>{hw.cuda ? 'Available' : 'Not available'}</dd></div>
      </dl>
      <p className="small muted">Models with hardware requirements (e.g. min VRAM) that this host cannot meet are marked unavailable instead of failing mid-generation. Detection: {hw.gpu_detection}.</p>
    </section>
  );
}
