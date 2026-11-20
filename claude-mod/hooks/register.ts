// aislop-ignore-next-line ai-slop/hallucinated-import -- 'claude-code' is the mod API the Claude Code engine provides, not an npm package
import type { Register } from 'claude-code'
import { formatRow } from './row'

// No `.catch`: a hook that throws falls through to the engine's own row.
export const register: Register = on => {
  on('ui.render', { component: 'AgentRow' }, async ($, e, next) =>
    next({ ...e, props: { ...e.props, body: formatRow(e.props, await $.clock.now()) } }),
  )
}
