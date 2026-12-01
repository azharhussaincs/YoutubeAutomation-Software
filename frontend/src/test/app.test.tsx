import { describe, expect, it } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Route, Routes } from 'react-router-dom';
import NewProjectPage from '../pages/NewProjectPage';
import Timeline, { flatten } from '../features/project/Timeline';
import ProductionPanel from '../features/project/ProductionPanel';
import { StatusBadge } from '../components/ui';
import { formatDuration } from '../lib/format';
import { catalog, failedJob, progress, project, structure } from './fixtures';
import { mockFetch, wrap } from './utils';

describe('format', () => {
  it('formats durations', () => {
    expect(formatDuration(65)).toBe('1:05');
    expect(formatDuration(3725)).toBe('1:02:05');
    expect(formatDuration(null)).toBe('—');
  });
});

describe('StatusBadge', () => {
  it('shows a live indicator for running work', () => {
    const { container } = render(<StatusBadge status="running" />);
    expect(screen.getByText('running')).toHaveClass('badge-live');
    expect(container.querySelector('.pulse')).not.toBeNull();
  });
});

describe('New project wizard', () => {
  it('creates the project with chosen format, style, language and starts generation', async () => {
    const calls = mockFetch({
      'GET /api/meta/catalog': catalog,
      'GET /api/meta/providers': { tts: { name: 'dev', available: ['dev'], is_dev: true, voices: [{ id: 'dev-low', name: 'Dev Low', gender: 'male' }] } },
      'POST /api/projects/p1/generate': { batch_id: 'b' },
      'POST /api/projects': project,
    });
    const user = userEvent.setup();
    render(wrap(
      <Routes>
        <Route path="/new" element={<NewProjectPage />} />
        <Route path="/projects/:id" element={<p>project page</p>} />
      </Routes>, '/new'));

    await screen.findByText(/Development providers are active/);
    await user.type(screen.getByLabelText('Title'), 'Internet blackout');
    await user.type(screen.getByLabelText(/What is this video about/), 'What if the Internet vanished for 48 hours?');
    await user.click(screen.getByRole('button', { name: /9:16/ }));
    await user.click(screen.getByRole('button', { name: /Low Poly/ }));
    await user.selectOptions(screen.getByLabelText('Language'), 'ur');
    await user.selectOptions(screen.getByLabelText('Narrator voice'), 'dev-low');
    await user.click(screen.getByRole('button', { name: 'Generate video' }));

    await screen.findByText('project page');
    const create = calls.find((c) => c.method === 'POST' && c.url === '/api/projects')!;
    expect(create.body).toMatchObject({
      title: 'Internet blackout', master_aspect: '9:16', visual_style: 'low-poly', primary_language: 'ur',
      target_duration_s: 600,
      settings: { narrator_voice: 'dev-low', render_profiles: ['shorts-1080'], subtitle_mode: 'both', music: true },
    });
    expect(calls.some((c) => c.url === '/api/projects/p1/generate')).toBe(true);
  });
});

describe('Timeline', () => {
  it('lays out shots sequentially with real durations and all tracks', async () => {
    const flat = flatten(structure);
    expect(flat.map((f) => f.start)).toEqual([0, 5, 10]);
    let picked = '';
    render(<Timeline structure={structure} selected="b" onSelect={(id) => { picked = id; }} />);
    for (const t of ['Video', 'Characters', 'Narration', 'Music', 'SFX', 'Subtitles']) expect(screen.getByText(t)).toBeInTheDocument();
    const clip = screen.getByRole('listitem', { name: /Shot 2.*failed/ });
    expect(clip).toHaveClass('selected', 'status-failed');
    await userEvent.click(screen.getByRole('listitem', { name: /Shot 3/ }));
    expect(picked).toBe('c');
    expect(screen.getByText('Nova')).toBeInTheDocument();
    expect(screen.getByText('♪ tense')).toBeInTheDocument();
  });
});

describe('Production panel', () => {
  it('shows stage progress and retries a failed job', async () => {
    const calls = mockFetch({
      'GET /api/projects/p1/progress': progress,
      'GET /api/projects/p1/jobs': [failedJob],
      'GET /api/projects/p1/estimate': { duration_s: 600, chapters: 7, scenes: 15, shots: 100, narration_words: 1275, renders: 1, cost_usd: { lines: {}, total_known: null, complete: false }, providers: { llm: 'dev' } },
      'GET /api/projects/p1/prompts': [{ id: 'q1', position: 0, kind: 'initial', text: 'Intro', target_duration_s: null }],
      'POST /api/projects/p1/jobs/j1/retry': { ...failedJob, status: 'queued' },
    });
    render(wrap(<ProductionPanel project={project} feed={[]} />));
    expect(await screen.findByText('Story & planning')).toBeInTheDocument();
    expect(screen.getByText('50%')).toBeInTheDocument();
    const attention = (await screen.findByText('Needs attention')).closest('section')!;
    expect(within(attention).getByText(/provider timeout/)).toBeInTheDocument();
    await userEvent.click(within(attention).getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.url.endsWith('/jobs/j1/retry'))).toBe(true));
    expect(screen.getByText('Unknown')).toBeInTheDocument(); // no fake pricing
  });
});
