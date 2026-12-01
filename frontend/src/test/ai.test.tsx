import { describe, expect, it } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Route, Routes } from 'react-router-dom';
import type { AIOverview, GenerationRecord } from '../api/ai';
import AppShell from '../components/AppShell';
import { AuthProvider } from '../auth/AuthContext';
import SettingsPage from '../pages/SettingsPage';
import GenerationAudit from '../features/project/GenerationAudit';
import { structure } from './fixtures';
import { mockFetch, wrap } from './utils';

const cand = (o: Partial<{ model: string; provider: string; location: string }>) => ({
  model_id: o.model ?? 'm', provider: o.provider ?? 'ollama', model: o.model ?? 'qwen', display_name: o.model ?? 'qwen',
  location: o.location ?? 'local', eligible: true, reasons: [], pinned: false,
});
const caps = ['llm', 'image', 'video', 'tts', 'music', 'sfx', 'embedding', 'vision', 'transcription'] as const;

function overview(mode = 'hybrid'): AIOverview {
  const capabilities = Object.fromEntries(caps.map((c) => [c, {
    chain: c === 'llm' ? [cand({ model: 'qwen2.5:7b' })] : c === 'vision' ? [] : [cand({ model: `dev-${c}`, provider: 'dev', location: 'dev' })],
    candidates: [], available: c !== 'vision', location_pref: 'any',
  }]));
  return {
    system_policy: { mode, profile: 'balanced', fallback: 'chain', allow_dev: true, capabilities: {} },
    env_locks: { mode: false, profile: false, fallback: false, allow_dev: false, capabilities: [] },
    routing: { policy: { mode, profile: 'balanced', fallback: 'chain', allow_dev: true, capabilities: {}, system_offline: mode === 'offline', sources: {} }, capabilities } as unknown as AIOverview['routing'],
    providers: [{
      id: 'p1', slug: 'ollama', display_name: 'Ollama', adapter: 'ollama', adapter_version: 1, adapter_available: true,
      capabilities: ['llm', 'embedding'], location: 'local', effective_location: 'local', base_url: 'http://localhost:11434',
      secret_ref: null, secret_configured: null, config: {}, enabled: true, source: 'env', is_dev: false,
      health: { status: 'online', detail: 'Ollama 0.30', latency_ms: 4, checked_at: null },
      models: [{ id: 'm1', provider_id: 'p1', capability: 'llm', model_name: 'qwen2.5:7b', display_name: 'qwen2.5:7b', description: '',
        enabled: true, quality_tier: 2, speed_tier: 2, priority: 50, context_window: 32768, max_output_tokens: null, languages: [],
        modalities: [], cost: {}, requirements: {}, config: {}, source: 'discovered' }],
    }],
    adapters: [{ key: 'ollama', version: 1, display_name: 'Ollama', description: 'Local', capabilities: ['llm'], default_location: 'local',
      default_base_url: 'http://localhost:11434', secret: 'optional', discovery: true, config_keys: [] }],
    hardware: { cpu_count: 12, ram_total_gb: 15, ram_available_gb: 8, cuda: false, vram_total_gb: 0, gpus: [], gpu_detection: 'none available' },
    options: { modes: ['cloud', 'local', 'hybrid', 'offline'], profiles: ['high_quality', 'balanced', 'fast', 'local', 'offline', 'custom'],
      fallbacks: ['chain', 'none'], locations: ['any', 'local', 'cloud'], capabilities: [...caps] },
  };
}

describe('AI settings', () => {
  it('shows providers with health/location, routing chains, and changes the mode', async () => {
    localStorage.setItem('studio.token', 't');
    const calls = mockFetch({
      'GET /api/auth/me': { id: 'u', email: 'a@b.c', display_name: 'Admin', role: 'admin' },
      'GET /api/ai/overview': overview(),
      'PUT /api/ai/policy': {},
      'POST /api/ai/providers/p1/test': { status: 'online', detail: 'ok', latency_ms: 3 },
    });
    render(wrap(<AuthProvider><SettingsPage /></AuthProvider>));
    const card = (await screen.findByText('Ollama', { selector: 'strong' })).closest('article')!;
    expect(within(card).getByText('Online')).toBeInTheDocument();
    expect(within(card).getByText('Local')).toBeInTheDocument();
    expect(screen.getAllByText('Development / Test', { selector: '.loc' }).length).toBeGreaterThan(0);
    expect(screen.getAllByText('No model registered').length).toBeGreaterThan(0); // vision has none
    expect(document.body.textContent).not.toMatch(/sk-|api_key=/i);
    await userEvent.click(screen.getByRole('radio', { name: /Offline/ }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT' && (c.body as { mode: string }).mode === 'offline')).toBe(true));
    await userEvent.click(within(card).getByRole('button', { name: 'Test connection' }));
    await waitFor(() => expect(calls.some((c) => c.url === '/api/ai/providers/p1/test')).toBe(true));
  });

  it('shows the OFFLINE MODE banner with available local models', async () => {
    localStorage.setItem('studio.token', 't');
    mockFetch({
      'GET /api/auth/me': { id: 'u', email: 'a@b.c', display_name: 'Admin', role: 'admin' },
      'GET /api/ai/overview': overview('offline'),
    });
    render(wrap(<AuthProvider><Routes><Route element={<AppShell />}><Route index element={<p>home</p>} /></Route></Routes></AuthProvider>));
    const banner = await screen.findByRole('status');
    expect(banner).toHaveTextContent('OFFLINE MODE');
    expect(banner).toHaveTextContent('qwen2.5:7b');
  });
});

describe('Generation audit', () => {
  it('lists provider, model, mode and timestamp per generated artifact', async () => {
    const rec = (o: Partial<GenerationRecord>): GenerationRecord => ({
      id: Math.random().toString(), capability: 'image', task: 'keyframe', target_type: 'shot', target_id: 'a', provider: 'comfy',
      adapter: 'openai_compatible', adapter_version: 1, model: 'sdxl', model_version: 'v1.0', location: 'local', is_dev: false,
      legacy: false, created_at: new Date().toISOString(), seed: 42, parameters: {}, prompt: 'a city at dusk', system_prompt: '',
      prompt_hash: 'abc', config_hash: 'def', output: {}, attempts: [], routing: {}, usage: {}, ...o,
    });
    mockFetch({
      'GET /api/projects/p1/shots/a/generations': [
        rec({}), rec({ capability: 'tts', provider: 'dev', model: 'dev-tone-voice-1', location: 'dev', is_dev: true }),
      ],
    });
    render(wrap(<GenerationAudit projectId="p1" shot={structure.chapters[0].scenes[0].shots[0]} />));
    const row = await screen.findByRole('button', { name: /sdxl/ });
    expect(row).toHaveTextContent('Local');
    expect(screen.getByRole('button', { name: /dev-tone-voice-1/ })).toHaveTextContent('Development / Test');
    await userEvent.click(row);
    expect(screen.getByText(/version v1.0/)).toBeInTheDocument();
    expect(screen.getByText('42')).toBeInTheDocument();
  });
});
