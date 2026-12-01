import type { Catalog, Job, Progress, Project, Structure } from '../api/types';

export const catalog: Catalog = {
  languages: [
    { code: 'en', name: 'English', native_name: 'English', direction: 'ltr', script: 'Latn', subtitle_font: 'Noto Sans' },
    { code: 'ur', name: 'Urdu', native_name: 'اردو', direction: 'rtl', script: 'Arab', subtitle_font: 'Noto Nastaliq Urdu' },
  ],
  styles: [
    { slug: 'cinematic-3d', name: 'Cinematic 3D', description: 'Film-grade CGI' },
    { slug: 'low-poly', name: 'Low Poly', description: 'Faceted' },
  ],
  aspect_ratios: [{ value: '16:9', label: 'YouTube landscape' }, { value: '9:16', label: 'Shorts' }],
  render_profiles: [
    { slug: 'youtube-1080p', name: 'YouTube 1080p (16:9)', width: 1920, height: 1080, fps: 30, aspect: '16:9', video_codec: 'h264' },
    { slug: 'shorts-1080', name: 'YouTube Shorts (9:16)', width: 1080, height: 1920, fps: 30, aspect: '9:16', video_codec: 'h264' },
  ],
  durations: [30, 60, 600],
};

export const project: Project = {
  id: 'p1', title: 'Internet blackout', description: '', status: 'generating', target_duration_s: 600,
  primary_language: 'en', visual_style: 'cinematic-3d', master_aspect: '16:9',
  settings: { music: true, sfx: true, fps: 30, max_shot_s: 6, reframe: 'blur', subtitle_mode: 'both', subtitle_style: {}, render_profiles: ['youtube-1080p'] },
  current_version: 0, created_at: '2026-11-30T10:00:00Z', updated_at: '2026-11-30T10:00:00Z',
};

const shot = (id: string, position: number, extra: Partial<Structure['chapters'][0]['scenes'][0]['shots'][0]> = {}) => ({
  id, position, action: `Action ${id}`, camera: { shot_type: 'wide', movement: 'pan left', lens: '35mm' },
  transition_in: 'cut', target_duration_s: 5, sfx: [], status: 'ready', current_take_id: `t-${id}`,
  character_ids: [], takes_count: 1,
  lines: [{ id: `l-${id}`, position: 0, language: 'en', speaker_kind: 'narrator', character_id: null, text: `Narration ${id}`, delivery: '', duration_s: 3, audio_url: null }],
  current_take: { id: `t-${id}`, version: 1, aspect: '16:9', compiled_prompt: '', duration_s: 5, provider: 'dev', model: 'dev', created_at: '', keyframe_url: null, clip_url: null, is_dev: true },
  ...extra,
});

export const structure: Structure = {
  chapters: [{
    id: 'c1', position: 0, title: 'The Silence', summary: 'Everything stops', target_duration_s: 15, status: 'ready', prompt_id: null,
    scenes: [{
      id: 's1', position: 0, title: 'Morning', summary: '', mood: 'tense', environment_id: null, target_duration_s: 15, status: 'ready',
      shots: [shot('a', 0, { character_ids: ['ch1'], sfx: ['whoosh'] }), shot('b', 1, { status: 'failed' }), shot('c', 2)],
    }],
  }],
  characters: [{ id: 'ch1', name: 'Nova', role: 'guide', description: '', appearance: 'blue', clothing: '', colors: '', personality: '', age_category: '', consistency_notes: '', voice_id: null, references: [] }],
  environments: [],
  languages: ['en'],
};

export const progress: Progress = {
  project_status: 'generating', overall: 0.5, active: true,
  stages: [
    { stage: 'planning', total: 3, completed: 3, running: 0, failed: 0, queued: 0, progress: 1, status: 'completed' },
    { stage: 'visuals', total: 6, completed: 2, running: 1, failed: 1, queued: 2, progress: 0.4, status: 'failed' },
  ],
};

export const failedJob: Job = {
  id: 'j1', kind: 'shot.clip', label: 'Animate', stage: 'visuals', status: 'failed', progress: 0, attempts: 3, max_attempts: 3,
  target_type: 'shot', target_id: 'b', provider: 'dev', model: 'dev', error: 'RuntimeError: provider timeout',
  created_at: '', started_at: null, finished_at: null, batch_id: null,
};
