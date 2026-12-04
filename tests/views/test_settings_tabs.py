"""Tests for the settings dialog's Accessibility and Appearance tabs.

Accessibility is a tab of its own, holding the font, the color vision,
the animation setting, the alert sounds and the language in its
sections; no tab is named Sounds or Language. Appearance keeps the
profile, the theme and the windows. The new settings carry a tooltip
that says what they do, the font size has no reset button of its own,
and the profile block has no Confirm button: OK saves every tab
together.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PySide6.QtWidgets import QLabel, QPushButton, QWidget
from pytestqt.qtbot import QtBot

from app.utils import sounds
from app.utils.app_info import AppInfo
from app.utils.sounds import WINDOWS_DEFAULT
from app.views.settings_dialog import SettingsDialog
from tests.settings_dialog_steps import select_by_identifier
from tests.views.translated_run import Dictionary

RESOURCES = Path(__file__).resolve().parents[2]

ACCESSIBILITY_HOLDS: tuple[str, ...] = (
    "font_family_combobox",
    "font_size_spinbox",
    "color_vision_combobox",
    "sorting_method_combobox",
    "colored_symbols_checkbox",
    "classic_color_visibility_checkbox",
    "disable_save_button_blinking_checkbox",
    "sound_set_combobox",
    "sound_volume_slider",
    "sound_volume_value_label",
    "sound_preview_button",
    "language_combobox",
)
# The tab's sections, in the order they are read
ACCESSIBILITY_SECTIONS: tuple[str, ...] = (
    "Font Settings",
    "Color Vision",
    "Animation Reductions",
    "Alert Sounds",
    "Language Setting",
)
APPEARANCE_HOLDS: tuple[str, ...] = (
    "profile_format_combobox",
    "enable_themes_checkbox",
    "themes_combobox",
    "main_launch_maximized_radio",
    "browser_custom_width_spinbox",
    "settings_custom_width_spinbox",
)
# Every setting this profile adds, each with a tooltip of its own
DESCRIBED: tuple[str, ...] = (
    "profile_format_combobox",
    "modern_row_style_combobox",
    "modern_category_style_combobox",
    "modern_category_align_combobox",
    "modern_active_style_combobox",
    "modern_panel_width_combobox",
    "modern_column_sizes_combobox",
    "font_family_combobox",
    "font_size_spinbox",
    "color_vision_combobox",
    "sorting_method_combobox",
    "colored_symbols_checkbox",
    "classic_color_visibility_checkbox",
    "disable_save_button_blinking_checkbox",
    "sound_set_combobox",
    "sound_volume_slider",
    "sound_preview_button",
    "language_combobox",
)


@pytest.fixture()
def dialog(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> SettingsDialog:
    monkeypatch.setattr(AppInfo(), "_theme_data_folder", RESOURCES / "themes")
    monkeypatch.setattr(AppInfo(), "_language_data_folder", RESOURCES / "locales")
    built = SettingsDialog()
    qtbot.addWidget(built)
    return built


def _tab_title(dialog: SettingsDialog, widget: QWidget) -> str:
    """The title of the tab the widget sits on."""
    parent = widget.parentWidget()
    while parent is not None and dialog.tab_widget.indexOf(parent) == -1:
        parent = parent.parentWidget()
    assert parent is not None
    return dialog.tab_widget.tabText(dialog.tab_widget.indexOf(parent))


def _is_inside(widget: QWidget, ancestor: QWidget) -> bool:
    parent = widget.parentWidget()
    while parent is not None:
        if parent is ancestor:
            return True
        parent = parent.parentWidget()
    return False


class TestTheTabs:
    def test_accessibility_holds_the_font_the_colors_the_sounds_and_the_language(
        self, dialog: SettingsDialog
    ) -> None:
        for name in ACCESSIBILITY_HOLDS:
            assert _tab_title(dialog, getattr(dialog, name)) == "Accessibility", name

    def test_no_tab_is_named_sounds_or_language(self, dialog: SettingsDialog) -> None:
        titles = [
            dialog.tab_widget.tabText(i) for i in range(dialog.tab_widget.count())
        ]
        assert "Sounds" not in titles
        assert "Language" not in titles

    def test_its_sections_run_font_color_vision_animation_sounds_language(
        self, dialog: SettingsDialog
    ) -> None:
        tab = dialog.font_family_combobox.parentWidget()
        while tab is not None and dialog.tab_widget.indexOf(tab) == -1:
            tab = tab.parentWidget()
        assert tab is not None
        page = tab.findChild(QWidget, "qt_scrollarea_viewport")
        assert page is not None
        headings = [label.text() for label in page.findChildren(QLabel)]
        at = [headings.index(section) for section in ACCESSIBILITY_SECTIONS]
        assert at == sorted(at)

    def test_appearance_keeps_the_profile_the_theme_and_the_windows(
        self, dialog: SettingsDialog
    ) -> None:
        for name in APPEARANCE_HOLDS:
            assert _tab_title(dialog, getattr(dialog, name)) == "Appearance", name

    def test_accessibility_follows_appearance(self, dialog: SettingsDialog) -> None:
        titles = [
            dialog.tab_widget.tabText(index)
            for index in range(dialog.tab_widget.count())
        ]
        at = titles.index("Appearance")
        assert titles[at + 1] == "Accessibility"


class TestTheTooltips:
    @pytest.mark.parametrize("name", DESCRIBED)
    def test_each_new_setting_says_what_it_does(
        self, dialog: SettingsDialog, name: str
    ) -> None:
        tooltip = getattr(dialog, name).toolTip()

        assert tooltip.strip() == tooltip and len(tooltip.split()) >= 4, tooltip

    def test_every_active_columns_slot_is_described(
        self, dialog: SettingsDialog
    ) -> None:
        for box in dialog.active_columns_comboboxes:
            assert box.toolTip()

    def test_the_category_file_field_is_described(self, dialog: SettingsDialog) -> None:
        assert dialog.categories_file_input.toolTip()

    def test_the_visibility_switch_says_what_it_shows(
        self, dialog: SettingsDialog
    ) -> None:
        tooltip = dialog.classic_color_visibility_checkbox.toolTip()

        assert "picked" in tooltip
        assert "hidden" in tooltip


class TestPanelCustomization:
    def test_the_section_stands_in_the_modern_group_with_its_two_settings(
        self, dialog: SettingsDialog
    ) -> None:
        select_by_identifier(dialog, "profile_format_combobox", "RimSort - Modern UI")
        group = dialog.modern_profile_group_box
        texts = {label.text() for label in group.findChildren(QLabel)}
        assert "Panel Customization" in texts
        assert "Panel Width" in texts
        assert "Column Sizes" in texts
        assert _is_inside(dialog.modern_panel_width_combobox, group)
        assert _is_inside(dialog.modern_column_sizes_combobox, group)

    def test_panel_width_offers_fixed_a_scrollbar_or_both(
        self, dialog: SettingsDialog
    ) -> None:
        box = dialog.modern_panel_width_combobox
        assert [box.itemText(index) for index in range(box.count())] == [
            "Fixed",
            "Horizontal Scrollbar",
            "Both",
        ]
        assert box.itemData(2) == "both"

    def test_column_sizes_offers_manual_or_automatic(
        self, dialog: SettingsDialog
    ) -> None:
        box = dialog.modern_column_sizes_combobox
        assert [box.itemText(index) for index in range(box.count())] == [
            "Manual",
            "Automatic",
        ]
        assert box.itemData(1) == "automatic"


# Every Modern UI choice box with the labels it offers, in order
MODERN_CHOICES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("modern_row_style_combobox", ("Plain", "Striped")),
    ("modern_category_style_combobox", ("Solid", "Neon")),
    ("modern_category_align_combobox", ("Left", "Center", "Right")),
    ("modern_active_style_combobox", ("Default", "Double Gradient")),
    ("modern_panel_width_combobox", ("Fixed", "Horizontal Scrollbar", "Both")),
    ("modern_column_sizes_combobox", ("Manual", "Automatic")),
)


class TestTheLabelsReachTheTranslators:
    @pytest.mark.parametrize(("name", "labels"), MODERN_CHOICES)
    def test_a_choice_is_shown_in_the_user_s_language(
        self,
        qtbot: QtBot,
        monkeypatch: pytest.MonkeyPatch,
        dictionary: Dictionary,
        name: str,
        labels: tuple[str, ...],
    ) -> None:
        """In a translated run a choice shows its label translated, and
        saves its identifier."""
        monkeypatch.setattr(AppInfo(), "_theme_data_folder", RESOURCES / "themes")
        monkeypatch.setattr(AppInfo(), "_language_data_folder", RESOURCES / "locales")
        built = SettingsDialog()
        qtbot.addWidget(built)
        box = getattr(built, name)

        assert [box.itemText(index) for index in range(box.count())] == [
            f"‹{label}›" for label in labels
        ]

    def test_every_choice_s_label_is_filed_for_the_translators(self) -> None:
        """The extractor files a label only where it is marked for
        translation; built inside the dialog, a label never reached the
        locale files and stayed English in every language."""
        catalog = (RESOURCES / "locales" / "en_US.ts").read_text(encoding="utf-8")
        for _name, labels in MODERN_CHOICES:
            for label in labels:
                assert f"<source>{label}</source>" in catalog, label


class TestWhatWasTakenOut:
    def test_the_font_size_has_no_reset_button_of_its_own(
        self, dialog: SettingsDialog
    ) -> None:
        # Reset to Defaults, the dialog's own button, stays
        assert "Reset" not in [
            button.text() for button in dialog.findChildren(QPushButton)
        ]

    def test_the_profile_block_has_no_confirm_button(
        self, dialog: SettingsDialog
    ) -> None:
        assert "Confirm" not in [
            button.text() for button in dialog.findChildren(QPushButton)
        ]

    def test_nothing_is_shown_as_the_classic_profile_under_modern(
        self, dialog: SettingsDialog
    ) -> None:
        select_by_identifier(dialog, "profile_format_combobox", "RimSort - Modern UI")
        texts = {label.text() for label in dialog.findChildren(QLabel)}
        assert not any("classic" in text.casefold() for text in texts)


@pytest.fixture()
def playable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Qt's sound player stands in, and the system has no alert sound."""
    monkeypatch.setattr(sounds, "_EFFECT_CLASS", MagicMock())
    monkeypatch.setattr(sounds, "_EFFECT_CLASS_MISSING", False)
    monkeypatch.setattr(sounds, "system_alert_available", lambda: False)


class TestThePreviewButton:
    def test_the_preview_plays_the_chosen_set_at_the_chosen_volume(
        self, dialog: SettingsDialog, playable: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        played: list[tuple[str, int]] = []

        def _play(set_id: str, volume: int, *_rest: object) -> bool:
            played.append((set_id, volume))
            return True

        monkeypatch.setattr(dialog._sound_preview, "play", _play)
        select_by_identifier(dialog, "sound_set_combobox", "loud")
        dialog.sound_volume_slider.setValue(40)

        dialog.sound_preview_button.click()

        assert played == [("loud", 40)]

    def test_a_rimsort_set_can_always_be_previewed(
        self, dialog: SettingsDialog, playable: None
    ) -> None:
        for identifier in ("soft", "standard", "loud"):
            select_by_identifier(dialog, "sound_set_combobox", identifier)
            assert dialog.sound_preview_button.isEnabled(), identifier

    def test_the_system_default_previews_only_where_the_system_has_a_sound(
        self, dialog: SettingsDialog, playable: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        select_by_identifier(dialog, "sound_set_combobox", "soft")
        select_by_identifier(dialog, "sound_set_combobox", WINDOWS_DEFAULT)
        assert not dialog.sound_preview_button.isEnabled()

        monkeypatch.setattr(sounds, "system_alert_available", lambda: True)
        select_by_identifier(dialog, "sound_set_combobox", "soft")
        select_by_identifier(dialog, "sound_set_combobox", WINDOWS_DEFAULT)

        assert dialog.sound_preview_button.isEnabled()
        assert not dialog.sound_volume_slider.isEnabled()
