import { useEffect, useRef, type ReactNode } from 'react';

const STATUS_TONE: Record<string, string> = {
  completed: 'ok', ready: 'ok', passed: 'ok',
  running: 'live', generating: 'live', rendering: 'live', planning: 'live', retrying: 'warn', qc: 'live',
  queued: 'idle', planned: 'idle', draft: 'idle', stale: 'warn',
  failed: 'bad', blocked: 'bad', cancelled: 'muted',
};

export function StatusBadge({ status }: { status: string }) {
  return (
    <span className={`badge badge-${STATUS_TONE[status] ?? 'idle'}`}>
      {['running', 'generating', 'rendering', 'planning'].includes(status) && <span className="pulse" aria-hidden />}
      {status}
    </span>
  );
}

export function ProgressBar({ value, label, tone }: { value: number; label: string; tone?: string }) {
  return (
    <progress className={`progress ${tone ? `progress-${tone}` : ''}`} max={1} value={value} aria-label={label}>
      {Math.round(value * 100)}%
    </progress>
  );
}

export function DevBadge() {
  return (
    <span className="badge badge-dev" title="Produced by the development provider (FFmpeg placeholder), not by an AI model">
      Development / Test
    </span>
  );
}

/** Native modal <dialog>: focus containment, Esc, inert page and focus return come from the browser. */
export function Modal({
  open, onClose, title, children, wide,
}: { open: boolean; onClose: () => void; title: string; children: ReactNode; wide?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    if (!open && d.open) d.close();
  }, [open]);
  return (
    <dialog
      ref={ref}
      className={`modal ${wide ? 'modal-wide' : ''}`}
      aria-labelledby="modal-title"
      onClose={onClose}
      {...({ closedby: 'any' } as Record<string, string>)}
    >
      <header className="modal-head">
        <h1 id="modal-title">{title}</h1>
        <button type="button" className="icon-btn" aria-label="Close" onClick={() => ref.current?.close()}>
          ✕
        </button>
      </header>
      <div className="modal-body">{open && children}</div>
    </dialog>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <h3>{title}</h3>
      {children}
    </div>
  );
}

export function ErrorNote({ error }: { error: unknown }) {
  if (!error) return null;
  return <p role="alert" className="error-note">{error instanceof Error ? error.message : String(error)}</p>;
}

export function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="field-hint">{hint}</span>}
    </label>
  );
}
