import { useState } from 'react';
import {
  useDeleteShot, useEditLine, useEditShot, useRegenerateShot, useSelectTake, useTakes,
} from '../../api/hooks';
import type { Character, Shot } from '../../api/types';
import GenerationAudit from './GenerationAudit';
import { DevBadge, ErrorNote, StatusBadge } from '../../components/ui';
import { formatDuration } from '../../lib/format';

interface Props {
  projectId: string;
  shot: Shot;
  label: string;
  characters: Character[];
  onClose: () => void;
}

export default function ShotInspector({ projectId, shot, label, characters, onClose }: Props) {
  const editShot = useEditShot(projectId);
  const editLine = useEditLine(projectId);
  const regen = useRegenerateShot(projectId);
  const select = useSelectTake(projectId);
  const del = useDeleteShot(projectId);
  const { data: takes } = useTakes(projectId, shot.id);
  const [action, setAction] = useState(shot.action);
  const [lines, setLines] = useState(() => Object.fromEntries(shot.lines.map((l) => [l.id, l.text])));
  const take = shot.current_take;
  const dirtyAction = action !== shot.action;
  const dirtyLines = shot.lines.filter((l) => lines[l.id] !== undefined && lines[l.id] !== l.text);
  const err = editShot.error || editLine.error || regen.error || select.error || del.error;

  async function save() {
    if (dirtyAction) await editShot.mutateAsync({ shotId: shot.id, patch: { action } });
    for (const l of dirtyLines) await editLine.mutateAsync({ lineId: l.id, text: lines[l.id] });
  }

  return (
    <aside className="inspector" aria-label={`Shot ${label}`}>
      <header className="inspector-head">
        <div>
          <p className="eyebrow">{label}</p>
          <div className="row gap-sm">
            <StatusBadge status={shot.status} />
            {take?.is_dev && <DevBadge />}
            <span className="muted small">{formatDuration(take?.duration_s ?? shot.target_duration_s)}</span>
          </div>
        </div>
        <button type="button" className="icon-btn" aria-label="Close inspector" onClick={onClose}>✕</button>
      </header>

      <div className="inspector-media">
        {take?.clip_url ? (
          <video key={take.clip_url} src={take.clip_url} poster={take.keyframe_url ?? undefined} controls playsInline preload="metadata" />
        ) : take?.keyframe_url ? (
          <img src={take.keyframe_url} alt="Shot keyframe" />
        ) : (
          <div className="media-ph">Not generated yet</div>
        )}
      </div>

      <div className="stack">
        <label className="field">
          <span className="field-label">Visual action</span>
          <textarea rows={4} value={action} onChange={(e) => setAction(e.target.value)} />
        </label>
        <dl className="meta-list">
          <dt>Camera</dt><dd>{[shot.camera.shot_type, shot.camera.movement, shot.camera.lens].filter(Boolean).join(' · ') || '—'}</dd>
          <dt>Transition</dt><dd>{shot.transition_in}</dd>
          <dt>Characters</dt>
          <dd>{shot.character_ids.map((id) => characters.find((c) => c.id === id)?.name).filter(Boolean).join(', ') || '—'}</dd>
          {shot.sfx.length > 0 && (<><dt>SFX</dt><dd>{shot.sfx.join(', ')}</dd></>)}
        </dl>

        <div>
          <span className="field-label">Narration & dialogue</span>
          {shot.lines.length === 0 && <p className="muted small">No lines in this shot.</p>}
          {shot.lines.map((l) => (
            <div key={l.id} className="line-edit">
              <div className="row-between small muted">
                <span>{l.character_id ? characters.find((c) => c.id === l.character_id)?.name : 'Narrator'}{l.delivery && ` · ${l.delivery}`}</span>
                <span>{l.duration_s ? `${l.duration_s.toFixed(1)}s` : 'no audio'}</span>
              </div>
              <textarea rows={3} value={lines[l.id] ?? l.text} aria-label="Line text" onChange={(e) => setLines({ ...lines, [l.id]: e.target.value })} />
              {l.audio_url && <audio src={l.audio_url} controls preload="none" />}
            </div>
          ))}
        </div>

        <ErrorNote error={err} />
        <div className="row gap-sm wrap">
          <button className="btn" disabled={!dirtyAction && dirtyLines.length === 0} onClick={save}>Save edits</button>
          <button className="btn btn-primary" disabled={regen.isPending}
            onClick={async () => { await save(); regen.mutate({ shotId: shot.id, visual: true, voice: dirtyLines.length > 0 }); }}>
            Regenerate shot
          </button>
          <button className="btn btn-ghost" disabled={regen.isPending}
            onClick={async () => { await save(); regen.mutate({ shotId: shot.id, visual: false, voice: true }); }}>
            Re-voice only
          </button>
        </div>

        {takes && takes.length > 1 && (
          <div>
            <span className="field-label">Takes ({takes.length})</span>
            <ul className="takes">
              {takes.map((t) => (
                <li key={t.id}>
                  <button type="button" className={`take ${t.id === shot.current_take_id ? 'on' : ''}`}
                    disabled={!t.clip_url || t.id === shot.current_take_id}
                    onClick={() => select.mutate({ shotId: shot.id, takeId: t.id })}>
                    {t.keyframe_url && <img src={t.keyframe_url} alt="" />}
                    <span>v{t.version}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
        <GenerationAudit projectId={projectId} shot={shot} />
        <button className="btn btn-danger-ghost" onClick={() => { if (confirm('Remove this shot from the timeline? Generated media is kept.')) del.mutate(shot.id, { onSuccess: onClose }); }}>
          Remove shot
        </button>
      </div>
    </aside>
  );
}
