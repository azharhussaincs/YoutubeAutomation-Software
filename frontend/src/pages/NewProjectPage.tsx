import { useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../api/client';
import { useCatalog, useCreateProject, useProviders } from '../api/hooks';
import type { SubtitleMode } from '../api/types';
import { ErrorNote, Field } from '../components/ui';
import { durationLabel } from '../lib/format';

const PROFILE_FOR_ASPECT: Record<string, string> = {
  '16:9': 'youtube-1080p', '9:16': 'shorts-1080', '1:1': 'square-1080', '4:5': 'portrait-4x5', '21:9': 'youtube-1080p',
};

interface DraftCharacter { name: string; appearance: string; file: File | null }

export default function NewProjectPage() {
  const nav = useNavigate();
  const { data: catalog } = useCatalog();
  const { data: providers } = useProviders();
  const create = useCreateProject();
  const [duration, setDuration] = useState(600);
  const [aspect, setAspect] = useState('16:9');
  const [style, setStyle] = useState('cinematic-3d');
  const [extraProfiles, setExtraProfiles] = useState<string[]>([]);
  const [characters, setCharacters] = useState<DraftCharacter[]>([]);
  const [rightsOk, setRightsOk] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const devMode = providers && Object.values(providers).some((p) => p.is_dev);
  const voices = providers?.tts?.voices ?? [];

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    if (characters.some((c) => c.file) && !rightsOk) {
      setError(new Error('Confirm you have the rights to the uploaded reference images.'));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const profiles = [PROFILE_FOR_ASPECT[aspect], ...extraProfiles.filter((p) => p !== PROFILE_FOR_ASPECT[aspect])];
      const project = await create.mutateAsync({
        title: String(f.get('title')),
        prompt: String(f.get('prompt')),
        target_duration_s: duration,
        primary_language: String(f.get('language')),
        visual_style: style,
        master_aspect: aspect,
        settings: {
          narrator_voice: (f.get('voice') as string) || null,
          music: f.get('music') === 'on',
          sfx: f.get('sfx') === 'on',
          subtitle_mode: f.get('subtitles') as SubtitleMode,
          render_profiles: profiles,
        },
      });
      for (const c of characters.filter((c) => c.name.trim())) {
        const created = await api<{ id: string }>(`/api/projects/${project.id}/characters`, {
          method: 'POST', json: { name: c.name, appearance: c.appearance, role: 'main character' },
        });
        if (c.file) {
          const fd = new FormData();
          fd.append('file', c.file);
          fd.append('rights_confirmed', 'true');
          await api(`/api/projects/${project.id}/characters/${created.id}/references`, { method: 'POST', body: fd });
        }
      }
      if (f.get('start') === 'on') {
        await api(`/api/projects/${project.id}/generate`, { method: 'POST', json: {} });
      }
      nav(`/projects/${project.id}`);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  if (!catalog) return <div className="page" aria-busy="true" />;

  return (
    <div className="page page-narrow">
      <header className="page-head">
        <div>
          <h1>Create a video</h1>
          <p className="muted">Describe the video. The studio writes, directs, voices, animates and renders it.</p>
        </div>
      </header>
      {devMode && (
        <p className="notice">
          Development providers are active: visuals and voices are FFmpeg placeholders, which exercise the full
          pipeline. Configure real providers in <code>.env</code> for AI generation.
        </p>
      )}
      <form className="wizard" onSubmit={submit}>
        <section className="panel stack">
          <Field label="Title">
            <input name="title" required maxLength={300} placeholder="What Would Happen If the Internet Disappeared?" />
          </Field>
          <Field label="What is this video about?" hint="Be specific about story, tone, audience and key moments. You can add more prompts later.">
            <textarea
              name="prompt" required minLength={3} maxLength={20000} rows={7} className="prompt-editor"
              placeholder="Create a 10-minute 3D animated documentary explaining what would happen if the Internet disappeared for 48 hours…"
            />
          </Field>
        </section>

        <section className="panel">
          <h2 className="panel-title">Format</h2>
          <div className="grid-2">
            <fieldset className="field">
              <legend className="field-label">Duration</legend>
              <div className="chips">
                {catalog.durations.map((d) => (
                  <button key={d} type="button" className={`chip ${duration === d ? 'chip-on' : ''}`} aria-pressed={duration === d} onClick={() => setDuration(d)}>
                    {durationLabel(d)}
                  </button>
                ))}
              </div>
              <input
                type="number" min={10} max={14400} value={duration} aria-label="Custom duration in seconds"
                onChange={(e) => setDuration(Number(e.target.value))} className="input-sm"
              />
            </fieldset>
            <fieldset className="field">
              <legend className="field-label">Aspect ratio</legend>
              <div className="aspect-picker">
                {catalog.aspect_ratios.map((a) => (
                  <button key={a.value} type="button" className={`aspect-opt ${aspect === a.value ? 'on' : ''}`} aria-pressed={aspect === a.value} onClick={() => setAspect(a.value)}>
                    <span className={`aspect-box aspect-${a.value.replace(':', 'x')}`} aria-hidden />
                    <strong>{a.value}</strong>
                    <span className="small muted">{a.label}</span>
                  </button>
                ))}
              </div>
            </fieldset>
          </div>
          <fieldset className="field">
            <legend className="field-label">Also render</legend>
            <div className="chips">
              {catalog.render_profiles.filter((p) => !p.slug.startsWith('preview')).map((p) => (
                <label key={p.slug} className="chip chip-check">
                  <input
                    type="checkbox" checked={extraProfiles.includes(p.slug) || PROFILE_FOR_ASPECT[aspect] === p.slug}
                    disabled={PROFILE_FOR_ASPECT[aspect] === p.slug}
                    onChange={(e) => setExtraProfiles((cur) => (e.target.checked ? [...cur, p.slug] : cur.filter((x) => x !== p.slug)))}
                  />
                  {p.name}
                </label>
              ))}
            </div>
          </fieldset>
        </section>

        <section className="panel">
          <h2 className="panel-title">Look</h2>
          <div className="style-grid">
            {catalog.styles.map((s) => (
              <button key={s.slug} type="button" className={`style-card ${style === s.slug ? 'on' : ''}`} aria-pressed={style === s.slug} onClick={() => setStyle(s.slug)}>
                <span className={`style-swatch sw-${s.slug}`} aria-hidden />
                <strong>{s.name}</strong>
                <span className="small muted">{s.description}</span>
              </button>
            ))}
          </div>
        </section>

        <section className="panel">
          <h2 className="panel-title">Language & audio</h2>
          <div className="grid-3">
            <Field label="Language">
              <select name="language" defaultValue="en">
                {catalog.languages.map((l) => (
                  <option key={l.code} value={l.code}>{l.name} — {l.native_name}</option>
                ))}
              </select>
            </Field>
            <Field label="Narrator voice">
              <select name="voice" defaultValue="">
                <option value="">Provider default</option>
                {voices.map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}
              </select>
            </Field>
            <Field label="Subtitles">
              <select name="subtitles" defaultValue="both">
                <option value="both">Burned-in + SRT/VTT files</option>
                <option value="burned">Burned-in only</option>
                <option value="file">Files only</option>
                <option value="none">No subtitles</option>
              </select>
            </Field>
          </div>
          <div className="row gap">
            <label className="check"><input type="checkbox" name="music" defaultChecked /> Background music</label>
            <label className="check"><input type="checkbox" name="sfx" defaultChecked /> Sound effects</label>
          </div>
        </section>

        <section className="panel">
          <div className="row-between">
            <h2 className="panel-title">Characters</h2>
            <button type="button" className="btn btn-ghost" onClick={() => setCharacters([...characters, { name: '', appearance: '', file: null }])}>
              + Add character
            </button>
          </div>
          {characters.length === 0 && <p className="muted small">Optional. The planner creates characters if the story needs them; add your own to keep a specific protagonist consistent.</p>}
          {characters.map((c, i) => (
            <div key={i} className="char-draft">
              <input aria-label="Character name" placeholder="Name" value={c.name} onChange={(e) => setCharacters(characters.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)))} />
              <input aria-label="Appearance" placeholder="Appearance, clothing, colors…" value={c.appearance} onChange={(e) => setCharacters(characters.map((x, j) => (j === i ? { ...x, appearance: e.target.value } : x)))} />
              <input aria-label="Reference image" type="file" accept="image/png,image/jpeg,image/webp" onChange={(e) => setCharacters(characters.map((x, j) => (j === i ? { ...x, file: e.target.files?.[0] ?? null } : x)))} />
              <button type="button" className="icon-btn" aria-label="Remove character" onClick={() => setCharacters(characters.filter((_, j) => j !== i))}>✕</button>
            </div>
          ))}
          {characters.some((c) => c.file) && (
            <label className="check">
              <input type="checkbox" checked={rightsOk} onChange={(e) => setRightsOk(e.target.checked)} />
              I own these images or have permission to use them, including any real person's likeness.
            </label>
          )}
        </section>

        <ErrorNote error={error} />
        <div className="wizard-actions">
          <label className="check"><input type="checkbox" name="start" defaultChecked /> Start generating immediately</label>
          <button className="btn btn-primary btn-lg" disabled={busy}>{busy ? 'Creating…' : 'Generate video'}</button>
        </div>
      </form>
    </div>
  );
}
