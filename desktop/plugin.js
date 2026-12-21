/**
 * Desktop half of hermes-coding-inbox: a full page at /coding-inbox in Hermes
 * Desktop, reachable from a sidebar row and the command palette.
 *
 * Plain ESM loaded uncompiled: UI is jsx() calls, not JSX syntax. Only
 * @hermes/plugin-sdk, react and react/jsx-runtime are imported. Every request
 * goes through ctx.rest to this plugin's own backend routes:
 *
 *   GET /status
 *   GET /sessions
 *   GET /sessions/<harness>/<session_id>
 *
 * Transcript text is untrusted input. Turns are rendered as text children of
 * React elements, never as HTML, and never execute markup or scripts.
 */

import {
  Badge,
  Button,
  cn,
  Codicon,
  CopyButton,
  EmptyState,
  ErrorState,
  GlyphSpinner,
  host,
  PALETTE_AREA,
  ROUTES_AREA,
  SearchField,
  SegmentedControl,
  SIDEBAR_NAV_AREA,
  Switch,
  Tip,
  useQuery,
  useQueryClient,
  useValue
} from '@hermes/plugin-sdk'
import { useDeferredValue, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

export const PLUGIN_ID = 'hermes-coding-inbox'
export const PAGE_PATH = '/coding-inbox'

const QUERY_ROOT = [PLUGIN_ID]
const LIST_POLL_MS = 10000
const DETAIL_POLL_MS = 30000

export const HARNESS_LABELS = {
  codex: 'Codex CLI',
  'claude-code': 'Claude Code',
  opencode: 'OpenCode'
}

export const STATE_LABELS = {
  active: 'Active',
  idle: 'Idle',
  waiting: 'Waiting',
  ended: 'Ended',
  unknown: 'Unknown'
}

const STATE_VARIANTS = {
  active: 'success',
  idle: 'muted',
  waiting: 'warn',
  ended: 'outline',
  unknown: 'outline'
}

const ROLE_VARIANTS = {
  user: 'default',
  assistant: 'muted',
  system: 'outline',
  tool: 'outline'
}

export function harnessLabel(harness) {
  return HARNESS_LABELS[harness] || String(harness || 'unknown')
}

export function stateLabel(state) {
  return STATE_LABELS[state] || 'Unknown'
}

export function stateVariant(state) {
  return STATE_VARIANTS[state] || 'outline'
}

/** Costs come from a CLI store and are never a billing figure: always approximate. */
export function formatCost(value) {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) {
    return null
  }
  if (value === 0) {
    return '~$0.00'
  }
  const fixed = value >= 0.01 ? value.toFixed(2) : value.toFixed(4)
  return `~$${fixed}`
}

/** Sum the per-kind token counters; ignore Codex's redundant total_tokens key. */
export function tokenTotal(tokens) {
  if (!tokens || typeof tokens !== 'object') {
    return null
  }
  let total = 0
  let seen = false
  for (const key of ['input', 'output', 'cache_read', 'cache_write', 'reasoning']) {
    const n = tokens[key]
    if (typeof n === 'number' && Number.isFinite(n) && n >= 0) {
      total += n
      seen = true
    }
  }
  return seen ? total : null
}

export function formatTokens(count) {
  if (typeof count !== 'number' || !Number.isFinite(count)) {
    return null
  }
  if (count >= 1e6) {
    return `${(count / 1e6).toFixed(1)}M tokens`
  }
  if (count >= 1e3) {
    return `${(count / 1e3).toFixed(1)}k tokens`
  }
  return `${Math.round(count)} tokens`
}

export function formatAge(iso, nowMs = Date.now()) {
  if (typeof iso !== 'string' || !iso) {
    return 'unknown'
  }
  const parsed = Date.parse(iso)
  if (!Number.isFinite(parsed)) {
    return 'unknown'
  }
  const seconds = Math.max(0, Math.floor((nowMs - parsed) / 1000))
  if (seconds < 60) {
    return `${seconds}s ago`
  }
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) {
    return `${minutes}m ago`
  }
  const hours = Math.floor(minutes / 60)
  if (hours < 24) {
    return `${hours}h ago`
  }
  const days = Math.floor(hours / 24)
  return `${days}d ago`
}

export function formatClock(iso) {
  if (typeof iso !== 'string' || !iso) {
    return ''
  }
  const parsed = Date.parse(iso)
  if (!Number.isFinite(parsed)) {
    return iso
  }
  try {
    return new Date(parsed).toLocaleString()
  } catch {
    return iso
  }
}

export function buildSessionsPath(filters = {}) {
  const search = new URLSearchParams()
  const harness = filters.harness
  if (harness && harness !== 'all') {
    search.set('harness', harness)
  }
  const state = filters.state
  if (state && state !== 'all') {
    search.set('state', state)
  }
  const query = typeof filters.query === 'string' ? filters.query.trim() : ''
  if (query) {
    search.set('query', query)
  }
  if (filters.includeEnded === false) {
    search.set('include_ended', 'false')
  }
  if (typeof filters.limit === 'number') {
    search.set('limit', String(filters.limit))
  }
  const suffix = search.toString()
  return suffix ? `/sessions?${suffix}` : '/sessions'
}

/**
 * Normalize an error thrown by ctx.rest. The desktop transport throws
 * Error("<status>: <json body>") and may carry statusCode; the backend body is
 * a JSON envelope {ok: false, error: {code, message}}. Returns plain data.
 */
export function parseRestError(error) {
  const raw =
    error && typeof error === 'object' && typeof error.message === 'string'
      ? error.message
      : String(error ?? '')
  let status =
    error && typeof error === 'object' && typeof error.statusCode === 'number'
      ? error.statusCode
      : null
  let body = raw
  const match = /^(\d{3}):\s*([\s\S]*)$/.exec(raw)
  if (match) {
    if (status === null) {
      status = Number(match[1])
    }
    body = match[2]
  }
  let code = null
  let message = body || raw || 'Request failed'
  try {
    const payload = JSON.parse(body)
    if (payload && typeof payload === 'object') {
      if (payload.error && typeof payload.error === 'object') {
        if (typeof payload.error.code === 'string') {
          code = payload.error.code
        }
        if (typeof payload.error.message === 'string' && payload.error.message) {
          message = payload.error.message
        }
      } else if (typeof payload.detail === 'string') {
        message = payload.detail
      }
    }
  } catch {
    // Not a JSON envelope: keep the raw text.
  }
  return { status, code, message }
}

/** Do not retry a client error (bad arguments, missing or unreadable store). */
function shouldRetry(failureCount, error) {
  const { status } = parseRestError(error)
  if (typeof status === 'number' && status >= 400 && status < 500) {
    return false
  }
  return failureCount < 2
}

function envelopeError(payload) {
  if (payload && typeof payload === 'object' && payload.ok === false) {
    const err = payload.error && typeof payload.error === 'object' ? payload.error : {}
    return {
      status: null,
      code: typeof err.code === 'string' ? err.code : null,
      message: typeof err.message === 'string' && err.message ? err.message : 'The backend reported an error.'
    }
  }
  return null
}

function listSummary(list) {
  if (!list) {
    return ''
  }
  const base = list.count === 1 ? '1 session' : `${list.count} sessions`
  return list.count > list.returned ? `${base} (showing ${list.returned})` : base
}

function isSelected(selected, session) {
  return Boolean(selected) && selected.harness === session.harness && selected.id === session.id
}

function useStatus(rest, profile) {
  return useQuery({
    queryKey: [...QUERY_ROOT, 'status', profile],
    queryFn: () => rest('/status'),
    staleTime: 30000,
    refetchInterval: 60000,
    retry: shouldRetry
  })
}

function useSessions(rest, profile, filters) {
  const path = buildSessionsPath(filters)
  return useQuery({
    queryKey: [...QUERY_ROOT, 'sessions', profile, path],
    queryFn: () => rest(path),
    refetchInterval: LIST_POLL_MS,
    retry: shouldRetry
  })
}

function StateBadge({ state }) {
  return jsx(Tip, {
    label: 'Inferred from the local session store. Not a live runtime status.',
    children: jsx('span', {
      className: 'inline-flex',
      children: jsx(Badge, { variant: stateVariant(state), size: 'xs', children: stateLabel(state) })
    })
  })
}

function StoreBadges({ harnesses, loaded, failed }) {
  if (!loaded) {
    return jsx(Badge, { variant: 'outline', size: 'xs', children: failed ? 'Stores: unavailable' : 'Stores: checking' })
  }
  return jsx('div', {
    className: 'flex flex-wrap items-center gap-1',
    children: Object.keys(HARNESS_LABELS).map(key => {
      const available = Boolean(harnesses && harnesses[key])
      return jsx(
        Tip,
        {
          label: available
            ? `${HARNESS_LABELS[key]} session store found`
            : `${HARNESS_LABELS[key]} session store not found`,
          children: jsx('span', {
            className: 'inline-flex',
            children: jsx(Badge, {
              variant: available ? 'success' : 'outline',
              size: 'xs',
              children: HARNESS_LABELS[key]
            })
          })
        },
        key
      )
    })
  })
}

function PageHeader({ status, statusFailed, onRefresh }) {
  return jsxs('header', {
    className: 'flex shrink-0 flex-wrap items-start gap-3 border-b border-(--ui-stroke-secondary) px-4 py-3',
    children: [
      jsxs('div', {
        className: 'min-w-0 flex-1',
        children: [
          jsx('h1', { className: 'text-sm font-semibold', children: 'Coding Inbox' }),
          jsx('p', {
            className: 'mt-0.5 text-[0.6875rem] text-(--ui-text-tertiary)',
            children:
              'Local sessions from Codex CLI, Claude Code CLI and OpenCode. Every status is inferred from local files, not a live runtime status.'
          })
        ]
      }),
      jsxs('div', {
        className: 'flex items-center gap-2',
        children: [
          jsx(StoreBadges, {
            harnesses: status ? status.harnesses : null,
            loaded: Boolean(status),
            failed: Boolean(statusFailed)
          }),
          jsx(Button, {
            variant: 'ghost',
            size: 'xs',
            onClick: onRefresh,
            children: [jsx(Codicon, { key: 'icon', name: 'refresh', size: '0.75rem' }), 'Refresh']
          })
        ]
      })
    ]
  })
}

const HARNESS_OPTIONS = [
  { id: 'all', label: 'All' },
  { id: 'codex', label: 'Codex CLI' },
  { id: 'claude-code', label: 'Claude Code' },
  { id: 'opencode', label: 'OpenCode' }
]

const STATE_OPTIONS = [
  { id: 'all', label: 'Any state' },
  { id: 'active', label: 'Active' },
  { id: 'idle', label: 'Idle' },
  { id: 'waiting', label: 'Waiting' },
  { id: 'ended', label: 'Ended' },
  { id: 'unknown', label: 'Unknown' }
]

function FilterBar({ filters, onChange }) {
  return jsxs('div', {
    className: 'flex shrink-0 flex-wrap items-center gap-2 border-b border-(--ui-stroke-secondary) px-4 py-2',
    children: [
      jsx(SearchField, {
        placeholder: 'Search sessions',
        value: filters.query,
        onChange: value => onChange({ query: value }),
        variant: 'box',
        containerClassName: 'w-56',
        'aria-label': 'Search coding sessions'
      }),
      jsx(SegmentedControl, {
        options: HARNESS_OPTIONS,
        value: filters.harness,
        onChange: value => onChange({ harness: value }),
        sizing: 'content'
      }),
      jsx(SegmentedControl, {
        options: STATE_OPTIONS,
        value: filters.state,
        onChange: value => onChange({ state: value }),
        sizing: 'content'
      }),
      jsxs('label', {
        className: 'flex items-center gap-1.5 text-[0.6875rem] text-(--ui-text-tertiary)',
        children: [
          jsx(Switch, {
            checked: filters.includeEnded,
            onCheckedChange: value => onChange({ includeEnded: Boolean(value) }),
            size: 'xs',
            'aria-label': 'Include ended sessions'
          }),
          'Include ended'
        ]
      })
    ]
  })
}

function SessionRow({ session, selected, onSelect }) {
  const age = formatAge(session.last_activity)
  const cost = formatCost(session.cost)
  const rows = []
  rows.push(`${harnessLabel(session.harness)} · ${age}`)
  if (cost) {
    rows.push(cost)
  }
  return jsxs('button', {
    type: 'button',
    'data-inbox-row': 'true',
    'aria-pressed': selected ? 'true' : 'false',
    onClick: onSelect,
    className: cn(
      'flex w-full flex-col gap-1 border-b border-(--ui-stroke-secondary) px-4 py-2.5 text-left transition-colors',
      'hover:bg-(--chrome-action-hover) focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring',
      selected && 'bg-(--ui-bg-quaternary)'
    ),
    children: [
      jsxs('div', {
        className: 'flex w-full items-start justify-between gap-2',
        children: [
          jsx('span', {
            className: 'min-w-0 truncate text-xs font-medium',
            children: session.title || session.id
          }),
          jsx(StateBadge, { state: session.state })
        ]
      }),
      jsx('div', {
        className: 'text-[0.6875rem] text-(--ui-text-tertiary)',
        children: rows.join(' · ')
      }),
      session.last_message
        ? jsx('div', {
            className: 'line-clamp-2 text-[0.6875rem] text-(--ui-text-tertiary)',
            children: session.last_message
          })
        : null
    ]
  })
}

function SessionsSkeleton() {
  return jsx('div', {
    className: 'flex flex-col gap-3 p-4',
    children: [0, 1, 2, 3, 4].map(index =>
      jsxs(
        'div',
        {
          className: 'flex flex-col gap-1.5',
          children: [
            jsx('div', { className: 'h-3 w-3/4 animate-pulse rounded-md bg-accent' }),
            jsx('div', { className: 'h-2.5 w-1/2 animate-pulse rounded-md bg-accent' })
          ]
        },
        index
      )
    )
  })
}

function ListBody({ sessionsQuery, list, selected, onSelect, onRetry, onClearFilters, filtersActive }) {
  if (sessionsQuery.isLoading) {
    return jsx(SessionsSkeleton, {})
  }
  if (sessionsQuery.isError) {
    const err = parseRestError(sessionsQuery.error)
    return jsx('div', {
      className: 'p-4',
      children: jsx(ErrorState, {
        title: 'Could not load sessions',
        description: err.message,
        children: jsx(Button, { variant: 'secondary', size: 'sm', onClick: onRetry, children: 'Retry' })
      })
    })
  }
  const bad = envelopeError(sessionsQuery.data)
  if (bad) {
    return jsx('div', {
      className: 'p-4',
      children: jsx(ErrorState, {
        title: 'Could not load sessions',
        description: bad.message,
        children: jsx(Button, { variant: 'secondary', size: 'sm', onClick: onRetry, children: 'Retry' })
      })
    })
  }
  if (!list) {
    return null
  }
  const sessions = Array.isArray(list.sessions) ? list.sessions : []
  if (sessions.length === 0) {
    const stores = list.available && typeof list.available === 'object' ? list.available : {}
    const anyStore = Object.keys(HARNESS_LABELS).some(key => stores[key])
    return jsx(EmptyState, {
      title: 'No sessions found',
      description: anyStore
        ? 'No local coding-agent sessions match the current filters.'
        : 'No local session stores were found for Codex CLI, Claude Code CLI or OpenCode.',
      action: filtersActive
        ? jsx(Button, { variant: 'secondary', size: 'sm', onClick: onClearFilters, children: 'Clear filters' })
        : null
    })
  }
  return jsx('div', {
    className: 'min-h-0 flex-1 overflow-y-auto',
    'aria-label': 'Coding sessions',
    onKeyDown: event => {
      if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') {
        return
      }
      const rows = Array.from(event.currentTarget.querySelectorAll('[data-inbox-row="true"]'))
      const index = rows.indexOf(document.activeElement)
      if (index === -1) {
        return
      }
      event.preventDefault()
      const next = rows[index + (event.key === 'ArrowDown' ? 1 : -1)]
      if (next) {
        next.focus()
      }
    },
    children: sessions.map(session =>
      jsx(
        SessionRow,
        {
          session,
          selected: isSelected(selected, session),
          onSelect: () => onSelect({ harness: session.harness, id: session.id })
        },
        `${session.harness}:${session.id}`
      )
    )
  })
}

function TranscriptTurn({ turn }) {
  const role = typeof turn.role === 'string' ? turn.role : 'assistant'
  const text = typeof turn.text === 'string' ? turn.text : ''
  const isTool = role === 'tool'
  return jsxs('article', {
    className: cn('rounded-md border border-(--ui-stroke-secondary) px-3 py-2', isTool && 'bg-(--ui-bg-quaternary)'),
    children: [
      jsxs('div', {
        className: 'mb-1 flex items-center gap-2 text-[0.6875rem] text-(--ui-text-tertiary)',
        children: [
          jsx(Badge, { variant: ROLE_VARIANTS[role] || 'outline', size: 'xs', children: role }),
          turn.timestamp ? jsx('span', { children: formatClock(turn.timestamp) }) : null
        ]
      }),
      jsx('div', {
        className: cn(
          'whitespace-pre-wrap break-words text-xs leading-5',
          isTool ? 'font-mono text-(--ui-text-secondary)' : 'text-(--ui-text-primary)'
        ),
        children: text
      })
    ]
  })
}

function MetaRow({ label, children }) {
  return jsxs('div', {
    className: 'contents',
    children: [
      jsx('dt', { className: 'text-(--ui-text-tertiary)', children: label }),
      jsx('dd', { className: 'min-w-0', children })
    ]
  })
}

function SessionDetail({ rest, profile, selected, narrow, onBack }) {
  const path = `/sessions/${encodeURIComponent(selected.harness)}/${encodeURIComponent(selected.id)}`
  const detailQuery = useQuery({
    queryKey: [...QUERY_ROOT, 'session', profile, selected.harness, selected.id],
    queryFn: () => rest(path),
    refetchInterval: DETAIL_POLL_MS,
    retry: shouldRetry
  })

  const back = narrow
    ? jsx(Button, {
        variant: 'ghost',
        size: 'xs',
        onClick: onBack,
        children: [jsx(Codicon, { key: 'icon', name: 'chevron-left', size: '0.75rem' }), 'Sessions']
      })
    : null

  if (detailQuery.isLoading) {
    return jsxs('div', {
      className: 'flex min-h-0 min-w-0 flex-1 flex-col items-center justify-center gap-2 p-6 text-xs text-(--ui-text-tertiary)',
      children: [back, jsx(GlyphSpinner, { ariaLabel: 'Loading session' }), 'Loading session...']
    })
  }

  const thrown = detailQuery.isError ? parseRestError(detailQuery.error) : null
  const bad = thrown || envelopeError(detailQuery.data)
  if (bad) {
    const title =
      bad.status === 422 || bad.code === 'unreadable'
        ? 'This transcript could not be read'
        : bad.status === 404 || bad.code === 'not_found'
          ? 'Session not found'
          : 'Could not load the session'
    return jsxs('div', {
      className: 'flex min-h-0 min-w-0 flex-1 flex-col gap-3 p-6',
      children: [
        back,
        jsx(ErrorState, {
          title,
          description: bad.message,
          children: jsxs('div', {
            className: 'flex items-center justify-center gap-2',
            children: [
              jsx(Button, {
                variant: 'secondary',
                size: 'sm',
                onClick: () => detailQuery.refetch(),
                children: 'Retry'
              }),
              jsx(Button, { variant: 'ghost', size: 'sm', onClick: onBack, children: 'Back to sessions' })
            ]
          })
        })
      ]
    })
  }

  const data = detailQuery.data && typeof detailQuery.data === 'object' ? detailQuery.data : {}
  const session = data.session && typeof data.session === 'object' ? data.session : {}
  const turns = Array.isArray(data.transcript) ? data.transcript : []
  const state = typeof session.state === 'string' ? session.state : 'unknown'
  const cost = formatCost(session.cost)
  const tokens = formatTokens(tokenTotal(session.tokens))
  const errors = Array.isArray(data.errors) ? data.errors : []

  return jsxs('div', {
    className: 'flex min-h-0 min-w-0 flex-1 flex-col',
    children: [
      jsxs('div', {
        className: 'flex shrink-0 flex-wrap items-start justify-between gap-2 border-b border-(--ui-stroke-secondary) px-4 py-3',
        children: [
          jsxs('div', {
            className: 'min-w-0 flex-1',
            children: [
              jsxs('div', {
                className: 'flex items-center gap-2',
                children: [
                  back,
                  jsx('h2', {
                    className: 'min-w-0 truncate text-sm font-semibold',
                    children: session.title || selected.id
                  })
                ]
              }),
              jsxs('div', {
                className: 'mt-1 flex flex-wrap items-center gap-1.5 text-[0.6875rem] text-(--ui-text-tertiary)',
                children: [
                  jsx(Badge, { variant: 'outline', size: 'xs', children: harnessLabel(selected.harness) }),
                  jsx(StateBadge, { state }),
                  jsx('span', {
                    children: session.state_basis
                      ? `Inferred state from local store: ${session.state_basis}`
                      : 'Inferred from the local store'
                  }),
                  jsx('span', { children: `id ${selected.id}` })
                ]
              })
            ]
          }),
          data.truncated
            ? jsx(Badge, {
                variant: 'warn',
                size: 'xs',
                children: `Showing the most recent ${data.returned_turns} of ${data.total_turns} turns`
              })
            : null
        ]
      }),
      jsxs('dl', {
        className: 'grid shrink-0 grid-cols-[auto_1fr] gap-x-3 gap-y-1 border-b border-(--ui-stroke-secondary) px-4 py-2 text-[0.6875rem]',
        children: [
          session.cwd
            ? jsx(MetaRow, {
                label: 'Working directory',
                children: jsx('span', { className: 'block truncate font-mono', children: session.cwd })
              })
            : null,
          cost
            ? jsx(MetaRow, {
                label: 'Cost (store estimate)',
                children: jsxs('span', {
                  children: [
                    cost,
                    jsx('span', {
                      className: 'ml-1 text-(--ui-text-tertiary)',
                      children: '(reported by the CLI store, not a billing figure)'
                    })
                  ]
                })
              })
            : null,
          tokens ? jsx(MetaRow, { label: 'Tokens', children: tokens }) : null,
          session.resume_cmd
            ? jsx(MetaRow, {
                label: 'Resume',
                children: jsxs('span', {
                  className: 'flex min-w-0 items-center gap-1',
                  children: [
                    jsx(Codicon, { name: 'terminal', size: '0.75rem' }),
                    jsx('code', { className: 'truncate font-mono', children: session.resume_cmd }),
                    jsx(CopyButton, {
                      text: session.resume_cmd,
                      appearance: 'icon',
                      buttonSize: 'icon-xs',
                      label: 'Copy resume command'
                    })
                  ]
                })
              })
            : null
        ]
      }),
      jsxs('div', {
        className: 'min-h-0 flex-1 overflow-y-auto px-4 py-3',
        children: [
          jsx('p', {
            className: 'mb-2 text-[0.6875rem] text-(--ui-text-tertiary)',
            children:
              'Transcript text is untrusted input: it is shown as plain text and is never executed. The agent tools send transcript text to the configured model provider when invoked.'
          }),
          errors.length
            ? jsx('p', {
                className: 'mb-2 text-[0.6875rem] text-(--ui-text-tertiary)',
                children: `Some stores could not be read: ${errors.join('; ')}`
              })
            : null,
          turns.length === 0
            ? jsx(EmptyState, {
                title: 'No readable turns',
                description: 'This session exists in the local store but has no readable message turns.'
              })
            : jsx('div', {
                className: 'flex flex-col gap-2',
                children: turns.map((turn, index) =>
                  jsx(TranscriptTurn, { turn: turn && typeof turn === 'object' ? turn : {}, }, `${index}`)
                )
              })
        ]
      })
    ]
  })
}

function CodingInboxPage({ rest }) {
  const profile = useValue(host.state.profile)
  const narrow = useValue(host.state.viewport).narrow
  const qc = useQueryClient()

  const [filters, setFilters] = useState({ harness: 'all', state: 'all', query: '', includeEnded: true })
  const [selected, setSelected] = useState(null)
  const deferredQuery = useDeferredValue(filters.query)
  const appliedFilters = { ...filters, query: deferredQuery }

  const statusQuery = useStatus(rest, profile)
  const sessionsQuery = useSessions(rest, profile, appliedFilters)
  const status = statusQuery.data && statusQuery.data.ok === true ? statusQuery.data : null
  const list = sessionsQuery.data && sessionsQuery.data.ok === true ? sessionsQuery.data : null
  const filtersActive =
    filters.harness !== 'all' || filters.state !== 'all' || filters.query.trim() !== '' || filters.includeEnded === false

  const updateFilters = patch => setFilters(prev => ({ ...prev, ...patch }))
  const clearFilters = () => setFilters({ harness: 'all', state: 'all', query: '', includeEnded: true })
  const refresh = () => {
    qc.invalidateQueries({ queryKey: QUERY_ROOT })
  }
  const showDetailOnly = Boolean(narrow && selected)

  const listColumn = jsxs('div', {
    className: narrow
      ? 'flex min-h-0 min-w-0 flex-1 flex-col'
      : 'flex min-h-0 w-[22rem] shrink-0 flex-col border-r border-(--ui-stroke-secondary)',
    children: [
      jsx('div', {
        className: 'flex shrink-0 items-center justify-between gap-2 px-4 py-1.5 text-[0.6875rem] text-(--ui-text-tertiary)',
        children: sessionsQuery.isLoading ? 'Loading...' : listSummary(list)
      }),
      list && Array.isArray(list.errors) && list.errors.length
        ? jsx('div', {
            className: 'shrink-0 border-b border-(--ui-stroke-secondary) px-4 py-1.5 text-[0.6875rem] text-(--ui-text-tertiary)',
            children: `Some stores could not be read: ${list.errors.join('; ')}`
          })
        : null,
      jsx(ListBody, {
        sessionsQuery,
        list,
        selected,
        onSelect: setSelected,
        onRetry: () => sessionsQuery.refetch(),
        onClearFilters: clearFilters,
        filtersActive
      })
    ]
  })

  const detail = selected
    ? jsx(SessionDetail, {
        rest,
        profile,
        selected,
        narrow: Boolean(narrow),
        onBack: () => setSelected(null)
      })
    : jsx('div', {
        className: 'flex min-h-0 min-w-0 flex-1 items-center justify-center p-6',
        children: jsx(EmptyState, {
          title: 'Select a session',
          description: 'Pick a session in the list to read its latest turns.'
        })
      })

  return jsxs('div', {
    className: 'flex h-full min-h-0 flex-col overflow-hidden bg-(--ui-surface-background)',
    children: [
      jsx(PageHeader, {
        status,
        statusFailed: statusQuery.isError,
        onRefresh: refresh
      }),
      jsx(FilterBar, { filters, onChange: updateFilters }),
      jsxs('div', {
        className: narrow ? 'flex min-h-0 flex-1 flex-col' : 'flex min-h-0 flex-1 flex-row',
        children: showDetailOnly ? detail : [listColumn, narrow ? null : detail]
      })
    ]
  })
}

export default {
  id: PLUGIN_ID,
  name: 'Coding Inbox',
  register(ctx) {
    const rest = ctx.rest
    ctx.registerMany([
      {
        id: 'page',
        area: ROUTES_AREA,
        data: { path: PAGE_PATH },
        render: () => jsx(CodingInboxPage, { rest })
      },
      {
        id: 'nav',
        area: SIDEBAR_NAV_AREA,
        order: 55,
        data: { path: PAGE_PATH, label: 'Coding Inbox', codicon: 'inbox' }
      },
      {
        id: 'open',
        area: PALETTE_AREA,
        data: {
          id: 'coding-inbox.open',
          label: 'Open Coding Inbox',
          keywords: ['coding', 'sessions', 'inbox', 'codex', 'claude', 'opencode'],
          run: () => host.navigate(PAGE_PATH)
        }
      }
    ])
  }
}

/** Pure helpers exposed for the Node smoke test in tests/test_desktop_plugin.py. */
export const __testing = Object.freeze({
  buildSessionsPath,
  formatAge,
  formatCost,
  formatTokens,
  harnessLabel,
  parseRestError,
  stateLabel,
  tokenTotal
})
