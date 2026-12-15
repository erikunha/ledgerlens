#!/usr/bin/env bash
# Provision a loopback-only Supabase PostgreSQL database for synthetic demos.
set -euo pipefail

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

[[ $# == 4 ]] || fail 'Usage: start_demo_db.sh MIGRATIONS RUNTIME DB_PORT PROJECT_ID'
migrations=$(cd -- "$1" && pwd -P)
runtime=$2
db_port=$3
project=$4
host=127.0.0.1
postgres_port=5432
image=public.ecr.aws/supabase/postgres:17.12.0.006
db_password=postgres
startup_attempts=90
if [[ ! "$db_port" =~ ^[1-9][0-9]{0,4}$ ]] || (( db_port > 65535 )); then
    fail 'Supply a database port from 1 to 65535.'
fi
[[ "$project" =~ ^[a-z0-9][a-z0-9-]*$ ]] || fail 'Supply a lowercase project ID.'
shopt -s nullglob
migration_files=("$migrations"/*.sql)
(( ${#migration_files[@]} )) || fail 'The supplied migrations directory has no SQL files.'

for program in docker supabase; do
    command -v "$program" >/dev/null || fail "Missing prerequisite: $program"
done

# Both tools use the selected local engine. A remote daemon would publish on a different host.
docker_endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}') ||
    fail 'Start your local Docker engine and select its context.'
case "${DOCKER_HOST:-$docker_endpoint}" in
    unix://*) docker_endpoint=${DOCKER_HOST:-$docker_endpoint} ;;
    *) fail 'The demo requires a local Docker Unix socket.' ;;
esac
unset DOCKER_CONTEXT
export DOCKER_HOST="$docker_endpoint"
docker info --format '{{.ServerVersion}}' >/dev/null ||
    fail 'Start your local Docker engine before running the demo.'

db_container="supabase_db_$project"
data_volume="$project-postgres"
data_directory=/var/lib/postgresql/data
owner_label=org.ledgerlens.demo.project
expected_binding="$host:$db_port"
binding_format='{{range (index .HostConfig.PortBindings "5432/tcp")}}{{.HostIp}}:{{.HostPort}}{{end}}'

if ! docker volume inspect "$data_volume" >/dev/null 2>&1; then
    docker volume create --label "$owner_label=$project" "$data_volume" >/dev/null
fi
[[ $(docker volume inspect --format "{{index .Labels \"$owner_label\"}}" "$data_volume") == "$project" ]] ||
    fail "Existing volume $data_volume does not belong to this demo."

if docker inspect --type container "$db_container" >/dev/null 2>&1; then
    mount_format="{{range .Mounts}}{{if eq .Destination \"$data_directory\"}}{{.Name}}{{end}}{{end}}"
    [[ $(docker inspect --format "{{index .Config.Labels \"$owner_label\"}}" "$db_container") == "$project" &&
        $(docker inspect --format "$binding_format" "$db_container") == "$expected_binding" &&
        $(docker inspect --format "$mount_format" "$db_container") == "$data_volume" ]] ||
        fail "Existing container $db_container does not belong to this loopback demo."
    if [[ $(docker inspect --format '{{.State.Running}}' "$db_container") != true ]]; then
        docker start "$db_container" >/dev/null
    fi
else
    docker run --detach --name "$db_container" --label "$owner_label=$project" \
        --publish "$expected_binding:$postgres_port" \
        --env "POSTGRES_PASSWORD=$db_password" \
        --volume "$data_volume:$data_directory" "$image" >/dev/null
fi

[[ $(docker port "$db_container" "$postgres_port/tcp") == "$expected_binding" ]] ||
    fail "The Supabase database must publish only on $expected_binding."

# TCP readiness excludes the temporary Unix socket used during image initialization.
for (( attempt=0; attempt<startup_attempts; attempt++ )); do
    if docker exec --env "PGPASSWORD=$db_password" "$db_container" \
        psql --no-psqlrc --no-password --host "$host" --username postgres --dbname postgres \
        --tuples-only --command 'SELECT 1' >/dev/null 2>&1; then
        mkdir -p "$runtime/supabase"
        printf 'project_id = "%s"\n\n[db]\nport = %s\nmajor_version = 17\n\n[db.seed]\nenabled = false\n' \
            "$project" "$db_port" > "$runtime/supabase/config.toml"
        if [[ ! -e "$runtime/supabase/migrations" ]]; then
            ln -s "$migrations" "$runtime/supabase/migrations"
        fi
        [[ $(cd -- "$runtime/supabase/migrations" && pwd -P) == "$migrations" ]] ||
            fail 'The demo runtime directory already points to different migrations.'
        cd -- "$runtime"
        local_cli=(
            env -i "PATH=$PATH" "HOME=$HOME" "DOCKER_HOST=$DOCKER_HOST" DO_NOT_TRACK=1
            "PGPASSWORD=$db_password" supabase
        )
        migration_help=$("${local_cli[@]}" migration up --help)
        case "$migration_help" in
            *"Local by default"*|*"--remote"*) exec "${local_cli[@]}" migration up ;;
            *"--local"*) exec "${local_cli[@]}" migration up --local ;;
            *) fail 'This Supabase CLI does not advertise a local migration target.' ;;
        esac
    fi
    [[ $(docker inspect --format '{{.State.Running}}' "$db_container") == true ]] ||
        fail "The database stopped. Inspect it with docker logs $db_container."
    sleep 1
done
fail "The database did not become ready. Inspect it with docker logs $db_container."
