// aislop-ignore-next-line ai-slop/hallucinated-import -- 'claude-code' is the mod API the Claude Code engine provides, not an npm package
import type { AgentInfo } from 'claude-code'
import { formatCache, formatContext, formatCost, formatElapsed, formatModelBadge, statusIcon } from './format'

export type RowAgent = Pick<
  AgentInfo,
  | 'description'
  | 'label'
  | 'name'
  | 'status'
  | 'startTime'
  | 'model'
  | 'contextWindowSize'
  | 'tokenCount'
  | 'usage'
  | 'cost'
>

function sumUsage(agent: RowAgent): [number, number, number] {
  let read = 0
  let write = 0
  let input = 0
  for (const turn of agent.usage ?? []) {
    read += turn.cache_read_input_tokens ?? 0
    write += turn.cache_creation_input_tokens ?? 0
    input += turn.input_tokens ?? 0
  }
  return [read, write, input]
}

export function formatRow(agent: RowAgent, nowMilliseconds: number): string {
  const description = (agent.description || agent.label || agent.name || '').replace(/\s+/g, ' ').trim()
  const head = [statusIcon(agent.status), formatModelBadge(agent.model), description]
    .filter(piece => piece !== '')
    .join(' ')
  const [read, write, input] = sumUsage(agent)
  return [
    head,
    formatContext(agent.tokenCount, agent.contextWindowSize ?? 0, agent.model ?? ''),
    formatCache(read, write, input),
    formatCost(agent.cost?.usd),
    formatElapsed(agent.startTime, agent.status, nowMilliseconds),
  ]
    .filter(piece => piece !== '')
    .join(' | ')
}
