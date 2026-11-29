from alice.tools.tools import CreateFolderTool
from alice.planner.legacy_planner import TaskPlanner


class _PermissiveAccess:
    def __init__(self, config):
        self.config = config

    def permission_enabled(self, permission):
        return permission == "create_folder"

    def validate_path(self, path):
        return True, ""


def test_create_folder_tool_builds_complete_nested_tree(tmp_path, monkeypatch):
    from types import SimpleNamespace

    config = SimpleNamespace()
    monkeypatch.setattr("alice.core.config.Config.load", staticmethod(lambda: config))
    monkeypatch.setattr("alice.tools.tools.ComputerAccessManager", _PermissiveAccess)

    root = tmp_path / "ALICE-Tree"
    result = CreateFolderTool().execute(
        path=str(root),
        folders=["src", "src/components", "src/utils", "assets", "docs"],
    )

    assert result["status"] == "success"
    assert result["verification"]["all_folders_exist"] is True
    expected = [
        root, root / "src", root / "src" / "components",
        root / "src" / "utils", root / "assets", root / "docs",
    ]
    assert all(folder.is_dir() for folder in expected)
    assert result["verification"]["folder_count"] == len(expected)


def test_create_folder_tool_rejects_paths_that_escape_root(tmp_path, monkeypatch):
    from types import SimpleNamespace

    config = SimpleNamespace()
    monkeypatch.setattr("alice.core.config.Config.load", staticmethod(lambda: config))
    monkeypatch.setattr("alice.tools.tools.ComputerAccessManager", _PermissiveAccess)

    root = tmp_path / "ALICE-Tree"
    result = CreateFolderTool().execute(path=str(root), folders=["src", "../outside"])

    assert result["status"] == "error"
    assert not root.exists()
    assert not (tmp_path / "outside").exists()


def test_legacy_planner_batches_nested_folder_relationships():
    planner = TaskPlanner(tool_registry=None)
    steps = planner.plan(
        "Create a folder named Project on my Desktop with subfolders src and docs inside it, "
        "and subfolders components and utils inside src."
    )

    assert len(steps) == 1
    assert steps[0].tool_name == "create_folder"
    assert set(steps[0].parameters["folders"]) == {
        "src", "docs", "src/components", "src/utils"
    }


def test_legacy_planner_parses_indented_folder_tree():
    planner = TaskPlanner(tool_registry=None)
    steps = planner.plan(
        "Create a folder named Project on my Desktop with this structure:\n"
        "src/\n"
        "  components/\n"
        "  utils/\n"
        "assets/\n"
        "docs/\n"
    )

    assert len(steps) == 1
    assert set(steps[0].parameters["folders"]) == {
        "src", "src/components", "src/utils", "assets", "docs"
    }
