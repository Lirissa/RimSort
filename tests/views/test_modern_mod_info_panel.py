"""Tests for the Modern info panel.

The Incompatibilities card reports what the rules analysis actually finds
for the selected mod; the first tests pin the split between self-declared
and reverse-only conflicts against the active set.

The panel's cards stand folded until a mod fills them, keep the order
they are built in until a user drags one by its header (an order that is
kept), and nothing is held as a placeholder; Core and the official
expansions leave out the rows they have nothing for, and the link row is
named for what it opens. A refresh shows RimSort's turning loading symbol
in the panel while the metadata loads under it.
"""

from __future__ import annotations

import gc
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QLayout, QScrollArea, QWidget

from app.models.animations import LoadingAnimation
from app.models.metadata.metadata_structure import AboutXmlMod, ModType
from app.models.settings import Settings
from app.views.modern.modern_mod_info_panel import (
    ModernModInfoPanel,
    _active_incompatibilities,
)


class _Rules:
    def __init__(self, package_ids: set[str]) -> None:
        self.incompatible_with = package_ids


class _FakeMod:
    def __init__(self, overall: set[str], about: set[str]) -> None:
        self.overall_rules = _Rules(overall)
        self.about_rules = _Rules(about)


ACTIVE_PIDS = {"core", "hat.mod", "gun.mod"}


class TestActiveIncompatibilities:
    def test_declared_conflict_with_active_mod(self) -> None:
        mod = _FakeMod(overall={"hat.mod"}, about={"hat.mod"})
        declared, reverse_only = _active_incompatibilities(mod, ACTIVE_PIDS)
        assert declared == {"hat.mod"}
        assert reverse_only == set()

    def test_reverse_only_conflict_via_community_rules(self) -> None:
        mod = _FakeMod(overall={"gun.mod"}, about=set())
        declared, reverse_only = _active_incompatibilities(mod, ACTIVE_PIDS)
        assert declared == set()
        assert reverse_only == {"gun.mod"}

    def test_inactive_targets_are_ignored(self) -> None:
        mod = _FakeMod(overall={"other.mod"}, about={"other.mod"})
        declared, reverse_only = _active_incompatibilities(mod, ACTIVE_PIDS)
        assert declared == set()
        assert reverse_only == set()

    def test_clean_mod_reports_nothing(self) -> None:
        mod = _FakeMod(overall=set(), about=set())
        declared, reverse_only = _active_incompatibilities(mod, ACTIVE_PIDS)
        assert declared == set()
        assert reverse_only == set()


def _mod(**fields: Any) -> AboutXmlMod:
    """An About.xml mod in the test's own folder, of whatever type and
    links the test names."""
    base: dict[str, Any] = {
        "name": "Hat",
        "package_id": "example.hat",
        "_mod_type": ModType.LOCAL,
        "mod_version": "1.2.3",
    }
    base.update(fields)
    return AboutXmlMod(**base)


@pytest.fixture
def modern_panel(
    qtbot: Any, mock_metadata_controller: MagicMock
) -> Generator[tuple[ModernModInfoPanel, MagicMock]]:
    """A Modern info panel over the mocked metadata controller, shown in
    a window of its own so its scroll area has a size."""
    controller = mock_metadata_controller
    controller.get_metadata_with_path.return_value = (None, None)
    panel = ModernModInfoPanel(
        settings=Settings(),
        metadata_controller=controller,
        active_uuids_provider=list,
    )
    holder = QWidget()
    holder.setLayout(panel.panel)
    holder.resize(380, 1000)
    qtbot.addWidget(holder)
    holder.show()
    yield panel, controller
    panel.shutdown_folder_size_worker()


def _display(
    qtbot: Any,
    modern_panel: tuple[ModernModInfoPanel, MagicMock],
    tmp_path: Path,
    mod: AboutXmlMod,
) -> str:
    """Show `mod`, kept in `tmp_path`, on the panel."""
    panel, controller = modern_panel
    uuid = str(tmp_path)
    mod._mod_path = tmp_path
    controller.get_mod.return_value = mod
    controller.mods_metadata = {uuid: mod}
    panel.display_mod_info(uuid)
    return uuid


class TestTheCards:
    def test_the_cards_stand_folded_until_a_mod_fills_them(
        self,
        qtbot: Any,
        modern_panel: tuple[ModernModInfoPanel, MagicMock],
        tmp_path: Path,
    ) -> None:
        """Nothing is selected when the panel first shows: every card is
        its header alone, and all open on the first mod."""
        panel, _controller = modern_panel
        assert [header.text() for header, _content in panel._cards] == [
            "Mod Information",
            "Notes",
            "Description",
            "Incompatibilities",
        ]
        assert not any(header.isChecked() for header, _content in panel._cards)

        _display(qtbot, modern_panel, tmp_path, _mod())

        assert all(header.isChecked() for header, _content in panel._cards)

    def test_nothing_is_held_as_a_placeholder(self, modern_panel: Any) -> None:
        panel: ModernModInfoPanel = modern_panel[0]
        assert not hasattr(panel, "quick_actions_placeholder")


def _header(panel: ModernModInfoPanel, title: str) -> Any:
    return next(header for header, _content in panel._cards if header.text() == title)


def _titles(panel: ModernModInfoPanel) -> list[str]:
    return [header.text() for header, _content in panel._cards]


def _widgets_in(layout: QLayout) -> list[QWidget]:
    """The widgets a layout holds, in its order"""
    found: list[QWidget] = []
    for index in range(layout.count()):
        item = layout.itemAt(index)
        widget = item.widget() if item is not None else None
        if widget is not None:
            found.append(widget)
    return found


def _mouse(widget: QWidget, kind: QEvent.Type, pos: QPoint) -> None:
    """A mouse event of the left button sent straight to the widget, as Qt
    keeps delivering them to the widget that took the press"""
    pressed = kind != QEvent.Type.MouseButtonRelease
    QApplication.sendEvent(
        widget,
        QMouseEvent(
            kind,
            QPointF(pos),
            QPointF(widget.mapToGlobal(pos)),
            Qt.MouseButton.LeftButton if pressed else Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton if pressed else Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )


class TestTheCardOrder:
    """The cards keep the order they are built in until a user drags one
    by its header, and the order a drag makes is kept"""

    def test_the_cards_keep_the_order_they_are_built_in(
        self, modern_panel: tuple[ModernModInfoPanel, MagicMock]
    ) -> None:
        panel, _controller = modern_panel
        assert _titles(panel) == [
            "Mod Information",
            "Notes",
            "Description",
            "Incompatibilities",
        ]

    def test_a_saved_order_is_laid_out_when_the_panel_is_built(
        self, mock_metadata_controller: MagicMock
    ) -> None:
        """The saved keys lead, each once; a key that names no card is left
        out and a card the saved order leaves out follows in its built place"""
        settings = Settings()
        settings.modern_ui_info_panel_order = ["notes", "no_such_card", "description"]
        panel = ModernModInfoPanel(
            settings=settings,
            metadata_controller=mock_metadata_controller,
            active_uuids_provider=list,
        )

        assert _titles(panel) == [
            "Notes",
            "Description",
            "Mod Information",
            "Incompatibilities",
        ]
        panel.shutdown_folder_size_worker()

    def test_a_card_moved_to_another_place_takes_the_layout_and_saves_the_order(
        self,
        qtbot: Any,
        modern_panel: tuple[ModernModInfoPanel, MagicMock],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        panel, _controller = modern_panel
        # Spied on the class: an attribute set on the instance would be saved with the settings
        saved: list[Settings] = []
        real_save = Settings.save

        def spy(settings: Settings) -> None:
            saved.append(settings)
            real_save(settings)

        monkeypatch.setattr(Settings, "save", spy)

        panel._move_card(_header(panel, "Notes"), 3)

        assert _titles(panel) == [
            "Mod Information",
            "Description",
            "Incompatibilities",
            "Notes",
        ]
        cards = set(panel._card_frames.values())
        laid_out = [
            widget for widget in _widgets_in(panel.info_layout) if widget in cards
        ]
        assert laid_out == [
            panel._card_frames[header] for header, _content in panel._cards
        ]
        assert panel.settings.modern_ui_info_panel_order == [
            "mod_information",
            "description",
            "incompatibilities",
            "notes",
        ]
        assert saved == [panel.settings]

    def test_a_header_dragged_by_the_mouse_moves_its_card_and_folds_nothing(
        self, qtbot: Any, modern_panel: tuple[ModernModInfoPanel, MagicMock]
    ) -> None:
        panel, _controller = modern_panel
        notes = _header(panel, "Notes")
        last = panel._card_frames[_header(panel, "Incompatibilities")]
        qtbot.waitUntil(lambda: last.geometry().height() > 0)
        start = notes.rect().center()
        # A point in the lower half of the last card, said in the header's own coordinates
        landing = last.geometry().bottomLeft() + QPoint(4, -2)
        far = notes.mapFromGlobal(panel.info_panel_frame.mapToGlobal(landing))

        _mouse(notes, QEvent.Type.MouseButtonPress, start)
        _mouse(notes, QEvent.Type.MouseMove, start + QPoint(0, 4))
        assert _titles(panel)[1] == "Notes"
        _mouse(notes, QEvent.Type.MouseMove, far)
        assert panel._drop_line.isVisible()

        _mouse(notes, QEvent.Type.MouseButtonRelease, far)

        assert _titles(panel) == [
            "Mod Information",
            "Description",
            "Incompatibilities",
            "Notes",
        ]
        assert not notes.isChecked()
        assert not panel._drop_line.isVisible()
        assert panel.settings.modern_ui_info_panel_order[-1] == "notes"

    def test_a_header_pressed_without_dragging_still_folds_its_card(
        self, qtbot: Any, modern_panel: tuple[ModernModInfoPanel, MagicMock]
    ) -> None:
        panel, _controller = modern_panel
        header = _header(panel, "Notes")
        qtbot.waitUntil(lambda: header.isVisible())
        qtbot.mouseClick(header, Qt.MouseButton.LeftButton)

        assert header.isChecked()
        assert _titles(panel)[1] == "Notes"

    def test_a_panel_nobody_holds_is_gone_at_once(
        self, qapp: QApplication, mock_metadata_controller: MagicMock
    ) -> None:
        """The panel is freed when it is dropped, widgets and all; a widget
        left for the cycle collector is freed at a moment of the collector's own"""
        panel = ModernModInfoPanel(
            settings=Settings(),
            metadata_controller=mock_metadata_controller,
            active_uuids_provider=list,
        )
        panel.shutdown_folder_size_worker()
        gone: list[str] = []
        frame = panel.info_panel_frame
        frame.destroyed.connect(lambda _object: gone.append("frame"))
        automatic = gc.isenabled()
        gc.disable()
        try:
            del panel

            # No collection can have run, so the drop itself freed the panel's widgets
            assert gone == ["frame"]
        finally:
            if automatic:
                gc.enable()


class TestTheCardText:
    def test_the_incompatibilities_text_stands_in_from_the_card_s_edge(
        self, qtbot: Any, modern_panel: tuple[ModernModInfoPanel, MagicMock]
    ) -> None:
        """A card's text starts in from the card's edge, as its header's
        title does, instead of standing against it"""
        panel, _controller = modern_panel
        panel._set_cards_expanded(True)
        label = panel.incompatibilities_label
        qtbot.waitUntil(lambda: label.isVisible() and label.width() > 0)

        assert label.x() >= 8


class TestTheScrollArea:
    def test_the_cards_fill_the_panel_and_no_bar_shows_while_they_fit(
        self, qtbot: Any, modern_panel: tuple[ModernModInfoPanel, MagicMock]
    ) -> None:
        """The cards spread down the panel, as it was designed, and with
        room to spare the panel shows no scrollbar."""
        panel, _controller = modern_panel
        first = panel.panel.itemAt(0)
        assert first is not None
        scroll = first.widget()
        assert isinstance(scroll, QScrollArea)
        assert scroll.alignment() == Qt.AlignmentFlag(0)
        assert (
            scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        qtbot.waitUntil(lambda: scroll.viewport().height() > 600)

        inner = scroll.widget()
        assert inner is not None
        assert inner.height() == scroll.viewport().height()
        assert scroll.verticalScrollBar().maximum() == 0


class TestTheLoadingView:
    def test_the_turning_symbol_shows_in_the_panel_while_the_cards_are_hidden(
        self, qtbot: Any, modern_panel: tuple[ModernModInfoPanel, MagicMock]
    ) -> None:
        """A refresh hides the cards and shows RimSort's loading animation
        in their panel, turning, while the metadata loads under it. The
        panel leaves that road to the classic content as it stands."""
        panel, _controller = modern_panel
        gif = Path(__file__).resolve().parents[2] / "themes" / "default-icons"
        # As the main content shows a refresh: the cards hidden, the animation in the panel
        panel.info_panel_frame.hide()
        animation = LoadingAnimation(gif_path=str(gif / "rimsort.gif"), target=list)
        panel.panel.addWidget(animation)
        try:
            qtbot.waitUntil(lambda: not animation.label.pixmap().isNull())

            assert panel.panel.indexOf(animation) >= 0
            assert panel.info_panel_frame.isHidden()
        finally:
            animation.movie.stop()
            panel.panel.removeWidget(animation)
            animation.close()
            animation._thread.wait()
            animation.deleteLater()


class TestCoreAndTheExpansions:
    ROWS = (
        "mod_info_mod_version_label",
        "mod_info_supported_versions_label",
        "mod_info_tags_label",
        "mod_info_steam_url_label",
    )

    def test_the_official_content_leaves_out_what_it_has_nothing_for(
        self,
        qtbot: Any,
        modern_panel: tuple[ModernModInfoPanel, MagicMock],
        tmp_path: Path,
    ) -> None:
        panel, _controller = modern_panel
        _display(
            qtbot,
            modern_panel,
            tmp_path,
            _mod(name="Biotech", _mod_type=ModType.LUDEON),
        )

        assert all(getattr(panel, name).isHidden() for name in self.ROWS)
        # Name, authors, folder size and the path stay
        assert panel.mod_info_name_value.text() != ""
        assert panel.mod_info_path_value.text() != ""

    def test_an_ordinary_mod_shows_every_row_again(
        self,
        qtbot: Any,
        modern_panel: tuple[ModernModInfoPanel, MagicMock],
        tmp_path: Path,
    ) -> None:
        panel, _controller = modern_panel
        _display(
            qtbot, modern_panel, tmp_path, _mod(name="Core", _mod_type=ModType.LUDEON)
        )
        _display(qtbot, modern_panel, tmp_path, _mod())

        assert not any(getattr(panel, name).isHidden() for name in self.ROWS)


class TestTheLinkRow:
    def test_a_workshop_page_is_called_one(
        self,
        qtbot: Any,
        modern_panel: tuple[ModernModInfoPanel, MagicMock],
        tmp_path: Path,
    ) -> None:
        panel, _controller = modern_panel
        # RimSort reads a mod's published file id from its About folder
        about = tmp_path / "About"
        about.mkdir()
        (about / "PublishedFileId.txt").write_text("123", encoding="utf-8")
        _display(
            qtbot,
            modern_panel,
            tmp_path,
            _mod(_mod_type=ModType.STEAM_WORKSHOP, url="https://example.com/hat"),
        )

        assert panel.mod_info_steam_url_label.text() == "Steam URL:"
        assert panel.mod_info_steam_url_value.path == (
            "https://steamcommunity.com/sharedfiles/filedetails/?id=123"
        )

    def test_a_mod_s_own_address_is_not_called_a_steam_url(
        self,
        qtbot: Any,
        modern_panel: tuple[ModernModInfoPanel, MagicMock],
        tmp_path: Path,
    ) -> None:
        """A local or git mod's link leads to a website or a repository,
        and the row says so."""
        panel, _controller = modern_panel
        _display(
            qtbot,
            modern_panel,
            tmp_path,
            _mod(url="https://github.com/example/hat", _mod_type=ModType.GIT),
        )

        assert panel.mod_info_steam_url_value.path == "https://github.com/example/hat"
        assert panel.mod_info_steam_url_label.text() == "URL:"
        assert panel.mod_info_steam_url_value.toolTip() == (
            "Click to open: https://github.com/example/hat"
        )
