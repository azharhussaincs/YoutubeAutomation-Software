import { useMemo, useState } from 'react';
import type { Character, Shot, Structure } from '../../api/types';
import { formatDuration } from '../../lib/format';

export interface FlatShot {
  shot: Shot;
  chapterIdx: number;
  chapterTitle: string;
  sceneIdx: number;
  sceneTitle: string;
  sceneMood: string;
  start: number;
  duration: number;
  label: string;
}

export function flatten(structure: Structure): FlatShot[] {
  const out: FlatShot[] = [];
  let t = 0;
  structure.chapters.forEach((ch, ci) =>
    ch.scenes.forEach((sc, si) =>
      sc.shots.forEach((sh) => {
        const voice = sh.lines.reduce((a, l) => a + (l.duration_s ?? 0), 0);
        const duration = Math.max(sh.current_take?.duration_s ?? sh.target_duration_s, voice ? voice + 0.8 : 0);
        out.push({
          shot: sh, chapterIdx: ci, chapterTitle: ch.title, sceneIdx: si, sceneTitle: sc.title, sceneMood: sc.mood,
          start: t, duration, label: `Ch ${ci + 1} · Sc ${si + 1} · Shot ${sh.position + 1}`,
        });
        t += duration;
      }),
    ),
  );
  return out;
}

const TRACKS = ['Video', 'Characters', 'Narration', 'Music', 'SFX', 'Subtitles'] as const;

interface Props {
  structure: Structure;
  selected: string | null;
  onSelect: (shotId: string) => void;
}

export default function Timeline({ structure, selected, onSelect }: Props) {
  const [zoom, setZoom] = useState(14); // px per second
  const shots = useMemo(() => flatten(structure), [structure]);
  const total = shots.length ? shots[shots.length - 1].start + shots[shots.length - 1].duration : 0;
  const chars = useMemo(() => new Map<string, Character>(structure.characters.map((c) => [c.id, c])), [structure]);
  const width = Math.max(600, total * zoom);
  const tickEvery = zoom > 30 ? 5 : zoom > 10 ? 15 : zoom > 4 ? 30 : 60;

  const chapters = useMemo(() => {
    const groups: { title: string; start: number; duration: number }[] = [];
    for (const s of shots) {
      const last = groups[groups.length - 1];
      if (last && last.title === s.chapterTitle) last.duration += s.duration;
      else groups.push({ title: s.chapterTitle, start: s.start, duration: s.duration });
    }
    return groups;
  }, [shots]);
  const moods = useMemo(() => {
    const groups: { mood: string; start: number; duration: number }[] = [];
    for (const s of shots) {
      const last = groups[groups.length - 1];
      if (last && last.mood === s.sceneMood) last.duration += s.duration;
      else groups.push({ mood: s.sceneMood || 'score', start: s.start, duration: s.duration });
    }
    return groups;
  }, [shots]);

  const px = (sec: number) => `${sec * zoom}px`;

  return (
    <section className="timeline" aria-label="Timeline">
      <div className="timeline-toolbar">
        <strong>{shots.length} shots</strong>
        <span className="muted">{formatDuration(total)}</span>
        <label className="row gap-sm small muted">
          Zoom
          <input type="range" min={2} max={60} value={zoom} onChange={(e) => setZoom(Number(e.target.value))} />
        </label>
      </div>
      <div className="timeline-body">
        <div className="track-labels" aria-hidden>
          <div className="track-label ruler-label" />
          <div className="track-label chapter-label">Chapters</div>
          {TRACKS.map((t) => <div key={t} className="track-label">{t}</div>)}
        </div>
        <div className="timeline-scroll">
          <div className="timeline-canvas" style={{ width }}>
            <div className="ruler">
              {Array.from({ length: Math.floor(total / tickEvery) + 1 }, (_, i) => (
                <span key={i} className="tick" style={{ left: px(i * tickEvery) }}>{formatDuration(i * tickEvery)}</span>
              ))}
            </div>
            <div className="track track-chapters">
              {chapters.map((c, i) => (
                <div key={i} className="clip clip-chapter" style={{ left: px(c.start), width: px(c.duration) }} title={c.title}>{c.title}</div>
              ))}
            </div>
            {/* VIDEO */}
            <div className="track" role="list">
              {shots.map((s) => (
                <button
                  key={s.shot.id} type="button" role="listitem"
                  className={`clip clip-video status-${s.shot.status} ${selected === s.shot.id ? 'selected' : ''}`}
                  style={{ left: px(s.start), width: px(s.duration) }}
                  onClick={() => onSelect(s.shot.id)} aria-label={`${s.label}, ${formatDuration(s.duration)}, ${s.shot.status}`}
                  title={s.shot.action}
                >
                  {s.shot.current_take?.keyframe_url && <img src={s.shot.current_take.keyframe_url} alt="" loading="lazy" />}
                  <span className="clip-label">{s.shot.position + 1}</span>
                </button>
              ))}
            </div>
            {/* CHARACTERS */}
            <div className="track">
              {shots.filter((s) => s.shot.character_ids.length).map((s) => (
                <div key={s.shot.id} className="clip clip-char" style={{ left: px(s.start), width: px(s.duration) }}>
                  {s.shot.character_ids.map((id) => chars.get(id)?.name).join(', ')}
                </div>
              ))}
            </div>
            {/* NARRATION / DIALOGUE */}
            <div className="track">
              {shots.flatMap((s) => {
                let off = 0.25;
                return s.shot.lines.map((l) => {
                  const d = l.duration_s ?? 0;
                  const el = (
                    <div key={l.id} className={`clip ${l.character_id ? 'clip-dialogue' : 'clip-voice'} ${d ? '' : 'missing'}`}
                      style={{ left: px(s.start + off), width: px(Math.max(d, 0.3)) }} title={l.text}>
                      <span className="wave" aria-hidden />
                    </div>
                  );
                  off += d + 0.2;
                  return el;
                });
              })}
            </div>
            {/* MUSIC */}
            <div className="track">
              {moods.map((m, i) => (
                <div key={i} className="clip clip-music" style={{ left: px(m.start), width: px(m.duration) }}>♪ {m.mood}</div>
              ))}
            </div>
            {/* SFX */}
            <div className="track">
              {shots.filter((s) => s.shot.sfx.length).map((s) => (
                <div key={s.shot.id} className="clip clip-sfx" style={{ left: px(s.start), width: px(Math.min(1.5, s.duration)) }} title={s.shot.sfx.join(', ')}>
                  ✦
                </div>
              ))}
            </div>
            {/* SUBTITLES */}
            <div className="track">
              {shots.filter((s) => s.shot.lines.length).map((s) => (
                <div key={s.shot.id} className="clip clip-sub" style={{ left: px(s.start + 0.25), width: px(Math.max(0.5, s.duration - 0.5)) }}>
                  {s.shot.lines[0].text}
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
