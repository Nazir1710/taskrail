#!/bin/sh
# Runs the TaskRail stack of this directory. Settings come from deploy/.env.
#
#   taskrail.sh start               build the images, prepare the database, start everything
#   taskrail.sh stop                stop everything; the data stays
#   taskrail.sh status              list the services and their health
#   taskrail.sh admin ARGUMENT…     run taskrail-admin, for example: admin create-key --name NAME --role ROLE
#   taskrail.sh backup [FILE]       write a dump of the database
#   taskrail.sh restore FILE        replace the database with a dump; the present one is kept aside
#   taskrail.sh upgrade             back up, then build and start the version in this checkout
#
# TASKRAIL_SKIP_BUILD=1 uses the images that exist.
set -eu
umask 077

started_in=$PWD
cd "$(dirname "$0")"

say() { printf '%s\n' "$*" >&2; }
fail() { say "taskrail.sh: $*"; exit 1; }
psql() { docker compose exec -T db psql -U taskrail --no-psqlrc --quiet -v ON_ERROR_STOP=1 "$@"; }
# The services that use the database. The database itself keeps running.
stop_services() {
    if docker compose config --services | grep -qx ingress; then
        docker compose stop ingress
    fi
    docker compose stop api worker maintenance dashboard
}
# A path as the caller meant it, not relative to this directory.
absolute() { case $1 in /*) printf '%s' "$1" ;; *) printf '%s/%s' "$started_in" "$1" ;; esac; }

start() {
    [ -n "${TASKRAIL_SKIP_BUILD:-}" ] || docker compose build
    docker compose up --detach --wait
}

backup() {
    file=$(absolute "${1:-taskrail-$(date -u +%Y%m%dT%H%M%SZ).dump}")
    [ ! -e "$file" ] && [ ! -L "$file" ] || fail "$file exists"
    docker compose up --detach --wait db
    # Under another name until it is complete, so that half a dump never looks like a backup.
    partial=$(mktemp "$file.partial.XXXXXXXX")
    trap 'rm -f -- "$partial"' EXIT
    docker compose exec -T db pg_dump -U taskrail -d taskrail --format=custom >"$partial"
    docker compose exec -T db pg_restore --list <"$partial" >/dev/null
    # Publish a complete dump without replacing an existing path, even if it appeared meanwhile.
    ln -T -- "$partial" "$file"
    rm -f -- "$partial"
    trap - EXIT
    say "wrote $file. It holds job inputs and results in clear; protect it like the database."
}

restore() {
    [ $# -eq 1 ] || fail "restore needs the file to restore"
    file=$(absolute "$1")
    [ -r "$file" ] || fail "cannot read $file"
    docker compose up --detach --wait db
    docker compose exec -T db pg_restore --list <"$file" >/dev/null || fail "$file is not a dump"
    # A dump names the roles that own and use the tables, but does not contain them.
    docker compose run --rm --no-deps -T database-roles

    suffix=$(date -u +%Y%m%d%H%M%S)_$$
    restored=taskrail_restored_$suffix
    psql -d postgres -c "CREATE DATABASE $restored"
    docker compose exec -T db pg_restore -U taskrail -d "$restored" --exit-on-error <"$file"

    stop_services
    kept=taskrail_before_$suffix
    psql -d postgres --single-transaction \
        -c "ALTER DATABASE taskrail RENAME TO $kept" \
        -c "ALTER DATABASE $restored RENAME TO taskrail"
    say "The previous database is kept as $kept."
    say "The public ingress stays stopped. Revoke again the keys that"
    say "were revoked after the dump:"
    docker compose up --detach --wait dashboard
    docker compose exec -T api taskrail-admin list-keys
    say "Then run: taskrail.sh start"
}

upgrade() {
    backup "before-upgrade-$(date -u +%Y%m%dT%H%M%SZ).dump"
    [ -n "${TASKRAIL_SKIP_BUILD:-}" ] || docker compose build
    # Versions do not run together, and a migration must not wait for a service's transaction.
    stop_services
    docker compose up --detach --wait
}

command=${1:-help}
[ $# -eq 0 ] || shift
case $command in
    start) start ;;
    stop) docker compose --profile '*' stop ;;
    status) docker compose ps --all ;;
    admin) docker compose exec -T api taskrail-admin "$@" ;;
    backup) backup "$@" ;;
    restore) restore "$@" ;;
    upgrade) upgrade ;;
    help | -h | --help) sed -n '2,13s/^# \{0,1\}//p' "$(basename "$0")" ;;
    *) fail "unknown command $command; try: taskrail.sh help" ;;
esac
