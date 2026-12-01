export type Uuid = string;

export interface User { id: Uuid; email: string; display_name: string; role: string }
export interface TokenOut { access_token: string; user: User }

export interface Language {
  code: string; name: string; native_name: string; direction: 'ltr' | 'rtl'; script: string; subtitle_font: string;
}
export interface StyleOption { slug: string; name: string; description: string }
export interface RenderProfile {
  slug: string; name: string; width: number; height: number; fps: number; aspect: string; video_codec: string;
}
export interface Catalog {
  languages: Language[];
  styles: StyleOption[];
  aspect_ratios: { value: string; label: string }[];
  render_profiles: RenderProfile[];
  durations: number[];
}

export type SubtitleMode = 'none' | 'burned' | 'file' | 'both';

export interface ProjectSettings {
  narrator_voice?: string | null;
  music: boolean;
  sfx: boolean;
  fps: number;
  max_shot_s: number;
  reframe: 'blur' | 'crop' | 'pad';
  subtitle_mode: SubtitleMode;
  subtitle_style: Record<string, unknown>;
  render_profiles: string[];
}

export interface Project {
  id: Uuid; title: string; description: string; status: string; target_duration_s: number;
  primary_language: string; visual_style: string; master_aspect: string; settings: ProjectSettings;
  current_version: number; created_at: string; updated_at: string;
}
export interface ProjectSummary extends Project {
  thumbnail_url: string | null; shots_total: number; shots_ready: number; renders_completed: number;
}

export interface ProjectCreate {
  title: string; description?: string; prompt: string; target_duration_s: number; primary_language: string;
  visual_style: string; master_aspect: string; settings: Partial<ProjectSettings>;
}

export interface PromptItem { id: Uuid; position: number; kind: string; text: string; target_duration_s: number | null }

export interface Asset {
  id: Uuid; kind: string; source: string; mime_type: string; original_filename: string | null; size_bytes: number;
  duration_s: number | null; width: number | null; height: number | null; provider: string | null;
  model: string | null; is_dev_placeholder: boolean; license: Record<string, unknown>; created_at: string; url: string;
}
export interface CharacterRef { id: Uuid; kind: string; notes: string; asset: Asset }
export interface Character {
  id: Uuid; name: string; role: string; description: string; appearance: string; clothing: string; colors: string;
  personality: string; age_category: string; consistency_notes: string; voice_id: string | null;
  references: CharacterRef[];
}
export type CharacterInput = Omit<Character, 'id' | 'references'>;

export interface Environment {
  id: Uuid; name: string; description: string; lighting: string; time_of_day: string; weather: string; palette: string;
}

export interface Line {
  id: Uuid; position: number; language: string; speaker_kind: string; character_id: Uuid | null; text: string;
  delivery: string; duration_s: number | null; audio_url: string | null;
}
export interface Take {
  id: Uuid; version: number; aspect: string; compiled_prompt: string; duration_s: number | null;
  provider: string | null; model: string | null; created_at: string; keyframe_url: string | null;
  clip_url: string | null; is_dev: boolean;
}
export interface Shot {
  id: Uuid; position: number; action: string; camera: Record<string, string>; transition_in: string;
  target_duration_s: number; sfx: string[]; status: string; current_take_id: Uuid | null;
  character_ids: Uuid[]; lines: Line[]; current_take: Take | null; takes_count: number;
}
export interface Scene {
  id: Uuid; position: number; title: string; summary: string; mood: string; environment_id: Uuid | null;
  target_duration_s: number; status: string; shots: Shot[];
}
export interface Chapter {
  id: Uuid; position: number; title: string; summary: string; target_duration_s: number; status: string;
  prompt_id: Uuid | null; scenes: Scene[];
}
export interface Structure {
  chapters: Chapter[]; characters: Character[]; environments: Environment[]; languages: string[];
}

export interface StageProgress {
  stage: string; total: number; completed: number; running: number; failed: number; queued: number;
  progress: number; status: string;
}
export interface Progress { project_status: string; overall: number; stages: StageProgress[]; active: boolean }

export interface Job {
  id: Uuid; kind: string; label: string; stage: string; status: string; progress: number; attempts: number;
  max_attempts: number; target_type: string | null; target_id: Uuid | null; provider: string | null;
  model: string | null; error: string | null; created_at: string; started_at: string | null;
  finished_at: string | null; batch_id: Uuid | null;
}

export interface QCCheck { name: string; ok: boolean; detail: string; severity: string }
export interface Render {
  id: Uuid; language: string; profile: string; profile_spec: RenderProfile; subtitle_mode: SubtitleMode;
  status: string; duration_s: number | null; qc_report: { passed: boolean; checks: QCCheck[] } | null;
  error: string | null; created_at: string; completed_at: string | null; video_url: string | null;
  subtitles: { format: string; language: string; cues: number; url: string }[]; is_dev: boolean;
}

export interface PlanDoc {
  id: Uuid; kind: string; language: string; content: Record<string, unknown>; revision: number;
  edited_by_user: boolean; provider: string | null; model: string | null; updated_at: string;
}
export interface Version { id: Uuid; number: number; label: string; created_at: string }

export interface Estimate {
  duration_s: number; chapters: number; scenes: number; shots: number; narration_words: number; renders: number;
  cost_usd: { lines: Record<string, number | null>; total_known: number | null; complete: boolean };
  providers: Record<string, string>;
}

export interface ProviderInfo {
  name: string; available: string[]; model?: string; is_dev?: boolean; notes?: string; error?: string;
  voices?: { id: string; name: string; gender: string }[];
}

export interface JobEvent {
  id: number; job_id: Uuid; event: string; status: string; progress: number; message: string; kind: string;
  label: string; stage: string; target_type: string | null; target_id: Uuid | null; at: string;
}
