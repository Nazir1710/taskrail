/**
 * The dependency graph of a workflow. Zoom and pan with the mouse, touch or the controls; Tab
 * moves between nodes and Enter selects one.
 */
import {
  Background,
  ControlButton,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  useViewportStore,
  type Edge,
  type Node,
  type NodeProps,
  type Viewport,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { Maximize, Minus, Plus, Scan } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'

import { Dialog } from '../../components/dialog'
import { Badge, type Status } from '../../components/state-badge'
import { Button, cn, SelectField } from '../../components/ui'
import { layoutGraph, NODE_HEIGHT, NODE_WIDTH, topology, type Dependencies } from './layout'

export interface GraphItem {
  id: string
  depends_on?: readonly string[]
  task: string
  /** Absent for a definition, which describes runs and has no state of its own. */
  status?: Status
  note?: string
  /** Whether nodes that depend on this one can have started. */
  satisfied?: boolean
}

type TaskNode = Node<{ item: GraphItem }, 'task'>

function TaskNodeView({ data: { item }, selected }: NodeProps<TaskNode>) {
  return (
    <div
      style={{ width: NODE_WIDTH, height: NODE_HEIGHT }}
      className={cn(
        'flex flex-col justify-center gap-0.5 rounded-md border bg-surface px-3 text-left',
        selected
          ? 'border-accent-text bg-[color-mix(in_srgb,var(--accent)_12%,var(--surface))] ring-2 ring-accent-text'
          : 'border-line-strong',
      )}
    >
      <Handle type="target" position={Position.Left} isConnectable={false} />
      <span className="truncate font-mono text-[0.8125rem] font-semibold" title={item.id}>
        {item.id}
      </span>
      <span className="truncate font-mono text-xs text-muted">{item.task}</span>
      <span className="flex items-center justify-between gap-2 text-xs">
        {item.status && <Badge status={item.status} />}
        <span className="truncate text-muted">{item.note}</span>
      </span>
      <Handle type="source" position={Position.Right} isConnectable={false} />
    </div>
  )
}

const NODE_TYPES = { task: TaskNodeView }
const FIT = { padding: '6%', maxZoom: 1 } as const

interface Props {
  items: readonly GraphItem[]
  selected: string | null
  onSelect: (id: string | null) => void
  label: string
}

export function WorkflowGraph(props: Props) {
  return <GraphWorkspace key={topology(props.items)} {...props} />
}

function GraphWorkspace(props: Props) {
  const [expanded, setExpanded] = useState(false)
  const [viewport, setViewport] = useState<Viewport>()
  return (
    <>
      <div className="mb-2 flex justify-end">
        <Button onClick={() => setExpanded(true)} aria-label="Open fullscreen graph">
          <Maximize size={15} aria-hidden /> Fullscreen
        </Button>
      </div>
      {expanded ? (
        <>
          <div className="h-[28rem] md:h-[34rem]" aria-hidden />
          <Dialog open title="Workflow graph" fullscreen onClose={() => setExpanded(false)}>
            <ReactFlowProvider>
              <Graph {...props} viewport={viewport} remember={setViewport} expanded />
            </ReactFlowProvider>
          </Dialog>
        </>
      ) : (
        <ReactFlowProvider>
          <Graph {...props} viewport={viewport} remember={setViewport} />
        </ReactFlowProvider>
      )}
    </>
  )
}

function Graph({
  items,
  selected,
  onSelect,
  label,
  viewport,
  remember,
  expanded,
}: Props & {
  viewport?: Viewport
  remember: (viewport?: Viewport) => void
  expanded?: boolean
}) {
  const flow = useReactFlow()
  const shape = topology(items)
  const positions = useMemo(() => layoutGraph(JSON.parse(shape) as Dependencies[]), [shape])

  // Opening the node panel narrows the graph. Keep all of it in view until the reader has
  // chosen a view of their own.
  const width = useViewportStore((state) => state.width)
  const height = useViewportStore((state) => state.height)
  const moved = useRef(viewport !== undefined)
  useEffect(() => {
    if (!moved.current) void flow.fitView(FIT)
  }, [width, height, flow])

  const nodes: TaskNode[] = items.map((item) => ({
    id: item.id,
    type: 'task',
    position: positions.get(item.id) ?? { x: 0, y: 0 },
    data: { item },
    selected: item.id === selected,
    width: NODE_WIDTH,
    height: NODE_HEIGHT,
    ariaLabel: [item.id, item.task, item.status?.label, item.note].filter(Boolean).join(', '),
  }))
  const byId = new Map(items.map((item) => [item.id, item]))
  const edges: Edge[] = items.flatMap((item) =>
    (item.depends_on ?? []).map((parent) => {
      const satisfied = byId.get(parent)?.satisfied
      const focused = parent === selected || item.id === selected
      const color = focused
        ? 'var(--accent-text)'
        : satisfied
          ? 'var(--state-done)'
          : 'var(--graph-edge)'
      return {
        id: `${parent}->${item.id}`,
        source: parent,
        target: item.id,
        focusable: false,
        ariaLabel: `${item.id} depends on ${parent}`,
        style: { stroke: color, strokeWidth: focused ? 3 : 1.8 },
        markerEnd: { type: MarkerType.ArrowClosed, color },
      }
    }),
  )

  const move = async (update: () => Promise<boolean>) => {
    moved.current = true
    await update()
    remember(flow.getViewport())
  }
  const fit = () => {
    moved.current = false
    remember(undefined)
    void flow.fitView(FIT)
  }
  const jumpTo = (id: string) => {
    onSelect(id || null)
    const position = positions.get(id)
    if (position) {
      void move(() =>
        flow.setCenter(position.x + NODE_WIDTH / 2, position.y + NODE_HEIGHT / 2, { zoom: 1 }),
      )
    }
  }

  return (
    <div className={cn('flex flex-col gap-2', expanded && 'min-h-0 flex-1')}>
      {items.length > 6 && (
        <div className="max-w-xs">
          <SelectField
            label="Go to node"
            value={selected ?? ''}
            onChange={(event) => jumpTo(event.target.value)}
          >
            <option value="">Choose one of {items.length} nodes</option>
            {items.map((item) => (
              <option key={item.id} value={item.id}>
                {item.id}
                {item.status ? ` (${item.status.label})` : ''}
              </option>
            ))}
          </SelectField>
        </div>
      )}
      <div
        role="group"
        aria-label={label}
        className={cn(
          'overflow-hidden rounded-md border border-line',
          expanded ? 'min-h-0 flex-1' : 'h-[28rem] md:h-[34rem]',
        )}
      >
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={NODE_TYPES}
          fitView={viewport === undefined}
          defaultViewport={viewport}
          fitViewOptions={FIT}
          onMove={(event) => {
            // Only a move by the reader comes with an input event.
            if (event) moved.current = true
          }}
          onMoveEnd={(event, view) => {
            if (event) remember(view)
          }}
          minZoom={0.05}
          maxZoom={1.75}
          nodesDraggable={false}
          nodesConnectable={false}
          deleteKeyCode={null}
          onNodeClick={(_, node) => onSelect(node.id)}
          onNodesChange={(changes) => {
            for (const change of changes) {
              // Selecting with the keyboard arrives here, not as a click.
              if (change.type === 'select' && change.selected) onSelect(change.id)
            }
          }}
          onPaneClick={() => onSelect(null)}
        >
          <Background />
          <Controls showZoom={false} showFitView={false} showInteractive={false}>
            <ControlButton
              aria-label="Zoom in"
              title="Zoom in"
              onClick={() => void move(flow.zoomIn)}
            >
              <Plus aria-hidden />
            </ControlButton>
            <ControlButton
              aria-label="Zoom out"
              title="Zoom out"
              onClick={() => void move(flow.zoomOut)}
            >
              <Minus aria-hidden />
            </ControlButton>
            <ControlButton aria-label="Fit view" title="Fit view" onClick={fit}>
              <Scan aria-hidden />
            </ControlButton>
          </Controls>
          {items.length > 8 && (
            <MiniMap<TaskNode>
              className="rounded border border-line-strong"
              width={158}
              height={110}
              nodeColor={(node) => (node.selected ? 'var(--accent-text)' : 'var(--graph-edge)')}
              maskColor="color-mix(in srgb, var(--bg) 42%, transparent)"
              maskStrokeColor="var(--accent-text)"
              maskStrokeWidth={2}
              onNodeClick={(_, node) => jumpTo(node.id)}
              pannable
              zoomable
              ariaLabel="Overview of the graph"
            />
          )}
        </ReactFlow>
      </div>
    </div>
  )
}
