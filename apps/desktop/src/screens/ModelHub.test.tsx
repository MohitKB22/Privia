import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { CloudProvider, ModelHubState } from '@/lib/types';
import { ModelHub } from './ModelHub';

const KEY = 'testkey-gemini-testkey-gemini';

function provider(id: string, patch: Partial<CloudProvider> = {}): CloudProvider {
  return {
    id,
    label: id === 'gemini' ? 'Google Gemini' : id === 'groq' ? 'Groq' : 'OpenRouter',
    location: 'cloud',
    default_model: `${id}-default`,
    env_var: `${id.toUpperCase()}_API_KEY`,
    key_url: `https://${id}.example/keys`,
    docs_url: `https://${id}.example/docs`,
    privacy_note: `Your messages are sent to ${id}.`,
    limits_note: 'Free tier with limits.',
    warning: id === 'gemini' ? 'Do not send sensitive information on the free tier.' : '',
    tags: [],
    configured: false,
    key_source: null,
    model: `${id}-default`,
    selected: false,
    fallback: false,
    ...patch,
  };
}

function hub(patch: Partial<ModelHubState> = {}): ModelHubState {
  return {
    local: {
      id: 'ollama',
      label: 'Ollama',
      location: 'local',
      provider: 'ollama',
      model: 'llama3.1:8b',
      ollama_url: 'http://127.0.0.1:11434',
    },
    providers: [provider('gemini'), provider('groq'), provider('openrouter')],
    routing: { mode: 'local_first', cloud_provider: null, fallback: [] },
    cloud_enabled: false,
    cloud_permission: false,
    data_leaving_device: false,
    ...patch,
  };
}

const calls: { url: string; method: string; body: string | null }[] = [];

function serve(responses: Record<string, () => unknown>) {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((url: string, init: RequestInit = {}) => {
      const path = new URL(url, 'http://localhost').pathname;
      const method = init.method ?? 'GET';
      calls.push({ url: path, method, body: (init.body as string) ?? null });
      const make = responses[`${method} ${path}`];
      const body = make ? make() : { error: { code: 'NOT_FOUND', message: 'no' } };
      return Promise.resolve(new Response(JSON.stringify(body), { status: make ? 200 : 404 }));
    }),
  );
}

describe('AI Model Hub', () => {
  beforeEach(() => {
    calls.length = 0;
  });

  it('shows where data goes and that cloud is off, before any key exists', async () => {
    serve({ 'GET /api/v1/models/providers': () => hub() });
    render(<ModelHub />);
    expect(await screen.findByText('Google Gemini')).toBeInTheDocument();
    expect(screen.getByText('Your messages are sent to gemini.')).toBeInTheDocument();
    expect(
      screen.getByText('Do not send sensitive information on the free tier.'),
    ).toBeInTheDocument();
    expect(screen.getByText('No message is sent to any provider.')).toBeInTheDocument();
    expect(screen.getAllByText('Not set up')).toHaveLength(3);
  });

  it('sends a key once, clears the field, and never shows it again', async () => {
    serve({
      'GET /api/v1/models/providers': () => hub(),
      'PUT /api/v1/models/providers/gemini/key': () =>
        hub({
          providers: [
            provider('gemini', { configured: true, key_source: 'secret_store', selected: true }),
            provider('groq'),
            provider('openrouter'),
          ],
          routing: { mode: 'local_first', cloud_provider: 'gemini', fallback: [] },
        }),
    });
    const { container } = render(<ModelHub />);
    const input = await screen.findByLabelText('Google Gemini API key');
    expect(input).toHaveAttribute('type', 'password');
    fireEvent.change(input, { target: { value: KEY } });
    fireEvent.click(screen.getAllByRole('button', { name: 'Save key' })[0]!);

    await screen.findByText('Key saved');
    const put = calls.find((c) => c.method === 'PUT');
    expect(put?.body).toContain(KEY);
    expect(container.innerHTML).not.toContain(KEY);
    expect(screen.queryByLabelText('Google Gemini API key')).not.toBeInTheDocument();
  });

  it('only offers configured providers as backups, and saves the order you tick', async () => {
    const configured = hub({
      providers: [
        provider('gemini', { configured: true, key_source: 'secret_store', selected: true }),
        provider('groq', { configured: true, key_source: 'secret_store' }),
        provider('openrouter'),
      ],
      routing: { mode: 'selected', cloud_provider: 'gemini', fallback: [] },
    });
    serve({
      'GET /api/v1/models/providers': () => configured,
      'PUT /api/v1/models/routing': () => ({
        ...configured,
        routing: { ...configured.routing, fallback: ['groq'] },
      }),
    });
    render(<ModelHub />);
    const groq = await screen.findByRole('checkbox', { name: /Groq/ });
    expect(screen.queryByRole('checkbox', { name: /OpenRouter/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: /Gemini/ })).not.toBeInTheDocument();
    expect(groq).not.toBeChecked();
    fireEvent.click(groq);
    await waitFor(() => expect(screen.getByRole('checkbox', { name: /Groq/ })).toBeChecked());
    const put = calls.find((c) => c.url === '/api/v1/models/routing');
    expect(JSON.parse(put?.body ?? '{}')).toEqual({ fallback: ['groq'] });
  });
});
