import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { NotebookDetail, NotebookMessage } from '@/lib/types';
import { NotebookScreen } from './Notebook';

const NOTEBOOK = {
  id: 'nb_1',
  title: 'Thesis',
  description: '',
  created_at: '2026-12-03T00:00:00Z',
  updated_at: '2026-12-03T00:00:00Z',
  source_count: 1,
};

const SOURCE = {
  id: 'src_1',
  notebook_id: 'nb_1',
  kind: 'file' as const,
  title: 'Annual report',
  origin: 'report.pdf',
  media_type: 'application/pdf',
  characters: 900,
  pages: 3,
  chunk_count: 2,
  sha256: 'x',
  injection_score: 45,
  injection_flags: ['override_instructions'],
  created_at: '2026-12-03T00:00:00Z',
};

const ANSWER: NotebookMessage = {
  id: 'nbm_2',
  notebook_id: 'nb_1',
  role: 'assistant',
  content: 'Revenue grew 12 percent [S1].',
  citations: [
    {
      label: 'S1',
      source_id: 'src_1',
      source_title: 'Annual report',
      chunk_id: 'chk_1',
      page: 3,
      heading: 'Results',
      excerpt: 'Revenue grew 12 percent in 2025.',
    },
  ],
  grounded: true,
  processing_location: 'local',
  model_used: 'ollama:llama3.1:8b',
  created_at: '2026-12-03T00:00:01Z',
};

function detail(patch: Partial<NotebookDetail> = {}): NotebookDetail {
  return { notebook: NOTEBOOK, sources: [SOURCE], messages: [], documents: [], ...patch };
}

function serve(routes: Record<string, () => Response>) {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((url: string, init: RequestInit = {}) => {
      const path = new URL(url, 'http://localhost').pathname;
      const make = routes[`${init.method ?? 'GET'} ${path}`];
      return Promise.resolve(
        make
          ? make()
          : new Response(JSON.stringify({ error: { code: 'NOT_FOUND', message: path } }), {
              status: 404,
            }),
      );
    }),
  );
}

const json = (body: unknown) => () => new Response(JSON.stringify(body), { status: 200 });

describe('Notebook', () => {
  beforeEach(() => vi.restoreAllMocks());

  it('invites you to create a notebook when there is none', async () => {
    serve({ 'GET /api/v1/notebooks': json({ notebooks: [], document_types: [] }) });
    render(<NotebookScreen />);
    expect(await screen.findByText('Ask questions about your own documents')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create notebook' })).toBeDisabled();
  });

  it('flags sources that contain instructions aimed at the assistant', async () => {
    serve({
      'GET /api/v1/notebooks': json({ notebooks: [NOTEBOOK], document_types: [] }),
      'GET /api/v1/notebooks/nb_1': json(detail()),
    });
    render(<NotebookScreen />);
    expect(await screen.findByText('Annual report')).toBeInTheDocument();
    expect(screen.getByText('instructions inside')).toBeInTheDocument();
  });

  it('shows the verified answer and opens the cited passage', async () => {
    const events = [
      { type: 'token', text: 'Revenue grew [S1][S9]' },
      { type: 'done', message: ANSWER, dropped_citations: 1 },
    ];
    serve({
      'GET /api/v1/notebooks': json({ notebooks: [NOTEBOOK], document_types: [] }),
      'GET /api/v1/notebooks/nb_1': json(detail()),
      'POST /api/v1/notebooks/nb_1/ask/stream': () =>
        new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(''), {
          status: 200,
          headers: { 'content-type': 'text/event-stream' },
        }),
      'GET /api/v1/notebooks/nb_1/sources/src_1': json({
        source: SOURCE,
        passages: [
          {
            id: 'chk_1',
            source_id: 'src_1',
            ordinal: 0,
            text: 'Revenue grew 12 percent in 2025, mostly in Europe.',
            heading: 'Results',
            page: 3,
          },
        ],
      }),
    });
    render(<NotebookScreen />);
    const input = await screen.findByLabelText('Question');
    fireEvent.change(input, { target: { value: 'How much did revenue grow?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }));

    const chip = await screen.findByRole('button', { name: 'Show source passage S1' });
    expect(screen.queryByText(/S9/)).not.toBeInTheDocument();
    expect(screen.getByText('1 cited passage')).toBeInTheDocument();
    fireEvent.click(chip);
    await waitFor(() =>
      expect(
        screen.getByText('Revenue grew 12 percent in 2025, mostly in Europe.'),
      ).toBeInTheDocument(),
    );
    expect(screen.getByText('page 3 · section “Results”')).toBeInTheDocument();
  });

  it('says plainly when the sources do not cover a question', async () => {
    serve({
      'GET /api/v1/notebooks': json({ notebooks: [NOTEBOOK], document_types: [] }),
      'GET /api/v1/notebooks/nb_1': json(
        detail({
          messages: [
            {
              ...ANSWER,
              id: 'nbm_3',
              content: "The sources in this notebook don't answer that.",
              citations: [],
              grounded: false,
              model_used: null,
            },
          ],
        }),
      ),
    });
    render(<NotebookScreen />);
    expect(await screen.findByText('not in your sources')).toBeInTheDocument();
  });
});
