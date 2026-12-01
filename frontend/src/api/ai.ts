import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from './client';
import { keys } from './hooks';

export type Capability = 'llm' | 'image' | 'video' | 'tts' | 'music' | 'sfx' | 'embedding' | 'vision' | 'transcription';
export type Mode = 'cloud' | 'local' | 'hybrid' | 'offline';

export interface AIModelRow {
  id: string; provider_id: string; capability: Capability; model_name: string; display_name: string;
  description: string; enabled: boolean; quality_tier: number; speed_tier: number; priority: number;
  context_window: number | null; max_output_tokens: number | null; languages: string[]; modalities: string[];
  cost: Record<string, unknown>; requirements: Record<string, unknown>; config: Record<string, unknown>; source: string;
}
export interface Health { status: string; detail: string; latency_ms: number | null; checked_at: string | null }
export interface AIProviderRow {
  id: string; slug: string; display_name: string; adapter: string; adapter_version: number; adapter_available: boolean;
  capabilities: Capability[]; location: string; effective_location: string; base_url: string | null;
  secret_ref: string | null; secret_configured: boolean | null; config: Record<string, unknown>; enabled: boolean;
  source: string; is_dev: boolean; health: Health; models: AIModelRow[];
}
export interface CandidateOut {
  model_id: string; provider: string; model: string; display_name: string; location: string; eligible: boolean;
  reasons: string[]; pinned: boolean;
}
export interface CapabilityPolicy { models?: string[]; location?: 'any' | 'local' | 'cloud'; fallback?: boolean; inherit?: boolean; source?: string }
export interface PolicyRow {
  mode: string; profile: string; fallback: string; allow_dev: boolean | null; capabilities: Record<string, CapabilityPolicy>;
}
export interface EffectivePolicy {
  mode: Mode; profile: string; fallback: string; allow_dev: boolean; capabilities: Record<string, CapabilityPolicy>;
  system_offline: boolean; sources: Record<string, string>;
}
export interface RoutingPreview {
  policy: EffectivePolicy;
  capabilities: Record<Capability, { chain: CandidateOut[]; candidates: CandidateOut[]; available: boolean; location_pref: string }>;
}
export interface AdapterInfo {
  key: string; version: number; display_name: string; description: string; capabilities: Capability[];
  default_location: string; default_base_url: string | null; secret: string; discovery: boolean; config_keys: string[];
}
export interface Hardware {
  cpu_count: number | null; ram_total_gb: number | null; ram_available_gb: number | null; cuda: boolean;
  vram_total_gb: number; gpus: { name: string; vram_total_gb: number }[]; gpu_detection: string;
}
export interface AIOverview {
  system_policy: PolicyRow;
  env_locks: { mode: boolean; profile: boolean; fallback: boolean; allow_dev: boolean; capabilities: string[] };
  routing: RoutingPreview; providers: AIProviderRow[]; adapters: AdapterInfo[]; hardware: Hardware;
  options: { modes: string[]; profiles: string[]; fallbacks: string[]; locations: string[]; capabilities: Capability[] };
}
export interface GenerationRecord {
  id: string; capability: string; task: string; target_type: string | null; target_id: string | null; provider: string;
  adapter: string; adapter_version: number; model: string; model_version: string | null; location: string;
  is_dev: boolean; legacy: boolean; created_at: string; seed: number | null; parameters: Record<string, unknown>;
  prompt: string; system_prompt: string; prompt_hash: string; config_hash: string; output: Record<string, unknown>;
  attempts: { provider: string; model: string; error: string; kind: string }[];
  routing: Record<string, unknown>; usage: Record<string, unknown>;
}
export interface PolicyUpdate {
  mode?: string; profile?: string; fallback?: string; allow_dev?: boolean | null;
  capabilities?: Record<string, CapabilityPolicy>;
}

export const CAPABILITY_LABELS: Record<Capability, string> = {
  llm: 'LLM (planning & script)', image: 'Image', video: 'Video', tts: 'Speech (TTS)', music: 'Music', sfx: 'Sound effects',
  embedding: 'Embeddings', vision: 'Vision', transcription: 'Transcription',
};

const AI_KEY = ['ai'] as const;

export const useAIOverview = () =>
  useQuery({ queryKey: AI_KEY, queryFn: () => api<AIOverview>('/api/ai/overview'), refetchInterval: 30_000 });

function useAIMutation<V, R = unknown>(fn: (v: V) => Promise<R>) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: AI_KEY });
      qc.invalidateQueries({ queryKey: keys.providers });
    },
  });
}

export const useUpdateSystemPolicy = () =>
  useAIMutation((body: PolicyUpdate) => api('/api/ai/policy', { method: 'PUT', json: body }));
export const useCreateProvider = () =>
  useAIMutation((body: Record<string, unknown>) => api<AIProviderRow>('/api/ai/providers', { method: 'POST', json: body }));
export const useUpdateProvider = () =>
  useAIMutation((v: { id: string; patch: Record<string, unknown> }) =>
    api<AIProviderRow>(`/api/ai/providers/${v.id}`, { method: 'PATCH', json: v.patch }));
export const useDeleteProvider = () =>
  useAIMutation((id: string) => api(`/api/ai/providers/${id}`, { method: 'DELETE' }));
export const useTestProvider = () =>
  useAIMutation((id: string) =>
    api<{ status: string; detail: string; latency_ms: number | null }>(`/api/ai/providers/${id}/test`, { method: 'POST' }));
export const useDiscover = () =>
  useAIMutation((id: string) =>
    api<{ found: { model_name: string; capability: string; new: boolean }[] }>(`/api/ai/providers/${id}/discover`, { method: 'POST' }));
export const useRegisterModel = () =>
  useAIMutation((v: { providerId: string; body: Record<string, unknown> }) =>
    api(`/api/ai/providers/${v.providerId}/models`, { method: 'POST', json: v.body }));
export const useUpdateModel = () =>
  useAIMutation((v: { id: string; patch: Partial<AIModelRow> }) =>
    api(`/api/ai/models/${v.id}`, { method: 'PATCH', json: v.patch }));
export const useDeleteModel = () => useAIMutation((id: string) => api(`/api/ai/models/${id}`, { method: 'DELETE' }));
export const useTestModel = () =>
  useAIMutation((id: string) =>
    api<{ ok: boolean; output?: string; error?: string; model_version?: string }>(`/api/ai/models/${id}/test`, { method: 'POST' }));

export const useProjectAI = (projectId: string) =>
  useQuery({
    queryKey: keys.sub(projectId, 'ai'),
    queryFn: () => api<{ policy: PolicyRow; routing: RoutingPreview }>(`/api/projects/${projectId}/ai`),
  });

export function useSetProjectAI(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: PolicyUpdate) => api(`/api/projects/${projectId}/ai`, { method: 'PUT', json: body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.project(projectId) }),
  });
}

export const useShotGenerations = (projectId: string, shotId: string) =>
  useQuery({
    queryKey: keys.sub(projectId, 'generations', shotId),
    queryFn: () => api<GenerationRecord[]>(`/api/projects/${projectId}/shots/${shotId}/generations`),
  });
