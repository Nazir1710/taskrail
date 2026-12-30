/** Everything about one node of a run: its job, result, attempts and events. */
import { X } from 'lucide-react'
import { Link } from 'react-router'

import { useJob } from '../../api/queries'
import type { Definition, Run, RunNode } from '../../api/types'
import { Details, Identifier, JsonView, Mono, Panel, Time } from '../../components/display'
import { LoadError } from '../../components/feedback'
import { JobBadge } from '../../components/state-badge'
import { Button } from '../../components/ui'
import { Attempts, Events } from '../jobs/history'
import { CancelJobButton } from '../jobs/job-actions'
import { describeReference } from './references'

const ACTIVE = ['BLOCKED', 'READY', 'RUNNING']

export function NodePanel({
  run,
  node,
  definition,
  onSelect,
  onClose,
}: {
  run: Run
  node: RunNode
  definition: Definition | undefined
  onSelect: (id: string) => void
  onClose: () => void
}) {
  const job = useJob(node.id)
  const name = node.node_id ?? node.id
  const dependents = run.nodes
    .filter((other) => other.depends_on.includes(name))
    .map((other) => other.node_id!)
  const references = definition?.nodes.find((other) => other.id === name)?.references ?? []

  const links = (ids: readonly string[]) =>
    ids.length ? (
      <span className="flex flex-wrap gap-x-3">
        {ids.map((id) => (
          <button
            key={id}
            type="button"
            className="link cursor-pointer"
            onClick={() => onSelect(id)}
          >
            <Mono>{id}</Mono>
          </button>
        ))}
      </span>
    ) : (
      'Nothing'
    )

  return (
    <Panel
      title={`Node ${name}`}
      actions={
        <Button variant="ghost" aria-label="Close the node details" onClick={onClose}>
          <X size={15} aria-hidden />
        </Button>
      }
    >
      <div className="flex flex-col gap-4">
        <Details
          items={[
            ['State', <JobBadge job={node} />],
            [
              'Job',
              <span className="flex flex-wrap items-center gap-2">
                <Link className="link" to={`/jobs/${node.id}`}>
                  Open job
                </Link>
                <Identifier id={node.id} />
              </span>,
            ],
            [
              'Task',
              <Mono>
                {node.task_name} v{node.task_version}
              </Mono>,
            ],
            ['Queue', <Mono>{node.queue}</Mono>],
            ['Attempts', `${node.attempt_count} of ${node.max_attempts}`],
            ['Finished', <Time value={node.finished_at} />],
            ['Depends on', links(node.depends_on)],
            ['Needed by', links(dependents)],
            ...(references.length
              ? [
                  [
                    'Input takes',
                    <ul>
                      {references.map((reference, index) => (
                        <li key={index}>
                          <Mono>{describeReference(reference)}</Mono>
                        </li>
                      ))}
                    </ul>,
                  ] as [string, React.ReactNode],
                ]
              : []),
          ]}
        />
        {node.error_code && (
          <p>
            Failed with <Mono>{node.error_code}</Mono>
            {node.attempt_count === 0 && ' before any attempt: its input could not be resolved'}.
          </p>
        )}
        {ACTIVE.includes(node.state) && !node.cancel_requested_at && (
          <div>
            <CancelJobButton key={node.id} job={node} />
          </div>
        )}
        <section aria-label="Result">
          <h3 className="mb-1 font-semibold">Result</h3>
          {node.state !== 'SUCCEEDED' ? (
            <p className="text-muted">Only a succeeded node has a result.</p>
          ) : job.data ? (
            <JsonView value={job.data.result} label={`Result of node ${name}`} />
          ) : job.error ? (
            <LoadError error={job.error} />
          ) : (
            <p className="text-muted">Loading…</p>
          )}
        </section>
        <section aria-label="Attempts of the node">
          <h3 className="mb-1 font-semibold">Attempts</h3>
          <Attempts key={node.id} jobId={node.id} compact />
        </section>
        <section aria-label="Events of the node">
          <h3 className="mb-1 font-semibold">Events</h3>
          <Events key={node.id} jobId={node.id} />
        </section>
      </div>
    </Panel>
  )
}
