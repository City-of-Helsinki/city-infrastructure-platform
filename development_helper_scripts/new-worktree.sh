#!/usr/bin/env bash
# Creates a git worktree for a LIIK ticket, ready for a parallel Claude Code session.
#
# Two modes:
#   - new ticket: creates a new branch from origin/master
#   - review:     checks out an existing branch from origin
#
# Both copy the main folder's untracked local files (WTDB_COPIED in worktree-db.sh, and .env), point
# the new .env at a separate database and create a virtualenv with the main folder's Python.
set -euo pipefail

# shellcheck source=worktree-db.sh
source "$(dirname "$(realpath "$0")")/worktree-db.sh"

ALLOWED_TYPES="feat fix chore refactor docs test"

usage() {
    cat <<EOF
Usage:
  $(basename "$0") <ticket-number> <short-description> [options]   new ticket
  $(basename "$0") --review <branch> [options]                     review an existing branch

New ticket: creates branch <type>/LIIK-<n>-<description> from origin/master
in the folder ../${FOLDER_PREFIX}LIIK-<n>.

Review: checks out an existing branch from origin (with tracking, so 'git pull' works)
in the folder ../${FOLDER_PREFIX}review-LIIK-<n>.

Arguments:
  ticket-number       Ticket number, e.g. 1068 or LIIK-1068
  short-description   Short description, e.g. helusers_update ("fix sign import" becomes fix_sign_import)

Options:
  --review <branch>   Review mode: branch name on origin, e.g. feat/LIIK-1050-foo (origin/ prefix allowed)
  --type <type>       New ticket only. Branch type: ${ALLOWED_TYPES// /, } (default: feat)
  --base <ref>        New ticket only. Ref to branch from (default: origin/master)
  --no-fetch          Don't fetch from origin first. By default the script fetches origin (in review
                      mode only the branch being reviewed), so the branch starts from the current base
                      and the check for an existing branch on origin is up to date
  --create-db         Create the worktree's database empty, with PostGIS, and run migrations
  --copy-db           Create the worktree's database as a copy of the main folder's database, then
                      run migrations (nothing may be connected to the main database while copying)
  -h, --help          Show this help

Copies ${WTDB_COPIED[*]} and .env from the main folder. The virtualenv is built on the
interpreter of the main folder's .venv (without one: a Python 3.12 of this machine, not one uv
downloads), from uv.lock as it is.

The worktree's database is named after its folder in lowercase, e.g. cip-liik-1068. Without
--create-db or --copy-db, create it later with development_helper_scripts/worktree-db.sh.
The main folder's .env may have one plain DATABASE_URL=postgis://user:password@host:port/name line
(no quotes, 'export', query string or comment); with any other form the script stops before creating
anything. Without the line, the worktree gets DATABASE_URL=postgis:///<database> (the local server,
your own user). An etc/ folder next to the main folder is refused: Django would read ../etc/env then.

Needs git 2.31 or newer, uv, and the PostgreSQL client (psql) for the database steps.

To cd into the new folder automatically, add the 'new-worktree' shell function from README.md
("Working on several branches at once") to ~/.bashrc or ~/.zshrc. The script writes the folder to the
file named in NEW_WORKTREE_CD_FILE, if set; the function cd's there.

Examples:
  $(basename "$0") 1068 helusers_update
  $(basename "$0") 1100 "fix sign import" --type fix --create-db
  $(basename "$0") 1101 bigger_change --copy-db
  $(basename "$0") --review feat/LIIK-1050-some_feature
EOF
}

# --- Argument parsing -------------------------------------------------------

TYPE=""
BASE=""
REVIEW_BRANCH=""
DO_FETCH=1
CREATE_DB=0
COPY_DB=0
POSITIONAL=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        -h | --help) usage; exit 0 ;;
        --review) REVIEW_BRANCH="${2:-}"; [[ -n "$REVIEW_BRANCH" ]] || die "--review needs a branch"; shift 2 ;;
        --type) TYPE="${2:-}"; [[ -n "$TYPE" ]] || die "--type needs a value"; shift 2 ;;
        --base) BASE="${2:-}"; [[ -n "$BASE" ]] || die "--base needs a value"; shift 2 ;;
        --no-fetch) DO_FETCH=0; shift ;;
        --create-db) CREATE_DB=1; shift ;;
        --copy-db) COPY_DB=1; shift ;;
        -*) die "unknown option: $1 (see --help)" ;;
        *) POSITIONAL+=("$1"); shift ;;
    esac
done

MAIN_DIR="$(wtdb_main_dir)" || die "not inside a git repository"
PARENT_DIR="$(dirname "$MAIN_DIR")"
[[ $CREATE_DB -eq 0 || $COPY_DB -eq 0 ]] || die "use either --create-db or --copy-db, not both"

# --- Mode setup: sets BRANCH and WORKTREE_DIR -------------------------------

setup_new_ticket() {
    [[ ${#POSITIONAL[@]} -eq 2 ]] || { usage >&2; exit 1; }
    TYPE="${TYPE:-feat}"
    BASE="${BASE:-origin/master}"

    local ticket
    ticket="$(wtdb_ticket_number "${POSITIONAL[0]}")" \
        || die "ticket number must be digits, optionally prefixed with LIIK-, got '${POSITIONAL[0]}'"

    local description
    description="$(echo "${POSITIONAL[1]}" | tr '[:upper:]' '[:lower:]' | sed -E 's/[[:space:]]+/_/g')"
    [[ "$description" =~ ^[a-z0-9_-]+$ ]] \
        || die "description may only contain letters, digits, '_' and '-', got '${POSITIONAL[1]}'"
    [[ " $ALLOWED_TYPES " == *" $TYPE "* ]] || die "type must be one of: $ALLOWED_TYPES"

    BRANCH="${TYPE}/LIIK-${ticket}-${description}"
    WORKTREE_DIR="$(wtdb_ticket_dir "$MAIN_DIR" "$ticket")"
}

setup_review() {
    [[ ${#POSITIONAL[@]} -eq 0 ]] || die "--review takes no other arguments, got '${POSITIONAL[*]}'"
    [[ -z "$TYPE" && -z "$BASE" ]] || die "--type and --base can't be used with --review"

    BRANCH="${REVIEW_BRANCH#origin/}"
    git check-ref-format --branch "$BRANCH" >/dev/null 2>&1 || die "invalid branch name '${BRANCH}'"

    # Name the folder after the ticket, or after the branch if it has no ticket number.
    local name
    if [[ "$BRANCH" =~ LIIK-([0-9]+) ]]; then
        name="LIIK-${BASH_REMATCH[1]}"
    else
        name="$(echo "$BRANCH" | tr '[:upper:]' '[:lower:]' | sed -E 's#[^a-z0-9_-]+#_#g' | cut -c1-30)"
    fi
    WORKTREE_DIR="${PARENT_DIR}/${FOLDER_PREFIX}review-${name}"
}

# --- Creating the worktree --------------------------------------------------

local_branch_exists() {
    git -C "$MAIN_DIR" show-ref --verify --quiet "refs/heads/${BRANCH}"
}

# Stops before anything is created when the worktree couldn't get its own database: Django would
# read a shared ../etc/env, or the main folder's DATABASE_URL has a form this script can't rewrite
# (quoted, 'export', query string, set twice), which would leave the worktree on the main database.
check_main_env() {
    wtdb_require_own_env "$WORKTREE_DIR" || exit 1
    wtdb_database_url "$MAIN_DIR" >/dev/null || die "fix DATABASE_URL in ${MAIN_DIR}/.env first"
}

# Runs before the checks, so check_not_existing sees the branches on origin as they are now.
fetch_origin() {
    [[ $DO_FETCH -eq 1 ]] || return 0
    if [[ -n "$REVIEW_BRANCH" ]]; then
        echo "==> Fetching ${BRANCH} from origin"
        git -C "$MAIN_DIR" fetch origin "$BRANCH" \
            || die "could not fetch ${BRANCH} from origin; check the branch name, or use --no-fetch to work offline"
    else
        echo "==> Fetching origin"
        git -C "$MAIN_DIR" fetch origin || die "could not fetch from origin; use --no-fetch to work offline"
    fi
}

# A new ticket branch must not exist locally or on origin (as of the fetch, or the last one with
# --no-fetch): starting it again
# from the base would leave out the pushed commits, and a later forced push would overwrite them.
check_not_existing() {
    [[ ! -e "$WORKTREE_DIR" ]] || die "folder '${WORKTREE_DIR}' already exists"
    [[ -z "$REVIEW_BRANCH" ]] || return 0
    if local_branch_exists; then
        die "branch '${BRANCH}' already exists; to work on it, use --review ${BRANCH}"
    fi
    if git -C "$MAIN_DIR" show-ref --verify --quiet "refs/remotes/origin/${BRANCH}"; then
        die "branch '${BRANCH}' already exists on origin; to work on it, use --review ${BRANCH}"
    fi
}

# Checks, before anything is created, whether DB_NAME already exists, e.g. kept from an earlier
# worktree removed without --drop-db. Fails with --create-db or --copy-db; otherwise sets DB_EXISTED
# so the summary says the old database is used as is. Skipped when the server can't be reached.
check_database_not_existing() {
    DB_EXISTED=0
    wtdb_exists "$MAIN_DIR" "$DB_NAME" 2>/dev/null || return 0
    if [[ $CREATE_DB -eq 1 || $COPY_DB -eq 1 ]]; then
        die "database ${DB_NAME} already exists, probably from an earlier worktree. Rerun without" \
            "--create-db/--copy-db, then drop and recreate it with: $(wtdb_command drop "$WORKTREE_DIR")" \
            "&& $(wtdb_command create "$WORKTREE_DIR")"
    fi
    DB_EXISTED=1
    warn "database ${DB_NAME} already exists, probably from an earlier worktree; it will be used as is"
}

create_new_ticket_worktree() {
    git -C "$MAIN_DIR" rev-parse --verify --quiet "${BASE}^{commit}" >/dev/null || die "base '${BASE}' not found"
    echo "==> Creating worktree ${WORKTREE_DIR} on new branch ${BRANCH} (from ${BASE})"
    git -C "$MAIN_DIR" worktree add --quiet --no-track -b "$BRANCH" "$WORKTREE_DIR" "$BASE"
}

create_review_worktree() {
    if local_branch_exists; then
        echo "==> Creating worktree ${WORKTREE_DIR} on existing local branch ${BRANCH}"
        git -C "$MAIN_DIR" worktree add --quiet "$WORKTREE_DIR" "$BRANCH"
        warn "the local branch was used as is; run 'git pull' in the worktree if it is behind origin"
        return 0
    fi
    git -C "$MAIN_DIR" rev-parse --verify --quiet "origin/${BRANCH}^{commit}" >/dev/null \
        || die "origin/${BRANCH} not found locally; check the branch name, or rerun without --no-fetch"
    echo "==> Creating worktree ${WORKTREE_DIR} on branch ${BRANCH} (tracking origin/${BRANCH})"
    git -C "$MAIN_DIR" worktree add --quiet --track -b "$BRANCH" "$WORKTREE_DIR" "origin/${BRANCH}"
}

# --- Setup steps after the worktree exists ----------------------------------
# These run inside 'if', where 'set -e' is off, so each step returns 1 itself on failure.

# Copies <item> from the main folder into <target>, leaving out Claude Code's .claude/worktrees/.
copy_item() {
    tar -C "$MAIN_DIR" --exclude=.claude/worktrees -cf - "$1" | tar -C "$2" -xf -
}

# Copies WTDB_COPIED and .env from the main folder, skipping what the branch tracks itself. Also
# keeps a snapshot of the WTDB_COPIED files in the worktree's git folder, which remove-worktree.sh
# compares them with to tell whether they were changed. .env gets no snapshot: it is rewritten next.
copy_local_files() {
    echo "==> Copying local untracked files"
    local item snapshot
    snapshot="$(wtdb_snapshot_dir "$WORKTREE_DIR")" && mkdir -p "$snapshot" || return 1
    for item in "${WTDB_COPIED[@]%/}" .env; do
        if [[ ! -e "${MAIN_DIR}/${item}" ]]; then
            warn "${item} not found in ${MAIN_DIR}, skipped"
        elif [[ -n "$(git -C "$WORKTREE_DIR" ls-files -- "$item")" ]]; then
            echo "    kept ${item} from the branch (it is tracked there)"
        else
            copy_item "$item" "$WORKTREE_DIR" || return 1
            [[ "$item" == .env ]] || copy_item "$item" "$snapshot" || return 1
            echo "    copied ${item}"
        fi
    done
    warn_local_settings_database
}

# local_settings.py imports settings.py, which reads DATABASE_URL from .env. A DATABASES setting of its
# own would win over .env and could point the worktree at the main folder's database.
warn_local_settings_database() {
    local file="${WORKTREE_DIR}/cityinfra/local_settings.py"
    if [[ -f "$file" ]] && grep -q DATABASES "$file"; then
        warn "cityinfra/local_settings.py sets DATABASES, which overrides .env; check it doesn't use the main database"
    fi
}

# Replaces <file> with the output of <command...>, which reads the current file. Writes a new file
# and moves it over <file> instead of 'sed -i', whose syntax differs between GNU and macOS sed. The
# move also replaces a symlinked .env, so the main folder's .env is never changed through the link.
replace_env_file() {
    local env_file="$1" tmp rc
    shift
    tmp="$(mktemp "${env_file}.XXXXXX")" || return 1
    "$@" >"$tmp" && mv "$tmp" "$env_file"
    rc=$?
    rm -f "$tmp"
    return $rc
}

# Prints the worktree's .env with its DATABASE_URL line replaced by DATABASE_URL=<url>. The value goes
# through the environment, because awk -v would interpret backslashes in a password.
env_with_db_url() {
    WTDB_NEW_LINE="DATABASE_URL=$1" awk '/^DATABASE_URL=/ { print ENVIRON["WTDB_NEW_LINE"]; next } { print }' \
        "${WORKTREE_DIR}/.env"
}

# Prints the worktree's .env, if any, with a DATABASE_URL line for DB_NAME added at the end.
env_with_added_db_url() {
    local env_file="${WORKTREE_DIR}/.env"
    if [[ -f "$env_file" ]]; then
        cat "$env_file"
        [[ -z "$(tail -c 1 "$env_file")" ]] || echo
    fi
    echo "DATABASE_URL=postgis:///${DB_NAME}"
}

# Points the worktree's .env at DB_NAME, keeping user, password and host. Without a DATABASE_URL,
# Django would use its default, the main folder's database, so one is added for the local server.
point_env_to_own_db() {
    local env_file="${WORKTREE_DIR}/.env" url new_url
    url="$(wtdb_database_url "$WORKTREE_DIR")" || return 1
    if [[ -n "$url" ]]; then
        new_url="$(wtdb_url_with_name "$url" "$DB_NAME")" || return 1
        replace_env_file "$env_file" env_with_db_url "$new_url" || return 1
    else
        warn "no DATABASE_URL in the main folder's .env; adding DATABASE_URL=postgis:///${DB_NAME} so the" \
            "worktree doesn't use the main database (edit it if your database needs a host or user)"
        replace_env_file "$env_file" env_with_added_db_url || return 1
    fi
    if [[ "$(wtdb_name_of "$WORKTREE_DIR")" != "$DB_NAME" ]]; then
        echo "Error: could not change .env to use ${DB_NAME}" >&2
        return 1
    fi
    echo "==> .env now uses database ${DB_NAME}"
}

# Sets PYTHON and VENV_CMD, the uv command that creates the worktree's virtualenv. It uses the
# interpreter the main folder's .venv was built on (e.g. pyenv's on macOS): asked only for a version,
# uv may pick a Python it downloaded itself, which doesn't find Homebrew's libraries. Without a main
# .venv, it takes a Python 3.12 of this machine, never a downloaded one. --frozen keeps uv.lock as is.
set_venv_command() {
    local main_python="${MAIN_DIR}/.venv/bin/python"
    if [[ -x "$main_python" ]]; then
        PYTHON="$(realpath "$main_python")"
        VENV_CMD=(uv sync --frozen --python "$PYTHON")
    else
        PYTHON="3.12"
        VENV_CMD=(uv sync --frozen --python "$PYTHON" --python-preference only-system)
    fi
}

# Prints VENV_CMD as a command line, for the "finish by hand" hint.
venv_command() {
    local line
    line="$(printf '%q ' "${VENV_CMD[@]}")"
    echo "${line% }"
}

create_venv() {
    echo "==> Creating virtualenv with Python ${PYTHON}"
    (cd "$WORKTREE_DIR" && "${VENV_CMD[@]}" --quiet)
}

setup_database() {
    if [[ $CREATE_DB -eq 1 ]]; then
        wtdb_create "$WORKTREE_DIR"
    elif [[ $COPY_DB -eq 1 ]]; then
        wtdb_copy "$WORKTREE_DIR"
    fi
}

# Runs the setup steps in order. On failure, FAILED_STEP names the step that failed.
run_setup_steps() {
    FAILED_STEP="copying local files"
    copy_local_files || return 1
    FAILED_STEP="pointing .env at the worktree's database"
    point_env_to_own_db || return 1
    FAILED_STEP="creating the virtualenv"
    create_venv || return 1
    FAILED_STEP="setting up the database"
    setup_database || return 1
    FAILED_STEP=""
}

# --- Summary ----------------------------------------------------------------

# Prints the command that creates the worktree's database: copy with --copy-db, else create.
database_setup_command() {
    if [[ $COPY_DB -eq 1 ]]; then
        wtdb_command copy "$WORKTREE_DIR"
    else
        echo "$(wtdb_command create "$WORKTREE_DIR")    (or: copy)"
    fi
}

# Prints the command that finishes the database setup: migrate when the worktree's database already
# exists (only the migrations failed), otherwise create or copy.
database_finish_command() {
    if wtdb_exists "$WORKTREE_DIR" "$DB_NAME" 2>/dev/null; then
        wtdb_command migrate "$WORKTREE_DIR"
    else
        database_setup_command
    fi
}

# Prints what is still to do when a setup step failed: the steps after it, and how to start over.
# <own_db> is the worktree's database when .env already points at it, else empty: then .env may still
# use the main folder's database, so no database command is suggested before .env is fixed.
print_unfinished_steps() {
    local own_db="$1" remove_cmd="$2" drop=""
    echo "  Setup stopped while ${FAILED_STEP} (see the error above). Fix the problem, then finish by hand:"
    [[ -n "$own_db" ]] \
        || echo "    edit ${WORKTREE_DIR}/.env: DATABASE_URL=postgis://user:password@host:port/${DB_NAME}"
    if [[ "$FAILED_STEP" == "setting up the database" ]]; then
        drop=" --drop-db"
    else
        echo "    cd ${WORKTREE_DIR} && $(venv_command)"
    fi
    if [[ -n "$own_db" ]]; then
        echo "    $(database_finish_command)"
    elif [[ $CREATE_DB -eq 1 || $COPY_DB -eq 1 ]]; then
        echo "    $(database_setup_command)"
    fi
    echo "  Or start over:     ${remove_cmd} ${WORKTREE_DIR} --delete-branch${drop}"
}

# Sets OWN_DB to the worktree's database when its .env points at it, else to empty, and DB_LINE to
# the Database line of the summary. A failed setup can leave .env on the main folder's database.
read_database_state() {
    local db
    OWN_DB=""
    if ! db="$(wtdb_name_of "$WORKTREE_DIR" 2>/dev/null)"; then
        DB_LINE="not set up: unsupported DATABASE_URL in .env"
    elif [[ "$db" == "$DB_NAME" ]]; then
        OWN_DB="$db"
        DB_LINE="$db"
    else
        DB_LINE="not set up: .env still uses ${db:-the default database}, not ${DB_NAME}"
    fi
}

print_summary() {
    local remove_cmd
    read_database_state
    remove_cmd="${WTDB_SCRIPT_DIR}/remove-worktree.sh"
    echo
    if [[ -z "$FAILED_STEP" ]]; then
        echo "Done."
    else
        echo "The worktree and branch were created, but the setup did not finish."
    fi
    cat <<EOF
  Folder:   ${WORKTREE_DIR}
  Branch:   ${BRANCH}
  Database: ${DB_LINE}

Next steps:
EOF
    if [[ -n "$FAILED_STEP" ]]; then
        print_unfinished_steps "$OWN_DB" "$remove_cmd"
    elif [[ -n "$OWN_DB" && $DB_EXISTED -eq 1 ]]; then
        cat <<EOF
  The database ${OWN_DB} already existed, probably from an earlier worktree. It may hold another
  branch's data and migrations. Bring it up to date, or start it over:
    $(wtdb_command migrate "$WORKTREE_DIR")
    $(wtdb_command drop "$WORKTREE_DIR") && $(wtdb_command create "$WORKTREE_DIR")
EOF
    elif [[ -n "$OWN_DB" && $CREATE_DB -eq 0 && $COPY_DB -eq 0 ]]; then
        cat <<EOF
  Create the database, empty or as a copy of the main folder's database:
    $(wtdb_command create "$WORKTREE_DIR")
    $(wtdb_command copy "$WORKTREE_DIR")
EOF
    fi
    if [[ -n "$REVIEW_BRANCH" ]]; then
        echo "  Get new commits:   cd ${WORKTREE_DIR} && git pull"
    fi
    cat <<EOF
  Start a session:   cd ${WORKTREE_DIR} && claude
  Dev server:        use another port, e.g. manage.py runserver 8001
  When done:         ${remove_cmd} ${WORKTREE_DIR}${OWN_DB:+ --drop-db}
                     (see ${WTDB_SCRIPT_DIR}/remove-worktree.sh --help)
EOF
}

# --- Main -------------------------------------------------------------------

main() {
    if [[ -n "$REVIEW_BRANCH" ]]; then
        setup_review
    else
        setup_new_ticket
    fi
    DB_NAME="$(wtdb_expected_name "$WORKTREE_DIR")"
    set_venv_command
    fetch_origin
    check_not_existing
    check_main_env
    check_database_not_existing
    if [[ -n "$REVIEW_BRANCH" ]]; then
        create_review_worktree
    else
        create_new_ticket_worktree
    fi
    run_setup_steps || true
    print_summary
    # For the README's new-worktree shell function, which cd's there; also after a failed setup, so
    # it can be fixed in the folder.
    [[ -z "${NEW_WORKTREE_CD_FILE:-}" ]] || echo "$WORKTREE_DIR" >"$NEW_WORKTREE_CD_FILE"
    [[ -z "$FAILED_STEP" ]] || exit 1
}

main
