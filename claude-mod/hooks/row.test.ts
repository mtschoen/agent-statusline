import { expect, test } from 'claude-code/testing'
import { formatCache, formatContext, formatCost, formatModelBadge, statusIcon } from './format'
import { formatRow, type RowAgent } from './row'

const NOW = 1700000000000

const FULL: RowAgent = {
  description: 'Map the installer',
  label: 'ignored',
  name: 'mapper',
  status: 'running',
  startTime: NOW - 65000,
  model: 'claude-haiku-5-5',
  contextWindowSize: 200000,
  tokenCount: 40000,
  cost: { usd: 1.5 },
  usage: [
    { model: 'claude-haiku-5-5', input_tokens: 2500, output_tokens: 10, cache_read_input_tokens: 45000, cache_creation_input_tokens: 2500 },
    { model: 'claude-sonnet-5-5', input_tokens: 2500, output_tokens: 10, cache_read_input_tokens: 45000, cache_creation_input_tokens: 2500 },
  ],
}

test('a full row has every piece in order', async () => {
  const head = [statusIcon('running'), formatModelBadge('claude-haiku-5-5'), 'Map the installer'].join(' ')
  const expected = [
    head,
    formatContext(40000, 200000, 'claude-haiku-5-5'),
    formatCache(90000, 5000, 5000),
    formatCost(1.5),
    '1m05s',
  ].join(' | ')
  expect(formatRow(FULL, NOW)).toBe(expected)
})

test('a pane teammate row has no stray separators', async () => {
  const { model, contextWindowSize, usage, cost, ...bare } = FULL
  const row = formatRow({ ...bare, tokenCount: 0 }, NOW)
  expect(row).toBe(`${statusIcon('running')} Map the installer | 1m05s`)
})

test('a multi-line label stays on one line', async () => {
  const row = formatRow({ ...FULL, description: '', label: 'first\n  second' }, NOW)
  expect(row).toContain('first second')
  expect(row).not.toContain('\n')
})

test('a finished agent shows no elapsed', async () => {
  const head = [statusIcon('completed'), formatModelBadge('claude-haiku-5-5'), 'Map the installer'].join(' ')
  const expected = [
    head,
    formatContext(40000, 200000, 'claude-haiku-5-5'),
    formatCache(90000, 5000, 5000),
    formatCost(1.5),
  ].join(' | ')
  expect(formatRow({ ...FULL, status: 'completed' }, NOW)).toBe(expected)
})

test('the hook writes the body over an incoming one', async ($, on) => {
  let seen: string | undefined
  on('clock.now', () => ({ value: NOW }))
  on('ui.render', { component: 'AgentRow' }, ($, e) => {
    seen = e.props.body
    const { Text } = $.ui.resolve(e)
    return Text({ children: 'engine' }) as never
  })
  const ui = await $.ui.mount({
    plugin: 'agent-statusline-rows',
    surface: 'terminal',
    component: 'AgentRow',
    props: { ...FULL, body: 'from settings' } as never,
  })
  expect(seen).toBe(formatRow(FULL, NOW))
  await ui.unmount()
})
