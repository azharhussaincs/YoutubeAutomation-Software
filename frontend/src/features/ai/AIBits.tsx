import type { CandidateOut } from '../../api/ai';

const HEALTH_TONE: Record<string, string> = {
  online: 'ok', offline: 'bad', configuration_error: 'warn', auth_error: 'bad', rate_limited: 'warn', unknown: 'idle',
};
const HEALTH_LABEL: Record<string, string> = {
  online: 'Online', offline: 'Offline', configuration_error: 'Config error', auth_error: 'Auth error',
  rate_limited: 'Rate limited', unknown: 'Unknown',
};

export function HealthDot({ status, detail }: { status: string; detail?: string }) {
  return (
    <span className={`health health-${HEALTH_TONE[status] ?? 'idle'}`} title={detail}>
      <span className="health-dot" aria-hidden />
      {HEALTH_LABEL[status] ?? status}
    </span>
  );
}

export function LocationTag({ location }: { location: string }) {
  const label = location === 'dev' ? 'Development / Test' : location === 'local' ? 'Local' : 'Cloud';
  return <span className={`loc loc-${location}`}>{label}</span>;
}

export function ChainView({ chain, empty }: { chain: CandidateOut[]; empty: string }) {
  if (!chain.length) return <span className="error-note small">{empty}</span>;
  return (
    <ol className="chain">
      {chain.map((c, i) => (
        <li key={c.model_id}>
          {i > 0 && <span className="chain-arrow" aria-label="then falls back to">→</span>}
          <span className="chain-item">
            <strong>{c.display_name}</strong>
            <span className="muted small">{c.provider}</span>
            <LocationTag location={c.location} />
          </span>
        </li>
      ))}
    </ol>
  );
}
