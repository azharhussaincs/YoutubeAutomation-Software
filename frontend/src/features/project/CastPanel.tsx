import { useState, type FormEvent } from 'react';
import { useCreateCharacter, useDeleteCharacter, useUpdateCharacter, useUploadReference } from '../../api/hooks';
import type { Character, CharacterInput, Structure } from '../../api/types';
import { ErrorNote, Field, Modal } from '../../components/ui';

const FIELDS: [keyof CharacterInput, string, boolean][] = [
  ['name', 'Name', false], ['role', 'Role', false], ['age_category', 'Age category', false],
  ['colors', 'Signature colors', false], ['voice_id', 'Voice id', false], ['description', 'Description', true],
  ['appearance', 'Appearance', true], ['clothing', 'Clothing', true], ['personality', 'Personality', true],
  ['consistency_notes', 'Consistency rules', true],
];

export default function CastPanel({ projectId, structure }: { projectId: string; structure: Structure }) {
  const [editing, setEditing] = useState<Character | 'new' | null>(null);
  return (
    <div className="stack-lg">
      <section className="panel">
        <div className="row-between">
          <div>
            <h2 className="panel-title">Character bible</h2>
            <p className="small muted">Identity blocks are injected verbatim into every shot prompt; references go to providers that support image conditioning.</p>
          </div>
          <button className="btn btn-primary" onClick={() => setEditing('new')}>+ Add character</button>
        </div>
        <ul className="cast-grid">
          {structure.characters.map((c) => (
            <li key={c.id} className="cast-card">
              <div className="cast-refs">
                {c.references.length ? c.references.slice(0, 3).map((r) => <img key={r.id} src={r.asset.url} alt={`${c.name} reference`} />) : <span className="cast-initial">{c.name[0]}</span>}
              </div>
              <div className="stack-sm">
                <div className="row-between"><strong>{c.name}</strong><span className="small muted">{c.role}</span></div>
                <p className="small">{c.appearance || c.description || 'No appearance notes'}</p>
                <button className="btn btn-sm" onClick={() => setEditing(c)}>Edit</button>
              </div>
            </li>
          ))}
          {structure.characters.length === 0 && <li className="muted">No characters yet.</li>}
        </ul>
      </section>
      <section className="panel">
        <h2 className="panel-title">Environment bible</h2>
        <ul className="env-list">
          {structure.environments.map((e) => (
            <li key={e.id}>
              <strong>{e.name}</strong>
              <p className="small">{e.description}</p>
              <p className="small muted">{[e.lighting, e.time_of_day, e.weather, e.palette].filter((x) => x && x !== 'n/a').join(' · ')}</p>
            </li>
          ))}
          {structure.environments.length === 0 && <li className="muted">Environments are created during planning.</li>}
        </ul>
      </section>
      <Modal open={editing !== null} onClose={() => setEditing(null)} title={editing === 'new' ? 'New character' : 'Edit character'} wide>
        {editing !== null && <CharacterForm projectId={projectId} character={editing === 'new' ? null : editing} onDone={() => setEditing(null)} />}
      </Modal>
    </div>
  );
}

function CharacterForm({ projectId, character, onDone }: { projectId: string; character: Character | null; onDone: () => void }) {
  const create = useCreateCharacter(projectId);
  const update = useUpdateCharacter(projectId);
  const del = useDeleteCharacter(projectId);
  const upload = useUploadReference(projectId);
  const [rights, setRights] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const file = f.get('reference') as File | null;
    if (file && file.size && !rights) {
      setLocalError('Confirm you have the rights to the reference image.');
      return;
    }
    setLocalError(null);
    const patch = Object.fromEntries(FIELDS.map(([k]) => [k, String(f.get(k) ?? '')])) as Partial<CharacterInput>;
    if (!patch.voice_id) patch.voice_id = null;
    const saved = character
      ? await update.mutateAsync({ characterId: character.id, patch })
      : await create.mutateAsync(patch);
    if (file && file.size) await upload.mutateAsync({ characterId: saved.id, file, notes: '' });
    onDone();
  }

  return (
    <form onSubmit={submit} className="stack">
      <div className="grid-2">
        {FIELDS.map(([k, label, multi]) => (
          <Field key={k} label={label}>
            {multi
              ? <textarea name={k} rows={2} defaultValue={(character?.[k] as string) ?? ''} />
              : <input name={k} required={k === 'name'} defaultValue={(character?.[k] as string) ?? ''} autoFocus={k === 'name'} />}
          </Field>
        ))}
      </div>
      <Field label="Reference image" hint="PNG, JPEG or WebP up to 25 MB. Only use images you own or have permission to use.">
        <input type="file" name="reference" accept="image/png,image/jpeg,image/webp" />
      </Field>
      <label className="check"><input type="checkbox" checked={rights} onChange={(e) => setRights(e.target.checked)} /> I have the rights to any image I upload</label>
      <ErrorNote error={localError || create.error || update.error || upload.error || del.error} />
      <div className="row-between">
        {character ? <button type="button" className="btn btn-danger-ghost" onClick={() => del.mutate(character.id, { onSuccess: onDone })}>Delete</button> : <span />}
        <button className="btn btn-primary" disabled={create.isPending || update.isPending}>Save character</button>
      </div>
    </form>
  );
}
