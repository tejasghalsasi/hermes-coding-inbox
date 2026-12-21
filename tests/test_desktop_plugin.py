"""Tests for the desktop half (desktop/plugin.js).

The desktop app loads plugin.js uncompiled as plain ESM. These tests do not
need the desktop app: they check the source contract the loader and the review
requirements depend on, and (when node is installed) import the module against
small stubs of @hermes/plugin-sdk and react to exercise register(), the page
component and the pure helpers.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_JS = ROOT / "desktop" / "plugin.js"

ALLOWED_IMPORTS = {"@hermes/plugin-sdk", "react", "react/jsx-runtime"}

SDK_STUB = """\
export const ROUTES_AREA = 'routes'
export const SIDEBAR_NAV_AREA = 'sidebar.nav'
export const PALETTE_AREA = 'palette'
export const host = {
  state: {
    profile: { get: () => 'default' },
    viewport: { get: () => ({ width: 1280, height: 800, narrow: false }) }
  },
  navigate: path => {
    globalThis.__inboxNavCalls = globalThis.__inboxNavCalls || []
    globalThis.__inboxNavCalls.push(path)
  }
}
export const useValue = atom => atom.get()
export const useQuery = () => ({
  data: undefined,
  isLoading: false,
  isError: false,
  error: null,
  refetch: () => {}
})
export const useQueryClient = () => ({ invalidateQueries: () => {} })
export const cn = (...parts) => parts.filter(Boolean).join(' ')
const component = name => {
  const fn = props => ({ component: name, props })
  fn.displayName = name
  return fn
}
export const Badge = component('Badge')
export const Button = component('Button')
export const Codicon = component('Codicon')
export const CopyButton = component('CopyButton')
export const EmptyState = component('EmptyState')
export const ErrorState = component('ErrorState')
export const GlyphSpinner = component('GlyphSpinner')
export const SearchField = component('SearchField')
export const SegmentedControl = component('SegmentedControl')
export const Switch = component('Switch')
export const Tip = component('Tip')
"""

REACT_STUB = """\
export function useState(initial) {
  return [initial, () => {}]
}
export function useDeferredValue(value) {
  return value
}
"""

JSX_RUNTIME_STUB = """\
export function jsx(type, props, key) {
  return { type, props: props || {}, key }
}
export const jsxs = jsx
"""

HARNESS = """\
import assert from 'node:assert/strict'
import plugin, { __testing } from './plugin.js'

const failures = []
function check(name, fn) {
  try {
    fn()
  } catch (error) {
    failures.push(name + ': ' + (error && error.message ? error.message : String(error)))
  }
}

const registered = []
const ctx = {
  rest: async () => ({ ok: true }),
  registerMany: items => {
    registered.push(...items)
    return () => {}
  }
}

check('default export shape', () => {
  assert.equal(plugin.id, 'hermes-coding-inbox')
  assert.equal(plugin.name, 'Coding Inbox')
  assert.equal(typeof plugin.register, 'function')
})

check('register contributes route, nav row and palette command', () => {
  plugin.register(ctx)
  assert.equal(registered.length, 3)
  const route = registered.find(item => item.area === 'routes')
  assert.ok(route, 'route contribution missing')
  assert.equal(route.data.path, '/coding-inbox')
  assert.equal(typeof route.render, 'function')
  const nav = registered.find(item => item.area === 'sidebar.nav')
  assert.ok(nav, 'sidebar nav contribution missing')
  assert.equal(nav.data.path, '/coding-inbox')
  assert.equal(nav.data.label, 'Coding Inbox')
  assert.equal(nav.data.codicon, 'inbox')
  const palette = registered.find(item => item.area === 'palette')
  assert.ok(palette, 'palette contribution missing')
  assert.equal(palette.data.id, 'coding-inbox.open')
  palette.data.run()
  assert.deepEqual(globalThis.__inboxNavCalls, ['/coding-inbox'])
})

check('page component renders an element descriptor', () => {
  const route = registered.find(item => item.area === 'routes')
  const element = route.render()
  assert.ok(element && typeof element.type === 'function')
  assert.equal(typeof element.props.rest, 'function')
  const tree = element.type(element.props)
  assert.ok(tree && typeof tree === 'object')
})

check('formatCost never shows an exact or negative figure', () => {
  const { formatCost } = __testing
  assert.equal(formatCost(0.42), '~$0.42')
  assert.equal(formatCost(0), '~$0.00')
  assert.equal(formatCost(0.0004), '~$0.0004')
  assert.equal(formatCost(null), null)
  assert.equal(formatCost(-1), null)
  assert.equal(formatCost(Number.NaN), null)
})

check('tokenTotal ignores the redundant total key and formatTokens scales', () => {
  const { tokenTotal, formatTokens } = __testing
  assert.equal(tokenTotal({ input: 100, output: 50, total: 999 }), 150)
  assert.equal(tokenTotal({ reasoning: 5, cache_read: 10 }), 15)
  assert.equal(tokenTotal(null), null)
  assert.equal(tokenTotal({}), null)
  assert.equal(formatTokens(1500), '1.5k tokens')
  assert.equal(formatTokens(999), '999 tokens')
  assert.equal(formatTokens(2500000), '2.5M tokens')
  assert.equal(formatTokens(null), null)
})

check('formatAge reads ISO timestamps relative to now', () => {
  const { formatAge } = __testing
  const now = Date.parse('2026-12-21T17:34:00Z')
  assert.equal(formatAge('2026-12-21T17:33:15Z', now), '45s ago')
  assert.equal(formatAge('2026-12-21T17:30:00Z', now), '4m ago')
  assert.equal(formatAge('2026-12-21T14:00:00Z', now), '3h ago')
  assert.equal(formatAge('2026-12-19T17:00:00Z', now), '2d ago')
  assert.equal(formatAge('not a date', now), 'unknown')
  assert.equal(formatAge(null, now), 'unknown')
})

check('buildSessionsPath encodes only non-default filters', () => {
  const { buildSessionsPath } = __testing
  assert.equal(buildSessionsPath({}), '/sessions')
  assert.equal(buildSessionsPath({ harness: 'all', state: 'all', query: '   ', includeEnded: true }), '/sessions')
  assert.equal(
    buildSessionsPath({ harness: 'codex', state: 'idle', query: ' hello ', includeEnded: false, limit: 20 }),
    '/sessions?harness=codex&state=idle&query=hello&include_ended=false&limit=20'
  )
})

check('parseRestError reads the backend JSON envelope', () => {
  const { parseRestError } = __testing
  const unreadable = parseRestError(
    new Error('422: {"ok":false,"error":{"code":"unreadable","message":"cannot parse store"}}')
  )
  assert.equal(unreadable.status, 422)
  assert.equal(unreadable.code, 'unreadable')
  assert.equal(unreadable.message, 'cannot parse store')
  const notFound = parseRestError({
    statusCode: 404,
    message: '404: {"ok":false,"error":{"code":"not_found","message":"gone"}}'
  })
  assert.equal(notFound.status, 404)
  assert.equal(notFound.code, 'not_found')
  assert.equal(notFound.message, 'gone')
  const plain = parseRestError(new Error('boom'))
  assert.equal(plain.status, null)
  assert.equal(plain.code, null)
  assert.equal(plain.message, 'boom')
})

check('labels cover every harness and state', () => {
  const { harnessLabel, stateLabel } = __testing
  assert.equal(harnessLabel('claude-code'), 'Claude Code')
  assert.equal(harnessLabel('codex'), 'Codex CLI')
  assert.equal(harnessLabel('opencode'), 'OpenCode')
  assert.equal(harnessLabel('other'), 'other')
  assert.equal(stateLabel('waiting'), 'Waiting')
  assert.equal(stateLabel('nope'), 'Unknown')
})

if (failures.length) {
  console.error(failures.join('\\n'))
  process.exit(1)
}
console.log(JSON.stringify({ ok: true, checks: 9 }))
"""


def test_plugin_source_contract():
    text = PLUGIN_JS.read_text(encoding="utf-8")
    assert "\u2014" not in text, "em dash found in desktop/plugin.js"
    imports = set(re.findall(r"from\s+['\"]([^'\"]+)['\"]", text))
    assert imports, "no imports found"
    assert imports <= ALLOWED_IMPORTS, f"disallowed import specifiers: {sorted(imports - ALLOWED_IMPORTS)}"
    for banned in ("dangerouslySetInnerHTML", "innerHTML", "eval(", "new Function", "require("):
        assert banned not in text, f"forbidden pattern in plugin.js: {banned}"
    assert "id: PLUGIN_ID" in text
    assert "name: 'Coding Inbox'" in text
    assert "register(ctx)" in text


def _write_node_stubs(root: Path) -> None:
    (root / "package.json").write_text('{"type": "module"}', encoding="utf-8")

    sdk = root / "node_modules" / "@hermes" / "plugin-sdk"
    sdk.mkdir(parents=True)
    (sdk / "package.json").write_text(
        json.dumps({"name": "@hermes/plugin-sdk", "version": "0.0.0-stub", "type": "module", "exports": "./index.js"})
    )
    (sdk / "index.js").write_text(SDK_STUB, encoding="utf-8")

    react = root / "node_modules" / "react"
    react.mkdir(parents=True)
    (react / "package.json").write_text(
        json.dumps(
            {
                "name": "react",
                "version": "0.0.0-stub",
                "type": "module",
                "exports": {".": "./index.js", "./jsx-runtime": "./jsx-runtime.js"},
            }
        )
    )
    (react / "index.js").write_text(REACT_STUB, encoding="utf-8")
    (react / "jsx-runtime.js").write_text(JSX_RUNTIME_STUB, encoding="utf-8")


def test_desktop_plugin_node_smoke(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    shutil.copy2(PLUGIN_JS, tmp_path / "plugin.js")
    _write_node_stubs(tmp_path)
    (tmp_path / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    proc = subprocess.run(
        [node, "harness.mjs"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"node harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload == {"ok": True, "checks": 9}
