"""Guards the transaction-ownership rule (see ``app/services/__init__.py``).

Services own commit/rollback. Repositories, API routes and dependencies must not
call them. Source files are scanned with ``ast``, so comments and docstrings that
merely mention ``commit`` do not trigger a failure.
"""

import ast
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1] / "app"
FORBIDDEN_CALLS = {"commit", "rollback"}

NON_SERVICE_FILES = sorted(
    [
        *(APP_DIR / "api").rglob("*.py"),
        *(APP_DIR / "repositories").rglob("*.py"),
        APP_DIR / "core" / "dependencies.py",
        APP_DIR / "core" / "errors.py",
    ]
)


def transaction_calls(path: Path, function: str | None = None) -> list[str]:
    """commit()/rollback() calls in a file, or only inside the named function."""
    tree: ast.AST = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    if function is not None:
        (tree,) = (
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == function
        )
    return [
        f"{path.name}:{node.lineno} .{node.func.attr}()"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in FORBIDDEN_CALLS
    ]


def test_scan_covers_the_expected_layers() -> None:
    names = {path.name for path in NON_SERVICE_FILES}

    assert {
        "router.py",
        "health.py",
        "auth.py",  # api/v1/auth.py (the registration route)
        "user.py",  # repositories/user.py
        "dependencies.py",
        "errors.py",
    } <= names


@pytest.mark.parametrize("path", NON_SERVICE_FILES, ids=lambda p: p.name)
def test_non_service_code_never_commits_or_rolls_back(path: Path) -> None:
    assert transaction_calls(path) == []


def test_auth_service_owns_commit_and_rollback() -> None:
    calls = transaction_calls(APP_DIR / "services" / "auth.py")

    assert any(".commit()" in call for call in calls)
    assert any(".rollback()" in call for call in calls)


def test_register_user_owns_commit_and_rollback() -> None:
    calls = transaction_calls(APP_DIR / "services" / "auth.py", "register_user")

    assert any(".commit()" in call for call in calls)
    assert any(".rollback()" in call for call in calls)


def test_update_profile_service_owns_commit_and_rollback() -> None:
    calls = transaction_calls(APP_DIR / "services" / "user.py", "update_profile")

    assert any(".commit()" in call for call in calls)
    assert any(".rollback()" in call for call in calls)


@pytest.mark.parametrize("function", ["follow_source", "unfollow_source"])
def test_subscription_write_services_own_commit_and_rollback(function: str) -> None:
    calls = transaction_calls(APP_DIR / "services" / "subscription.py", function)

    assert any(".commit()" in call for call in calls)
    assert any(".rollback()" in call for call in calls)


def test_followed_source_listing_is_read_only() -> None:
    service = APP_DIR / "services" / "subscription.py"

    assert transaction_calls(service, "list_followed") == []


@pytest.mark.parametrize("function", ["list_catalog", "get_catalog_source"])
def test_source_catalog_service_is_read_only(function: str) -> None:
    """Catalog reads never commit or roll back (there is nothing to write)."""
    service = APP_DIR / "services" / "source.py"

    assert transaction_calls(service, function) == []


def test_authenticate_user_is_read_only() -> None:
    """Login never commits or rolls back (it does not write anything)."""
    service = APP_DIR / "services" / "auth.py"

    assert transaction_calls(service, "authenticate_user") == []


def test_content_discovery_layers_are_scanned() -> None:
    scanned = {path.relative_to(APP_DIR).as_posix() for path in NON_SERVICE_FILES}

    assert {
        "api/v1/categories.py",
        "api/v1/preferences.py",
        "api/v1/articles.py",
        "api/v1/feed.py",
        "repositories/category.py",
        "repositories/user_preference.py",
        "repositories/article_read.py",
    } <= scanned


def test_replace_preferences_owns_commit_and_rollback() -> None:
    calls = transaction_calls(
        APP_DIR / "services" / "preference.py", "replace_preferences"
    )

    assert any(".commit()" in call for call in calls)
    assert any(".rollback()" in call for call in calls)


def test_get_preferences_is_read_only() -> None:
    service = APP_DIR / "services" / "preference.py"

    assert transaction_calls(service, "get_preferences") == []


@pytest.mark.parametrize("service", ["category.py", "article.py"])
def test_category_and_article_services_are_read_only(service: str) -> None:
    """Browsing, details, the feed and the catalog never commit or roll back."""
    assert transaction_calls(APP_DIR / "services" / service) == []


def test_the_article_read_repository_cannot_write() -> None:
    """Reads stay apart from ingestion writes: no insert/update/delete/add/flush."""
    path = APP_DIR / "repositories" / "article_read.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    writers = {"insert", "update", "delete", "add", "add_all", "flush", "merge"}

    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    called = {
        node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute | ast.Name)
    }

    assert not imported & writers
    assert not called & writers


def test_interaction_layers_are_scanned() -> None:
    scanned = {path.relative_to(APP_DIR).as_posix() for path in NON_SERVICE_FILES}

    assert {
        "api/v1/bookmarks.py",
        "api/v1/reading.py",
        "api/v1/feedback.py",
        "repositories/bookmark.py",
        "repositories/reading_history.py",
        "repositories/feedback.py",
    } <= scanned


INTERACTION_WRITES = [
    ("bookmark.py", "add_bookmark"),
    ("bookmark.py", "remove_bookmark"),
    ("reading.py", "record_open"),
    ("reading.py", "mark_read"),
    ("reading.py", "mark_unread"),
    ("feedback.py", "set_feedback"),
    ("feedback.py", "remove_feedback"),
]


@pytest.mark.parametrize(("service", "function"), INTERACTION_WRITES)
def test_interaction_write_services_own_commit_and_rollback(
    service: str, function: str
) -> None:
    calls = transaction_calls(APP_DIR / "services" / service, function)

    assert any(".commit()" in call for call in calls)
    assert any(".rollback()" in call for call in calls)


@pytest.mark.parametrize(
    ("service", "function"),
    [
        ("bookmark.py", "list_bookmarks"),
        ("reading.py", "list_history"),
        ("feedback.py", "list_feedback"),
    ],
)
def test_interaction_listings_are_read_only(service: str, function: str) -> None:
    assert transaction_calls(APP_DIR / "services" / service, function) == []


def test_function_scoped_detector_ignores_other_functions(tmp_path: Path) -> None:
    sample = tmp_path / "mixed.py"
    sample.write_text(
        "def writes(db):\n    db.commit()\n\ndef reads(db):\n    return db.scalar(1)\n",
        encoding="utf-8",
    )

    assert transaction_calls(sample, "reads") == []
    assert len(transaction_calls(sample, "writes")) == 1


def test_detector_finds_commit_and_rollback_calls(tmp_path: Path) -> None:
    sample = tmp_path / "bad.py"
    sample.write_text(
        "def f(db):\n    db.commit()\n    db.rollback()\n    # db.commit()\n",
        encoding="utf-8",
    )

    assert len(transaction_calls(sample)) == 2


def test_recommendation_service_is_read_only() -> None:
    """Ranking reads the user's signals and candidates; it never writes."""
    assert transaction_calls(APP_DIR / "services" / "recommendation.py") == []
