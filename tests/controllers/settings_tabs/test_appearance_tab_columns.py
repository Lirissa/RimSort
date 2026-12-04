"""Regression tests for the Active Columns slot identifiers.

The slot comboboxes translate their display labels, so the saved
settings must carry the stable identifier from item data; loading must
resolve the identifier (and, for settings saved by older versions, the
plain label, or the name of a column that was split or joined since)
regardless of the UI language.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QComboBox

COLUMN_CHOICES: tuple[str, ...] = (
    "Default",
    "Category",
    "Mod/Game Version",
    "Author",
    "Modified Time",
    "Workshop Updated",
    "Folder Size",
    "PackageId",
    "None",
)


def _slot_boxes(dialog: Any) -> list[QComboBox]:
    return list(dialog.active_columns_comboboxes)


def _translate_slot_labels(dialog: Any) -> None:
    """Stand in for a translated run: every label differs, the item data
    keeps the identifier."""
    for box in _slot_boxes(dialog):
        for index in range(box.count()):
            box.setItemText(index, f"译{index}")


class TestActiveColumnsIdentifiers:
    def test_save_stores_identifiers_not_labels(self, profile_block: Any) -> None:
        controller, dialog, settings = profile_block
        boxes = _slot_boxes(dialog)
        _translate_slot_labels(dialog)
        for box, identifier in zip(
            boxes,
            ("Default", "Category", "Default", "None", "None", "None"),
            strict=True,
        ):
            box.setCurrentIndex(box.findData(identifier))
        controller._update_model_from_view()

        assert settings.active_columns == [
            "Default",
            "Category",
            "Default",
            "None",
            "None",
            "None",
        ]

    def test_load_selects_by_identifier(self, profile_block: Any) -> None:
        controller, dialog, settings = profile_block
        _translate_slot_labels(dialog)
        settings.active_columns = [
            "Category",
            "Default",
            "None",
            "None",
            "None",
            "None",
        ]
        controller._update_view_from_model()

        assert [box.currentData() for box in _slot_boxes(dialog)] == [
            "Category",
            "Default",
            "None",
            "None",
            "None",
            "None",
        ]

    def test_load_falls_back_to_label_match(self, profile_block: Any) -> None:
        # Settings an older version wrote may carry the label itself; the text lookup resolves it
        controller, dialog, settings = profile_block
        boxes = _slot_boxes(dialog)
        for box in boxes:
            box.setItemText(box.findData("None"), "无")
        settings.active_columns = ["无", "无", "无", "无", "无", "无"]
        controller._update_view_from_model()

        assert all(box.currentData() == "None" for box in boxes)

    def test_every_slot_offers_every_column(self, profile_block: Any) -> None:
        _controller, dialog, _settings = profile_block

        for box in _slot_boxes(dialog):
            assert tuple(box.itemData(i) for i in range(box.count())) == COLUMN_CHOICES

    def test_the_alerts_column_keeps_its_identifier_under_its_new_name(
        self, profile_block: Any
    ) -> None:
        controller, dialog, _settings = profile_block
        box = _slot_boxes(dialog)[0]
        box.setCurrentIndex(box.findData("Default"))

        assert box.itemText(box.currentIndex()) == "Alerts"
        controller._update_model_from_view()
        assert box.currentData() == "Default"

    def test_load_lands_an_old_column_name_on_its_column(
        self, profile_block: Any
    ) -> None:
        # An earlier build saved two things in one time column; it lands on the first of them
        controller, dialog, settings = profile_block
        settings.active_columns = [
            "Modified Time/Workshop Updated",
            "None",
            "None",
            "None",
            "None",
            "None",
        ]

        controller._update_view_from_model()

        assert [box.currentData() for box in _slot_boxes(dialog)] == [
            "Modified Time",
            "None",
            "None",
            "None",
            "None",
            "None",
        ]

    def test_load_lands_the_two_version_columns_on_the_one_column(
        self, profile_block: Any
    ) -> None:
        """A build under review split the version column in two; settings
        saved under it name columns the table no longer has, and both land
        on the one column they came from."""
        controller, dialog, settings = profile_block
        settings.active_columns = [
            "Version",
            "Game Version",
            "None",
            "None",
            "None",
            "None",
        ]

        controller._update_view_from_model()

        assert [box.currentData() for box in _slot_boxes(dialog)] == [
            "Mod/Game Version",
            "Mod/Game Version",
            "None",
            "None",
            "None",
            "None",
        ]
