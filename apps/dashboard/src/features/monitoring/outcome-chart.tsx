/** Jobs that ended, by period and final state. The page has the same numbers in a table. */
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'

import type { Statistics } from '../../api/types'
import { formatTime } from '../../lib/format'

const SERIES = [
  { key: 'succeeded', name: 'Succeeded', color: 'var(--chart-succeeded)' },
  { key: 'cancelled', name: 'Cancelled', color: 'var(--chart-cancelled)' },
  { key: 'dead', name: 'Dead', color: 'var(--chart-dead)' },
] as const

const clock = (value: string) => new Date(value).toISOString().slice(11, 16)
const tick = { fill: 'var(--muted)', fontSize: 12 }

export default function OutcomeChart({ buckets }: { buckets: Statistics['buckets'] }) {
  return (
    <div role="img" aria-label="Jobs that ended in each period, by final state">
      <ResponsiveContainer width="100%" height={260}>
        <BarChart data={buckets} margin={{ left: 0, right: 8, top: 8 }} maxBarSize={24}>
          <CartesianGrid vertical={false} stroke="var(--line)" />
          <XAxis
            dataKey="start"
            tickFormatter={clock}
            minTickGap={24}
            tickLine={false}
            axisLine={{ stroke: 'var(--line-strong)' }}
            tick={tick}
          />
          <YAxis allowDecimals={false} width={44} tickLine={false} axisLine={false} tick={tick} />
          <Tooltip
            cursor={{ fill: 'var(--raised)' }}
            labelFormatter={(value) => `From ${formatTime(String(value))}`}
            contentStyle={{
              background: 'var(--surface)',
              border: '1px solid var(--line-strong)',
              borderRadius: 6,
              color: 'var(--ink)',
            }}
            itemStyle={{ color: 'var(--ink)' }}
          />
          <Legend
            iconType="square"
            itemSorter={null}
            formatter={(value: string) => <span style={{ color: 'var(--muted)' }}>{value}</span>}
          />
          {SERIES.map((series) => (
            <Bar
              key={series.key}
              dataKey={series.key}
              name={series.name}
              stackId="jobs"
              fill={series.color}
              stroke="var(--surface)"
              strokeWidth={1}
              isAnimationActive={false}
            />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}
