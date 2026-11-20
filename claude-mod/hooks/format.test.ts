import { expect, test } from 'claude-code/testing'
import type { AgentStatus } from 'claude-code'
import {
  formatCache,
  formatContext,
  formatCost,
  formatElapsed,
  formatModelBadge,
  formatTokens,
  statusIcon,
} from './format'
import { PARITY_CASES } from './parity-cases'

type ParityCase = { formatter: string; arguments: readonly unknown[]; expected: string }

function dispatch(parityCase: ParityCase): string {
  const given = parityCase.arguments as unknown[]
  switch (parityCase.formatter) {
    case 'tokens':
      return formatTokens(...(given as [number]))
    case 'modelBadge':
      return formatModelBadge(...(given as [string | undefined]))
    case 'context':
      return formatContext(...(given as [number, number, string]))
    case 'cache':
      return formatCache(...(given as [number, number, number]))
    case 'cost':
      return formatCost(...(given as [number | undefined]))
    case 'elapsed':
      return formatElapsed(...(given as [number, AgentStatus, number]))
    default:
      throw new Error(`unknown formatter ${parityCase.formatter}`)
  }
}

test('every parity case matches the Python formatter', async () => {
  for (const parityCase of PARITY_CASES as readonly ParityCase[]) {
    expect({ case: parityCase.arguments, got: dispatch(parityCase) }).toEqual({
      case: parityCase.arguments,
      got: parityCase.expected,
    })
  }
})

test('the seven statuses map to five distinct icons', async () => {
  const statuses: AgentStatus[] = ['pending', 'running', 'waiting', 'idle', 'completed', 'failed', 'killed']
  expect(new Set(statuses.map(statusIcon)).size).toBe(5)
  expect(statusIcon('waiting')).toBe(statusIcon('idle'))
  expect(statusIcon('failed')).toBe(statusIcon('killed'))
})

test('a killed agent shows no elapsed', async () => {
  expect(formatElapsed(1700000000000 - 65000, 'killed', 1700000000000)).toBe('')
})
