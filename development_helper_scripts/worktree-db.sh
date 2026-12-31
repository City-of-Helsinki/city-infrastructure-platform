#!/usr/bin/env bash
# Manages the separate database of a worktree created by new-worktree.sh. Also the shared library of
# new-worktree.sh and remove-worktree.sh, which source this file.
#
# Connects with the credentials in the worktree's .env (DATABASE_URL, and DATABASE_PASSWORD if set),
# so it works with the Docker database, which is only reachable over TCP. The password reaches psql
# in the PGPASSWORD environment variable, never on a command line.
#
# The library functions don't rely on 'set -e': callers may run them in an 'if' or with '||',
# where bash turns 'set -e' off, so every step that can fail returns 1 itself.

WTDB_SCRIPT="$(realpath "${BASH_SOURCE[0]}")"
WTDB_SCRIPT_DIR="$(dirname "$WTDB_SCRIPT")"
# Worktree folders are named <prefix>LIIK-<n> or <prefix>review-<name>, next to the main folder.
FOLDER_PREFIX="cip-"
# The local files new-worktree.sh copies from the main folder into a worktree, besides .env (which it
# rewrites, so remove-worktree.sh treats it as throwaway). A trailing '/' marks a folder.
WTDB_COPIED=(cityinfra/local_settings.py)
# Files that older versions of new-worktree.sh copied in, before they were added to git. Only
# remove-worktree.sh uses this, for worktrees that still have the copies. Once those are gone, remove it
# together with its uses in copied_untracked_re and usage, and relevant_diff_lines, which only handles
# .claude/ (copy_changed can then check diff's output directly).
WTDB_FORMERLY_COPIED=(CLAUDE.md .claude/)
# The database Django uses when DATABASE_URL is not set (cityinfra/settings.py).
WTDB_DEFAULT_DB_NAME="city-infrastructure-platform"
# The only DATABASE_URL form these scripts handle: no quotes, query string, comment or 'export'.
# Groups: 1 scheme, 2 [user[:password]@]host[:port], 3 database name.
WTDB_URL_RE='^(postgis|postgres|postgresql)://([^/"'"'"' #?]*)/([A-Za-z0-9_-]+)$'

# --- Shared helpers ---------------------------------------------------------

die() {
    echo "Error: $*" >&2
    exit 1
}

warn() {
    echo "Warning: $*" >&2
}

# Prints the main folder of the repository that <dir> (default: the current directory) belongs to:
# the parent of the shared .git folder, so this also works inside a worktree. Fails outside a repository.
wtdb_main_dir() {
    local common
    common="$(git -C "${1:-.}" rev-parse --path-format=absolute --git-common-dir)" || return 1
    dirname "$common"
}

# Prints the number of a ticket given as 1068 or LIIK-1068 (any case); fails for anything else.
wtdb_ticket_number() {
    [[ "$1" =~ ^([Ll][Ii][Ii][Kk]-)?([0-9]+)$ ]] || return 1
    echo "${BASH_REMATCH[2]}"
}

# Prints the worktree folder of ticket number <n> for the main folder <main>: ../<prefix>LIIK-<n>.
wtdb_ticket_dir() {
    echo "$(dirname "$1")/${FOLDER_PREFIX}LIIK-${2}"
}

# Prints the folder in worktree <dir>'s own git folder (.git/worktrees/<name>) where new-worktree.sh
# keeps a snapshot of the files it copied in, so remove-worktree.sh can tell whether they were changed.
# Git never shows it in 'git status', and 'git worktree remove' deletes it with the worktree.
wtdb_snapshot_dir() {
    local git_dir
    git_dir="$(git -C "$1" rev-parse --absolute-git-dir)" || return 1
    echo "${git_dir}/cip-copied"
}

# Prints the command line that runs <action> of this script on worktree <dir>, for hints.
wtdb_command() {
    echo "${WTDB_SCRIPT} $1 $2"
}

# Prints "<path>\t<branch>\t<locked>" for every worktree of the repository in <main>, the main
# folder first. <branch> is empty on a detached HEAD; <locked> is 1 for a locked worktree, else 0.
wtdb_worktrees() {
    git -C "$1" worktree list --porcelain | awk '
        function flush() {
            if (path != "") print path "\t" branch "\t" locked
            path = ""; branch = ""; locked = 0
        }
        BEGIN        { locked = 0 }
        /^worktree / { flush(); path = substr($0, 10) }
        /^branch /   { branch = substr($0, 8); sub("^refs/heads/", "", branch) }
        /^locked/    { locked = 1 }
        END          { flush() }
    '
}

# Succeeds when <dir> is a registered worktree of the repository in <main>, other than <main> itself.
wtdb_is_worktree() {
    [[ "$2" != "$1" ]] && wtdb_worktrees "$1" | cut -f 1 | grep -xF -- "$2" >/dev/null
}

# Fails when Django in <dir> would not read <dir>/.env: cityinfra/settings.py reads ../etc/env instead
# (and puts var/ in ../var) when the parent folder has an etc/ folder, so the worktree's own .env and
# database would be ignored.
wtdb_require_own_env() {
    local parent
    parent="$(dirname "$1")"
    [[ -d "${parent}/etc" ]] || return 0
    echo "Error: ${parent}/etc exists, so Django reads ${parent}/etc/env instead of each folder's .env;" \
        "worktrees can't have their own database in this layout" >&2
    return 1
}

# --- Reading .env -----------------------------------------------------------

# Prints the database name new-worktree.sh gives the worktree in <dir>: its folder name in lowercase.
wtdb_expected_name() {
    basename "$1" | tr '[:upper:]' '[:lower:]'
}

# Prints DATABASE_URL from <dir>/.env, or nothing when the file or the setting is missing.
# Fails when the setting has a form that WTDB_URL_RE doesn't accept, or is set more than once:
# Django uses the last line, so reading only one of them could point at the wrong database.
wtdb_database_url() {
    local file="${1}/.env" line value
    line="$(grep -E '^[[:space:]]*(export[[:space:]]+)?DATABASE_URL[[:space:]]*=' "$file" 2>/dev/null)" || true
    [[ -n "$line" ]] || return 0
    if [[ "$(grep -c . <<<"$line")" -gt 1 ]]; then
        echo "Error: DATABASE_URL is set more than once in ${file}; keep only one line" >&2
        return 1
    fi
    value="${line#*=}"
    if [[ "$line" != DATABASE_URL=* || ! "$value" =~ $WTDB_URL_RE ]]; then
        echo "Error: unsupported DATABASE_URL in ${file}: expected a line like" >&2
        echo "       DATABASE_URL=postgis://user:password@host:port/name" >&2
        echo "       with no quotes, spaces, 'export', query string or comment" >&2
        return 1
    fi
    echo "$value"
}

# Prints <url>, a DATABASE_URL that wtdb_database_url accepted, with its database name set to <name>.
wtdb_url_with_name() {
    [[ "$1" =~ $WTDB_URL_RE ]] || return 1
    echo "${BASH_REMATCH[1]}://${BASH_REMATCH[2]}/${2}"
}

# Prints the value of <key> in <dir>/.env without surrounding quotes, or nothing. Like Django, uses
# the last line when the key is set more than once.
wtdb_env_value() {
    local value
    value="$(grep -E "^${2}=" "${1}/.env" 2>/dev/null | tail -n 1 | cut -d= -f2-)" || true
    if [[ "$value" =~ ^\"(.*)\"$ || "$value" =~ ^\'(.*)\'$ ]]; then
        value="${BASH_REMATCH[1]}"
    fi
    echo "$value"
}

# Prints the database name of <dir>, or nothing when its .env has no DATABASE_URL.
wtdb_name_of() {
    local url
    url="$(wtdb_database_url "$1")" || return 1
    [[ ! "$url" =~ $WTDB_URL_RE ]] || echo "${BASH_REMATCH[3]}"
}

# Prints the database name of <dir>, failing when there is none.
wtdb_require_name() {
    local name
    name="$(wtdb_name_of "$1")" || return 1
    [[ -n "$name" ]] || { echo "Error: no DATABASE_URL in ${1}/.env" >&2; return 1; }
    echo "$name"
}

# Prints the database of the main folder of <dir>'s repository: the name in its .env, or Django's
# default when it has no DATABASE_URL. Fails when that setting can't be read, so nothing goes on
# without knowing which database to protect.
wtdb_main_db_name() {
    local main name
    main="$(wtdb_main_dir "$1")" || return 1
    name="$(wtdb_name_of "$main")" || return 1
    echo "${name:-$WTDB_DEFAULT_DB_NAME}"
}

# --- Talking to the server --------------------------------------------------

# Decodes %XX escapes, as in the user and password part of a URL.
wtdb_unquote() {
    printf '%b' "${1//%/\\x}"
}

# Sets the caller's WTDB_PG_ENV array to the libpq variables (PGHOST, PGPORT, PGUSER, PGPASSWORD)
# for <dir>'s server.
wtdb_pg_env() {
    local dir="$1" url authority hostport host port="" userinfo="" password
    url="$(wtdb_database_url "$dir")" || return 1
    [[ "$url" =~ $WTDB_URL_RE ]] || { echo "Error: no DATABASE_URL in ${dir}/.env" >&2; return 1; }
    authority="${BASH_REMATCH[2]}"
    hostport="${authority##*@}"
    [[ "$authority" != *@* ]] || userinfo="${authority%@*}"
    host="$hostport"
    if [[ "$hostport" =~ ^(.*):([0-9]+)$ ]]; then
        host="${BASH_REMATCH[1]}"
        port="${BASH_REMATCH[2]}"
    fi
    host="${host#\[}"
    host="${host%\]}"
    # Django's settings.py lets DATABASE_PASSWORD override the password in the URL.
    password="$(wtdb_env_value "$dir" DATABASE_PASSWORD)"
    [[ -n "$password" || "$userinfo" != *:* ]] || password="$(wtdb_unquote "${userinfo#*:}")"
    WTDB_PG_ENV=(PGCONNECT_TIMEOUT=5)
    [[ -z "$host" ]] || WTDB_PG_ENV+=("PGHOST=${host}")
    [[ -z "$port" ]] || WTDB_PG_ENV+=("PGPORT=${port}")
    [[ -z "$userinfo" ]] || WTDB_PG_ENV+=("PGUSER=$(wtdb_unquote "${userinfo%%:*}")")
    [[ -z "$password" ]] || WTDB_PG_ENV+=("PGPASSWORD=${password}")
}

# Prints <name> as a quoted SQL identifier.
wtdb_ident() {
    printf '"%s"' "${1//\"/\"\"}"
}

# Fails with a clear message when psql is not installed on this machine.
wtdb_require_psql() {
    command -v psql >/dev/null 2>&1 && return 0
    echo "Error: psql not found; install the PostgreSQL client (e.g. apt install postgresql-client)" >&2
    return 1
}

# Runs one SQL statement on <dir>'s server, in database <name>, and prints unaligned output.
# The libpq variables are exported in a subshell, so the password is never on a command line.
# -w: never prompt for a password, which would hang callers that hide psql's output.
wtdb_sql() {
    local WTDB_PG_ENV=()
    wtdb_require_psql || return 1
    wtdb_pg_env "$1" || return 1
    (
        export "${WTDB_PG_ENV[@]}"
        exec psql -X -q -w -t -A -v ON_ERROR_STOP=1 -d "$2" -c "$3"
    )
}

# Prints all database names on <dir>'s server, one per line.
wtdb_list() {
    wtdb_sql "$1" postgres "SELECT datname FROM pg_database WHERE NOT datistemplate ORDER BY datname"
}

# Succeeds when <name> is one of the database names in <all>, the output of wtdb_list.
wtdb_listed() {
    grep -qxF -- "$1" <<<"$2"
}

# Returns 0 when database <name> exists on <dir>'s server, 1 when it doesn't, and 2 when that can't
# be checked (no psql, server not reachable, unreadable .env).
wtdb_exists() {
    local all
    all="$(wtdb_list "$1")" || return 2
    wtdb_listed "$2" "$all"
}

# Fails when database <name> already exists on <dir>'s server, or the server can't be reached.
wtdb_require_absent() {
    local rc=0
    wtdb_exists "$1" "$2" || rc=$?
    [[ $rc -ne 0 ]] || echo "Error: database $2 already exists; drop it first with: $(wtdb_command drop "$1")" >&2
    [[ $rc -eq 1 ]]
}

# Prints the pytest test databases of <name>: test_<name> and test_<name>_gw<N>, also when
# Postgres has cut the name to 63 characters.
wtdb_test_databases() {
    local name="$1" all="$2"
    awk -v t="test_${name}" '
        $0 == t { print; next }
        index($0, t "_gw") == 1 && substr($0, length(t) + 4) ~ /^[0-9]*$/ { print; next }
        length($0) == 63 && index(t "_gw", $0) == 1 { print; next }
        length($0) == 63 && index($0, t "_gw") == 1 { print }
    ' <<<"$all"
}

# --- Actions ----------------------------------------------------------------

# Prints the database name of <dir> if <action> (e.g. drop, migrate) may change it: it must be the
# worktree's own database, named after its folder, and not the main folder's database. Fails when the
# main folder's database can't be determined.
wtdb_own_name() {
    local dir="$1" action="$2" name expected protected
    name="$(wtdb_require_name "$dir")" || return 1
    expected="$(wtdb_expected_name "$dir")"
    protected="$(wtdb_main_db_name "$dir")" || {
        echo "Error: can't tell which database the main folder uses, refusing to ${action} ${name}" >&2
        return 1
    }
    if [[ "$name" == "$protected" ]]; then
        echo "Error: ${name} is the main folder's database, refusing to ${action} it" >&2
        return 1
    elif [[ "$name" != "$expected" ]]; then
        echo "Error: ${dir}/.env uses database ${name}, not the worktree's own ${expected};" \
            "refusing to ${action} it" >&2
        return 1
    fi
    echo "$name"
}

# Runs the migrations in <dir>, only on the worktree's own database. Unsets DATABASE_URL and
# DATABASE_PASSWORD, because an exported value would win over the worktree's .env and migrate some
# other database.
wtdb_migrate() {
    local dir="$1"
    wtdb_require_own_env "$dir" || return 1
    wtdb_own_name "$dir" migrate >/dev/null || return 1
    [[ -x "${dir}/.venv/bin/python" ]] || { echo "Error: no virtualenv in ${dir}; run 'uv sync' there" >&2; return 1; }
    (cd "$dir" && env -u DATABASE_URL -u DATABASE_PASSWORD .venv/bin/python manage.py migrate --no-input) || {
        echo "Hint: fix the problem, then run: $(wtdb_command migrate "$dir")" >&2
        return 1
    }
}

# Creates the worktree's own database for <dir>, empty with PostGIS or, given <template>, as a copy of
# that database (no connections to it allowed while copying), then runs the migrations.
wtdb_new_db() {
    local dir="$1" template="${2:-}" name sql
    wtdb_require_own_env "$dir" || return 1
    name="$(wtdb_own_name "$dir" create)" || return 1
    wtdb_require_absent "$dir" "$name" || return 1
    sql="CREATE DATABASE $(wtdb_ident "$name")"
    if [[ -n "$template" ]]; then
        echo "==> Copying database ${template} to ${name}"
        wtdb_sql "$dir" postgres "${sql} TEMPLATE $(wtdb_ident "$template")" || {
            echo "Hint: stop everything connected to ${template} (dev server, shell, IDE), then run:" >&2
            echo "      $(wtdb_command copy "$dir")" >&2
            return 1
        }
    else
        echo "==> Creating database ${name}"
        wtdb_sql "$dir" postgres "$sql" || return 1
        wtdb_sql "$dir" "$name" "CREATE EXTENSION IF NOT EXISTS postgis" || return 1
    fi
    echo "==> Running migrations of this branch"
    wtdb_migrate "$dir"
}

# Creates an empty database for <dir> with PostGIS and runs the migrations.
wtdb_create() {
    wtdb_new_db "$1"
}

# Creates the database for <dir> as a copy of the main folder's database, then runs the migrations.
wtdb_copy() {
    local source
    source="$(wtdb_main_db_name "$1")" || return 1
    wtdb_new_db "$1" "$source"
}

# Drops the database of <dir> and its pytest test databases. Refuses the main folder's database,
# its test databases, and any database not named after the worktree's folder.
wtdb_drop() {
    local dir="$1" name protected all keep db dropped=0
    name="$(wtdb_own_name "$dir" drop)" || return 1
    protected="$(wtdb_main_db_name "$dir")" || return 1
    all="$(wtdb_list "$dir")" || return 1
    keep="$(echo "$protected"; wtdb_test_databases "$protected" "$all")"
    while IFS= read -r db; do
        [[ -n "$db" ]] && ! wtdb_listed "$db" "$keep" || continue
        echo "==> Dropping database ${db}"
        wtdb_sql "$dir" postgres "DROP DATABASE IF EXISTS $(wtdb_ident "$db")" || return 1
        dropped=$((dropped + 1))
    done < <(grep -xF -- "$name" <<<"$all"; wtdb_test_databases "$name" "$all")
    [[ $dropped -gt 0 ]] || echo "==> Database ${name} doesn't exist, nothing to drop"
}

# Prints "<name> (exists, N test DBs)" style status for <dir>'s database. Never fails.
wtdb_status() {
    local dir="$1" name all tests
    name="$(wtdb_name_of "$dir" 2>/dev/null)" || { echo "unsupported DATABASE_URL in .env"; return 0; }
    [[ -n "$name" ]] || { echo "-"; return 0; }
    wtdb_require_psql 2>/dev/null || { echo "${name} (psql not installed, can't check)"; return 0; }
    all="$(wtdb_list "$dir" 2>/dev/null)" || { echo "${name} (server not reachable)"; return 0; }
    tests="$(wtdb_test_databases "$name" "$all" | grep -c . || true)"
    if wtdb_listed "$name" "$all"; then
        echo "${name} (exists, ${tests} test DBs)"
    else
        echo "${name} (not created, ${tests} test DBs)"
    fi
}

# --- Command ----------------------------------------------------------------

wtdb_usage() {
    cat <<EOF
Usage: $(basename "$0") <command> [worktree-folder]

Manages the separate database of a worktree. The folder defaults to the worktree you are in.
Needs the PostgreSQL client (psql) on this machine, also when the database runs in Docker.

Commands:
  create   Create an empty database with PostGIS and run migrations
  copy     Create the database as a copy of the main folder's database, then run migrations
           (nothing may be connected to the main database while copying)
  migrate  Run the migrations against the worktree's own database (ignores an exported DATABASE_URL)
  drop     Drop the database and its pytest test databases. Only drops the worktree's own
           database, the one named after its folder in lowercase, never the main folder's.
  status   Show the database name and whether it exists
EOF
}

wtdb_main() {
    set -euo pipefail
    local command="${1:-}" dir main_dir
    case "$command" in
        "" | -h | --help) wtdb_usage; return 0 ;;
        create | copy | migrate | drop | status) ;;
        *) echo "Error: unknown command '${command}'" >&2; wtdb_usage >&2; return 1 ;;
    esac
    dir="$(git -C "${2:-.}" rev-parse --show-toplevel)"
    main_dir="$(wtdb_main_dir "$dir")"
    [[ "$dir" != "$main_dir" ]] || die "${dir} is the main folder, not a worktree"
    wtdb_is_worktree "$main_dir" "$dir" || die "${dir} is not a worktree of ${main_dir}"
    case "$command" in
        create) wtdb_create "$dir" ;;
        copy) wtdb_copy "$dir" ;;
        migrate) wtdb_migrate "$dir" ;;
        drop) wtdb_drop "$dir" ;;
        status) wtdb_status "$dir" ;;
    esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    wtdb_main "$@"
fi
