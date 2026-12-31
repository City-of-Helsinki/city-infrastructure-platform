# GitHub Copilot Instructions - Python Development Standards

## Testing Standards
- **Framework**: Always use `pytest` for generating and running tests.
- **Execution**: Always run tests using `pytest` directly (never `python -m pytest`), always including the `--reuse-db` flag to optimize performance. After editing an existing migration or switching branches, add `--create-db` to the first run, because `--reuse-db` alone keeps the old schema.
- **Style**: Prefer functional tests and fixtures over class-based unit tests where appropriate.
- **Factory Pattern**: Always use existing factory classes (e.g., `AdditionalSignPlanFactory`, `TrafficSignRealFactory`) instead of `Model.objects.create()` when creating test data. Only use direct model instantiation (e.g., `Model()` constructor) when testing validation with `full_clean()` before saving.
- **Pytest fixtures**: If a test requires fixtures, then always prefer `pytest-django` and `pytest` utility fixtures if they are applicable. If several modules under the same tree use similar always-on fixtures, consider moving them to a `conftest.py` file at the appropriate level.

## Code Style & Quality
- **Type Hinting**: Always use explicit Type Hinting for all Python function signatures (parameters and return types).
- **Complexity**: Maintain a maximum cognitive complexity of 10.
- **Return Statements**: Use a maximum of **3 return statements** per function. If more are needed, refactor the logic into helper methods.
- **PEP 8**: Follow PEP 8 guidelines strictly.
- **Line Length**: The maximum allowed line length is 120 characters.
- **Style**: Follow single responsibility principle.

## Django Models
- **String fields**: Never use `null=True` on string-based fields (`CharField`, `TextField`, `SlugField`, `EmailField`, `URLField`). Use `blank=True` alone so the "no value" state is always the empty string `""` and not two distinct empty states. This follows the Django documentation's convention for `Field.null`.
- **Exceptions**: Only use `null=True` on a string field when `NULL` must be distinguishable from `""` (e.g. a `unique=True` field where multiple rows need "no value"). Document the reason in a comment.
- **Non-string fields**: `null=True` is fine and expected for optional non-string fields (dates, numbers, foreign keys), paired with `blank=True` when the field is optional in forms.

```python
# Good
description = models.CharField(_("Description"), max_length=254, blank=True)

# Bad - creates two empty states ("" and None)
description = models.CharField(_("Description"), max_length=254, blank=True, null=True)
```

## Linting (Ruff)
All generated Python code must comply with the project's ruff configuration (`pyproject.toml`):
- **Pyflakes (`F`)**: No unused imports, undefined names, or other pyflakes violations. Note: unused imports in `__init__.py` files are allowed (`F401` is ignored there).
- **Pycodestyle (`E`, `W`)**: Follow pycodestyle error and warning rules (consistent with PEP 8).
- **McCabe complexity (`C90`)**: Keep function complexity at or below `max-complexity = 10`.
- **Isort (`I`)**: Imports must be sorted according to isort rules; combine `as`-imports (`combine-as-imports = true`) and do not order by type (`order-by-type = false`).
- **Migrations excluded**: Ruff rules do not apply to migration files — avoid modifying generated migration code to satisfy linting.
- **Verification**: After generating or modifying Python code, mentally verify it would pass `ruff check` and `ruff format --check` with the project settings.

## Linting Templates (djLint)
All generated Django HTML templates must comply with the project's djLint configuration (`pyproject.toml`, `[tool.djlint]`, `profile = "django"`, `max_line_length = 120`, `max_attribute_length = 20`; `map-view` is excluded):
- **Required checks**: Templates must pass both `djlint .` (lint) and `djlint --check .` (formatting); CI runs them.
- **Formatting**: Follow djLint's formatting, e.g. split long attributes onto separate lines and omit the trailing semicolon in a `style` attribute. After generating or modifying a template, mentally verify it would pass both checks.

## Documentation
- **Format**: Always use **Google-style** docstrings for all new functions, classes, and modules.
- **Structure**:
    - Include a concise summary line.
    - Include an `Args:` section (with types and descriptions).
    - Include a `Returns:` section (with type and description).
    - Include a `Raises:` section if the code explicitly raises an exception.

## Translations
- **Catalogs**: Finnish and Swedish translations live in `locale/fi/LC_MESSAGES/django.po` and `locale/sv/LC_MESSAGES/django.po`. Update them with `./scripts/makemessages.sh` and compile them with `./scripts/compilemessages.sh`.
- **AI translations**: Mark every entry whose `msgstr` was written by an AI with the translator comment `# AI translation - needs human review`, on the line directly above its `msgid`. A person reviews these entries later. `makemessages` keeps the comment.

```po
# AI translation - needs human review
msgid "Traffic sign plans and additional sign plans"
msgstr "Liikennemerkit ja lisäkilvet (suunnitelmat)"
```

## Agent Documentation Files
- **Location**: All AI agent-generated summary, implementation, and refactoring documentation files must be placed in the `agent_docs/` folder.
- **Examples**: Implementation summaries, refactoring reports, verification documents, improvement notes, etc.
- **Naming**: Use descriptive names with dates (e.g., `implementation_user_deactivation_2026-02-24.md`, `refactoring_complexity_reduction_2026-02-24.md`).
- **Purpose**: Keep project root clean and organize all agent-generated documentation in one location.
- **Exception**: User-facing documentation (README, installation guides, etc.) should remain in appropriate locations (`docs/`, project root, etc.).

## Example Reference
```python
def validate_and_score(value: int, limit: int) -> str:
    """
    Checks a value against a limit and returns a category string.

    Args:
        value (int): The score to be evaluated.
        limit (int): The threshold for passing.

    Returns:
        str: A string indicating the status ('invalid', 'fail', 'pass', or 'high-pass').
    """
    if value < 0:
        return "invalid"  # Return 1

    if value < limit:
        return "fail"     # Return 2

    if value > limit * 2:
        return "high-pass" # Return 3

    return "pass"          # Return 4
