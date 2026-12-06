// PC Optimizer dashboard page: live status, terminal guard, download throttle, latency monitor, and sound log.
import {createElement as h, useEffect, useState} from 'react'

const API = '/api/apps/pc-optimizer'
const muted = {color: 'var(--muted)', fontSize: 13, lineHeight: 1.6}
const card = {background: 'var(--card)', border: '1px solid var(--border)', borderRadius: 10, padding: 20}
const btn = {font: 'inherit', fontSize: 13, minHeight: 34, padding: '6px 14px', border: '1px solid var(--border)', borderRadius: 6, background: 'var(--bg)', color: 'var(--text)', cursor: 'pointer'}
const inp = {font: 'inherit', fontSize: 13, width: 88, padding: '6px 8px', border: '1px solid var(--border)', borderRadius: 6, background: 'var(--bg)', color: 'var(--text)'}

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
  const [kbps, setKbps] = useState('2000'), [warnMs, setWarnMs] = useState('120')

  const syncInputs = d => {
    if (!d) return
    if (d.download_throttle_kbps != null) setKbps(String(d.download_throttle_kbps))
    if (d.latency_warn_ms != null) setWarnMs(String(Math.round(d.latency_warn_ms)))
  }
  const refresh = async () => { const d = await call('/status'); setS(d); syncInputs(d) }

  useEffect(() => {
    refresh().catch(e => setErr(e.message))
    const t = setInterval(() => call('/status').then(setS).catch(() => {}), 5000)
    return () => clearInterval(t)
  }, [])

  async function patch(payload) {
    setBusy(true); setErr('')
    try { const d = await call('/settings', payload); setS(d); syncInputs(d) }
    catch (e) { setErr(e.message) }
    finally { setBusy(false) }
  }

  const g = s && s.guard ? s.guard : {actions: {}, recent: []}
  const lat = s && s.latest_latency ? s.latest_latency : null
  const sounds = s && Array.isArray(s.recent_sounds) ? s.recent_sounds : []

  return h('main', {style: {maxWidth: 1000, margin: '0 auto', padding: '28px 24px 48px', color: 'var(--text)', fontFamily: 'system-ui,sans-serif'}},
    h('header', {style: {display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 16}},
      h('div', {},
        h('h1', {style: {fontSize: 24, margin: 0, fontWeight: 650}}, 'PC Optimizer'),
        h('p', {style: {...muted, margin: '6px 0 0'}}, 'Low level gaming resource allocator: focus protection, bulk download throttling (never pauses), live latency monitoring, and error sound tracing.')),
      h('button', {type: 'button', style: btn, onClick: () => refresh().catch(e => setErr(e.message))}, 'Refresh')),
    err && h('p', {role: 'alert', style: {color: 'var(--danger,#d95d64)', marginTop: 16}}, err),
    !s && !err && h('p', {style: {...muted, marginTop: 16}}, 'Loading status...'),
    s && h('div', {style: {display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(270px,1fr))', gap: 16, marginTop: 20}},
      h('section', {style: card},
        h('h2', {style: {fontSize: 15, margin: '0 0 10px'}}, 'Terminal Guard'),
        h('p', {style: {...muted, margin: '0 0 14px'}}, 'Hides, logs, and routes stray console windows off the main gaming display.'),
        h('div', {style: {display: 'flex', alignItems: 'center', gap: 12}},
          h('span', {style: {fontWeight: 600, color: s.terminal_guard_enabled ? 'var(--ok,#2ea043)' : 'var(--muted)'}}, s.terminal_guard_enabled ? 'Enabled' : 'Disabled'),
          h('button', {type: 'button', disabled: busy, style: {...btn, marginLeft: 'auto'}, onClick: () => patch({terminal_guard_enabled: !s.terminal_guard_enabled})}, busy ? '...' : (s.terminal_guard_enabled ? 'Turn off' : 'Turn on')))),
      h('section', {style: card},
        h('h2', {style: {fontSize: 15, margin: '0 0 10px'}}, 'Download Throttle (Never Pause)'),
        h('p', {style: {...muted, margin: '0 0 10px'}}, 'Keeps Steam and bulk sync moving at a capped KB/s rate while gaming so ping stays low.'),
        h('div', {style: {display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap'}},
          h('input', {type: 'number', min: 250, max: 100000, value: kbps, onChange: e => setKbps(e.target.value), style: inp}),
          h('span', {style: muted}, 'KB/s'),
          h('button', {type: 'button', disabled: busy, style: btn, onClick: () => patch({download_throttle_kbps: Number(kbps) || 2000})}, 'Set'),
          h('button', {type: 'button', disabled: busy, style: {...btn, marginLeft: 'auto'}, onClick: () => patch({download_throttle_enabled: !s.download_throttle_enabled})}, s.download_throttle_enabled ? 'On' : 'Off'))),
      h('section', {style: card},
        h('h2', {style: {fontSize: 15, margin: '0 0 10px'}}, 'Latency Monitor'),
        h('p', {style: {...muted, margin: '0 0 10px'}}, lat
          ? ('Latest (' + lat.target + '): ' + Math.round(lat.median_ms || 0) + ' ms median, ' + Math.round(lat.loss_pct || 0) + '% loss (' + lat.status + ')')
          : 'Waiting for first latency sample.'),
        h('div', {style: {display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap'}},
          h('input', {type: 'number', min: 20, max: 5000, value: warnMs, onChange: e => setWarnMs(e.target.value), style: inp}),
          h('span', {style: muted}, 'ms warn'),
          h('button', {type: 'button', disabled: busy, style: btn, onClick: () => { const w = Number(warnMs) || 120; patch({latency_warn_ms: w, latency_bad_ms: w * 2}) }}, 'Set'),
          h('button', {type: 'button', disabled: busy, style: {...btn, marginLeft: 'auto'}, onClick: () => patch({latency_monitor_enabled: !s.latency_monitor_enabled})}, s.latency_monitor_enabled ? 'On' : 'Off')))),
    s && g.recent.length > 0 && h('section', {style: {...card, marginTop: 16}},
      h('h2', {style: {fontSize: 15, margin: '0 0 10px'}}, 'Recent Consoles'),
      ...g.recent.slice().reverse().map((r, i) => h('div', {key: i, style: {...muted, borderTop: i ? '1px solid var(--border)' : 'none', padding: '6px 0'}},
        (r.action || '?') + ' · ' + (r.process || '?') + (r.parent_process ? ' (parent: ' + r.parent_process + ')' : '') + (r.wants_input ? ' · wants input' : '')))),
    s && h('section', {style: {...card, marginTop: 16}},
      h('h2', {style: {fontSize: 15, margin: '0 0 10px'}}, 'Recent Error Sounds and Audio Dings'),
      sounds.length > 0
        ? sounds.slice().reverse().map((r, i) => h('div', {key: i, style: {...muted, borderTop: i ? '1px solid var(--border)' : 'none', padding: '6px 0'}},
            (r.event || '?') + ' · ' + (r.source_process || r.foreground_process || '?') + (r.peak != null ? (' · peak ' + r.peak) : '')))
        : h('p', {style: muted}, 'No unexpected system sounds or background audio bursts recorded yet.')),
    s && h('p', {style: {...muted, marginTop: 24}}, 'Settings write directly to PC Optimizer settings.json and are picked up live by the running watchers.')
  )
}
