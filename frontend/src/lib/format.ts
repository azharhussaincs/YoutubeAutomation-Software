export function formatDuration(totalSeconds: number | null | undefined): string {
  if (totalSeconds == null || Number.isNaN(totalSeconds)) return '—';
  const s = Math.max(0, Math.round(totalSeconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  if (h) return `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}`;
  return `${m}:${String(sec).padStart(2, '0')}`;
}

export function durationLabel(seconds: number): string {
  if (seconds < 60) return `${seconds} sec`;
  const m = seconds / 60;
  if (m < 60) return `${Number.isInteger(m) ? m : m.toFixed(1)} min`;
  return `${(m / 60).toFixed(m % 60 ? 1 : 0)} hr`;
}

export const STAGE_LABELS: Record<string, string> = {
  planning: 'Story & planning',
  voice: 'Narration & dialogue',
  visuals: 'Scene generation',
  audio: 'Music & sound',
  finalize: 'Assembly prep',
  render: 'Rendering',
  qc: 'Quality control',
  metadata: 'YouTube metadata',
};

export function relativeTime(iso: string): string {
  const diff = (Date.now() - new Date(iso).getTime()) / 1000;
  const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' });
  if (Math.abs(diff) < 60) return rtf.format(-Math.round(diff), 'second');
  if (Math.abs(diff) < 3600) return rtf.format(-Math.round(diff / 60), 'minute');
  if (Math.abs(diff) < 86400) return rtf.format(-Math.round(diff / 3600), 'hour');
  return rtf.format(-Math.round(diff / 86400), 'day');
}

export function bytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}
