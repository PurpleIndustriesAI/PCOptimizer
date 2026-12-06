// PC Optimizer dashboard page: live status and a terminal-guard toggle.
import {createElement as h, useEffect, useState} from 'react'

const API = '/api/apps/pc-optimizer'
const muted = {color: 'var(--muted)', fontSize: 13, lineHeight: 1.6}
const card = {background: 'var(--card)', border: '1px solid var(--border)', borderRadius: 10, padding: 20}
const btn = {font: 'inherit', fontSize: 13, minHeight: 38, padding: '8px 16px', border: '1px solid var(--border)', borderRadius: 6, background: 'var(--bg)', color: 'var(--text)', cursor: 'pointer'}

async function call(path, body) {
  const r = await fetch(API + path, {
    method: body ? 'POST' : 'GET',
    credentials: 'same-origin',
    headers: body ? {'Content-Type': 'application/json'} : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  const d = await r.json().catch(() => ({}))
  if (!r.ok) throw Error(r.status === 401 || r.status === 403
    ? 'Owner access or app trust is required. Check Core Settings, then retry.'
    : d.error || 'PC Optimizer is unavailable.')
  return d
}

export default function PCOptimizer() {
  const [s, setS] = useState(null), [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const refresh = async () => setS(await call('/status'))
  useEffect(() => {
    refresh().catch(e => setErr(e.message))
    const t = setInterval(() => refresh().catch(() => {}), 5000)
    return () => clearInterval(t)
  }, [])
  async function toggleGuard() {
    setBusy(true); setErr('')
    try { setS(await call('/terminal-guard', {enabled: !s.terminal_guard_enabled})) }
    catch (e) { setErr(e.message) }
    finally { setBusy(false) }
  }
  const g = s && s.guard ? s.guard : {actions: {}, recent: []}
  return h('main', {style: {maxWidth: 1000, margin: '0 auto', padding: '28px 24px 48px', color: 'var(--text)', fontFamily: 'system-ui,sans-serif'}},
    h('header', {style: {display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 16}},
      h('div', {},
        h('h1', {style: {fontSize: 24, margin: 0, fontWeight: 650}}, 'PC Optimizer'),
        h('p', {style: {...muted, margin: '6px 0 0'}}, 'Low-level gaming resource allocator: real-RAM/CPU priority for the active game, PSU power safety, and focus protection.')),
      h('button', {type: 'button', style: btn, onClick: () => refresh().catch(e => setErr(e.message))}, 'Refresh')),
    err && h('p', {role: 'alert', style: {color: 'var(--danger,#d95d64)', marginTop: 16}}, err),
    !s && !err && h('p', {style: {...muted, marginTop: 16}}, 'Loading status…'),
    s && h('div', {style: {display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(260px,1fr))', gap: 16, marginTop: 20}},
      h('section', {style: card},
        h('h2', {style: {fontSize: 15, margin: '0 0 10px'}}, 'Terminal guard'),
        h('p', {style: {...muted, margin: '0 0 14px'}}, 'Hides, logs and side-routes stray console windows that steal focus from your game.'),
        h('div', {style: {display: 'flex', alignItems: 'center', gap: 12}},
          h('span', {style: {fontWeight: 600, color: s.terminal_guard_enabled ? 'var(--ok,#2ea043)' : 'var(--muted)'}}, s.terminal_guard_enabled ? 'Enabled' : 'Disabled'),
          h('button', {type: 'button', disabled: busy, style: {...btn, marginLeft: 'auto'}, onClick: toggleGuard}, busy ? '…' : (s.terminal_guard_enabled ? 'Turn off' : 'Turn on')))),
      h('section', {style: card},
        h('h2', {style: {fontSize: 15, margin: '0 0 10px'}}, 'Side display routing'),
        h('p', {style: {...muted, margin: 0}}, (s.side_display_routing ? 'On' : 'Off') + ' · preference: ' + s.side_display_preference)),
      h('section', {style: card},
        h('h2', {style: {fontSize: 15, margin: '0 0 10px'}}, 'Guard activity'),
        Object.keys(g.actions).length
          ? h('ul', {style: {...muted, margin: 0, paddingLeft: 18}}, ...Object.entries(g.actions).map(([a, n]) => h('li', {key: a}, a + ': ' + n)))
          : h('p', {style: muted}, 'No console events recorded yet.'))),
    s && g.recent.length > 0 && h('section', {style: {...card, marginTop: 16}},
      h('h2', {style: {fontSize: 15, margin: '0 0 10px'}}, 'Recent consoles'),
      ...g.recent.slice().reverse().map((r, i) => h('div', {key: i, style: {...muted, borderTop: i ? '1px solid var(--border)' : 'none', padding: '6px 0'}},
        (r.action || '?') + ' · ' + (r.process || '?') + (r.wants_input ? ' · wants input' : '')))),
    s && h('p', {style: {...muted, marginTop: 24}}, 'Changes here write PC Optimizer settings; the running guard applies them within a couple of seconds.')
  )
}
