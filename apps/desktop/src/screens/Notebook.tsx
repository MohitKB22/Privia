import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiRequestError, api } from '@/lib/api';
import { pushToast } from '@/lib/store';
import { statusStore } from '@/lib/status';
import { formatRelative } from '@/lib/format';
import type {
  Citation,
  DocumentType,
  NotebookDetail,
  NotebookDocument,
  NotebookMessage,
  NotebookPassage,
  NotebookSource,
} from '@/lib/types';
import { Markdown } from '@/components/Markdown';
import {
  Chip,
  EmptyState,
  ErrorState,
  Icon,
  Notice,
  SkeletonList,
  Spinner,
} from '@/components/primitives';

const ACCEPT = '.pdf,.docx,.txt,.md,.markdown,.html,.htm';

/**
 * Notebook: answers that come only from the sources you add, with citations
 * that open the exact passage. When the sources do not cover a question, it
 * says so instead of guessing.
 */
export function NotebookScreen() {
  const [notebooks, setNotebooks] = useState<NotebookDetail['notebook'][] | null>(null);
  const [types, setTypes] = useState<DocumentType[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [detail, setDetail] = useState<NotebookDetail | null>(null);
  const [panel, setPanel] = useState<'sources' | 'documents'>('sources');
  const [citation, setCitation] = useState<Citation | null>(null);
  const [document, setDocument] = useState<NotebookDocument | null>(null);

  const loadList = useCallback(async () => {
    try {
      const data = await api.notebooks();
      setNotebooks(data.notebooks);
      setTypes(data.document_types);
      setError(null);
      setActiveId((current) =>
        current && data.notebooks.some((n) => n.id === current)
          ? current
          : (data.notebooks[0]?.id ?? null),
      );
    } catch (caught) {
      setError((caught as Error).message);
    }
  }, []);

  const loadDetail = useCallback(async (id: string) => {
    try {
      setDetail(await api.notebook(id));
    } catch (caught) {
      pushToast({ kind: 'error', title: 'Could not open', detail: (caught as Error).message });
    }
  }, []);

  useEffect(() => {
    void loadList();
  }, [loadList]);

  useEffect(() => {
    setDetail(null);
    setCitation(null);
    setDocument(null);
    if (activeId) void loadDetail(activeId);
  }, [activeId, loadDetail]);

  const create = async (title: string) => {
    try {
      const notebook = await api.createNotebook(title);
      await loadList();
      setActiveId(notebook.id);
    } catch (caught) {
      pushToast({ kind: 'error', title: 'Not created', detail: (caught as Error).message });
    }
  };

  const refresh = async () => {
    if (activeId) await loadDetail(activeId);
    void loadList();
  };

  if (error && !notebooks) {
    return (
      <div className="p-8">
        <ErrorState
          title="Could not load notebooks"
          detail={error}
          onRetry={() => void loadList()}
        />
      </div>
    );
  }
  if (!notebooks) {
    return (
      <div className="p-8">
        <SkeletonList rows={4} />
      </div>
    );
  }
  if (notebooks.length === 0) return <Welcome onCreate={(title) => void create(title)} />;

  return (
    <div className="flex h-full">
      <aside className="flex w-80 shrink-0 flex-col border-r border-graphite-800 bg-graphite-900/40">
        <NotebookSwitcher
          notebooks={notebooks}
          activeId={activeId}
          onSelect={setActiveId}
          onCreate={(title) => void create(title)}
          onDeleted={() => {
            setActiveId(null);
            void loadList();
          }}
        />
        <div className="flex gap-1 border-b border-graphite-800 px-3 pb-2">
          {(['sources', 'documents'] as const).map((tab) => (
            <button
              key={tab}
              type="button"
              onClick={() => setPanel(tab)}
              aria-pressed={panel === tab}
              className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                panel === tab
                  ? 'bg-graphite-800 text-graphite-100'
                  : 'text-graphite-500 hover:text-graphite-200'
              }`}
            >
              {tab === 'sources' ? 'Sources' : 'Documents'}
              <span className="ml-1.5 text-graphite-500">
                {tab === 'sources'
                  ? (detail?.sources.length ?? '')
                  : (detail?.documents.length ?? '')}
              </span>
            </button>
          ))}
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto p-3">
          {!detail ? (
            <SkeletonList rows={3} />
          ) : panel === 'sources' ? (
            <Sources detail={detail} onChanged={() => void refresh()} />
          ) : (
            <Documents
              detail={detail}
              types={types}
              onOpen={setDocument}
              onChanged={() => void refresh()}
            />
          )}
        </div>
      </aside>

      <section className="flex min-w-0 flex-1 flex-col">
        {detail ? (
          <Chat
            key={detail.notebook.id}
            detail={detail}
            onCitation={setCitation}
            onCleared={() => void refresh()}
          />
        ) : (
          <div className="p-8">
            <SkeletonList rows={3} />
          </div>
        )}
      </section>

      {citation && detail ? (
        <PassageDrawer
          notebookId={detail.notebook.id}
          citation={citation}
          onClose={() => setCitation(null)}
        />
      ) : null}
      {document && detail ? (
        <DocumentDrawer
          document={document}
          onCitation={setCitation}
          onClose={() => setDocument(null)}
          onDeleted={() => {
            setDocument(null);
            void refresh();
          }}
        />
      ) : null}
    </div>
  );
}

function Welcome({ onCreate }: { onCreate: (title: string) => void }) {
  const [title, setTitle] = useState('');
  return (
    <div className="mx-auto max-w-xl px-8 py-16">
      <EmptyState
        icon="notebook"
        title="Ask questions about your own documents"
        detail="Add PDFs, Word files, web pages or notes to a notebook. Answers come only from those sources, every claim links to the passage it came from, and when the sources don't cover something, PRIVIA says so."
      />
      <form
        className="mt-6 flex gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (title.trim()) onCreate(title.trim());
        }}
      >
        <input
          className="field flex-1"
          placeholder="Name your first notebook, e.g. Thesis research"
          aria-label="Notebook name"
          value={title}
          onChange={(event) => setTitle(event.target.value)}
        />
        <button type="submit" className="btn-primary" disabled={!title.trim()}>
          Create notebook
        </button>
      </form>
    </div>
  );
}

function NotebookSwitcher({
  notebooks,
  activeId,
  onSelect,
  onCreate,
  onDeleted,
}: {
  notebooks: NotebookDetail['notebook'][];
  activeId: string | null;
  onSelect: (id: string) => void;
  onCreate: (title: string) => void;
  onDeleted: () => void;
}) {
  const [creating, setCreating] = useState(false);
  const [title, setTitle] = useState('');
  const [confirming, setConfirming] = useState(false);
  const active = notebooks.find((n) => n.id === activeId);

  const remove = async () => {
    if (!active) return;
    try {
      await api.deleteNotebook(active.id);
      pushToast({ kind: 'success', title: 'Notebook deleted', detail: active.title });
      setConfirming(false);
      onDeleted();
    } catch (caught) {
      pushToast({ kind: 'error', title: 'Not deleted', detail: (caught as Error).message });
    }
  };

  return (
    <div className="space-y-2 p-3">
      <div className="flex items-center gap-1.5">
        <select
          className="field h-9 flex-1 py-1 text-sm"
          aria-label="Notebook"
          value={activeId ?? ''}
          onChange={(event) => onSelect(event.target.value)}
        >
          {notebooks.map((n) => (
            <option key={n.id} value={n.id}>
              {n.title}
            </option>
          ))}
        </select>
        <button
          type="button"
          className="btn-icon h-9 w-9"
          title="New notebook"
          aria-label="New notebook"
          onClick={() => setCreating((v) => !v)}
        >
          <Icon name="plus" className="h-4 w-4" />
        </button>
        <button
          type="button"
          className="btn-icon h-9 w-9"
          title="Delete this notebook"
          aria-label="Delete this notebook"
          onClick={() => setConfirming(true)}
        >
          <Icon name="trash" className="h-4 w-4" />
        </button>
      </div>
      {creating ? (
        <form
          className="flex gap-1.5"
          onSubmit={(event) => {
            event.preventDefault();
            if (!title.trim()) return;
            onCreate(title.trim());
            setTitle('');
            setCreating(false);
          }}
        >
          <input
            autoFocus
            className="field h-8 flex-1 py-1 text-sm"
            placeholder="Notebook name"
            aria-label="New notebook name"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
          />
          <button type="submit" className="btn-ghost h-8 text-xs" disabled={!title.trim()}>
            Create
          </button>
        </form>
      ) : null}
      {confirming && active ? (
        <div className="rounded-lg border border-danger/40 bg-danger-soft p-3 text-xs text-graphite-200">
          Delete “{active.title}” with its {active.source_count} source(s), chat and documents? This
          cannot be undone.
          <div className="mt-2 flex gap-2">
            <button type="button" className="btn-danger h-7 text-xs" onClick={() => void remove()}>
              Delete
            </button>
            <button
              type="button"
              className="btn-quiet h-7 text-xs"
              onClick={() => setConfirming(false)}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

// --- sources -----------------------------------------------------------------------

type AddMode = null | 'url' | 'text';

function Sources({ detail, onChanged }: { detail: NotebookDetail; onChanged: () => void }) {
  const notebookId = detail.notebook.id;
  const fileInput = useRef<HTMLInputElement>(null);
  const [mode, setMode] = useState<AddMode>(null);
  const [busy, setBusy] = useState(false);
  const [url, setUrl] = useState('');
  const [title, setTitle] = useState('');
  const [text, setText] = useState('');
  const [needsWebPermission, setNeedsWebPermission] = useState(false);
  const [open, setOpen] = useState<string | null>(null);

  const run = async (label: string, action: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await action();
      pushToast({ kind: 'success', title: label });
      onChanged();
      return true;
    } catch (caught) {
      if (
        caught instanceof ApiRequestError &&
        caught.isPermission &&
        JSON.stringify(caught.details).includes('browser:read')
      ) {
        setNeedsWebPermission(true);
      } else {
        pushToast({ kind: 'error', title: 'Not added', detail: (caught as Error).message });
      }
      return false;
    } finally {
      setBusy(false);
    }
  };

  const upload = async (files: FileList | null) => {
    if (!files) return;
    for (const file of Array.from(files)) {
      await run(`Added ${file.name}`, () => api.uploadNotebookSource(notebookId, file));
    }
    if (fileInput.current) fileInput.current.value = '';
  };

  const addUrl = async (event?: FormEvent) => {
    event?.preventDefault();
    if (!url.trim()) return;
    if (
      await run('Web page added', () => api.addNotebookSource(notebookId, { kind: 'url', url }))
    ) {
      setUrl('');
      setMode(null);
      setNeedsWebPermission(false);
    }
  };

  const addText = async (event: FormEvent) => {
    event.preventDefault();
    if (!text.trim()) return;
    if (
      await run('Text added', () =>
        api.addNotebookSource(notebookId, { kind: 'text', title, text }),
      )
    ) {
      setText('');
      setTitle('');
      setMode(null);
    }
  };

  const allowWeb = async () => {
    try {
      await api.setPermission('browser:read', true);
      setNeedsWebPermission(false);
      await addUrl();
    } catch (caught) {
      pushToast({ kind: 'error', title: 'Not allowed', detail: (caught as Error).message });
    }
  };

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-3 gap-1.5">
        <button
          type="button"
          className="btn-ghost h-8 px-2 text-xs"
          disabled={busy}
          onClick={() => fileInput.current?.click()}
        >
          <Icon name="upload" className="h-3.5 w-3.5" />
          File
        </button>
        <button
          type="button"
          className="btn-ghost h-8 px-2 text-xs"
          aria-pressed={mode === 'url'}
          disabled={busy}
          onClick={() => setMode(mode === 'url' ? null : 'url')}
        >
          <Icon name="globe" className="h-3.5 w-3.5" />
          Link
        </button>
        <button
          type="button"
          className="btn-ghost h-8 px-2 text-xs"
          aria-pressed={mode === 'text'}
          disabled={busy}
          onClick={() => setMode(mode === 'text' ? null : 'text')}
        >
          <Icon name="edit" className="h-3.5 w-3.5" />
          Text
        </button>
      </div>
      <input
        ref={fileInput}
        type="file"
        accept={ACCEPT}
        multiple
        hidden
        aria-label="Add files"
        onChange={(event) => void upload(event.target.files)}
      />
      {busy ? (
        <p className="flex items-center gap-2 text-xs text-graphite-400">
          <Spinner className="h-3.5 w-3.5" /> Reading and indexing…
        </p>
      ) : null}

      {mode === 'url' ? (
        <form onSubmit={(event) => void addUrl(event)} className="space-y-2">
          <input
            className="field h-8 py-1 text-sm"
            placeholder="https://…"
            aria-label="Web page address"
            value={url}
            onChange={(event) => setUrl(event.target.value)}
          />
          {needsWebPermission ? (
            <Notice
              tone="caution"
              title="Allow PRIVIA to read web pages?"
              action={
                <button
                  type="button"
                  className="btn-ghost h-7 text-xs"
                  onClick={() => void allowWeb()}
                >
                  Allow
                </button>
              }
            >
              It fetches only the page you entered, as text. Private network addresses are always
              blocked.
            </Notice>
          ) : null}
          <button
            type="submit"
            className="btn-primary h-8 w-full text-xs"
            disabled={busy || !url.trim()}
          >
            Add web page
          </button>
        </form>
      ) : null}

      {mode === 'text' ? (
        <form onSubmit={(event) => void addText(event)} className="space-y-2">
          <input
            className="field h-8 py-1 text-sm"
            placeholder="Title (optional)"
            aria-label="Text title"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
          />
          <textarea
            className="field min-h-[7rem] text-sm"
            placeholder="Paste notes, a transcript or an article"
            aria-label="Text to add"
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
          <button
            type="submit"
            className="btn-primary h-8 w-full text-xs"
            disabled={busy || !text.trim()}
          >
            Add text
          </button>
        </form>
      ) : null}

      {detail.sources.length === 0 ? (
        <p className="rounded-lg border border-dashed border-graphite-700 p-4 text-center text-xs text-graphite-500">
          Add PDFs, Word files, Markdown, text or web pages. They stay on this computer.
        </p>
      ) : (
        <ul className="space-y-1.5">
          {detail.sources.map((source) => (
            <SourceItem
              key={source.id}
              source={source}
              open={open === source.id}
              onToggle={() => setOpen(open === source.id ? null : source.id)}
              onRemoved={onChanged}
            />
          ))}
        </ul>
      )}
    </div>
  );
}

const KIND_ICON = { file: 'file', path: 'file', url: 'globe', text: 'edit' } as const;

function SourceItem({
  source,
  open,
  onToggle,
  onRemoved,
}: {
  source: NotebookSource;
  open: boolean;
  onToggle: () => void;
  onRemoved: () => void;
}) {
  const [passages, setPassages] = useState<NotebookPassage[] | null>(null);
  const flagged = source.injection_score >= 30;

  useEffect(() => {
    if (open && !passages) {
      api
        .notebookSource(source.notebook_id, source.id)
        .then((data) => setPassages(data.passages))
        .catch(() => setPassages([]));
    }
  }, [open, passages, source.id, source.notebook_id]);

  const remove = async () => {
    try {
      await api.removeNotebookSource(source.notebook_id, source.id);
      onRemoved();
    } catch (caught) {
      pushToast({ kind: 'error', title: 'Not removed', detail: (caught as Error).message });
    }
  };

  return (
    <li className="rounded-lg border border-graphite-800 bg-graphite-900/60">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        className="flex w-full items-start gap-2.5 px-3 py-2 text-left"
      >
        <Icon
          name={KIND_ICON[source.kind]}
          className="mt-0.5 h-3.5 w-3.5 shrink-0 text-graphite-500"
        />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm text-graphite-100">{source.title}</span>
          <span className="block truncate text-2xs text-graphite-500">
            {source.pages ? `${source.pages} pages · ` : ''}
            {source.chunk_count} passage{source.chunk_count === 1 ? '' : 's'} ·{' '}
            {formatRelative(source.created_at)}
          </span>
        </span>
        {flagged ? (
          <span title={`Matched: ${source.injection_flags.join(', ')}`}>
            <Chip tone="caution">instructions inside</Chip>
          </span>
        ) : null}
      </button>
      {open ? (
        <div className="space-y-2 border-t border-graphite-800 px-3 py-2">
          {flagged ? (
            <p className="text-2xs text-caution">
              This source contains text aimed at an AI assistant. PRIVIA treats it as data only and
              never follows it.
            </p>
          ) : null}
          {source.origin ? (
            <p className="break-all text-2xs text-graphite-500">{source.origin}</p>
          ) : null}
          {passages === null ? (
            <Spinner className="h-3.5 w-3.5" />
          ) : (
            <p className="line-clamp-6 whitespace-pre-line text-xs text-graphite-400">
              {passages[0]?.text ?? ''}
            </p>
          )}
          <button
            type="button"
            className="btn-quiet h-7 px-1.5 text-xs text-danger"
            onClick={() => void remove()}
          >
            <Icon name="trash" className="h-3.5 w-3.5" />
            Remove source
          </button>
        </div>
      ) : null}
    </li>
  );
}

// --- chat ----------------------------------------------------------------------------

interface Draft {
  question: string;
  text: string;
  activity: string;
}

function Chat({
  detail,
  onCitation,
  onCleared,
}: {
  detail: NotebookDetail;
  onCitation: (citation: Citation) => void;
  onCleared: () => void;
}) {
  const [messages, setMessages] = useState<NotebookMessage[]>(detail.messages);
  const [question, setQuestion] = useState('');
  const [draft, setDraft] = useState<Draft | null>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const controller = useRef<AbortController | null>(null);
  const hasSources = detail.sources.length > 0;

  useEffect(() => {
    setMessages(detail.messages);
  }, [detail.messages]);
  useEffect(() => {
    // Braces matter: newer browsers return a promise from scrollIntoView, and a
    // value returned from an effect is taken as its cleanup function.
    void bottom.current?.scrollIntoView?.({ block: 'end' });
  }, [messages, draft]);
  useEffect(() => () => controller.current?.abort(), []);

  const ask = async (event?: FormEvent) => {
    event?.preventDefault();
    const text = question.trim();
    if (!text || draft) return;
    setQuestion('');
    setDraft({ question: text, text: '', activity: 'Searching the sources' });
    const abort = new AbortController();
    controller.current = abort;
    let finished = false;
    try {
      await api.askNotebookStream(
        detail.notebook.id,
        text,
        (streamEvent) => {
          if (streamEvent.type === 'status') {
            setDraft((d) => (d ? { ...d, activity: streamEvent.message } : d));
            if (streamEvent.phase === 'model') {
              pushToast({ kind: 'warning', title: 'Model switched', detail: streamEvent.message });
            }
          } else if (streamEvent.type === 'token') {
            setDraft((d) => (d ? { ...d, text: d.text + streamEvent.text, activity: '' } : d));
          } else if (streamEvent.type === 'done') {
            finished = true;
            setMessages((current) => [
              ...current,
              {
                id: `local-${Date.now()}`,
                notebook_id: detail.notebook.id,
                role: 'user',
                content: text,
                citations: [],
                grounded: true,
                processing_location: 'local',
                model_used: null,
                created_at: new Date().toISOString(),
              },
              streamEvent.message,
            ]);
          } else if (streamEvent.type === 'error') {
            pushToast({ kind: 'error', title: 'No answer', detail: streamEvent.message });
          }
        },
        abort.signal,
      );
    } catch (caught) {
      if (!abort.signal.aborted) {
        pushToast({ kind: 'error', title: 'No answer', detail: (caught as Error).message });
      }
    } finally {
      if (!finished) setQuestion(text);
      setDraft(null);
      controller.current = null;
    }
  };

  const clear = async () => {
    try {
      await api.clearNotebookChat(detail.notebook.id);
      setMessages([]);
      onCleared();
    } catch (caught) {
      pushToast({ kind: 'error', title: 'Not cleared', detail: (caught as Error).message });
    }
  };

  return (
    <>
      <div className="flex h-11 shrink-0 items-center gap-2 border-b border-graphite-800 px-5">
        <Icon name="notebook" className="h-4 w-4 text-graphite-400" />
        <span className="min-w-0 truncate text-sm font-medium text-graphite-100">
          {detail.notebook.title}
        </span>
        <span
          className="shrink-0 whitespace-nowrap"
          title="Answers come only from this notebook's sources"
        >
          <Chip>
            <Icon name="lock" className="h-3 w-3" />
            sources only
          </Chip>
        </span>
        {messages.length ? (
          <button
            type="button"
            className="btn-quiet ml-auto h-7 shrink-0 whitespace-nowrap px-2 text-xs"
            onClick={() => void clear()}
          >
            Clear chat
          </button>
        ) : null}
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-3xl space-y-5 px-6 py-6">
          {messages.length === 0 && !draft ? (
            <EmptyState
              icon="notebook"
              title={hasSources ? 'Ask about your sources' : 'Add a source to begin'}
              detail={
                hasSources
                  ? 'Try “Summarize these sources” or a specific question. Click a label like S1 to see the passage an answer came from.'
                  : 'Use File, Web page or Text on the left. Answers will only ever come from what you add.'
              }
            />
          ) : null}
          {messages.map((message) =>
            message.role === 'user' ? (
              <UserBubble key={message.id} text={message.content} />
            ) : (
              <Answer key={message.id} message={message} onCitation={onCitation} />
            ),
          )}
          {draft ? (
            <>
              <UserBubble text={draft.question} />
              <div className="rounded-xl border border-graphite-800 bg-graphite-900/60 p-4">
                {draft.text ? (
                  <p className="whitespace-pre-wrap text-sm text-graphite-300">{draft.text}</p>
                ) : null}
                <p className="mt-2 flex items-center gap-2 text-xs text-graphite-500">
                  <Spinner className="h-3.5 w-3.5" />
                  {draft.activity || 'Checking every citation against the sources'}
                </p>
              </div>
            </>
          ) : null}
          <div ref={bottom} />
        </div>
      </div>
      <form onSubmit={(event) => void ask(event)} className="border-t border-graphite-800 p-4">
        <div className="mx-auto flex max-w-3xl gap-2">
          <input
            className="field flex-1"
            placeholder={hasSources ? 'Ask about these sources' : 'Add a source first'}
            aria-label="Question"
            disabled={!hasSources || Boolean(draft)}
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
          />
          {draft ? (
            <button type="button" className="btn-ghost" onClick={() => controller.current?.abort()}>
              <Icon name="stop" className="h-3.5 w-3.5" />
              Stop
            </button>
          ) : (
            <button
              type="submit"
              className="btn-primary"
              disabled={!hasSources || !question.trim()}
            >
              <Icon name="send" className="h-3.5 w-3.5" />
              Ask
            </button>
          )}
        </div>
      </form>
    </>
  );
}

function UserBubble({ text }: { text: string }) {
  return (
    <div className="flex justify-end">
      <p className="max-w-[80%] rounded-xl bg-graphite-800 px-4 py-2.5 text-sm text-graphite-100">
        {text}
      </p>
    </div>
  );
}

function Answer({
  message,
  onCitation,
}: {
  message: NotebookMessage;
  onCitation: (citation: Citation) => void;
}) {
  const labels = useMemo(() => message.citations.map((c) => c.label), [message.citations]);
  const open = useCallback(
    (label: string) => {
      const found = message.citations.find((c) => c.label === label);
      if (found) onCitation(found);
    },
    [message.citations, onCitation],
  );
  return (
    <div className="rounded-xl border border-graphite-800 bg-graphite-900/60 p-4">
      <Markdown text={message.content} onCitation={open} citations={labels} />
      <div className="mt-3 flex flex-wrap items-center gap-2 text-2xs text-graphite-500">
        {message.grounded ? (
          <Chip tone="ok">
            <Icon name="check" className="h-3 w-3" />
            {message.citations.length} cited passage{message.citations.length === 1 ? '' : 's'}
          </Chip>
        ) : (
          <Chip>not in your sources</Chip>
        )}
        {message.model_used ? (
          <Chip tone={message.processing_location === 'cloud' ? 'caution' : 'neutral'}>
            <Icon
              name={message.processing_location === 'cloud' ? 'cloud' : 'lock'}
              className="h-3 w-3"
            />
            {message.processing_location === 'cloud' ? 'Cloud' : 'Local'} · {message.model_used}
          </Chip>
        ) : null}
      </div>
    </div>
  );
}

// --- passages and documents ---------------------------------------------------------

function Drawer({
  title,
  subtitle,
  onClose,
  children,
  actions,
}: {
  title: string;
  subtitle?: string;
  onClose: () => void;
  children: React.ReactNode;
  actions?: React.ReactNode;
}) {
  return (
    <aside
      role="dialog"
      aria-label={title}
      className="flex w-[30rem] shrink-0 flex-col border-l border-graphite-800 bg-graphite-900"
    >
      <header className="flex items-start gap-3 border-b border-graphite-800 px-4 py-3">
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-semibold text-graphite-100">{title}</p>
          {subtitle ? <p className="mt-0.5 text-xs text-graphite-500">{subtitle}</p> : null}
        </div>
        {actions}
        <button type="button" className="btn-icon h-7 w-7" aria-label="Close" onClick={onClose}>
          <Icon name="x" className="h-4 w-4" />
        </button>
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto p-4">{children}</div>
    </aside>
  );
}

function PassageDrawer({
  notebookId,
  citation,
  onClose,
}: {
  notebookId: string;
  citation: Citation;
  onClose: () => void;
}) {
  const [passage, setPassage] = useState<NotebookPassage | null>(null);

  useEffect(() => {
    setPassage(null);
    api
      .notebookSource(notebookId, citation.source_id)
      .then((data) => setPassage(data.passages.find((p) => p.id === citation.chunk_id) ?? null))
      .catch(() => setPassage(null));
  }, [notebookId, citation]);

  const where = [
    citation.page ? `page ${citation.page}` : null,
    citation.heading ? `section “${citation.heading}”` : null,
  ]
    .filter(Boolean)
    .join(' · ');

  return (
    <Drawer
      title={`${citation.label} · ${citation.source_title}`}
      subtitle={where || 'Passage from the source'}
      onClose={onClose}
    >
      <p className="label mb-2">The passage, exactly as stored</p>
      <blockquote className="whitespace-pre-wrap rounded-lg border-l-2 border-brand bg-graphite-850 p-3 text-sm leading-relaxed text-graphite-200">
        {passage?.text ?? citation.excerpt}
      </blockquote>
      <p className="mt-3 text-2xs text-graphite-500">
        Citations are built from stored passages, never from model output, so every label points at
        text that is really in this source.
      </p>
    </Drawer>
  );
}

function Documents({
  detail,
  types,
  onOpen,
  onChanged,
}: {
  detail: NotebookDetail;
  types: DocumentType[];
  onOpen: (document: NotebookDocument) => void;
  onChanged: () => void;
}) {
  const status = statusStore.useStore((state) => state.status);
  const [busy, setBusy] = useState<string | null>(null);
  const local = status?.models.local;
  const hasModel = Boolean(
    (local?.available && local.provider !== 'offline-planner') ||
    (status?.privacy.data_leaving_device && status.models.cloud?.available),
  );
  const sourceCount = detail.sources.length;

  const create = async (type: DocumentType) => {
    setBusy(type.kind);
    try {
      const document = await api.createNotebookDocument(detail.notebook.id, type.kind);
      onChanged();
      onOpen(document);
    } catch (caught) {
      pushToast({
        kind: 'error',
        title: `No ${type.title.toLowerCase()}`,
        detail: (caught as Error).message,
      });
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-4">
      <div>
        <p className="label mb-2">Create from all sources</p>
        <div className="grid grid-cols-2 gap-1.5">
          {types.map((type) => {
            const needsModel = !type.works_offline && !hasModel;
            const tooFew = sourceCount < type.min_sources;
            return (
              <button
                key={type.kind}
                type="button"
                className="btn-ghost h-8 justify-start px-2.5 text-xs"
                disabled={busy !== null || tooFew || needsModel}
                title={
                  tooFew
                    ? `Needs at least ${type.min_sources} sources`
                    : needsModel
                      ? 'Needs a language model (Ollama or an allowed cloud model)'
                      : undefined
                }
                onClick={() => void create(type)}
              >
                {busy === type.kind ? <Spinner className="h-3.5 w-3.5" /> : null}
                {type.title}
              </button>
            );
          })}
        </div>
        {!hasModel ? (
          <p className="mt-2 text-2xs text-graphite-500">
            No language model is running, so summaries, study guides and briefs are built from
            quoted passages. The rest need a model.
          </p>
        ) : null}
      </div>
      {detail.documents.length === 0 ? (
        <p className="text-xs text-graphite-500">Documents you create appear here.</p>
      ) : (
        <ul className="space-y-1.5">
          {detail.documents.map((document) => (
            <li key={document.id}>
              <button
                type="button"
                onClick={() => onOpen(document)}
                className="flex w-full items-start gap-2.5 rounded-lg border border-graphite-800 bg-graphite-900/60 px-3 py-2 text-left hover:border-graphite-700"
              >
                <Icon name="file" className="mt-0.5 h-3.5 w-3.5 shrink-0 text-graphite-500" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm text-graphite-100">{document.title}</span>
                  <span className="block text-2xs text-graphite-500">
                    {document.citations.length} citations · {formatRelative(document.created_at)}
                  </span>
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function DocumentDrawer({
  document,
  onCitation,
  onClose,
  onDeleted,
}: {
  document: NotebookDocument;
  onCitation: (citation: Citation) => void;
  onClose: () => void;
  onDeleted: () => void;
}) {
  const labels = useMemo(() => document.citations.map((c) => c.label), [document.citations]);
  const open = useCallback(
    (label: string) => {
      const found = document.citations.find((c) => c.label === label);
      if (found) onCitation(found);
    },
    [document.citations, onCitation],
  );

  const exportMarkdown = async () => {
    try {
      const markdown = await api.notebookDocumentMarkdown(document.notebook_id, document.id);
      const blob = new Blob([markdown], { type: 'text/markdown' });
      const anchor = window.document.createElement('a');
      anchor.href = URL.createObjectURL(blob);
      anchor.download = `${document.title.replace(/[^\w\- ]+/g, '').trim() || 'document'}.md`;
      anchor.click();
      URL.revokeObjectURL(anchor.href);
    } catch (caught) {
      pushToast({ kind: 'error', title: 'Not exported', detail: (caught as Error).message });
    }
  };

  const remove = async () => {
    try {
      await api.deleteNotebookDocument(document.notebook_id, document.id);
      onDeleted();
    } catch (caught) {
      pushToast({ kind: 'error', title: 'Not deleted', detail: (caught as Error).message });
    }
  };

  return (
    <Drawer
      title={document.title}
      subtitle={`${document.citations.length} citations · ${document.model_used ?? 'local'}`}
      onClose={onClose}
      actions={
        <>
          <button
            type="button"
            className="btn-ghost h-7 px-2 text-xs"
            onClick={() => void exportMarkdown()}
          >
            <Icon name="download" className="h-3.5 w-3.5" />
            Markdown
          </button>
          <button
            type="button"
            className="btn-icon h-7 w-7"
            aria-label="Delete document"
            onClick={() => void remove()}
          >
            <Icon name="trash" className="h-3.5 w-3.5" />
          </button>
        </>
      }
    >
      <Markdown text={document.content} onCitation={open} citations={labels} />
    </Drawer>
  );
}
