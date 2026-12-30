#!/bin/sh
# The command line from sign-in to a finished workflow. Needs TASKRAIL_API_KEY, or a file that
# TASKRAIL_API_KEY_FILE names.
set -eu
cd "$(dirname "$0")"

taskrail whoami
taskrail jobs submit example.send_email --task-version 1 --wait \
    --input '{"to": "customer@example.com", "subject": "Hello", "body": "From the command line"}'

taskrail workflows publish workflows/parallel_totals.json
taskrail workflows submit example.parallel_totals --workflow-version 1 --wait \
    --input '{"values": [1, 2, 3], "pause_seconds": 0.5}'

taskrail jobs list --limit 3
taskrail workers list
