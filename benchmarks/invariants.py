"""Properties across tables that must hold at any moment. Each query finds violations."""

INVARIANTS = {
    "a job is RUNNING exactly when it has one matching open attempt": """
        SELECT j.id FROM jobs j
        LEFT JOIN job_attempts a ON a.job_id = j.id AND a.finished_at IS NULL
        WHERE (j.state = 'RUNNING') <> (a.id IS NOT NULL)
           OR (a.id IS NOT NULL
               AND (a.lease_epoch <> j.lease_epoch OR a.worker_id <> j.lease_owner))
    """,
    "the attempt counter equals the number of attempts": """
        SELECT j.id FROM jobs j
        WHERE j.attempt_count <> (SELECT count(*) FROM job_attempts a WHERE a.job_id = j.id)
    """,
    # One event each for submission, every claim, every closed attempt and a cancellation
    # request, numbered 1..n. For a queued job, the request is the cancellation. A workflow node
    # with dependencies has one more when it is released, skipped or fails without an attempt.
    "every change has its event, numbered without gaps": """
        SELECT j.id FROM jobs j
        LEFT JOIN execution_events e ON e.entity_id = j.id
        GROUP BY j.id
        HAVING count(e.id) <> 1 + j.attempt_count + (j.cancel_requested_at IS NOT NULL)::int + (
                SELECT count(*) FROM job_attempts a
                WHERE a.job_id = j.id AND a.finished_at IS NOT NULL
            ) + (
                EXISTS (SELECT 1 FROM workflow_edges w WHERE
                        w.workflow_run_id = j.workflow_run_id AND w.child_node_id = j.node_id)
                AND (j.input IS NOT NULL OR j.state IN ('SKIPPED', 'DEAD'))
            )::int
            OR min(e.entity_sequence) <> 1
            OR max(e.entity_sequence) <> count(e.id)
    """,
    "a succeeded job has exactly one succeeded attempt, its last": """
        SELECT j.id FROM jobs j JOIN job_attempts a ON a.job_id = j.id
        WHERE j.state = 'SUCCEEDED'
        GROUP BY j.id, j.attempt_count
        HAVING count(*) FILTER (WHERE a.outcome = 'SUCCEEDED') <> 1
            OR max(a.attempt_no) FILTER (WHERE a.outcome = 'SUCCEEDED') <> j.attempt_count
    """,
    "no workflow node started before its dependencies had succeeded": """
        SELECT child.id
        FROM workflow_edges e
        JOIN jobs parent ON parent.workflow_run_id = e.workflow_run_id
                        AND parent.node_id = e.parent_node_id
        JOIN jobs child ON child.workflow_run_id = e.workflow_run_id
                       AND child.node_id = e.child_node_id
        JOIN job_attempts a ON a.job_id = child.id
        WHERE parent.state <> 'SUCCEEDED' OR parent.finished_at > a.claimed_at
    """,
    "no scheduled time was dispatched twice": """
        SELECT schedule_id FROM schedule_occurrences
        GROUP BY schedule_id, scheduled_for HAVING count(*) > 1
    """,
}
