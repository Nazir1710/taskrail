/** Unfinished jobs by queue. The table under the chart has the same numbers. */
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

import type { Overview } from '../../api/types'

const SERIES = [
  { key: 'running', name: 'Running', color: 'var(--chart-running)' },
  { key: 'due', name: 'Due', color: 'var(--chart-due)' },
  { key: 'waiting', name: 'Waiting', color: 'var(--chart-waiting)' },
] as const

export default function QueueChart({ queues }: { queues: Overview['queues'] }) {
  return (
    <div role="img" aria-label="Running, due and waiting jobs of each queue">
      <ResponsiveContainer width="100%" height={queues.length * 38 + 76}>
        <BarChart data={queues} layout="vertical" margin={{ left: 0, right: 16 }} barSize={18}>
          <CartesianGrid horizontal={false} stroke="var(--line)" />
          <XAxis
            type="number"
            allowDecimals={false}
            tickLine={false}
            axisLine={false}
            tick={{ fill: 'var(--muted)', fontSize: 12 }}
          />
          <YAxis
            type="category"
            dataKey="queue"
            width={110}
            tickLine={false}
            axisLine={{ stroke: 'var(--line-strong)' }}
            tick={{ fill: 'var(--muted)', fontSize: 12 }}
          />
          <Tooltip
            cursor={{ fill: 'var(--raised)' }}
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
            // In the order of the segments, not alphabetically.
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
              strokeWidth={2}
              isAnimationActive={false}
            />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}
