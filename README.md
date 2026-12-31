[![Build status](https://api.travis-ci.com/City-of-Helsinki/city-infrastructure-platform.svg?branch=master)](https://travis-ci.com/github/City-of-Helsinki/city-infrastructure-platform)
[![Codecov](https://codecov.io/gh/City-of-Helsinki/city-infrastructure-platform/branch/master/graph/badge.svg)](https://codecov.io/gh/City-of-Helsinki/city-infrastructure-platform)
[![Requirements](https://requires.io/github/City-of-Helsinki/city-infrastructure-platform/requirements.svg?branch=master)](https://requires.io/github/City-of-Helsinki/city-infrastructure-platform/requirements/?branch=master)
[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)

# City Infrastructure Platform

City Infrastructure Platform REST-API backend application.

## Setting up the environment for development

There are multiple ways to prepare the project for development. Described here is a method to run the auxiliary services using docker containers and a method to run these services directly using system packages. For both paths you should go through the common dependencies and setting up the python environment first.

The recommended setup is to run Django and the frontend (yarn) directly on your machine, and the auxiliary services (database, ClamAV, Azurite, Elasticsearch) with docker.

### Cloning the repository

```bash
git clone git@github.com:City-of-Helsinki/city-infrastructure-platform.git
```

### Setup git hooks

```bash
cd city-infrastructure-platform
./setup-hooks.sh
```

The pre-push hook runs `ruff` and `djlint` from the project's python environment, so activate it (`source .venv/bin/activate`) before pushing.

It also checks the frontend with `yarn`, so install [Node.js](https://nodejs.org/), enable yarn and install the frontend dependencies once:

```bash
corepack enable
cd map-view && yarn install && cd ..
```

On macOS, `yarn install` removes the Linux-only packages from `map-view/.yarn/cache` and adds macOS ones. Don't commit those changes; undo the removals with `git restore map-view/.yarn`.

### Common dependencies

Install required system packages, some of these are needed to build some of the python project dependencies and some of these are used in runtime.


```bash
sudo apt install binutils gdal-bin libpq-dev libproj-dev pipx
```

#### Common dependencies - macOS

On macOS, install the Xcode command line tools (the compiler needed to build some python dependencies) and the same dependencies with [Homebrew](https://brew.sh/):

```bash
xcode-select --install
brew install gdal geos proj cairo libpq pipx
```

Use a python 3.12 installed with pyenv (see [use correct python version](#common-dependencies---python-environment---use-correct-python-version-optional)). Homebrew's `python3` is too new to build `psycopg2`, and a python downloaded by uv doesn't find Homebrew's libraries.

`libpq` is not linked into the default paths by Homebrew, but it is needed to build `psycopg2` from source. Add these lines to your `~/.zshrc` and open a new terminal:

```bash
export PATH="$(brew --prefix libpq)/bin:$PATH"
export LDFLAGS="-L$(brew --prefix libpq)/lib $LDFLAGS"
export CPPFLAGS="-I$(brew --prefix libpq)/include $CPPFLAGS"
```

Django can't find Homebrew's GDAL and GEOS libraries by itself. Add their paths to your `~/.zshrc` as well:

```bash
export GDAL_LIBRARY_PATH="$(brew --prefix gdal)/lib/libgdal.dylib"
export GEOS_LIBRARY_PATH="$(brew --prefix geos)/lib/libgeos_c.dylib"
```

Don't put these in `.env`: the docker `api` service reads `.env` too, and the macOS paths break GDAL inside the container.

Install [uv](https://docs.astral.sh/uv/#installation) for managing python dependencies.

```bash
# Follow the "curl" steps on the site linked above or install latest version available on pypi
pipx install uv

# Or anchor installation to specific version
pipx install "uv==0.13.9"
```

#### Common dependencies - python environment

Check whether you have the required version of python (3.12)

```bash
python --version
```

or

```
python3 --version
```

##### Common dependencies - python environment - use correct python version (optional)

If your version of python is 3.12, you may skip this section. Newer versions may fail to build some dependencies (for example `psycopg2` doesn't build with python 3.15).

If your python version is different, we recommend you install [pyenv](https://github.com/pyenv/pyenv) to manage the installation of a newer version, follow the instructions to set up the [suggested build environment](https://github.com/pyenv/pyenv/wiki#suggested-build-environment) for your system, and then finally install and activate python 3.12.


```bash
# This command will build python version 3.12, it is a lengthy process
# so make sure you have followed the steps for setting up the suggested
# build environment linked above.
pyenv install 3.12
```

If you encounter trouble building python 3.12 even after setting up the suggested build environment, you should consult the [pyenv common problems FAQ](https://github.com/pyenv/pyenv/wiki/Common-build-problems) to proceed.

```bash
# This command will activate python 3.12
pyenv global 3.12
```

##### Common dependencies - python environment - virtual environment

Ensure you are using python 3.12 and at the root of this project run


```bash
# Create the environment (optional, if skipped uv will create the .venv environment itself)
python -m venv .venv

# Activate the environment (do this if you want to run python manage.py directly without having to explicitly call uv)
source .venv/bin/activate

# Install project dependencies (development)
uv sync --frozen

# Install project dependencies (production)
uv sync --frozen --no-dev
```

### Development environment with docker

Install [docker](https://docs.docker.com/engine/install/ubuntu/), their provided packages are preferred since system packages are likely to be lagging behind the official distribution.

```bash
# Add docker's official repository as described in the link above
# ...
# Install required docker packages
sudo apt-get install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

#### Development environment with docker - macOS

On macOS, install [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/) instead.

Some of the images are only published for amd64: `db`, `clamd` and the base image of `api` (these are marked with `platform: linux/amd64` in `docker-compose.yml`). On Apple Silicon, Docker Desktop runs them under emulation, which works but is slower. Make sure "Use Rosetta for x86_64/amd64 emulation on Apple Silicon" is enabled in Docker Desktop's settings.

#### Development environment with docker - rootless mode (optional)

By default, docker needs to be executed with root privileges, which may put your system at risk of malicious docker images, so you may consider setting [rootless mode](https://docs.docker.com/engine/security/rootless/). If you installed docker using the official packages and the commands suggested in the [install instructions](https://docs.docker.com/engine/install/ubuntu/) on a fresh Ubuntu system it will be as easy as running the following command as a regular user:

```bash
dockerd-rootless-setuptool.sh install
```

The script will be available in your PATH, and will let you know if you are missing any other system packages and give you a command to install them. Follow those steps and re-run the script, and it's done.

### Development environment without docker

**Note:** These instructions are currently outdated, and could use updating to a newer LTS version of Ubuntu

#### Development environment without docker - PostgreSQL and PostGIS

Install PostgreSQL and PostGIS.

```bash
# Ubuntu 18.04
sudo apt-get install python3-dev libpq-dev postgresql postgis
```

On macOS:

```bash
brew install postgresql@17 postgis
brew services start postgresql@17
```

Homebrew's PostgreSQL has no `postgres` user: your own user is the database superuser. When preparing the database below, leave out `sudo -u postgres` from the commands.

#### Development environment without docker - GeoDjango extra packages

```bash
# Ubuntu 18.04
export CPLUS_INCLUDE_PATH=/usr/include/gdal
export C_INCLUDE_PATH=/usr/include/gdal
```

#### Development environment without docker - Prepare the database

Enable PostGIS extension for the default template

```bash
sudo -u postgres psql -h localhost -d template1 -c "CREATE EXTENSION IF NOT EXISTS postgis;"
```

Create user and database

```bash
sudo -u postgres createuser -h localhost -P -R -S city-infrastructure-platform  # use password `city-infrastructure-platform`
sudo -u postgres createdb -h localhost -O city-infrastructure-platform city-infrastructure-platform
```

Allow user to create test database

```bash
sudo -u postgres psql -h localhost -c 'ALTER USER "city-infrastructure-platform" CREATEDB;'
```

## Running the project

### Running the project - Django

Environment variables are used to customize configuration in `cityinfra/settings.py`. If you wish to override any
settings, you can place them in a local `.env` file which will automatically be sourced when Django imports
the settings file.
Another way, easiest with Azurite emulation is to copy cityinfra/local_settings.py.example to cityinfra/local_settings.py and modify the settings there.
Example already sets AZURE_BLOBSTORAGE settings to use Azurite emulation.

```bash
# Use example configuration
cp .env.example .env

# Enable debug (optional)
echo 'DEBUG=True' >> .env

# Activate the python environment (optional, see at the end of this code block)
source .venv/bin/activate

# Run database migrations
# (Requires that the database is up and running)
python manage.py migrate

# Run server (host defaults to 127.0.0.1 and port defaults to 8000)
# (Requires that the database is up and running)
python manage.py runserver
# or with the local_settings
python manage.py runserver --settings=cityinfra.local_settings

# If you do not wish to activate the python environment you can prepend "uv run" to your commands and uv will
# automatically make use of the virtual environment
uv run python manage.py runserver --settings=cityinfra.local_settings
```

#### Running the project - Docker services (with compose)

The file `docker-compose.yml` contains the environment configuration for the different services that can be executed.

Run the entire application, with all its auxiliary services.

```bash
docker compose up
```

The services use the ports 5432 (`db`) and 8000 (`api`). If you also have a local PostgreSQL or Django server running, stop them first (for example `brew services stop postgresql@17` on macOS).

##### Running the project - Docker services - individual services

```bash
# Run just the DB
docker compose up db

# Run ClamAV locally (initialize clamd and then launch clamav-api)
docker compose up clamd
docker compose up clamav-api

# Run azurite (local emulation of azure storage)
# NOTE: To you use azurite you must also set the EMULATE_AZURE_BLOBSTORAGE variable on your .env file to True
docker compose -f docker-compose.azurite.yml up azurite

# Create the media, upload storage containers in azurite and grant it public read permissions for serving static files
docker compose -f docker-compose.azurite.yml up azurite-init

# Wipe the media, upload storage containers on azurite (you will need to re-run azurite-init after this)
docker compose -f docker-compose.azurite.yml up azurite-delete-storage-containers

# Run elasticsearch / kibana
# Locally hosted elastic search, helps you see what kind of auditlog entries you produce through resilient-logger
docker compose -f docker-compose.elastic.yml up
```

The `AUDIT_LOG_ES_URL` in `.env.example` (`http://localhost:9200`) works when Django runs directly on your machine. When the API runs in docker, `localhost` points to its own container instead, so set `AUDIT_LOG_ES_URL=http://host.docker.internal:9200` in your `.env`. This works out of the box with Docker Desktop; with Docker Engine on Linux, `host.docker.internal` also needs `extra_hosts: ["host.docker.internal:host-gateway"]` on the `api` service.

##### Running management tasks in the api - Docker services

If you're running the API in docker instead of a local virtual environment, you can prefix the `manage` command with `docker compose run --rm api`, for example:

```bash
# Create new database migrations
docker compose run --rm api ./manage.py makemigrations

# Apply database migrations
docker compose run --rm api ./manage.py migrate

# Create a Django superuser
docker compose run --rm api ./manage.py createsuperuser

# Open the Django interactive Python shell
docker compose run --rm api ./manage.py shell_plus
```
**NOTE:** If you're trying to run actions that alter the **volume**, like `collectstatic` or `compilemessages`, you must run these actions as root:

```bash
# Update static files
docker compose run --rm --user root api ./manage.py collectstatic

# Compile messages
docker compose run --rm --user root api ./scripts/compilemessages.sh
```

##### Accessing control panels for the docker services

###### Kibana (view resilient logger entries)

**NOTE**: Resilient logger entries will only show up after you run the `submit_unsent_entries` management command. The command will most likely throw errors for very old log entries, but it will complete.

1. Start the elasticsearch and kibana services
1. Access http://localhost:5601/app/home#/
1. (on the sidebar) Elasticsearch -> Index Management
1. (on the main view) resilient-auditlog (only shows up after `submit_unsent_entries` is executed)
1. (on the main view, right upper corner) Discover index
1. (on the sidebar) Add fields you want to observe. It helps to include timestamp and to sort entries by timestamp, otherwise you might not see the latest entries. Old entries may be lacking important data.

## Running tests

Tests need the database to be running (see above). Tests run in parallel by default with
[pytest-xdist](https://pytest-xdist.readthedocs.io/): one worker per physical CPU core, at most 8.
Each worker uses its own test database.

```bash
# Run all tests
pytest

# Run tests serially, e.g. to see print() output with -s
# (--pdb turns parallel runs off by itself)
pytest -n 0 -s path/to/test_file.py

# Use fewer workers, e.g. on a machine with 8 GB of RAM (each worker uses ~300-400 MB)
pytest -n 4

# Keep the test databases between runs to skip rebuilding them (~40 s)
pytest --reuse-db
# Rebuild them after editing existing migrations or switching branches
pytest --create-db
```

## Working on several branches at once (git worktrees)

`development_helper_scripts/` has scripts that create a [git worktree](https://git-scm.com/docs/git-worktree)
for a ticket, e.g. for a parallel Claude Code session, each with its own database:

- `new-worktree.sh` fetches from origin (`--no-fetch` skips it), creates the folder `../cip-LIIK-<n>` with a
  new branch (or `--review <branch>` for an existing one), copies `.env` and `cityinfra/local_settings.py`,
  points `.env` at the database `cip-liik-<n>` and creates the virtualenv (`uv sync --frozen`) on the same
  Python interpreter as the main folder's `.venv`. `--create-db` creates the database empty, `--copy-db`
  copies the main database. A new ticket branch that already exists locally or on origin is refused; use
  `--review`. `CLAUDE.md` and `.claude/` come from the branch: an older branch has no Claude Code rules until
  `master` is merged into it. A personal `.claude/settings.local.json` is not copied. A worktree made by an
  older version of the script has untracked copies of `CLAUDE.md` and `.claude/`, which make git refuse that
  merge: move them out of the worktree first, and put back only `.claude/settings.local.json` if you need it.
- `remove-worktree.sh` removes a worktree only when nothing would be lost, and with `--drop-db` also drops its
  database (never the main folder's). The worktree's `var/`, `map-view/build/` and other throwaway files go
  with it, but other gitignored files such as `agent_docs/` block the removal, as do copied-in files changed
  since they were copied. `--list` shows all worktrees and whether they are safe to remove.
- `worktree-db.sh` creates, copies, migrates, drops or shows the database of an existing worktree.

```bash
development_helper_scripts/new-worktree.sh 1068 helusers_update --create-db
development_helper_scripts/remove-worktree.sh 1068 --drop-db --delete-branch
```

Requirements:

- bash, git 2.31 or newer, uv, and the PostgreSQL client `psql` (also when the database runs in Docker);
  on macOS, version 13 or newer (for `realpath`).
- The main folder's `.env` has at most one plain `DATABASE_URL=postgis://user:password@host:port/name` line
  (no quotes, `export`, query string or comment); `new-worktree.sh` stops before creating anything
  otherwise. Without the line, the worktree gets `DATABASE_URL=postgis:///cip-liik-<n>`.
- No `etc/` folder next to the main folder: `cityinfra/settings.py` would then read `../etc/env` instead of
  each folder's `.env`, so the scripts refuse that layout.

To run the scripts without their path, add these functions to `~/.bashrc` (on macOS, `~/.bash_profile` must
source it) or `~/.zshrc`, with the path to your main folder's copy of the scripts (not a worktree's, which
goes away with the worktree), then open a new terminal. Like the scripts, they work in the main folder or any
of its worktrees. A script can't change your shell's folder, so `new-worktree` gets the new folder from the
script and `cd`s into it:

```bash
# remove-worktree: safely remove a git worktree made by new-worktree
remove-worktree() {
    ~/dev/city-infrastructure-platform/development_helper_scripts/remove-worktree.sh "$@"
}

# new-worktree: create a git worktree for a ticket and cd into it
new-worktree() {
    local cd_file rc
    cd_file="$(mktemp)"
    NEW_WORKTREE_CD_FILE="$cd_file" ~/dev/city-infrastructure-platform/development_helper_scripts/new-worktree.sh "$@"
    rc=$?
    [[ -s "$cd_file" ]] && cd "$(cat "$cd_file")" && echo "Now in $PWD"
    rm -f "$cd_file"
    return $rc
}
```

Then use `new-worktree 1068 helusers_update` and `remove-worktree 1068` instead of the script paths.
`new-worktree` also `cd`s into the folder when the setup after creating the worktree failed, so you can fix it
there. See each script's `--help` for all options.

## Translations (fi)

```
# Ensure gettext is installed
sudo apt install gettext
# or on macOS
brew install gettext

# Run the script
./scripts/makemessages.sh
```

## Traffic sign icons

Traffic sign icons are from Finnish Transport Infrastructure Agency which has released these icons in public
domain under Creative Commons 1.0 universal (CC0 1.0) license. Original icons can be found
[here](https://github.com/finnishtransportagency/liikennemerkit/tree/master/collections/new_signs/svg).

## Management command writing (and review) checklist

We currently have a very dissonant history of management commands. Some of them offer --dry-run option, some of them silently perform db writes, some of them produce operation log entries into the database.

In order to harmonize future management commands, follow this checklist when writing or reviewing a management command:

* If the command writes data onto the database (data imports, fixes, cleanup, etc):
  * It offers a `--dry-run` option
  * It produces an execution log onto the database detailing the relevant operations executed. The fine details of the operations may be written into a downloadable file instead.
  * It wraps its database operations in a `with set_actor(get_system_user())` block to ensure the produced audit log entries contain unambiguous information about the author of the changes produced being a management command
  * `created_by`, `updated_by` and `deleted_by` fields of objects affected by the management command are set to `get_system_user()` according to the operations executed (for example `created_by` on objects created by the management command)
  * start and end timestamps should be stored to fields `started_at` and `completed_at` of the execution log entry or database entry
