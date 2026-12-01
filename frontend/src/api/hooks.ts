import { useEffect } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, tokenStore } from './client';
import type {
  Catalog, Character, CharacterInput, CharacterRef, Estimate, Job, JobEvent, PlanDoc, Progress, Project,
  ProjectCreate, ProjectSummary, PromptItem, ProviderInfo, Render, Shot, Structure, SubtitleMode, Take, Version,
} from './types';

export const keys = {
  catalog: ['catalog'] as const,
  providers: ['providers'] as const,
  projects: ['projects'] as const,
  project: (id: string) => ['project', id] as const,
  sub: (id: string, part: string, ...rest: unknown[]) => ['project', id, part, ...rest] as const,
};

export const useCatalog = () =>
  useQuery({ queryKey: keys.catalog, queryFn: () => api<Catalog>('/api/meta/catalog'), staleTime: Infinity });

export const useProviders = () =>
  useQuery({ queryKey: keys.providers, queryFn: () => api<Record<string, ProviderInfo>>('/api/meta/providers') });

export const useProjects = () =>
  useQuery({ queryKey: keys.projects, queryFn: () => api<ProjectSummary[]>('/api/projects') });

export const useProject = (id: string) =>
  useQuery({ queryKey: keys.project(id), queryFn: () => api<Project>(`/api/projects/${id}`) });

export const useStructure = (id: string, language?: string) =>
  useQuery({
    queryKey: keys.sub(id, 'structure', language ?? ''),
    queryFn: () => api<Structure>(`/api/projects/${id}/structure${language ? `?language=${language}` : ''}`),
  });

export const useProgress = (id: string) =>
  useQuery({
    queryKey: keys.sub(id, 'progress'),
    queryFn: () => api<Progress>(`/api/projects/${id}/progress`),
    refetchInterval: (q) => (q.state.data?.active ? 3000 : false),
  });

export const useJobs = (id: string) =>
  useQuery({ queryKey: keys.sub(id, 'jobs'), queryFn: () => api<Job[]>(`/api/projects/${id}/jobs`) });

export const useRenders = (id: string) =>
  useQuery({ queryKey: keys.sub(id, 'renders'), queryFn: () => api<Render[]>(`/api/projects/${id}/renders`) });

export const usePrompts = (id: string) =>
  useQuery({ queryKey: keys.sub(id, 'prompts'), queryFn: () => api<PromptItem[]>(`/api/projects/${id}/prompts`) });

export const useDocuments = (id: string) =>
  useQuery({ queryKey: keys.sub(id, 'documents'), queryFn: () => api<PlanDoc[]>(`/api/projects/${id}/documents`) });

export const useVersions = (id: string) =>
  useQuery({ queryKey: keys.sub(id, 'versions'), queryFn: () => api<Version[]>(`/api/projects/${id}/versions`) });

export const useEstimate = (id: string) =>
  useQuery({ queryKey: keys.sub(id, 'estimate'), queryFn: () => api<Estimate>(`/api/projects/${id}/estimate`) });

export const useTakes = (id: string, shotId: string | null) =>
  useQuery({
    queryKey: keys.sub(id, 'takes', shotId),
    queryFn: () => api<Take[]>(`/api/projects/${id}/shots/${shotId}/takes`),
    enabled: !!shotId,
  });

function useInvalidateProject(id: string) {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ queryKey: keys.project(id) });
}

export function useCreateProject() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ProjectCreate) => api<Project>('/api/projects', { method: 'POST', json: body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.projects }),
  });
}

/** Generic project-scoped mutation that refreshes all project queries afterwards. */
export function useProjectAction<TVars = void, TOut = unknown>(
  id: string,
  fn: (vars: TVars) => { path: string; method?: string; json?: unknown; body?: BodyInit },
) {
  const invalidate = useInvalidateProject(id);
  return useMutation({
    mutationFn: (vars: TVars) => {
      const { path, method = 'POST', json, body } = fn(vars);
      return api<TOut>(`/api/projects/${id}${path}`, { method, json, body });
    },
    onSuccess: invalidate,
  });
}

export const useGenerate = (id: string) => useProjectAction(id, () => ({ path: '/generate', json: {} }));
export const useCancel = (id: string) => useProjectAction(id, () => ({ path: '/cancel' }));
export const useRetryFailed = (id: string) => useProjectAction(id, () => ({ path: '/jobs/retry-failed' }));
export const useRetryJob = (id: string) => useProjectAction<string>(id, (jobId) => ({ path: `/jobs/${jobId}/retry` }));
export const useExtend = (id: string) =>
  useProjectAction<{ prompt: string; duration_s: number }>(id, (v) => ({ path: '/extend', json: v }));
export const useLocalize = (id: string) =>
  useProjectAction<{ language: string }>(id, (v) => ({ path: '/localize', json: v }));
export const useCreateRender = (id: string) =>
  useProjectAction<{ profile: string; language?: string; subtitle_mode: SubtitleMode }, Render>(id, (v) => ({
    path: '/renders', json: v,
  }));
export const useAddPrompt = (id: string) =>
  useProjectAction<{ text: string }>(id, (v) => ({ path: '/prompts', json: v }));
export const useEditPrompt = (id: string) =>
  useProjectAction<{ promptId: string; text: string }>(id, (v) => ({
    path: `/prompts/${v.promptId}`, method: 'PATCH', json: { text: v.text },
  }));
export const useDeletePrompt = (id: string) =>
  useProjectAction<string>(id, (pid) => ({ path: `/prompts/${pid}`, method: 'DELETE' }));
export const useReorderPrompts = (id: string) =>
  useProjectAction<string[]>(id, (ids) => ({ path: '/prompts/reorder', json: { ids } }));
export const useRegenerateShot = (id: string) =>
  useProjectAction<{ shotId: string; visual: boolean; voice: boolean }>(id, (v) => ({
    path: `/shots/${v.shotId}/regenerate`, json: { visual: v.visual, voice: v.voice },
  }));
export const useRegenerateScene = (id: string) =>
  useProjectAction<{ sceneId: string }>(id, (v) => ({ path: `/scenes/${v.sceneId}/regenerate`, json: { visual: true } }));
export const useEditShot = (id: string) =>
  useProjectAction<{ shotId: string; patch: Partial<Shot> }, Shot>(id, (v) => ({
    path: `/shots/${v.shotId}`, method: 'PATCH', json: v.patch,
  }));
export const useEditLine = (id: string) =>
  useProjectAction<{ lineId: string; text: string }>(id, (v) => ({
    path: `/lines/${v.lineId}`, method: 'PATCH', json: { text: v.text },
  }));
export const useSelectTake = (id: string) =>
  useProjectAction<{ shotId: string; takeId: string }>(id, (v) => ({
    path: `/shots/${v.shotId}/select-take`, json: { take_id: v.takeId },
  }));
export const useDeleteShot = (id: string) =>
  useProjectAction<string>(id, (shotId) => ({ path: `/shots/${shotId}`, method: 'DELETE' }));
export const useReorderShots = (id: string) =>
  useProjectAction<{ sceneId: string; ids: string[] }>(id, (v) => ({ path: `/scenes/${v.sceneId}/reorder`, json: { ids: v.ids } }));
export const useCreateCharacter = (id: string) =>
  useProjectAction<Partial<CharacterInput>, Character>(id, (v) => ({ path: '/characters', json: v }));
export const useUpdateCharacter = (id: string) =>
  useProjectAction<{ characterId: string; patch: Partial<CharacterInput> }, Character>(id, (v) => ({
    path: `/characters/${v.characterId}`, method: 'PATCH', json: v.patch,
  }));
export const useDeleteCharacter = (id: string) =>
  useProjectAction<string>(id, (cid) => ({ path: `/characters/${cid}`, method: 'DELETE' }));
export const useUploadReference = (id: string) =>
  useProjectAction<{ characterId: string; file: File; notes: string }, CharacterRef>(id, (v) => {
    const fd = new FormData();
    fd.append('file', v.file);
    fd.append('notes', v.notes);
    fd.append('rights_confirmed', 'true');
    return { path: `/characters/${v.characterId}/references`, body: fd };
  });
export const useSaveDocument = (id: string) =>
  useProjectAction<{ kind: string; content: Record<string, unknown> }>(id, (v) => ({
    path: `/documents/${v.kind}`, method: 'PATCH', json: { content: v.content },
  }));
export const useCreateVersion = (id: string) =>
  useProjectAction<string>(id, (label) => ({ path: '/versions', json: { label } }));
export const useRevertVersion = (id: string) =>
  useProjectAction<number>(id, (n) => ({ path: `/versions/${n}/revert` }));

/**
 * Subscribe to the project's Server-Sent Events stream and refresh affected queries.
 * EventSource cannot send headers, so the token is passed as a query parameter.
 */
export function useProjectEvents(id: string, onEvent?: (e: JobEvent) => void) {
  const qc = useQueryClient();
  useEffect(() => {
    const token = tokenStore.get();
    if (!token) return;
    const es = new EventSource(`/api/projects/${id}/events?token=${encodeURIComponent(token)}`);
    let timer: ReturnType<typeof setTimeout> | null = null;
    const flush = () => {
      timer = null;
      qc.invalidateQueries({ queryKey: keys.project(id) });
    };
    es.addEventListener('job', (msg) => {
      const ev = JSON.parse((msg as MessageEvent).data) as JobEvent;
      onEvent?.(ev);
      // Coalesce bursts of events into one refresh.
      if (!timer) timer = setTimeout(flush, ev.event === 'progress' ? 1500 : 400);
    });
    return () => {
      es.close();
      if (timer) clearTimeout(timer);
    };
  }, [id, qc, onEvent]);
}
