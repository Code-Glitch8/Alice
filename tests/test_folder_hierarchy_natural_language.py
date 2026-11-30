"""Regression tests for natural-language folder hierarchy planning."""

from alice.planner.folder_hierarchy import normalize_folder_hierarchy_intent
from alice.planner.planner import TaskPlanner


class _NeverCallModel:
    """Sentinel adapter: explicit folder trees must bypass LLM planning."""

    def __call__(self, *_args, **_kwargs):
        raise AssertionError("AI planner must not handle explicit folder trees")


def test_three_named_sibling_folders_are_preserved_before_ai_planning(
    monkeypatch, tmp_path
):
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    monkeypatch.setattr(
        "alice.core.config.get_windows_known_folder",
        lambda _name: desktop,
    )

    planner = TaskPlanner(
        tool_registry={},
        model_adapter=_NeverCallModel(),
        use_ai_planning=True,
    )
    steps = planner.plan(
        "Create a folder named LS Project and inside of it there should be "
        "three folders: main, document, and resources."
    )

    assert len(steps) == 1
    assert steps[0].tool_name == "create_folder"
    assert steps[0].parameters["path"] == str(desktop / "LS Project")
    assert steps[0].parameters["folders"] == [
        "main",
        "document",
        "resources",
    ]
    assert planner.get_last_planner_used() == "deterministic-folder-hierarchy"


def test_folder_tree_location_is_preserved_for_documents(
    monkeypatch, tmp_path
):
    documents = tmp_path / "Documents"
    documents.mkdir()
    monkeypatch.setattr(
        "alice.core.config.get_windows_known_folder",
        lambda name: documents if name == "Documents" else None,
    )

    planner = TaskPlanner(use_ai_planning=False)
    steps = planner.plan(
        "Make a folder called Notes in my Documents and inside of it "
        "there should be two folders: school and personal."
    )

    assert steps[0].tool_name == "create_folder"
    assert steps[0].parameters["path"] == str(documents / "Notes")
    assert steps[0].parameters["folders"] == ["school", "personal"]
    assert "Notes in my Documents" not in steps[0].parameters["path"]


def test_declared_folder_count_mismatch_is_not_normalized():
    normalized = normalize_folder_hierarchy_intent(
        "Create a folder named Project and inside it there should be "
        "three folders: main and resources."
    )

    assert normalized is None


def test_explicitly_named_root_parent_builds_the_requested_desktop_tree(
    monkeypatch, tmp_path
):
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    monkeypatch.setattr(
        "alice.core.config.get_windows_known_folder",
        lambda _name: desktop,
    )

    planner = TaskPlanner(
        tool_registry={},
        model_adapter=_NeverCallModel(),
        use_ai_planning=True,
    )
    steps = planner.plan(
        "Create a folder named test on my desktop inside of the folder test "
        "there should be three folders: main, resources, and documents."
    )

    assert len(steps) == 1
    assert steps[0].tool_name == "create_folder"
    assert steps[0].parameters["path"] == str(desktop / "test")
    assert steps[0].parameters["folders"] == ["main", "resources", "documents"]
    assert planner.get_last_planner_used() == "deterministic-folder-hierarchy"


def test_named_parent_must_match_the_requested_root_folder():
    normalized = normalize_folder_hierarchy_intent(
        "Create a folder named test on my desktop inside of the folder other "
        "there should be three folders: main, resources, and documents."
    )

    assert normalized is None
