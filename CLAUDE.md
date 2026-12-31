# CLAUDE.md

Guidance for Claude Code when working in this repository.

## Safety Rules

These rules are mandatory and override any default behavior.

### Git and GitHub
- **Ask before committing**: Never run `git commit` without asking the user first and getting their approval.
- **Commit messages**: Start with a conventional commit line (e.g. `fix: ...`, `feat: ...`) and end with `Refs: LIIK-<n>` as the last line. Do not add a `Co-Authored-By` line. `hooks/commit-msg` checks the first and last lines.
- **No writes to GitHub**: Never push, and never create or edit pull requests, issues, comments, reviews, releases or anything else there. Give the user the exact commands to run instead.
- **No SSH**: Never open an SSH connection, for any purpose. `origin` is an SSH URL, so this includes `git ls-remote`.
- **No remote git commands**: Never run `git push`, `git pull` or `git fetch`, over any protocol. Ask the user to run them. This also covers scripts that run them: use `development_helper_scripts/new-worktree.sh` only with `--no-fetch`.
- **Read-only HTTPS is fine**: Viewing pull requests, public APIs, documentation and web search are allowed.
- **Local branches are off-limits**: Never delete, rename, rebase, reset, or otherwise rewrite the user's local branches unless explicitly asked to.

### File System
- **No destructive deletions**: Never run `rm -rf`, `rm -r`, `git clean`, or similar destructive commands on files on the user's machine.
- **Single files**: Deleting an individual tracked file is allowed when the task requires it. Ask before deleting an untracked file, because git cannot restore it, unless Claude created the file in the same session.
- **Recursive deletion**: Allowed only inside a temporary git worktree that Claude itself created (under `.claude/worktrees/`).

## Reviews
- **Review**: For a plain "review", use the `first-pass-review` agent.
- **Deep review**: For a "deep review", run the `deep-review` agent and, in parallel, a `code-reader` agent that does a DRY analysis of the same target: logic duplicated inside the change, and code that repeats something the codebase already has (helpers, mixins, fixtures, factories). Ask it for `file:line` references to both copies and what to reuse. Report both together, with the DRY findings in their own section.
- **Exhaustive review**: Use the `exhaustive-review` agent only when the user asks for an "exhaustive review". It is the slowest and most expensive option.

## Running Tools
- **Virtualenv**: Run Python tools from the project's virtualenv, e.g. `.venv/bin/pytest`, `.venv/bin/ruff` and `.venv/bin/djlint`. The bare commands may be missing or resolve to a system version without the project's dependencies.
- **Missing virtualenv**: If `.venv` is missing, say the checks were not run and ask the user before running `uv sync --frozen`. The same applies to scripts that use `uv run` (`generate-openapi-schema.sh`, `scripts/makemessages.sh`, `scripts/compilemessages.sh`), because it creates a missing virtualenv without asking.

## Testing Standards
- **Framework**: Always use `pytest` for writing and running tests.
- **Execution**: Run tests with `.venv/bin/pytest` directly (never `python -m pytest`) and always include the `--reuse-db` flag.
- **Rebuilding the test database**: After editing an existing migration or switching branches, add `--create-db` to the first run. `--reuse-db` alone keeps the old schema.
- **Style**: Prefer functional tests and fixtures over class-based unit tests where appropriate.
- **Factory pattern**: Always use the existing factory classes (e.g. `AdditionalSignPlanFactory`, `TrafficSignRealFactory`) instead of `Model.objects.create()` to create test data. Only instantiate models directly (e.g. `Model()`) when testing validation with `full_clean()` before saving.
- **Fixtures**: Prefer the built-in `pytest-django` and `pytest` utility fixtures where applicable. When several modules in the same tree share always-on fixtures, consider moving them to a `conftest.py` at the appropriate level.

## Code Style and Quality
- **Type hints**: Use explicit type hints on all Python function signatures (parameters and return types).
- **Complexity**: Keep cognitive complexity at 10 or below.
- **Return statements**: Use at most **3 return statements** per function. If more are needed, refactor the logic into helper functions.
- **PEP 8**: Follow PEP 8 strictly.
- **Line length**: Maximum 120 characters.
- **Design**: Follow the single responsibility principle.

## Django Models
- **String fields**: Never use `null=True` on string-based fields (`CharField`, `TextField`, `SlugField`, `EmailField`, `URLField`). Use `blank=True` alone, so the empty state is always `""` rather than two distinct empty states. This follows Django's convention for `Field.null`.
- **Exceptions**: Use `null=True` on a string field only when `NULL` must be distinguishable from `""` (e.g. a `unique=True` field where multiple rows need "no value"). Document the reason in a comment.
- **Non-string fields**: `null=True` is fine for optional non-string fields (dates, numbers, foreign keys), paired with `blank=True` when the field is optional in forms.

```python
# Good
description = models.CharField(_("Description"), max_length=254, blank=True)

# Bad - creates two empty states ("" and None)
description = models.CharField(_("Description"), max_length=254, blank=True, null=True)
```

## Linting (Ruff)
All Python code must pass the project's ruff configuration in `pyproject.toml`:
- **Pyflakes (`F`)**: No unused imports, undefined names, or other pyflakes violations. Unused imports in `__init__.py` files are allowed (`F401` is ignored there).
- **Pycodestyle (`E`, `W`)**: Follow pycodestyle error and warning rules.
- **McCabe complexity (`C90`)**: `max-complexity = 10`.
- **Isort (`I`)**: Imports must be sorted; `combine-as-imports = true`, `order-by-type = false`.
- **Migrations**: Ruff does not apply to migration files. Do not edit generated migrations to satisfy linting.
- **Verification**: After writing or changing Python code, run `.venv/bin/ruff check --force-exclude` and `.venv/bin/ruff format --check --force-exclude` on the changed files. Without `--force-exclude`, ruff also checks migrations that are named explicitly.

## Linting Templates (djLint)
All Django HTML templates must pass the project's djLint configuration in `pyproject.toml` (`[tool.djlint]`, `profile = "django"`, `max_line_length = 120`, `max_attribute_length = 20`; `map-view` is excluded):
- **Required checks**: After writing or changing a template, run both `.venv/bin/djlint .` (lint) and `.venv/bin/djlint --check .` (formatting) from the repository root. Both must pass; CI runs them.
- **Fixing formatting**: Use `.venv/bin/djlint --reformat <file>` on the changed template only, then rerun both checks. Long `style` attributes, for example, are split onto separate lines and lose their trailing semicolon.

## API Schema
- **Regenerate after API changes**: After changing serializers, API views, filters or API URLs, run `./generate-openapi-schema.sh` and include the updated `traffic_control/static/traffic_control/openapi/openapi.yaml` in the change. CI and the pre-push hook reject an outdated schema.

## Documentation
Use **Google-style** docstrings for all new functions, classes, and modules:
- A concise summary line.
- An `Args:` section with types and descriptions.
- A `Returns:` section with type and description.
- A `Raises:` section if the code explicitly raises an exception.

```python
def validate_and_score(value: int, limit: int) -> str:
    """Checks a value against a limit and returns a category string.

    Args:
        value (int): The score to be evaluated.
        limit (int): The threshold for passing.

    Returns:
        str: The status: 'invalid', 'fail', 'pass', or 'high-pass'.
    """
    if value < 0:
        return "invalid"
    if value < limit:
        return "fail"
    return "high-pass" if value > limit * 2 else "pass"
```

## Translations
- **Catalogs**: Finnish and Swedish translations live in `locale/fi/LC_MESSAGES/django.po` and `locale/sv/LC_MESSAGES/django.po`. Update them with `./scripts/makemessages.sh` and compile them with `./scripts/compilemessages.sh`.
- **AI translations**: Mark every entry whose `msgstr` was written by an AI with the translator comment `# AI translation - needs human review`, on the line directly above its `msgid`. A person reviews these entries later. `makemessages` keeps the comment.

```po
# AI translation - needs human review
msgid "Traffic sign plans and additional sign plans"
msgstr "Liikennemerkit ja lisäkilvet (suunnitelmat)"
```

## Agent Documentation Files
- **Location**: Put all AI-generated summaries, implementation notes, refactoring reports, and verification documents in the `agent_docs/` folder.
- **Naming**: Use descriptive names with dates, e.g. `implementation_user_deactivation_2026-02-24.md` or `refactoring_complexity_reduction_2026-02-24.md`.
- **Exception**: User-facing documentation (README, installation guides, etc.) stays in its usual location (`docs/`, project root, etc.).

## Source
The coding standards above mirror `.github/copilot-instructions.md`. Keep the two files in sync when either one changes.

### Intentional differences from the Copilot file
- **Safety rules, reviews, running tools and API schema**: These sections apply to Claude Code only and are not in the Copilot file.
- **Docstring example**: The Copilot example function has 4 return statements, which breaks its own "max 3 returns" rule. The example here merges the last two branches into one conditional return so it follows the rule it illustrates.
- **Ruff and djLint verification**: The Copilot file asks the model to "mentally verify" that code and templates pass ruff and djLint, because Copilot cannot run commands. Claude Code can, so this file says to actually run the checks, which is more reliable.
