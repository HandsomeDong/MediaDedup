from __future__ import annotations

import tkinter
from datetime import timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from mediadedup.models import InventoryItem, MediaType
from mediadedup.platform import normalize_path
from mediadedup.ui.comparison import load_comparison_image
from mediadedup.ui.tk_main_window import (MainWindow, TaskPage, format_local_timestamp,
                                          folder_pair_key, format_size,
                                          group_matches_by_folder, listbox_hit_index,
                                          project_state_text, reveal_in_folder_command)


def test_tk_ui_module_loads_in_current_environment() -> None:
    interpreter = tkinter.Tcl()
    assert float(interpreter.eval("info patchlevel").rsplit(".", 1)[0]) >= 8.6
    assert MainWindow is not None and TaskPage is not None
    assert format_size(1024 * 1024) == "1.0 MiB"
    assert project_state_text("scanning") == "扫描中"
    assert project_state_text("paused") == "已暂停"
    assert format_local_timestamp("2026-08-04 15:54:14", timezone(timedelta(hours=8))) == "2026-08-04 23:54:14"


def test_comparison_image_loader_applies_exif_orientation(tmp_path: Path) -> None:
    from PIL import Image

    path = tmp_path / "oriented.jpg"
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (80, 40), "#52739a").save(path, exif=exif)

    image = load_comparison_image(path)

    assert image.size == (40, 80)


def test_similarity_commit_refreshes_existing_dashboard_method() -> None:
    window = MainWindow.__new__(MainWindow)
    value = SimpleNamespace(current=80.0)
    value.get = lambda: value.current
    value.set = lambda new_value: setattr(value, "current", new_value)
    saved: list[bool] = []
    window.similarity_percent = value
    window.config = SimpleNamespace(
        matching=SimpleNamespace(display_similarity_threshold=0.55),
        save=lambda: saved.append(True),
    )
    window.results = object()
    refreshed: list[str] = []
    window.refresh_results = lambda: refreshed.append("results")
    window.refresh_incremental_matches = lambda: refreshed.append("incremental")
    window._refresh_dashboard_counts = lambda: refreshed.append("dashboard")
    assert window._commit_similarity_threshold()
    assert window.config.matching.display_similarity_threshold == 0.8
    assert saved == [True]
    assert refreshed == ["results", "incremental", "dashboard"]


def test_navigation_hit_test_rejects_blank_space() -> None:
    class FakeListbox:
        boxes = [(2, 2, 68, 20), (2, 22, 68, 20), (2, 42, 68, 20)]

        def size(self):
            return len(self.boxes)

        def bbox(self, index):
            return self.boxes[index]

    navigation = FakeListbox()
    assert listbox_hit_index(navigation, 20, 48) == 2
    assert listbox_hit_index(navigation, 90, 48) is None
    assert listbox_hit_index(navigation, 20, 100) is None


def test_blank_navigation_click_does_not_change_page() -> None:
    class FakeNav:
        def size(self): return 1
        def bbox(self, _index): return (2, 2, 50, 20)
        def selection_clear(self, *_args): raise AssertionError("blank click changed selection")
        def selection_set(self, *_args): raise AssertionError("blank click changed selection")
        def activate(self, *_args): raise AssertionError("blank click changed selection")

    window = MainWindow.__new__(MainWindow)
    window.nav = FakeNav()
    window._show = lambda _index: (_ for _ in ()).throw(AssertionError("blank click changed page"))
    assert window._nav_click(SimpleNamespace(x=80, y=100)) == "break"


def test_reveal_error_file_command_selects_existing_file(tmp_path) -> None:
    media = tmp_path / "中文 文件.jpg"
    media.write_bytes(b"test")
    command, selected = reveal_in_folder_command(media, "win32")
    assert selected is True
    assert command == ["explorer", "/select,", str(media)]


def test_reveal_error_file_command_falls_back_to_existing_parent(tmp_path) -> None:
    missing = tmp_path / "missing" / "gone.jpg"
    command, selected = reveal_in_folder_command(missing, "win32")
    assert selected is False
    assert command == ["explorer", str(tmp_path)]


def test_folder_pair_grouping_is_direction_independent_but_case_sensitive() -> None:
    first = {"left_path": r"E:\A\B\C.jpg", "right_path": r"E:\a\b\c.jpg"}
    second = {"left_path": r"E:\A\B\D.jpg", "right_path": r"E:\a\b\d.jpg"}
    reversed_pair = {"left_path": r"E:\a\b\e.jpg", "right_path": r"E:\A\B\E.jpg"}
    different_case = {"left_path": r"E:\A\b\F.jpg", "right_path": r"E:\a\b\f.jpg"}
    groups = group_matches_by_folder([first, second, reversed_pair, different_case])
    assert len(groups) == 2
    assert len(groups[folder_pair_key(first["left_path"], first["right_path"])]) == 3
    assert folder_pair_key(first["left_path"], first["right_path"]) != folder_pair_key(
        different_case["left_path"], different_case["right_path"])


def test_selecting_group_does_not_force_it_open() -> None:
    class FakeTree:
        def selection(self): return ("group:0",)
        def item(self, _item, option=None, **kwargs):
            assert "open" not in kwargs
            if option == "values": return ("", "", "", "", "A目录", "B目录", "")
            return None
        def get_children(self, _item): return ("match:1", "match:2")

    class FakeWidget:
        def configure(self, **_kwargs): pass

    class FakeVar:
        def set(self, value): self.value = value

    window = MainWindow.__new__(MainWindow)
    window.results = FakeTree()
    window.preview_request_id = 0
    window.preview_photos = []
    window.preview_a = FakeWidget(); window.preview_b = FakeWidget()
    window.preview_caption_a = FakeWidget(); window.preview_caption_b = FakeWidget()
    window.match_detail_var = FakeVar()
    window._result_selected()
    assert "2 条重复记录" in window.match_detail_var.value


def test_double_click_group_toggles_once_and_stops_default_handler() -> None:
    class FakeTree:
        opened = True
        selected = None
        focused = None
        def identify_row(self, _y): return "group:0"
        def item(self, _item, option=None, **kwargs):
            if "open" in kwargs: self.opened = kwargs["open"]
            if option == "open": return self.opened
            return None
        def selection_set(self, item): self.selected = item
        def focus(self, item): self.focused = item

    window = MainWindow.__new__(MainWindow)
    window.results = FakeTree()
    result = window._toggle_result_group(SimpleNamespace(y=20))
    assert result == "break"
    assert window.results.opened is False
    assert window.results.selected == "group:0" and window.results.focused == "group:0"


def test_double_click_match_opens_clear_preview() -> None:
    class FakeTree:
        selected = None
        focused = None
        def identify_row(self, _y): return "match:42"
        def selection_set(self, item): self.selected = item
        def focus(self, item): self.focused = item

    window = MainWindow.__new__(MainWindow)
    window.results = FakeTree()
    calls = []
    window.load_preview = lambda blurred: calls.append(blurred)
    result = window._toggle_result_group(SimpleNamespace(y=20))
    assert result == "break"
    assert window.results.selected == "match:42" and window.results.focused == "match:42"
    assert calls == [False]


def test_batch_selection_expands_groups_and_deduplicates_matches() -> None:
    class FakeTree:
        def selection(self): return ("group:0", "match:2", "group:1")
        def get_children(self, item):
            return {"group:0": ("match:1", "match:2"),
                    "group:1": ("match:2", "match:3")}.get(item, ())

    window = MainWindow.__new__(MainWindow)
    window.results = FakeTree()
    assert window._selected_match_ids_for_batch() == [1, 2, 3]


def test_dashboard_displays_pending_and_failed_separately(database, tmp_path: Path) -> None:
    root = database.upsert_root(tmp_path, normalize_path(tmp_path), "volume")
    ids = []
    for index, status in enumerate(("featured", "pending", "error")):
        path = tmp_path / f"状态-{index}.jpg"; path.write_bytes(b"x")
        item = InventoryItem(path, normalize_path(path), ".jpg", MediaType.IMAGE,
                             1, index + 1, index + 1, "volume", str(index))
        media_id = database.upsert_media(root, item)[0]; ids.append(media_id)
        with database.transaction() as con:
            con.execute("UPDATE media_item SET scan_status=? WHERE id=?", (status, media_id))

    class FakeVar:
        def set(self, value): self.value = value

    window = MainWindow.__new__(MainWindow)
    window.database = database
    window.dashboard_var = FakeVar()
    window._refresh_dashboard_counts()
    assert "待处理：1" in window.dashboard_var.value
    assert "失败：1" in window.dashboard_var.value
    assert "待处理或失败" not in window.dashboard_var.value
