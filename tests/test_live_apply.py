from types import SimpleNamespace
from unittest.mock import Mock

from blender_addon import events, live_apply
from conftest import isolated_addon_import


def test_project_mismatch_aborts_before_touching_the_model():
    scene = SimpleNamespace(blockblend_target_project_id="bound")
    model = Mock()
    assert not live_apply.apply_incremental_inplace(scene, model, model, {"project_id": "other"})
    assert scene.blockblend_conflict_code == "project_mismatch"
    assert "other" in scene.blockblend_last_error
    assert not model.mock_calls


def test_geometry_comparison_ignores_visibility_and_unset_uv():
    current = {"origin": [1, 2, 3], "visibility": True, "uv": {"north": {}}}
    assert live_apply._same_geometry(current, {"origin": [1.000001, 2, 3],
                                               "visibility": False, "uv": None})
    assert not live_apply._same_geometry(current, {"origin": [1, 2.25, 3]})
    assert not live_apply._same_geometry(current, {"uv": {"south": {}}})


def test_model_and_texture_events_are_applied_in_revision_order(monkeypatch):
    receiver = Mock()
    monkeypatch.setattr(live_apply, "apply_incremental_inplace", receiver.model)
    monkeypatch.setattr(live_apply, "apply_textures_inplace", receiver.textures)
    with isolated_addon_import(Mock(), "blender_addon.watcher") as modules:
        watcher = modules["watcher"]
        monkeypatch.setattr(watcher, "_serialize", lambda scene: None)
        monkeypatch.setattr(watcher, "note_model_applied", lambda scene, before: None)
        scene = SimpleNamespace(blockblend_target_project_id="p", blockblend_last_revision=0)
        arm, data = object(), object()
        events.apply_changes(scene, arm, {"changes": [
            ("model_changed", {"project_id": "p", "revision": 1, "payload": {"deleted": ["one"]}}),
            ("texture_changed", {"project_id": "p", "revision": 2, "textures": [{"name": "paint"}]}),
            ("model_changed", {"project_id": "p", "revision": 3, "payload": {"deleted": ["two"]}}),
        ]}, data)
    assert [entry[0] for entry in receiver.mock_calls] == ["model", "textures", "model"]
    assert scene.blockblend_last_revision == 3
