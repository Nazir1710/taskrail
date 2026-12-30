import { lazy, Suspense } from 'react'
import { Link, Route, Routes } from 'react-router'

import { Empty, Loading } from './components/display'
import { NavigationProvider } from './components/navigation'
import { Shell } from './components/shell'
import { AccessKeysPage } from './features/access-keys/access-keys-page'
import { DeadLettersPage } from './features/dead-letters/dead-letters-page'
import { JobHistoryPage, JobPage } from './features/jobs/job-page'
import { JobsPage } from './features/jobs/jobs-page'
import { MonitoringPage } from './features/monitoring/monitoring-page'
import { OverviewPage } from './features/overview/overview-page'
import { SchedulePage } from './features/schedules/schedule-page'
import { SchedulesPage } from './features/schedules/schedules-page'
import { WorkersPage } from './features/workers/workers-page'
import { DefinitionsPage } from './features/workflows/definitions-page'
import { RunsPage } from './features/workflows/runs-page'
import { ConnectionProvider } from './live/connection'
import type { Source } from './live/stream'
import { useCan } from './session/context'
import { SessionGate } from './session/session-gate'

// The graph library is large and only these two pages draw graphs.
const RunPage = lazy(() =>
  import('./features/workflows/run-page').then((module) => ({ default: module.RunPage })),
)
const DefinitionPage = lazy(() =>
  import('./features/workflows/definition-page').then((module) => ({
    default: module.DefinitionPage,
  })),
)

export function App({ createSource }: { createSource?: (url: string) => Source }) {
  return (
    <SessionGate>
      <ConnectionProvider createSource={createSource}>
        <Dashboard />
      </ConnectionProvider>
    </SessionGate>
  )
}

function Dashboard() {
  const can = useCan()
  return (
    <NavigationProvider>
      <Shell>
        <Suspense fallback={<Loading />}>
          <Routes>
            <Route path="/" element={<OverviewPage />} />
            <Route path="/jobs" element={<JobsPage />} />
            <Route path="/jobs/:jobId" element={<JobPage />} />
            <Route path="/jobs/:jobId/history" element={<JobHistoryPage />} />
            <Route path="/workflows" element={<RunsPage />} />
            <Route path="/workflows/runs/:runId" element={<RunPage />} />
            <Route path="/workflows/definitions" element={<DefinitionsPage />} />
            <Route path="/workflows/definitions/:definitionId" element={<DefinitionPage />} />
            <Route path="/workers" element={<WorkersPage />} />
            <Route path="/schedules" element={<SchedulesPage />} />
            <Route path="/schedules/:scheduleId" element={<SchedulePage />} />
            <Route path="/dead-letters" element={<DeadLettersPage />} />
            <Route path="/monitoring" element={<MonitoringPage />} />
            {can('credentials:manage') && (
              <Route path="/access-keys" element={<AccessKeysPage />} />
            )}
            <Route
              path="*"
              element={
                <Empty title="There is no such page.">
                  <Link className="link" to="/">
                    Go to the overview
                  </Link>
                </Empty>
              }
            />
          </Routes>
        </Suspense>
      </Shell>
    </NavigationProvider>
  )
}
