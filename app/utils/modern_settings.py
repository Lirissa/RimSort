"""The choices the Modern UI's settings offer: the label a combobox shows
and the identifier it saves."""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP

# (label, identifier): each label is marked for the translators and translated by the dialog
ROW_STYLES: tuple[tuple[str, str], ...] = (
    (str(QT_TRANSLATE_NOOP("SettingsDialog", "Plain")), "plain"),
    (str(QT_TRANSLATE_NOOP("SettingsDialog", "Striped")), "striped"),
)

CATEGORY_STYLES: tuple[tuple[str, str], ...] = (
    (str(QT_TRANSLATE_NOOP("SettingsDialog", "Solid")), "solid"),
    (str(QT_TRANSLATE_NOOP("SettingsDialog", "Neon")), "neon"),
)

CATEGORY_ALIGNS: tuple[tuple[str, str], ...] = (
    (str(QT_TRANSLATE_NOOP("SettingsDialog", "Left")), "left"),
    (str(QT_TRANSLATE_NOOP("SettingsDialog", "Center")), "center"),
    (str(QT_TRANSLATE_NOOP("SettingsDialog", "Right")), "right"),
)

ACTIVE_MOD_STYLES: tuple[tuple[str, str], ...] = (
    (str(QT_TRANSLATE_NOOP("SettingsDialog", "Default")), "default"),
    (str(QT_TRANSLATE_NOOP("SettingsDialog", "Double Gradient")), "double_gradient"),
)

PANEL_WIDTHS: tuple[tuple[str, str], ...] = (
    (str(QT_TRANSLATE_NOOP("SettingsDialog", "Fixed")), "fixed"),
    (
        str(QT_TRANSLATE_NOOP("SettingsDialog", "Horizontal Scrollbar")),
        "horizontal_scrollbar",
    ),
    (str(QT_TRANSLATE_NOOP("SettingsDialog", "Both")), "both"),
)

COLUMN_SIZES: tuple[tuple[str, str], ...] = (
    (str(QT_TRANSLATE_NOOP("SettingsDialog", "Manual")), "manual"),
    (str(QT_TRANSLATE_NOOP("SettingsDialog", "Automatic")), "automatic"),
)
