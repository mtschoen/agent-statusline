// aislop-ignore-next-line ai-slop/hallucinated-import -- 'claude-code' is the mod API the Claude Code engine provides, not an npm package
import type { AgentStatus } from 'claude-code'

// Pure TypeScript twins of the Python formatters. The parity cases in
// parity-cases.ts (generated from the Python) hold each one to its source.

const ESCAPE = String.fromCharCode(27)
const RESET = `${ESCAPE}[0m`
const GREEN = `${ESCAPE}[38;2;0;175;0m`
const YELLOW = `${ESCAPE}[38;2;175;175;0m`
const ORANGE = `${ESCAPE}[38;2;175;90;0m`
const RED = `${ESCAPE}[38;2;175;0;0m`
const CACHE_READ = `${ESCAPE}[38;5;38m`
const CACHE_WRITE = ORANGE
const CONTEXT_DENOMINATOR = `${ESCAPE}[38;5;139m`

const RAMP = [
  [0, 175, 0],
  [175, 175, 0],
  [175, 0, 0],
] as const

const COMPACT_BUFFER_TOKENS = 33000
const RED_MARGIN_TOKENS = 20000
const ORANGE_THRESHOLD_1M_TOKENS = 500000
const NUDGE_THRESHOLD_TOKENS = 250000

const MODEL_BADGES: ReadonlyArray<readonly [string, string]> = [
  ['opus', `${ESCAPE}[35m`],
  ['sonnet', `${ESCAPE}[36m`],
  ['haiku', `${ESCAPE}[34m`],
  ['fable', `${ESCAPE}[32m`],
]

const ICON_COMPLETED = `${GREEN}✓${RESET}`
const ICON_FAILED = `${RED}✗${RESET}`
const ICON_PAUSED = `${YELLOW}⏸${RESET}`
const ICON_PENDING = `${CONTEXT_DENOMINATOR}○${RESET}`
const ICON_RUNNING = `${YELLOW}●${RESET}`

/** Python `round()`: halves go to the even neighbour. */
function roundHalfEven(value: number): number {
  const floor = Math.floor(value)
  const difference = value - floor
  if (difference < 0.5) return floor
  if (difference > 0.5) return floor + 1
  return floor % 2 === 0 ? floor : floor + 1
}

/**
 * Python `f"{value:.{decimals}f}"`. `toFixed` agrees except on an exact binary
 * tie, where Python rounds half to even and `toFixed` rounds up.
 */
function formatFixed(value: number, decimals: number): string {
  const doubled = value * 2 ** (decimals + 1)
  const isExactTie = Number.isInteger(doubled) && Math.abs(doubled) % 2 === 1
  if (!isExactTie) return value.toFixed(decimals)
  const scale = 10 ** decimals
  return (roundHalfEven(value * scale) / scale).toFixed(decimals)
}

function rampColor(position: number): string {
  const clamped = position < 0 ? 0 : position > 1 ? 1 : position
  const scaled = clamped * (RAMP.length - 1)
  const index = Math.min(Math.floor(scaled), RAMP.length - 2)
  const fraction = scaled - index
  const [fromRed, fromGreen, fromBlue] = RAMP[index]!
  const [toRed, toGreen, toBlue] = RAMP[index + 1]!
  const red = roundHalfEven(fromRed + (toRed - fromRed) * fraction)
  const green = roundHalfEven(fromGreen + (toGreen - fromGreen) * fraction)
  const blue = roundHalfEven(fromBlue + (toBlue - fromBlue) * fraction)
  return `${ESCAPE}[38;2;${red};${green};${blue}m`
}

function rampColorFor(value: number, warn: number, danger: number): string {
  if (warn === danger) return rampColor(0.5)
  return rampColor((value - warn) / (danger - warn))
}

export function formatTokens(count: number): string {
  if (count >= 1000000) return `${formatFixed(count / 1000000, 2)}M`
  if (count >= 1000) return `${formatFixed(count / 1000, 1)}K`
  return String(Math.trunc(count))
}

function versionFor(modelId: string, family: string): string {
  const match = new RegExp(`${family}-(\\d+)(?:-(\\d+))?`).exec(modelId)
  if (!match) return ''
  return match[2] ? `${match[1]!}.${match[2]}` : match[1]!
}

export function formatModelBadge(modelId: string | undefined): string {
  if (!modelId) return ''
  const lowered = modelId.toLowerCase()
  const suffix = lowered.includes('[1m]') ? '[1m]' : ''
  for (const [family, color] of MODEL_BADGES) {
    if (lowered.includes(family)) {
      return `${color}${family}${versionFor(lowered, family)}${suffix}${RESET}`
    }
  }
  const fallback = modelId.replace(/^claude-/, '')
  return `${CONTEXT_DENOMINATOR}${fallback || '?'}${RESET}`
}

export function formatContext(used: number, windowSize: number, modelId: string): string {
  if (windowSize <= 0) {
    if (used <= 0) return ''
    return `${CONTEXT_DENOMINATOR}${formatTokens(used)}${RESET} / ${CONTEXT_DENOMINATOR}???${RESET}`
  }
  const compactTokens = Math.max(0, windowSize - COMPACT_BUFFER_TOKENS)
  const redTokens = Math.max(0, compactTokens - RED_MARGIN_TOKENS)
  const isMillionWindow = windowSize >= 1000000 || modelId.includes('[1m]')
  const isOrangeBand = isMillionWindow && redTokens > ORANGE_THRESHOLD_1M_TOKENS
  const yellowTokens =
    isMillionWindow && redTokens > NUDGE_THRESHOLD_TOKENS
      ? NUDGE_THRESHOLD_TOKENS
      : Math.floor(windowSize / 2)
  let color = GREEN
  if (used >= redTokens) color = RED
  else if (isOrangeBand && used >= ORANGE_THRESHOLD_1M_TOKENS) color = ORANGE
  else if (used >= yellowTokens) color = YELLOW
  const percent = formatFixed((100 * used) / windowSize, 1)
  return (
    `${color}${formatTokens(used)}${RESET} / ` +
    `${CONTEXT_DENOMINATOR}${formatTokens(windowSize)}${RESET} ` +
    `(${color}${percent}%${RESET})`
  )
}

export function formatCache(read: number, write: number, input: number): string {
  const total = read + write + input
  if (total <= 0) return ''
  const hitPercent = (read * 100) / total
  const hit = `${rampColorFor(hitPercent, 90, 75)}${formatFixed(hitPercent, 0)}%${RESET} hit`
  const readPart = `${CACHE_READ}${formatTokens(read)}${RESET}`
  const writePart = `${CACHE_WRITE}${formatTokens(write)}${RESET}`
  return [readPart, writePart, hit].join(' / ')
}

export function formatCost(usd: number | undefined): string {
  if (usd === undefined || usd <= 0) return ''
  const color = usd >= 50 ? RED : usd >= 25 ? YELLOW : GREEN
  return `${color}$${formatFixed(usd, 2)}${RESET}`
}

function isFinished(status: AgentStatus): boolean {
  return status === 'completed' || status === 'failed' || status === 'killed'
}

export function formatElapsed(
  startMilliseconds: number,
  status: AgentStatus,
  nowMilliseconds: number,
): string {
  if (isFinished(status) || !(startMilliseconds > 0)) return ''
  const seconds = Math.max(0, Math.floor(Math.trunc(nowMilliseconds - startMilliseconds) / 1000))
  if (seconds < 60) return `${seconds}s`
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m${String(seconds % 60).padStart(2, '0')}s`
  const minutes = Math.floor((seconds % 3600) / 60)
  return `${Math.floor(seconds / 3600)}h${String(minutes).padStart(2, '0')}m`
}

export function statusIcon(status: AgentStatus): string {
  switch (status) {
    case 'completed':
      return ICON_COMPLETED
    case 'failed':
    case 'killed':
      return ICON_FAILED
    case 'waiting':
    case 'idle':
      return ICON_PAUSED
    case 'pending':
      return ICON_PENDING
    default:
      return ICON_RUNNING
  }
}
