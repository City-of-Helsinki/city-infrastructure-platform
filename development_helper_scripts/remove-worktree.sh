#!/usr/bin/env bash
# Safely removes a git worktree created by new-worktree.sh.
#
# Refuses when the worktree has uncommitted changes, new untracked files, gitignored files that
# aren't throwaway (e.g. agent_docs/, *.log) or commits that are not on any remote. The files that
# new-worktree.sh copies in, or did in older versions (WTDB_COPIED and WTDB_FORMERLY_COPIED in
# worktree-db.sh), count only when they were changed since they were copied. Optionally drops the
# worktree's own database and deletes the local branch.
set -euo pipefail

# shellcheck source=worktree-db.sh
source "$(dirname "$(realpath "$0")")/worktree-db.sh"

# Prints a regex for the 'git status --porcelain' lines of the paths that new-worktree.sh copies in, or
# did in older versions, untracked (??) or ignored (!!, e.g. by a global gitignore); they count as work
# only when changed.
# Group 2 is the path, with a trailing '/' for a folder.
copied_untracked_re() {
    local item alternatives=()
    for item in "${WTDB_COPIED[@]}" "${WTDB_FORMERLY_COPIED[@]}"; do
        alternatives+=("$(sed 's/[].[\*^$()+?{}|]/\\&/g' <<<"$item")")
    done
    local IFS='|'
    echo "^(\?\?|!!) (${alternatives[*]})$"
}
COPIED_UNTRACKED_RE="$(copied_untracked_re)"

# Gitignored paths that can be recreated or belong to the worktree only, so removing them loses
# nothing: caches, build output, var/ (the worktree's own media and static files, e.g. test uploads)
# and macOS .DS_Store files. Any other ignored path (agent_docs/, *.log, .idea, download-batch-*/ ...)
# counts as work. The folders also match anything under them: with --ignored=matching, git lists the
# contents of a folder that ignores itself with its own '*' .gitignore (uv's .venv, pytest's and
# ruff's caches) instead of the folder. Claude Code's .claude/settings.local.json is also disposable
# here; it is ignored by the repository's .gitignore or, on older branches, by a global one.
# One extended regex per entry, matched against the whole path.
DISPOSABLE_IGNORED=(
    '(.*/)?(__pycache__|node_modules|\.pytest_cache|\.ruff_cache|\.mypy_cache|\.hypothesis)/.*'
    '(.*/)?\.DS_Store'
    '.*\.(py[cod]|mo)'
    '\.env'
    '\.venv/.*'
    'var/.*'
    'htmlcov/.*'
    '\.coverage(\..*)?'
    'coverage\.xml'
    'map-view/build/.*'
    '\.claude/settings\.local\.json'
)
DISPOSABLE_IGNORED_RE="^!! ($(IFS='|'; echo "${DISPOSABLE_IGNORED[*]}"))$"
# Untracked paths that are throwaway: the package zips 'yarn install' adds to map-view's committed
# cache for another platform (e.g. macOS-only optional packages); yarn downloads them again.
THROWAWAY_UNTRACKED_RE='^\?\? map-view/\.yarn/cache/[^/]+\.zip$'

usage() {
    cat <<EOF
Usage:
  $(basename "$0") <ticket-number> [options]       remove ../${FOLDER_PREFIX}LIIK-<n>
  $(basename "$0") --review <branch> [options]     remove the worktree that has <branch> checked out
  $(basename "$0") <path> [options]                remove the worktree in <path>
  $(basename "$0") <name> [options]                remove the worktree whose folder or branch is <name>
  $(basename "$0") [options]                       remove the worktree you are in
  $(basename "$0") --list                          list all worktrees with their status

Options:
  --list              List all worktrees with branch, database and whether they are safe to remove
  --review <branch>   Find the worktree by its branch (origin/ prefix allowed)
  --drop-db           Also drop the worktree's own database and its pytest test databases
                      (found from DATABASE_URL in its .env; only a database named after the
                      worktree's folder in lowercase is dropped, never the main folder's)
  --delete-branch     Also delete the local branch, if all its commits are on a remote
  --discard-changes   Remove even if there are uncommitted changes, new files, gitignored files
                      or unpushed commits. The files are lost; unpushed commits stay on the local
                      branch, which is then never deleted. Never removes a worktree that has
                      worktrees nested inside it (e.g. .claude/worktrees/), is locked, or is on a
                      detached HEAD with commits that are on no branch or remote.
  --dry-run           Show what would be done, change nothing
  -h, --help          Show this help

Throwaway gitignored files (.env, .venv/, var/, __pycache__/, caches, coverage, node_modules/, *.mo,
.DS_Store, map-view/build/) and new zips in map-view/.yarn/cache/ don't block removal; other gitignored
files, such as agent_docs/, do. The files new-worktree.sh copied in
(${WTDB_COPIED[*]}, and ${WTDB_FORMERLY_COPIED[*]} in older worktrees)
block it only when they were changed after they were copied. Commits of a squash-merged branch count
as unpushed once its remote branch is deleted; use --discard-changes for those.

Examples:
  $(basename "$0") --list
  $(basename "$0") 1068 --drop-db
  $(basename "$0") --review device_type_devices --delete-branch
  $(basename "$0") ../cip-LIIK-1100 --dry-run
  $(basename "$0") device_type_devices --dry-run
EOF
}

# --- Argument parsing -------------------------------------------------------

REVIEW_BRANCH=""
DROP_DB=0
DELETE_BRANCH=0
DISCARD=0
DRY_RUN=0
LIST=0
POSITIONAL=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        -h | --help) usage; exit 0 ;;
        --review) REVIEW_BRANCH="${2:-}"; [[ -n "$REVIEW_BRANCH" ]] || die "--review needs a branch"; shift 2 ;;
        --drop-db) DROP_DB=1; shift ;;
        --delete-branch) DELETE_BRANCH=1; shift ;;
        --discard-changes) DISCARD=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --list) LIST=1; shift ;;
        -*) die "unknown option: $1 (see --help)" ;;
        *) POSITIONAL+=("$1"); shift ;;
    esac
done

[[ ${#POSITIONAL[@]} -le 1 ]] || die "too many arguments: ${POSITIONAL[*]}"
[[ -z "$REVIEW_BRANCH" || ${#POSITIONAL[@]} -eq 0 ]] || die "--review takes no other arguments"

MAIN_DIR="$(wtdb_main_dir)" || die "not inside a git repository"

# --- Finding the worktree ---------------------------------------------------

# Prints "<path>\t<branch>" lines for every worktree except the main folder.
list_worktrees() {
    wtdb_worktrees "$MAIN_DIR" | tail -n +2 | cut -f 1,2
}

find_by_branch() {
    local branch="${1#origin/}"
    list_worktrees | awk -F '\t' -v b="$branch" '$2 == b { print $1 }'
}

resolve_target() {
    local arg="${POSITIONAL[0]:-}" ticket
    if [[ -n "$REVIEW_BRANCH" ]]; then
        find_by_branch "$REVIEW_BRANCH"
    elif [[ -z "$arg" ]]; then
        git rev-parse --show-toplevel
    elif ticket="$(wtdb_ticket_number "$arg")"; then
        wtdb_ticket_dir "$MAIN_DIR" "$ticket"
    else
        find_by_path_or_name "$arg"
    fi
}

# Prints the worktree for <arg>: a path, or else a bare name (no '/') that matches a worktree's
# folder name or branch, e.g. 'device_type_devices' for ../cip-review-device_type_devices.
find_by_path_or_name() {
    local path matches
    path="$(absolute_path "$1")"
    if [[ "$1" != */* ]] && ! wtdb_is_worktree "$MAIN_DIR" "$path"; then
        matches="$(list_worktrees | awk -F '\t' -v n="$1" '{ f = $1; sub(/.*\//, "", f) }
            f == n || $2 == n { print $1 }' | sort -u)"
        if [[ "$(grep -c . <<<"$matches")" -gt 1 ]]; then
            die "'$1' matches more than one worktree:"$'\n'"${matches}"
        fi
        [[ -z "$matches" ]] || path="$matches"
    fi
    echo "$path"
}

# Prints <path> as an absolute path, with symlinks resolved when the folder exists. Portable
# replacement for GNU 'realpath -m', which macOS doesn't have.
absolute_path() {
    local path="$1"
    [[ "$path" == /* ]] || path="${PWD}/${path}"
    path="${path%/}"
    if [[ -d "$path" ]]; then
        (cd "$path" && pwd -P)
    elif [[ -d "$(dirname "$path")" ]]; then
        echo "$(cd "$(dirname "$path")" && pwd -P)/$(basename "$path")"
    else
        echo "$path"
    fi
}

# --- Worktree state ---------------------------------------------------------

# Prints the lines of 'diff -rq <orig> <copy>' output that don't come from .claude/worktrees/, which
# is never copied, or from .claude/settings.local.json, where Claude Code saves the permissions approved
# in each session. Only those top-level paths are left out, whether one side or both have them; a
# 'worktrees' or 'settings.local.json' deeper in .claude/ still counts. The paths go through the
# environment, because awk -v would interpret backslashes.
relevant_diff_lines() {
    ORIG="$1" COPY="$2" awk '
        function skip(s) {
            return $0 == "Only in " s ": worktrees" || $0 == "Only in " s ": settings.local.json" \
                || index($0, "Only in " s "/worktrees:") == 1 || index($0, "Only in " s "/worktrees/") == 1 \
                || index($0, "Files " s "/worktrees/") == 1 || index($0, "File " s "/worktrees/") == 1
        }
        BEGIN {
            settings = "Files " ENVIRON["ORIG"] "/settings.local.json and " \
                ENVIRON["COPY"] "/settings.local.json differ"
        }
        $0 == settings { next }
        skip(ENVIRON["ORIG"]) || skip(ENVIRON["COPY"]) { next }
        { print }
    '
}

# Succeeds when <item> in worktree <dir> was changed since new-worktree.sh copied it in, or the
# comparison fails. Compares with the snapshot new-worktree.sh keeps in the worktree's git folder, so
# later edits in the main folder don't count; a worktree made without one (by another tool or an older
# new-worktree.sh) is compared with the main folder's copy. LC_ALL=C keeps diff's messages in English,
# the only form relevant_diff_lines knows.
copy_changed() {
    local dir="$1" item="$2" base out rc=0
    base="$(wtdb_snapshot_dir "$dir" 2>/dev/null)" || base=""
    [[ -n "$base" && -d "$base" ]] || base="$MAIN_DIR"
    out="$(LC_ALL=C diff -rq "${base}/${item}" "${dir}/${item}" 2>&1)" || rc=$?
    [[ $rc -le 1 ]] || return 0
    [[ -n "$(relevant_diff_lines "${base}/${item}" "${dir}/${item}" <<<"$out")" ]]
}

# Prints uncommitted changes, new files and gitignored files in <dir> that would be lost, leaving
# out throwaway files and unchanged copies of the files new-worktree.sh copied in. Fails when git
# status fails (e.g. a broken index), so that is never taken as "nothing to lose".
uncommitted_work() {
    local dir="$1" line status
    # --untracked-files=normal: a status.showUntrackedFiles=no setting would hide new and ignored files.
    # --ignored=matching: a new folder holding only ignored files (e.g. a .DS_Store) is listed file by
    # file, so each is judged on its own, instead of as one unknown ignored folder.
    status="$(git -C "$dir" status --porcelain --ignored=matching --untracked-files=normal)" || return 1
    while IFS= read -r line; do
        [[ -n "$line" ]] || continue
        if [[ "$line" =~ $COPIED_UNTRACKED_RE ]]; then
            ! copy_changed "$dir" "${BASH_REMATCH[2]%/}" || echo "${line} (new, or changed since it was copied in)"
        elif [[ ! "$line" =~ $DISPOSABLE_IGNORED_RE && ! "$line" =~ $THROWAWAY_UNTRACKED_RE ]]; then
            echo "$line"
        fi
    done <<<"$status"
}

# Prints the worktrees nested inside <dir>, e.g. Claude Code's .claude/worktrees/<name>, and any
# other content of .claude/worktrees/. 'git worktree remove --force' would delete them with their
# uncommitted work, and the other checks don't see them.
nested_worktrees() {
    local dir="$1"
    list_worktrees | cut -f 1 | awk -v p="${dir}/" 'index($0, p) == 1'
    if [[ -d "${dir}/.claude/worktrees" ]]; then
        find "${dir}/.claude/worktrees" -mindepth 1 -maxdepth 1
    fi
}

# Succeeds when worktree <dir> is locked ('git worktree lock'); 'git worktree remove --force' refuses it.
worktree_locked() {
    wtdb_worktrees "$MAIN_DIR" | awk -F '\t' -v t="$1" '$1 == t && $3 == 1 { found = 1 } END { exit !found }'
}

# Prints the commits in <dir>'s HEAD that are on no local branch and no remote. These are lost for
# good when a worktree on a detached HEAD is removed.
orphan_commits() {
    git -C "$1" log --oneline HEAD --not --branches --remotes
}

# Prints the commits of <ref> (default: HEAD) in <dir> that are not on any remote.
unpushed_commits() {
    git -C "$1" log --oneline "${2:-HEAD}" --not --remotes
}

# --- Listing ----------------------------------------------------------------

# Prints the status column for one worktree: "ok" or what blocks a safe removal.
worktree_status() {
    local dir="$1" changes commits nested status=""
    [[ -d "$dir" ]] || { echo "folder missing (run: git worktree prune)"; return 0; }
    nested="$(nested_worktrees "$dir" | sort -u | grep -c . || true)"
    changes="$(uncommitted_work "$dir")" || { echo "git status failed, check the worktree"; return 0; }
    changes="$(grep -c . <<<"$changes" || true)"
    commits="$(unpushed_commits "$dir")" || { echo "git log failed, check the worktree"; return 0; }
    commits="$(grep -c . <<<"$commits" || true)"
    ! worktree_locked "$dir" || status="locked"
    [[ "$nested" -eq 0 ]] || status="${status:+${status}, }${nested} nested worktrees"
    [[ "$changes" -eq 0 ]] || status="${status:+${status}, }${changes} changed/new/ignored files"
    [[ "$commits" -eq 0 ]] || status="${status:+${status}, }${commits} unpushed commits"
    echo "${status:-ok, safe to remove}"
}

list_all() {
    local path branch current
    current="$(git rev-parse --show-toplevel 2>/dev/null || true)"
    if [[ -z "$(list_worktrees)" ]]; then
        echo "No worktrees besides the main folder."
        return 0
    fi
    while IFS=$'\t' read -r path branch; do
        echo "$([[ "$path" == "$current" ]] && echo "* " || echo "  ")${path}"
        echo "      branch:   ${branch:-(detached)}"
        echo "      database: $(wtdb_status "$path")"
        echo "      status:   $(worktree_status "$path")"
    done < <(list_worktrees)
}

if [[ $LIST -eq 1 ]]; then
    list_all
    exit 0
fi

# --- Target -----------------------------------------------------------------

TARGET="$(resolve_target)"
[[ -n "$TARGET" ]] || die "no worktree has branch '${REVIEW_BRANCH#origin/}' checked out"
[[ "$TARGET" != "$MAIN_DIR" ]] || die "'${TARGET}' is the main folder, not a worktree"
wtdb_is_worktree "$MAIN_DIR" "$TARGET" || die "'${TARGET}' is not a worktree of this repository"
[[ -d "$TARGET" ]] || die "the folder '${TARGET}' is missing; run: git worktree prune"

BRANCH="$(git -C "$TARGET" branch --show-current)"
# For display only; check_db_safe reports a DATABASE_URL that can't be read.
DB_NAME="$(wtdb_name_of "$TARGET" 2>/dev/null || true)"

# --- Safety checks ----------------------------------------------------------

# Nested worktrees are never removed, not even with --discard-changes: they hold separate work.
check_no_nested_worktrees() {
    local nested
    nested="$(nested_worktrees "$TARGET" | sort -u)"
    [[ -n "$nested" ]] || return 0
    printf 'Nested worktrees (or other content of .claude/worktrees/):\n%s\n' "$nested" >&2
    die "not removing '${TARGET}'; remove the nested worktrees first (git worktree remove <path>)"
}

# Checked before anything is done, so a database is never dropped for a removal that then fails.
check_not_locked() {
    ! worktree_locked "$TARGET" || die "'${TARGET}' is locked; unlock it first: git worktree unlock ${TARGET}"
}

# Commits on a detached HEAD that no branch or remote has are lost with the worktree, so they block
# removal even with --discard-changes.
check_no_orphan_commits() {
    local orphans
    [[ -z "$BRANCH" ]] || return 0
    orphans="$(orphan_commits "$TARGET")" || die "git log failed in '${TARGET}'"
    [[ -n "$orphans" ]] || return 0
    printf 'Commits on the detached HEAD that are on no branch or remote:\n%s\n' "$orphans" >&2
    die "not removing '${TARGET}'; keep them on a branch first: git -C ${TARGET} branch <name>"
}

check_safe() {
    local changes commits
    changes="$(uncommitted_work "$TARGET")" || die "git status failed in '${TARGET}', not removing it"
    commits="$(unpushed_commits "$TARGET")" || die "git log failed in '${TARGET}', not removing it"
    [[ -n "$changes" || -n "$commits" ]] || return 0

    [[ -z "$changes" ]] || printf 'Uncommitted changes, new or gitignored files:\n%s\n' "$changes" >&2
    [[ -z "$commits" ]] || printf 'Commits not on any remote:\n%s\n' "$commits" >&2
    if [[ $DISCARD -eq 1 ]]; then
        warn "--discard-changes given, the files above will be lost"
    else
        die "not removing '${TARGET}'; commit and push first, or use --discard-changes"
    fi
}

check_db_safe() {
    [[ $DROP_DB -eq 1 ]] || return 0
    wtdb_own_name "$TARGET" drop >/dev/null || die "--drop-db: see the error above"
}

# --- Actions ----------------------------------------------------------------

run() {
    if [[ $DRY_RUN -eq 1 ]]; then
        echo "    would run: $*"
    else
        "$@"
    fi
}

# Runs before remove_worktree, because the database name and credentials come from the worktree's .env.
drop_database() {
    [[ $DROP_DB -eq 1 ]] || return 0
    if [[ $DRY_RUN -eq 1 ]]; then
        echo "==> Would drop database ${DB_NAME} and its test databases: $(wtdb_status "$TARGET")"
        return 0
    fi
    wtdb_drop "$TARGET" || die "dropping the database failed, the worktree was not removed"
}

remove_worktree() {
    echo "==> Removing worktree ${TARGET}"
    run git -C "$MAIN_DIR" worktree remove --force "$TARGET"
}

delete_branch() {
    local unpushed
    [[ $DELETE_BRANCH -eq 1 ]] || return 0
    if [[ -z "$BRANCH" ]]; then
        warn "worktree was on a detached HEAD, no branch to delete"
    elif ! unpushed="$(unpushed_commits "$MAIN_DIR" "refs/heads/${BRANCH}")"; then
        warn "could not check branch '${BRANCH}' for commits that are not on any remote, kept it"
    elif [[ -n "$unpushed" ]]; then
        warn "branch '${BRANCH}' has commits that are not on any remote, kept it"
    else
        echo "==> Deleting local branch ${BRANCH}"
        run git -C "$MAIN_DIR" branch -D "$BRANCH"
    fi
}

# Prints the database to suggest dropping by hand after a removal without --drop-db: only the
# worktree's own database (named after its folder, not the main folder's) and only when it exists.
# Checked before the removal, because the .env it reads goes with the worktree.
kept_database() {
    local name
    [[ $DROP_DB -eq 0 && $DRY_RUN -eq 0 ]] || return 0
    name="$(wtdb_own_name "$TARGET" drop 2>/dev/null)" || return 0
    ! wtdb_exists "$TARGET" "$name" 2>/dev/null || echo "$name"
}

main() {
    local kept_db
    echo "Worktree: ${TARGET}"
    echo "Branch:   ${BRANCH:-(detached)}"
    echo "Database: ${DB_NAME:-(none)}"
    check_no_nested_worktrees
    check_not_locked
    check_no_orphan_commits
    check_safe
    check_db_safe
    kept_db="$(kept_database)"
    drop_database
    remove_worktree
    delete_branch
    if [[ $DRY_RUN -eq 1 ]]; then
        echo "Dry run, nothing was changed."
        return 0
    fi
    if [[ -n "$kept_db" ]]; then
        echo "Database ${kept_db} was kept. The worktree is gone, so drop it by hand if you don't need it:"
        echo "    dropdb ${kept_db}    (and its pytest databases test_${kept_db}*; add -h/-p/-U for your server)"
    fi
    [[ $DELETE_BRANCH -eq 1 || -z "$BRANCH" ]] || echo "Branch ${BRANCH} was kept (use --delete-branch to delete it)."
    [[ "${PWD}/" != "${TARGET}/"* ]] || echo "You were in the removed folder; run: cd ${MAIN_DIR}"
}

main
