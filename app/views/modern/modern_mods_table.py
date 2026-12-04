from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from loguru import logger
from PySide6.QtCore import (
    QAbstractItemModel,
    QCoreApplication,
    QEvent,
    QMimeData,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QPointF,
    QRect,
    QSize,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QCursor,
    QDrag,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QHelpEvent,
    QIcon,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QApplication,
    QColorDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolButton,
    QToolTip,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import Shiboken

from app.models.filter_state import FilterState
from app.models.metadata.metadata_structure import ModType
from app.sort.mod_sorting import FolderSizeRequestWorker
from app.utils import mod_marks
from app.utils.aux_db_utils import (
    auxdb_get_all_tags,
    auxdb_update_all_mod_colors,
    auxdb_update_mod_symbols,
)
from app.utils.categories_utils import save_categories
from app.utils.color_vision import shown_color, shown_icon
from app.utils.event_bus import EventBus
from app.utils.modern_columns import ALERTS, current_slot, slot_label
from app.utils.symbols import symbol_icon, symbol_label
from app.views.filter_panel import FilterButton
from app.views.modern.modern_mod_type_scan import ModTypeScanWorker
from app.views.modern.modern_theme import current_palette, is_light, readable_on
from app.views.mods_panel import (
    DELETION_ACTION_PREFIX,
    ContextAction,
    ModListIcons,
    ModListWidget,
)
from app.views.symbol_dialog import SymbolDialog

if TYPE_CHECKING:
    from app.models.settings import Settings
    from app.utils.custom_list_widget_item_metadata import (
        CustomListWidgetItemMetadata,
    )
    from app.views.mods_panel import CustomListWidgetItem, ModsPanel

UNCATEGORIZED = "Uncategorized"


# Columns: the checkbox, the name, then the chosen slots, a "None" slot skipped
COL_CHECK = 0
COL_NAME = 1

# The data columns, by the metadata field each one reads
_DATA_COLUMNS: tuple[str, ...] = (
    "Mod/Game Version",
    "Author",
    "Modified Time",
    "Workshop Updated",
    "Folder Size",
    "PackageId",
)

# The checkbox column's width, a slot column's starting width, and the smallest name kept
_CHECK_WIDTH = 34
_SLOT_COLUMN_WIDTH = 110
_MIN_NAME_WIDTH = 200

# The fold arrow's inset and width; the rows beneath start where Qt's own arrows held them
_BRANCH_INSET = 10
_FOLD_ARROW = 8
_INDENTATION = 16

# Search fields: the label is what the menu shows, the key is what the metadata lookup reads
_SEARCH_FIELDS: tuple[tuple[str, str], ...] = (
    ("Name", "name"),
    ("Tags", "tags"),
    ("PackageId", "package_id"),
    ("Author(s)", "authors"),
    ("PublishedFileId", "published_file_id"),
    ("Version", "mod_version"),
)

# Row roles on the Name column, from UserRole on; the three roles defined here come last
_ROLE_METADATA = Qt.ItemDataRole.UserRole + 5
_ROLE_GROUP_SYMBOL = Qt.ItemDataRole.UserRole + 6
_ROLE_GROUP_INK = Qt.ItemDataRole.UserRole + 7

# The classic actions after which the center's rows show new colors or symbols
_MARK_ACTIONS = frozenset(
    {
        ContextAction.CHANGE_COLOR,
        ContextAction.RESET_COLOR,
        ContextAction.CHANGE_SYMBOL,
        ContextAction.RESET_SYMBOL,
    }
)

# A category's symbol on its divider, and the gap before the name
_DIVIDER_SYMBOL = 18
_DIVIDER_GAP = 6


def _category_symbol(category: dict[str, Any]) -> str:
    """The symbol a category gives its members; the fallback group for
    mods outside every category gives none."""
    if category["name"] == UNCATEGORIZED:
        return ""
    return str(category.get("symbol", "") or "")


# A divider block that carries no color of its own
_SLATE = QColor("#5e6f88")


def _fallback_color() -> QColor:
    """A divider's color when its category names none."""
    return QColor(_SLATE)


def _neutral_block(ink: QColor) -> QColor:
    """The block of a divider whose color has moved onto its symbol: slate,
    dark under a light color and light under a dark one, so the symbol
    reads against it."""
    slate = QColor(_SLATE)
    return slate if is_light(ink) else slate.lighter(135)


def _draw_label(
    painter: QPainter,
    rect: QRect,
    align: Qt.AlignmentFlag,
    lead: QIcon | None,
    text: str,
) -> None:
    """Draw a divider's name, with its category's symbol in front of it
    where it has one."""
    if lead is None:
        painter.drawText(rect, align, text)
        return
    text_width = painter.fontMetrics().horizontalAdvance(text)
    room = _DIVIDER_SYMBOL + _DIVIDER_GAP + text_width
    left = rect.x()
    if align & Qt.AlignmentFlag.AlignHCenter:
        left = rect.x() + (rect.width() - room) // 2
    elif align & Qt.AlignmentFlag.AlignRight:
        left = rect.x() + rect.width() - room
    top = rect.center().y() - _DIVIDER_SYMBOL // 2
    lead.paint(painter, QRect(left, top, _DIVIDER_SYMBOL, _DIVIDER_SYMBOL))
    if align & Qt.AlignmentFlag.AlignRight:
        # Drawn into the whole rect, as a name without a symbol is, so it lands on the same pixels
        painter.drawText(rect, align, text)
        return
    painter.drawText(
        QRect(
            left + _DIVIDER_SYMBOL + _DIVIDER_GAP,
            rect.y(),
            text_width + 4,
            rect.height(),
        ),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        text,
    )


def _live_source_item(candidate: object) -> CustomListWidgetItem | None:
    """The row's backing list item, but only while its C++ object is
    alive: Refresh and the other rebuilds delete and recreate the list
    items, and touching a deleted wrapper crashes."""
    if candidate is None or isinstance(candidate, str):
        return None
    if not Shiboken.isValid(candidate):
        return None
    return cast("CustomListWidgetItem", candidate)


def _source_filter_fails(mod: object, filter_state: FilterState) -> bool:
    """The classic source matching rules: git and steamcmd mods count as
    local and also match their own dedicated source keys."""
    mod_type = getattr(mod, "mod_type", None)
    _type_to_source = {
        ModType.LUDEON: "expansion",
        ModType.STEAM_WORKSHOP: "workshop",
        ModType.LOCAL: "local",
        ModType.GIT: "local",
        ModType.STEAM_CMD: "local",
        ModType.UNKNOWN: "local",
    }
    source = _type_to_source.get(cast("ModType", mod_type), "local")
    if source in filter_state.sources:
        return False
    if mod_type == ModType.GIT and "git_repo" in filter_state.sources:
        return False
    return not (mod_type == ModType.STEAM_CMD and "steamcmd" in filter_state.sources)


def _type_rule_fails(is_csharp: bool, filter_state: FilterState) -> bool:
    """The popup's C# Mods / XML-only constraint for one known flag,
    applied the way the classic list applies it."""
    if filter_state.mod_type == "all":
        return False
    return (filter_state.mod_type == "csharp" and not is_csharp) or (
        filter_state.mod_type == "xml" and is_csharp
    )


def _type_filter_fails(mod: object, filter_state: FilterState) -> bool:
    """The same constraint, read from the mod's C# flag."""
    return _type_rule_fails(bool(getattr(mod, "c_sharp_mod", False)), filter_state)


class GradientColor(QColor):
    """A QColor that returns a whole gradient's CSS from name(). RimSort's
    mod color paths put what name() returns straight into a stylesheet,
    so the gradient is painted at every repaint."""

    def __init__(self, css: str) -> None:
        super().__init__(255, 255, 255, 0)  # valid, truthy, paints nothing
        self._gradient_css = css

    def name(self, format: QColor.NameFormat = QColor.NameFormat.HexRgb) -> str:
        return self._gradient_css


# The tree's own drag format: the uuids of the dragged mod rows, one a line
_DRAG_FORMAT = "application/x-rimsort-modern-mods"
# The drag image stacks at most this many rows, this many pixels apart
_DRAG_ROWS_SHOWN = 5
_DRAG_STACK_OFFSET = 6


def _row_uuid(item: QTreeWidgetItem | None) -> str:
    if item is None:
        return ""
    return str(item.data(COL_NAME, Qt.ItemDataRole.UserRole) or "")


def _is_group_row(item: QTreeWidgetItem | None) -> bool:
    return _row_uuid(item) == "group"


def _is_mod_row(item: QTreeWidgetItem | None) -> bool:
    uuid = _row_uuid(item)
    return bool(uuid) and uuid != "group"


def _group_name(group: QTreeWidgetItem | None) -> str:
    if group is None:
        return ""
    return str(group.data(COL_NAME, Qt.ItemDataRole.UserRole + 1) or "")


def _dragged_uuids(mime: QMimeData) -> list[str]:
    raw = bytes(mime.data(_DRAG_FORMAT).data()).decode("utf-8")
    return [line for line in raw.split("\n") if line]


class ModernModsTree(QTreeWidget):
    """The center table's tree. A solid category divider is painted as an
    overlay in paintEvent, one flat muted block across the whole row
    after the normal render, so that cell backgrounds and selection
    fills stay under it; hover and selection thin the block, and the
    text follows the configured alignment."""

    # The viewport's width at every resize, for the table to size a name column that keeps its own
    width_changed = Signal(int)

    def __init__(self, settings: object, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        # Rows move by drag, as in the classic lists; a drag from empty space still draws the band
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragDropOverwriteMode(False)
        self._press_pos = QPoint()
        # The table decides where a drop may land and what it does
        self.can_drop: Callable[[QMimeData, QTreeWidgetItem, str], bool] | None = None
        self.on_drop: Callable[[QMimeData, QTreeWidgetItem, str], None] | None = None
        # The row a drop would land on and where, while a drag hovers
        self._drop_mark: tuple[QTreeWidgetItem, str] | None = None

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.width_changed.emit(self.viewport().width())

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._press_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mimeData(self, items: Sequence[QTreeWidgetItem]) -> QMimeData:
        """The dragged rows travel as their uuids: the rows carry Python
        objects in their roles, which Qt's own drag encoding cannot write."""
        mime = QMimeData()
        uuids = [_row_uuid(item) for item in items if _is_mod_row(item)]
        mime.setData(_DRAG_FORMAT, "\n".join(uuids).encode("utf-8"))
        return mime

    def startDrag(self, supported_actions: int | Qt.DropAction) -> None:
        rows = [item for item in self.selectedItems() if _is_mod_row(item)]
        if not rows:
            return
        drag = QDrag(self)
        drag.setMimeData(self.mimeData(rows))
        pixmap, hotspot = self._drag_pixmap(rows)
        if not pixmap.isNull():
            drag.setPixmap(pixmap)
            drag.setHotSpot(hotspot)
        drag.exec(Qt.DropAction.MoveAction)
        # The mark outlives a drag that ends off the tree, so it ends here
        self._set_drop_mark(None)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        # The tree's own drags are accepted so every move is reported, then judged by the cursor
        if event.mimeData().hasFormat(_DRAG_FORMAT):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        super().dragMoveEvent(event)
        mime = event.mimeData()
        if not mime.hasFormat(_DRAG_FORMAT):
            return
        target = self._drop_target(event.position().toPoint())
        taken = (
            target is not None
            and self.can_drop is not None
            and self.can_drop(mime, *target)
        )
        if taken:
            event.acceptProposedAction()
        else:
            event.ignore()
        self._set_drop_mark(target if taken else None)

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._set_drop_mark(None)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._set_drop_mark(None)
        mime = event.mimeData()
        target = self._drop_target(event.position().toPoint())
        if (
            mime.hasFormat(_DRAG_FORMAT)
            and target is not None
            and self.on_drop is not None
            and (self.can_drop is None or self.can_drop(mime, *target))
        ):
            self.on_drop(mime, *target)
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def _drop_target(self, pos: QPoint) -> tuple[QTreeWidgetItem, str] | None:
        """The row under the cursor and where the drop lands on it: "on",
        "above" or "below"."""
        item = self.itemAt(pos)
        if item is None:
            return None
        rect = self.visualItemRect(item)
        if _is_group_row(item):
            # A divider takes the drop on its middle half; nearer an edge, the rows go to that end
            edge = max(1, rect.height() // 4)
            if pos.y() < rect.top() + edge:
                return item, "above"
            if pos.y() > rect.bottom() - edge:
                return item, "below"
            return item, "on"
        return item, "above" if pos.y() < rect.center().y() else "below"

    def _set_drop_mark(self, mark: tuple[QTreeWidgetItem, str] | None) -> None:
        """Remember where a drop would land, repainting only when that
        place changes."""
        if mark != self._drop_mark:
            self._drop_mark = mark
            self.viewport().update()

    def drop_mark_rect(self) -> QRect:
        """Where the drop mark is drawn: a thin band along the edge the
        rows would land at, the divider itself for a drop onto it, or
        nothing while no drop is pending."""
        if self._drop_mark is None:
            return QRect()
        row, where = self._drop_mark
        rect = self.visualItemRect(row)
        if not rect.isValid():
            return QRect()
        width = self.viewport().width()
        if where == "above":
            return QRect(0, rect.top() - 1, width, 2)
        if where == "below":
            return QRect(0, rect.bottom(), width, 2)
        return QRect(0, rect.top(), width, rect.height())

    def _drag_pixmap(self, rows: list[QTreeWidgetItem]) -> tuple[QPixmap, QPoint]:
        """The dragged rows stacked a few pixels apart, so their number
        shows. The current row sits on top, under the pressed point."""
        viewport = self.viewport()
        current = self.currentItem()
        ordered = [row for row in rows if row is current] + [
            row for row in rows if row is not current
        ]
        rects = [
            rect
            for rect in (self.visualItemRect(row) for row in ordered)
            if rect.isValid() and viewport.rect().contains(rect)
        ]
        shown = rects[:_DRAG_ROWS_SHOWN]
        if not shown:
            return QPixmap(), QPoint()
        steps = len(shown) - 1
        width = max(rect.width() for rect in shown) + _DRAG_STACK_OFFSET * steps
        height = shown[0].height() + _DRAG_STACK_OFFSET * steps
        ratio = viewport.devicePixelRatioF()
        pixmap = QPixmap(round(width * ratio), round(height * ratio))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(0.85)
        for step in range(steps, -1, -1):
            origin = QPoint(_DRAG_STACK_OFFSET * step, _DRAG_STACK_OFFSET * step)
            painter.drawPixmap(origin, viewport.grab(shown[step]))
        if len(rows) > 1:
            painter.setOpacity(1.0)
            self._paint_count_badge(painter, len(rows), width)
        painter.end()
        pressed = self._press_pos - shown[0].topLeft()
        pressed.setX(max(0, min(pressed.x(), width - 1)))
        pressed.setY(max(0, min(pressed.y(), height - 1)))
        return pixmap, pressed

    def _paint_count_badge(self, painter: QPainter, count: int, width: int) -> None:
        """How many rows are being dragged, in a small pill at the top
        right of the stack."""
        palette = current_palette()
        font = QFont(self.font())
        font.setBold(True)
        text = str(count)
        pill = QFontMetrics(font).boundingRect(text).adjusted(-10, -2, 10, -2)
        pill.moveTopRight(QPoint(width - 4, 4))
        painter.setFont(font)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(palette.selection)
        painter.drawRoundedRect(pill, pill.height() / 2, pill.height() / 2)
        painter.setPen(palette.on_selection)
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        blocks = None
        if getattr(self._settings, "modern_ui_category_style", "solid") == "solid":
            blocks = self._paint_solid_dividers()
        self._paint_divider_arrows(blocks)
        if self._drop_mark is not None:
            self._paint_drop_mark(self._drop_mark[1])

    def _paint_drop_mark(self, where: str) -> None:
        """A faint line between rows, or a faint wash over a divider the
        rows would join."""
        palette = current_palette()
        rect = self.drop_mark_rect()
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if where != "on":
            line = QColor(palette.selection)
            line.setAlpha(190)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(line)
            painter.drawRect(rect)
            return
        wash = QColor(palette.selection)
        wash.setAlpha(40)
        edge = QColor(palette.selection)
        edge.setAlpha(170)
        painter.setPen(QPen(edge, 1))
        painter.setBrush(wash)
        painter.drawRoundedRect(rect.adjusted(1, 1, -2, -2), 3, 3)

    def _paint_solid_dividers(self) -> dict[QTreeWidgetItem, QColor]:
        """One block per category divider, drawn over the rendered rows.
        Hands back each divider's block color, for what is drawn over
        it."""
        painter = QPainter(self.viewport())
        align = getattr(self._settings, "modern_ui_category_text_align", "center")
        hover_index = self.indexAt(self.viewport().mapFromGlobal(QCursor.pos()))
        viewport_width = self.viewport().width()
        blocks: dict[QTreeWidgetItem, QColor] = {}
        for row in range(self.topLevelItemCount()):
            item = self.topLevelItem(row)
            if item is None:
                continue
            index = self.indexFromItem(item, 0)
            # The "group" marker lives on the Name column's roles
            if index.siblingAtColumn(1).data(Qt.ItemDataRole.UserRole) != "group":
                continue
            rect = self.visualRect(index)
            if not rect.isValid():
                continue
            color = index.siblingAtColumn(1).data(Qt.ItemDataRole.UserRole + 4)
            if not isinstance(color, QColor):
                color = _fallback_color()
            block_color = shown_color(muted_category_color(color))
            hovered = hover_index.isValid() and hover_index.siblingAtColumn(0) == index
            selected = self.selectionModel().isSelected(index)
            if hovered or selected:
                # A thinner shade of the block on hover/selection
                block_color.setAlpha(90)
            blocks[item] = block_color
            row_rect = QRect(0, rect.y(), viewport_width, rect.height())
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(block_color)
            painter.drawRoundedRect(row_rect, 3, 3)

            name = index.siblingAtColumn(1).data(Qt.ItemDataRole.UserRole + 1) or ""
            count = self.model().rowCount(index)
            symbol = index.siblingAtColumn(1).data(_ROLE_GROUP_SYMBOL) or ""
            text_rect = row_rect
            text_align = Qt.AlignmentFlag.AlignCenter
            if align == "left":
                text_align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                # Past the fold arrow, which the tree draws after the block
                text_rect = row_rect.adjusted(_BRANCH_INSET + _FOLD_ARROW + 6, 0, 0, 0)
            elif align == "right":
                text_align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                text_rect = row_rect.adjusted(0, 0, -12, 0)
            painter.setPen(readable_on(block_color))
            # A symbol takes the category's color where it has moved onto it; else the block's ink
            ink = index.siblingAtColumn(1).data(_ROLE_GROUP_INK)
            lead = (
                symbol_icon(
                    symbol,
                    ink if isinstance(ink, QColor) else readable_on(block_color),
                    _DIVIDER_SYMBOL,
                )
                if symbol
                else None
            )
            _draw_label(painter, text_rect, text_align, lead, f"{name}  ({count})")
        painter.end()
        return blocks

    def _paint_divider_arrows(
        self, blocks: dict[QTreeWidgetItem, QColor] | None
    ) -> None:
        """Each divider's fold arrow, in from the tree's edge. Qt places
        its own branch indicators by the tree's indentation alone, so the
        tree draws these itself, over a solid divider's block and in the
        theme's text color beside a neon band."""
        painter = QPainter(self.viewport())
        style = self.style()
        for row in range(self.topLevelItemCount()):
            item = self.topLevelItem(row)
            if item is None:
                continue
            index = self.indexFromItem(item, 0)
            if index.siblingAtColumn(1).data(Qt.ItemDataRole.UserRole) != "group":
                continue
            rect = self.visualRect(index)
            if not rect.isValid():
                continue
            block = blocks.get(item) if blocks is not None else None
            ink = readable_on(block) if block is not None else current_palette().text
            option = QStyleOptionViewItem()
            option.rect = QRect(_BRANCH_INSET, rect.top(), _FOLD_ARROW, rect.height())
            option.state = (
                QStyle.StateFlag.State_Enabled
                | QStyle.StateFlag.State_Active
                | QStyle.StateFlag.State_Children
            )
            if item.isExpanded():
                option.state |= QStyle.StateFlag.State_Open
            option.palette.setColor(QPalette.ColorRole.ButtonText, ink)
            option.palette.setColor(QPalette.ColorRole.Text, ink)
            style.drawPrimitive(
                QStyle.PrimitiveElement.PE_IndicatorBranch, option, painter, self
            )
        painter.end()


class CheckDelegate(QStyledItemDelegate):
    """Column 0's delegate: paints the checkbox indicator naturally,
    centered in its cell."""

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        return super().paint(painter, option, index)


def muted_category_color(color: QColor) -> QColor:
    """Tone a category color down for solid dividers: saturation is
    reduced and brightness steps down slightly, keeping the hue."""
    hue, sat, val, _ = cast(tuple[float, float, float, float], color.getHsvF())
    if hue < 0:
        hue, sat = 0.0, 0.0
    return QColor.fromHsvF(hue, min(sat * 0.75, 0.60), max(min(val * 0.85, 0.60), 0.32))


class ModernNameDelegate(QStyledItemDelegate):
    """Column 1's delegate. Group rows paint as category dividers in the
    configured style, a flat muted block for "solid" or a gradient band
    ending in a diagonal slash for "neon"; mod rows paint as usual, with
    a hover text for each of their symbols."""

    def __init__(
        self,
        parent: QWidget | None = None,
        settings: object | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        if index.data(Qt.ItemDataRole.UserRole) == "group":
            # For "solid" the tree paints the whole divider over the rows; nothing is painted here
            if getattr(self._settings, "modern_ui_category_style", "solid") == "solid":
                return
            # For "neon", a band that starts in the checkbox column, past the divider's fold arrow
            shifted = QStyleOptionViewItem(option)
            shifted.rect = option.rect.adjusted(
                _BRANCH_INSET + 10 - _CHECK_WIDTH, 0, 0, 0
            )
            self._paint_chip(painter, shifted, index)
            return
        # Mod rows: the icons and name sit two pixels nearer the checkboxes, clear of them
        shifted = QStyleOptionViewItem(option)
        shifted.rect = option.rect.adjusted(-2, 0, -2, 0)
        super().paint(painter, shifted, index)

    def _paint_chip(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        name = index.data(Qt.ItemDataRole.UserRole + 1) or ""
        color = index.data(Qt.ItemDataRole.UserRole + 4)
        if not isinstance(color, QColor):
            color = _fallback_color()
        color = shown_color(color)
        # The count is asked of the model, since an animation can rebuild the tree mid-paint
        model = index.model()
        count = model.rowCount(index) if model is not None else 0

        style = getattr(self._settings, "modern_ui_category_style", "solid")
        if style == "neon":
            ink = index.data(_ROLE_GROUP_INK)
            self._paint_neon_chip(
                painter,
                option,
                name,
                color,
                count,
                str(index.data(_ROLE_GROUP_SYMBOL) or ""),
                ink if isinstance(ink, QColor) else None,
            )
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Any other style: only the aligned text is drawn, over whatever the row itself paints
        align = {
            "left": Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "right": Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        }.get(
            getattr(self._settings, "modern_ui_category_text_align", "center"),
            Qt.AlignmentFlag.AlignCenter,
        )
        painter.setPen(current_palette().surface_text)
        painter.drawText(option.rect, align, f"{name}  ({count})")
        painter.restore()

    def _paint_neon_chip(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        name: str,
        color: QColor,
        count: int,
        symbol: str = "",
        ink: QColor | None = None,
    ) -> None:
        """A neon divider: a band in the category's own color, rising from
        translucent to solid across the name and ending in a diagonal
        slash from the top right down to the left. The category's
        symbol, where it has one, sits in the band before the name,
        drawn in `ink` when the category's color has moved onto it."""
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = option.rect.adjusted(2, 2, -6, -2)
        metrics = option.fontMetrics
        lead = (
            symbol_icon(symbol, ink or readable_on(color), _DIVIDER_SYMBOL)
            if symbol
            else None
        )
        # The band has to cover the symbol before it covers the name
        lead_room = _DIVIDER_SYMBOL + _DIVIDER_GAP if lead is not None else 0
        name_width = metrics.horizontalAdvance(name) + 18 + lead_room
        slash = 10
        band_width = max(
            slash + 10, min(name_width, max(10, rect.width() - slash - 12))
        )
        top = rect.top()
        bottom = rect.bottom()
        # One shape: a rectangle whose right end is the diagonal slash, from the top-right tip
        band_poly = QPolygonF(
            [
                QPointF(rect.left(), top),
                QPointF(rect.left() + band_width, top),
                QPointF(rect.left() + band_width - slash, bottom),
                QPointF(rect.left(), bottom),
            ]
        )
        # The left edge sits at reduced alpha and the color rises to fully solid at the slash tip
        faded = QColor(color)
        faded.setAlpha(120)
        gradient = QLinearGradient(rect.left(), 0, rect.left() + band_width, 0)
        gradient.setColorAt(0.0, faded)
        gradient.setColorAt(1.0, color)
        painter.setBrush(QBrush(gradient))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(band_poly)

        text_color = readable_on(color)
        painter.setPen(text_color)
        if lead is not None:
            lead.paint(
                painter,
                QRect(
                    rect.left() + 10,
                    rect.center().y() - _DIVIDER_SYMBOL // 2,
                    _DIVIDER_SYMBOL,
                    _DIVIDER_SYMBOL,
                ),
            )
        painter.drawText(
            rect.adjusted(10 + lead_room, 0, -8, 0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"{name}  ({count})",
        )
        painter.restore()

    def helpEvent(
        self,
        event: QEvent,
        view: QAbstractItemView,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        if event.type() == QEvent.Type.ToolTip and isinstance(event, QHelpEvent):
            tooltips = index.data(Qt.ItemDataRole.UserRole + 3)
            if tooltips:
                icon_rect = QRect(
                    option.rect.x(),
                    option.rect.y(),
                    20 * len(tooltips),
                    option.rect.height(),
                )
                if icon_rect.contains(event.pos()):
                    half = (event.pos().x() - option.rect.x()) // 20
                    half = max(0, min(half, len(tooltips) - 1))
                    QToolTip.showText(event.globalPos(), tooltips[half])
                    return True
        return super().helpEvent(cast("QHelpEvent", event), view, option, index)


class CenteredIconDelegate(QStyledItemDelegate):
    """The Alerts column: three fixed-width sections, for the latest save,
    the last update and the warning or error, each showing RimSort's own
    symbol or a muted dash, the three centered under the header's name.
    Clicking the warning section toggles the warning, as the classic row
    icons do."""

    _SLOT_WIDTH = 28

    def __init__(
        self,
        parent: QWidget | None = None,
        on_warning_click: Callable[..., None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_warning_click = on_warning_click

    @staticmethod
    def _sharp(icon: QIcon, painter: QPainter, side: int) -> QPixmap:
        # Asked for at the screen's own density, so the symbol stays crisp on a scaled screen
        device = painter.device()
        ratio = device.devicePixelRatioF() if device is not None else 1.0
        asked = QSize(round(side * ratio), round(side * ratio))
        pixmap = icon.pixmap(asked)
        # An icon made from one small picture hands back that picture, so it is scaled to one size
        pixmap.setDevicePixelRatio(1.0)
        if not pixmap.isNull() and pixmap.size() != asked:
            pixmap = pixmap.scaled(
                asked,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        pixmap.setDevicePixelRatio(ratio)
        return pixmap

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        # The icon is cleared so the style draws only background and text; the sections follow
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.icon = QIcon()
        widget = option.widget
        style = widget.style() if widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)
        rect = option.rect
        # A symbol never stands taller than its row, and a cell's painting stays inside the cell
        side = max(1, min(20, rect.height()))
        painter.save()
        painter.setClipRect(rect)
        # The metadata comes from its own role, which outlives the list items a rebuild deletes
        data = index.data(_ROLE_METADATA)
        slot_w = self._SLOT_WIDTH
        start = rect.left() + max(0, (rect.width() - slot_w * 3) // 2)
        first_center = start + slot_w / 2
        dash_pen = QPen(QColor(current_palette().muted), 1)

        def _slot(center_x: float, pixmap: QPixmap | None) -> None:
            sub = QRect(
                int(center_x - slot_w / 2),
                rect.top(),
                slot_w,
                rect.height(),
            )
            center = sub.center()
            if pixmap is not None and not pixmap.isNull():
                # A pixmap's own size counts device pixels, so its drawn size is asked of it
                size = pixmap.deviceIndependentSize()
                painter.drawPixmap(
                    QPoint(
                        round(center.x() - size.width() / 2),
                        round(center.y() - size.height() / 2),
                    ),
                    pixmap,
                )
                return
            # A rule where a symbol would be: a dash glyph sits above the middle and never lined up
            painter.setPen(dash_pen)
            painter.drawLine(
                QPoint(center.x() - 5, center.y()), QPoint(center.x() + 5, center.y())
            )
            painter.setPen(Qt.PenStyle.NoPen)

        # Metadata is read as attributes, as the classic list does; it only shims __getitem__
        row_data = data
        if row_data is None:
            has_warnings = has_errors = in_save = is_recently_updated = False
            updated_ts = None
            soft_warning = False
        else:
            # A warning switched off by the classic toggle hides its side, as the classic row does
            has_warnings = bool(row_data.warnings or row_data.mismatch) and not bool(
                getattr(row_data, "warning_toggled", False)
            )
            has_errors = bool(row_data.errors or row_data.invalid)
            in_save = bool(row_data.__dict__.get("in_save", False))
            is_recently_updated = bool(
                row_data.__dict__.get("is_recently_updated", False)
            )
            updated_ts = getattr(row_data, "updated_timestamp", None)
            # A lone soft version mismatch shows the muted icon, as the classic row marks it
            soft_warning = bool(row_data.__dict__.get("soft_warning", False))

        updated_pixmap = (
            self._sharp(shown_icon(ModListIcons.updated_icon()), painter, side)
            if is_recently_updated and updated_ts
            else None
        )
        if has_errors:
            warn_icon = ModListIcons.error_icon()
        elif has_warnings:
            warn_icon = (
                ModListIcons.soft_warning_icon()
                if soft_warning
                else ModListIcons.warning_icon()
            )
        else:
            warn_icon = None
        warn_pixmap = (
            self._sharp(shown_icon(warn_icon), painter, side)
            if warn_icon is not None
            else None
        )
        save_pixmap = (
            self._sharp(shown_icon(ModListIcons.clear_icon()), painter, side)
            if in_save
            else None
        )

        # Left to right: latest save, recently updated, warning or error
        _slot(first_center, save_pixmap)
        _slot(first_center + slot_w, updated_pixmap)
        _slot(first_center + slot_w * 2, warn_pixmap)
        painter.restore()

    def warning_rect(self, rect: QRect) -> QRect:
        """The section a click toggles the warning from, inside a cell of
        `rect`."""
        slot_w = self._SLOT_WIDTH
        start = rect.left() + max(0, (rect.width() - slot_w * 3) // 2)
        return QRect(start + slot_w * 2, rect.top(), slot_w, rect.height())

    def editorEvent(
        self,
        event: QEvent,
        model: QAbstractItemModel,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        """A click on the warning section toggles the warning, as a click
        on the classic row icon does."""
        if (
            self._on_warning_click is not None
            and event.type() == QEvent.Type.MouseButtonRelease
            and isinstance(event, QMouseEvent)
            and event.button() == Qt.MouseButton.LeftButton
        ):
            warn_rect = self.warning_rect(option.rect)
            if warn_rect.contains(event.pos()):
                data = index.data(_ROLE_METADATA)
                if data is not None and (
                    data.warnings or data.errors or data.mismatch or data.invalid
                ):
                    self._on_warning_click(index)
                    return True
        return super().editorEvent(event, model, option, index)


class ModernModsTable(QWidget):
    """The Modern UI's center panel: all mods in one table, their rows
    grouped by collapsible categories from the shareable categories
    file.

    A mod row's checkbox activates or deactivates the mod through the
    classic ModsPanel lists, so every existing signal path keeps
    working, and beyond the first fill the table leaves the right
    panel's load order alone.
    """

    mod_info_signal = Signal(str, object)  # (uuid, CustomListWidgetItem)
    active_count_changed = Signal(int)
    refresh_finished = Signal()

    def __init__(
        self,
        settings: Settings,
        mods_panel: ModsPanel,
        categories: dict[str, Any],
    ) -> None:
        super().__init__()
        self.settings = settings
        self.mods_panel = mods_panel
        self.categories = categories
        self._populating = False
        # Set while a selection follows one checkbox, so their sets do not re-enter the handler
        self._moving_selection = False
        self._uuid_rows: dict[str, QTreeWidgetItem] = {}
        # Rows dragged to a new place keep it until a sort; the place is kept in memory only
        self._manual_order: dict[str, list[str]] = {}
        self._slot_columns: list[str] = []
        self._default_col: int | None = None
        self._slot_columns_of: dict[str, list[int]] = {}
        self._slot_col_index: dict[str, int] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        header_row = QHBoxLayout()
        self.title_label = QLabel(self.tr("All Mods"))
        self.title_label.setObjectName("ModernPanelHeader")
        self.count_label = QLabel("")
        self.count_label.setObjectName("ModernCountChip")
        header_row.addWidget(self.title_label)
        header_row.addSpacing(8)
        header_row.addWidget(self.count_label)
        header_row.addStretch()
        layout.addLayout(header_row)

        self.search_box = QLineEdit()
        # The classic panels' strings are read through the class that translates them there
        self.search_box.setPlaceholderText(
            QCoreApplication.translate("ModsPanel", "Search by...")
        )
        self.search_box.setObjectName("ModernSearchBox")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.setFixedHeight(28)
        self.search_box.textChanged.connect(self._apply_search)
        self._search_key = _SEARCH_FIELDS[0][1]
        self.search_options_button = QToolButton()
        self.search_options_button.setText(
            QCoreApplication.translate("ModsPanel", _SEARCH_FIELDS[0][0])
        )
        self.search_options_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextOnly
        )
        self.search_options_button.setMinimumWidth(96)
        self.search_options_button.setFixedHeight(24)
        self.search_options_button.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup
        )
        self.search_options_button.setToolTip(
            self.tr("Search by which field the pattern matches")
        )
        search_row = QHBoxLayout()
        search_row.addWidget(self.search_box, 1)
        search_row.addWidget(self.search_options_button)
        options_menu = QMenu(self.search_options_button)
        for label, key in _SEARCH_FIELDS:
            action = options_menu.addAction(
                QCoreApplication.translate("ModsPanel", label)
            )
            action.setCheckable(True)
            action.setData(key)
            action.setChecked(key == self._search_key)
            if key == self._search_key:
                options_menu.setDefaultAction(action)

        def _pick(field_action: QAction) -> None:
            # The key travels in the action's data: the label is translated
            self._search_key = str(field_action.data())
            self.search_options_button.setText(field_action.text())
            for act in options_menu.actions():
                act.setChecked(act is field_action)
            self._apply_search(self.search_box.text())

        options_menu.triggered.connect(_pick)
        self.search_options_button.setMenu(options_menu)

        # The filter panel chooses which mods to show, by source and by tag
        self.filter_button = FilterButton(self)
        self.filter_button.filter_panel.filters_changed.connect(
            lambda: self._apply_search(self.search_box.text())
        )
        search_row.addWidget(self.filter_button)
        layout.addLayout(search_row)

        self.tree = ModernModsTree(self.settings)
        # The least width of the tree follows its columns, as Panel Width says
        self._panel_holds_width = True
        self._name_awaits_width = False
        self.tree.width_changed.connect(self._on_tree_width)
        self.tree.header().sectionResized.connect(self._on_section_resized)
        # Selection by Ctrl-click, Shift-click and drag band, as the classic list has it
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        # The tree draws each divider's arrow itself, in from the edge; Qt's own sits against it
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        # The rows start where they stood beside Qt's own arrows, close to the checkboxes
        self.tree.setIndentation(_INDENTATION)
        # The icon size is the classic indicator pair's, so icons draw at the right panel's size
        self.tree.setIconSize(QSize(40, 20))
        # Striped rows on or off, as the Modern UI settings choose; the alternate color follows
        self.tree.setAlternatingRowColors(self.settings.modern_ui_striped_rows)
        self.tree.setAnimated(False)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.currentItemChanged.connect(self._on_current_changed)
        # A click anywhere on a category divider folds it, not only on its arrow
        self.tree.itemClicked.connect(self._on_item_clicked)
        # Right-click actions come from the source list's own menu, so it is not built twice here
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_context_menu)
        # Drops land on a divider or among the dragged mods' own group; nothing else takes one
        self.tree.can_drop = self._can_drop_rows
        self.tree.on_drop = self._drop_rows
        layout.addWidget(self.tree)

        # Bulk list operations ask for many refreshes at once; the timer makes them one rebuild
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(200)
        self._refresh_timer.timeout.connect(self.refresh)

        # Header-click sorting: which column and which direction; the header's arrow shows both
        self._sort_column = COL_NAME
        self._sort_descending = False
        header = self.tree.header()
        header.sectionClicked.connect(self._on_header_clicked)
        header.setSortIndicatorShown(True)
        self._show_sort()

        # Folder sizes walk off the GUI thread; rows fill in progressively
        self._folder_sizes: dict[str, int] = {}
        self._folder_size_requested: set[str] = set()
        self._folder_size_seq = 0
        self._folder_size_thread = QThread(self)
        self._folder_size_worker = FolderSizeRequestWorker()
        self._folder_size_worker.moveToThread(self._folder_size_thread)
        self._folder_size_worker.result.connect(self._on_folder_size_result)
        self._folder_size_thread.start()

        # The C# flag is a folder scan behind a cached property, so it is read off the GUI thread
        self._csharp_flags: dict[str, bool] = {}
        self._csharp_scan_requested: set[str] = set()
        self._csharp_scan_seq = 0
        self._csharp_scan_thread = QThread(self)
        self._csharp_scan_worker = ModTypeScanWorker()
        self._csharp_scan_worker.moveToThread(self._csharp_scan_thread)
        self._csharp_scan_worker.result.connect(self._on_csharp_scan_result)
        self._csharp_scan_thread.start()
        # Both workers are stopped before quit: a thread Qt destroys while it runs aborts the exit
        app_instance = QApplication.instance()
        if app_instance is not None:
            app_instance.aboutToQuit.connect(self._stop_csharp_scan_thread)
            app_instance.aboutToQuit.connect(self._stop_folder_size_thread)

        for list_widget in (
            self.mods_panel.active_mods_list,
            self.mods_panel.inactive_mods_list,
        ):
            list_widget.list_update_signal.connect(
                lambda _uuid: self.schedule_refresh()
            )
            list_widget.refresh_signal.connect(self.schedule_refresh)
            # A warning toggle recalculates without touching the lists, so those columns refresh
            list_widget.recalculate_warnings_signal.connect(self.schedule_refresh)
            # The filter panel's tags are reloaded when the classic filter buttons reload theirs
            list_widget.tags_changed_signal.connect(self._refresh_tag_filter)
        # A refresh recreates the backing items, so the tree and size caches are cleared first
        EventBus().refresh_started.connect(self._on_metadata_refresh_starting)
        EventBus().refresh_finished.connect(self._refresh_tag_filter)

        self._setup_columns()
        self.refresh()

    def retheme(self) -> None:
        """Repaint from the theme in effect; the stylesheet itself
        comes from the Modern shell above."""
        self.tree.viewport().update()
        self.count_label.update()

    def _on_default_warning_clicked(
        self, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        """A click on a Default column's warning section toggles that mod's
        warning, through the list that owns the row."""
        data = index.data(_ROLE_METADATA)
        if data is None:
            return
        uuid = data.path
        mod = self.mods_panel.metadata_controller.get_mod(uuid)
        package_id = str(getattr(mod, "package_id", "") or "")
        if not package_id:
            return
        source_list = (
            self.mods_panel.active_mods_list
            if data.list_type == "Active"
            else self.mods_panel.inactive_mods_list
        )
        source_list.toggle_warning(package_id, uuid)
        self.schedule_refresh()

    def _on_metadata_refresh_starting(self) -> None:
        """Drop the tree's rows and the folder-size caches the moment a
        metadata refresh begins: the rebuild deletes the backing list
        items the rows reference, and the on-disk folder sizes may have
        changed since they were last computed. The C# flags are read again
        as well; the known ones stay on their rows until the new pass
        lands."""
        self.tree.clear()
        self._uuid_rows.clear()
        self._manual_order.clear()
        self._folder_sizes.clear()
        self._folder_size_requested.clear()
        self._csharp_scan_requested.clear()

    def _refresh_tag_filter(self) -> None:
        """Reload the popup's selectable tags from the aux database."""
        try:
            tags = auxdb_get_all_tags(self.settings)
        except Exception as e:
            logger.debug(f"Unable to load tag filter list: {e}")
            tags = []
        self.filter_button.filter_panel.set_available_tags(tags)

    def _stop_csharp_scan_thread(self) -> None:
        self._csharp_scan_worker.stop()
        self._csharp_scan_thread.quit()
        # The pass returns at its next mod once stop() is set; only a hung folder read outlives it
        if not self._csharp_scan_thread.wait(3000):
            logger.warning("Mod type scan still running at exit; ending process")
            os._exit(0)

    def _stop_folder_size_thread(self) -> None:
        self._folder_size_worker.stop()
        self._folder_size_thread.quit()
        # A folder read that hangs ends the process rather than holding the single-instance lock
        if not self._folder_size_thread.wait(3000):
            logger.warning("Folder size thread still walking at exit; ending process")
            os._exit(0)

    # Columns

    def _setup_columns(self) -> None:
        """Build the column set from the six Active Columns slots."""
        slot_columns: list[str] = []
        for slot in (self.settings.active_columns or [])[:6]:
            name = str(slot)
            if name == "None":
                continue
            current = current_slot(name)
            # A second old name that falls on a column already standing empties its slot
            if name != current and current in slot_columns:
                continue
            slot_columns.append(current)

        # Both sizing settings are read here too, so a change lays the columns out again
        signature = (
            tuple(slot_columns),
            self.settings.modern_ui_panel_width,
            self.settings.modern_ui_column_sizes,
        )
        if signature == getattr(self, "_columns_signature", None):
            return
        self._columns_signature = signature

        self._slot_columns = slot_columns
        self.tree.setColumnCount(2 + len(slot_columns))
        headers = ["", QCoreApplication.translate("ModsPanel", "Name")] + [
            self._slot_label(name) for name in slot_columns
        ]
        self.tree.setHeaderLabels(headers)

        header = self.tree.header()
        # Each slot keeps its width; where the panel holds its width the name takes the rest
        header.setSectionsClickable(True)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(COL_CHECK, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(COL_CHECK, _CHECK_WIDTH)
        header.setSectionResizeMode(
            COL_NAME,
            QHeaderView.ResizeMode.Stretch
            if self._name_is_stretched()
            else QHeaderView.ResizeMode.Interactive,
        )
        # Delegates are kept referenced: Python would collect them while Qt still paints with them
        self._delegates: list[CenteredIconDelegate] = []
        self._check_delegate = CheckDelegate(self.tree)
        self.tree.setItemDelegateForColumn(COL_CHECK, self._check_delegate)
        self._default_columns: list[int] = []
        self._name_delegate = ModernNameDelegate(self.tree, settings=self.settings)
        self.tree.setItemDelegateForColumn(COL_NAME, self._name_delegate)
        for offset, name in enumerate(slot_columns):
            column = 2 + offset
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            header.resizeSection(column, _SLOT_COLUMN_WIDTH)
            # None clears the delegate a moved slot leaves behind; the stubs do not say Qt takes it
            self.tree.setItemDelegateForColumn(
                column, cast(QAbstractItemDelegate, None)
            )
            self.tree.headerItem().setToolTip(column, "")
            if name == ALERTS:
                delegate = CenteredIconDelegate(
                    self.tree,
                    on_warning_click=self._on_default_warning_clicked,
                )
                self.tree.setItemDelegateForColumn(column, delegate)
                self._delegates.append(delegate)
                # The header's name stands over the centered sections
                self.tree.headerItem().setTextAlignment(
                    column, Qt.AlignmentFlag.AlignCenter
                )
                self.tree.headerItem().setToolTip(
                    column,
                    self.tr("RimSort's bundled warnings, incompatibilities and errors"),
                )
        # Every Alerts slot shows the classic status indicators, also when the slot is set twice
        self._default_columns = [
            2 + offset for offset, name in enumerate(slot_columns) if name == ALERTS
        ]
        # A column set in two slots has two columns; each reads its own
        self._slot_columns_of = {}
        for offset, name in enumerate(slot_columns):
            self._slot_columns_of.setdefault(name, []).append(2 + offset)
        self._slot_col_index = {
            name: columns[0] for name, columns in self._slot_columns_of.items()
        }
        # A name that keeps a width of its own is given it once the tree has a viewport to measure
        self._name_awaits_width = not self._name_is_stretched()
        self._apply_panel_width()
        self._show_sort()

    def _name_is_stretched(self) -> bool:
        """Whether the name column takes whatever room the slots leave. It
        does so where the panel holds its width and the sizes are
        Automatic; elsewhere it keeps a width of its own, so a narrow tree
        scrolls instead of squeezing it."""
        return (
            not self._columns_are_manual()
            and self.settings.modern_ui_panel_width != "horizontal_scrollbar"
        )

    def _columns_are_manual(self) -> bool:
        """Whether the user sizes the columns, as Column Sizes says."""
        return self.settings.modern_ui_column_sizes == "manual"

    def _apply_panel_width(self) -> None:
        """Panel Width: Fixed and Both keep the tree as wide as its columns,
        Horizontal Scrollbar lets it shrink to a name and scroll, and
        Fixed alone never shows the scrollbar."""
        panel = self.settings.modern_ui_panel_width
        self._panel_holds_width = panel != "horizontal_scrollbar"
        self.tree.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            if panel == "fixed"
            else Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self._update_least_width()

    def _update_least_width(self) -> None:
        """The tree's least width: what its columns take when the panel
        holds its width, and otherwise room for the checkboxes and a name."""
        header = self.tree.header()
        width = 0
        for column in range(self.tree.columnCount()):
            if column == COL_NAME and (
                self._name_is_stretched() or self._name_awaits_width
            ):
                width += _MIN_NAME_WIDTH
            else:
                width += header.sectionSize(column)
        if not self._panel_holds_width:
            width = _CHECK_WIDTH + _MIN_NAME_WIDTH
        self.tree.setMinimumWidth(width)

    def _on_section_resized(self, _logical: int, _old: int, _new: int) -> None:
        self._update_least_width()

    def _on_tree_width(self, width: int) -> None:
        """A name that keeps a width of its own takes the room the viewport
        leaves it: at every resize under Automatic, and once under
        Manual, after which the user's widths stand."""
        if self._name_is_stretched() or width <= 0:
            return
        manual = self._columns_are_manual()
        if manual and not self._name_awaits_width:
            return
        header = self.tree.header()
        taken = sum(
            header.sectionSize(column)
            for column in range(self.tree.columnCount())
            if column != COL_NAME
        )
        if width <= taken + _MIN_NAME_WIDTH:
            # A viewport too narrow for the columns leaves the name at its least
            if not manual:
                header.resizeSection(COL_NAME, _MIN_NAME_WIDTH)
            return
        self._name_awaits_width = False
        header.resizeSection(COL_NAME, width - taken)

    def _slot_label(self, slot: str) -> str:
        """A column slot's header text, in the settings dialog's words."""
        return slot_label(slot)

    def _category_label(self, name: str) -> str:
        """A category's name as shown: the fallback group is translated
        and the user's own category names appear as written."""
        if name == UNCATEGORIZED:
            return self.tr("Uncategorized")
        return name

    # Population

    def schedule_refresh(self) -> None:
        self._refresh_timer.start()

    def refresh(self) -> None:
        # The column slots may have changed since the last refresh
        self._setup_columns()

        self._populating = True
        try:
            # The rows come back from the same mods, so the view keeps its place and selection
            anchor, offset, scroll = self._view_anchor()
            selected = [uuid for _row, uuid, _src in self._selected_center_rows()]
            self.tree.clear()
            self._uuid_rows.clear()
            self._cats = self._ordered_categories()

            rows: list[tuple[str, CustomListWidgetItem, bool]] = []
            seen: set[str] = set()
            for source_is_active, list_widget in (
                (True, self.mods_panel.active_mods_list),
                (False, self.mods_panel.inactive_mods_list),
            ):
                for item in list_widget.get_all_mod_list_items():
                    data = item.data(Qt.ItemDataRole.UserRole)
                    if data is None:
                        continue
                    uuid = data.path
                    if uuid in seen:
                        continue
                    seen.add(uuid)
                    rows.append((uuid, item, source_is_active))

            groups: dict[str, QTreeWidgetItem] = {}
            for category in self._cats:
                groups[category["name"]] = self._make_group_row(category)
            self._current_groups = groups
            self._fallback_category = {
                "name": UNCATEGORIZED,
                "color": "#5e6f88",
                "symbol": "",
                "mods": [],
            }
            if UNCATEGORIZED not in groups:
                groups[UNCATEGORIZED] = self._make_group_row(self._fallback_category)

            active_count = 0
            for uuid, source_item, is_active in rows:
                if is_active:
                    active_count += 1
                mod = self.mods_panel.metadata_controller.get_mod(uuid)
                display_name = getattr(mod, "name", None) or uuid
                package_id = str(getattr(mod, "package_id", "") or "")
                category = self._category_for(display_name, package_id)
                row = self._make_mod_row(
                    uuid, source_item, is_active, display_name, category
                )
                self._uuid_rows[uuid] = row

            for name, group in groups.items():
                # Rows sort within their group, which leaves the right panel's order alone
                if name in self._manual_order:
                    self._apply_manual_order(group, self._manual_order[name])
                else:
                    self._apply_group_sort(group)
                group.setText(
                    1, f"{self._category_label(name)}    {group.childCount()}"
                )
                self.tree.addTopLevelItem(group)
            self.tree.expandAll()
            self._update_counts(active_count)
            self._queue_folder_sizes()
            if self.settings.mod_type_filter:
                self._queue_csharp_scan()
            self._apply_search(self.search_box.text())
            self._restore_view(anchor, offset, scroll, groups)
            for uuid in selected:
                restored = self._uuid_rows.get(uuid)
                if restored is not None:
                    restored.setSelected(True)
            self.refresh_finished.emit()
        finally:
            self._populating = False

    def _view_anchor(self) -> tuple[tuple[str, str] | None, int, int]:
        """Where the view stands: the row at the top of the viewport by the
        key its rows carry, that row's distance below the top edge, and the
        scrollbar's own value."""
        item = self.tree.itemFromIndex(self.tree.indexAt(QPoint(0, 0)))
        bar = self.tree.verticalScrollBar()
        if item is None:
            return None, 0, bar.value()
        if _is_group_row(item):
            key = ("group", _group_name(item))
        else:
            key = ("mod", _row_uuid(item))
        return key, self.tree.visualItemRect(item).top(), bar.value()

    def _restore_view(
        self,
        anchor: tuple[str, str] | None,
        offset: int,
        scroll: int,
        groups: dict[str, QTreeWidgetItem],
    ) -> None:
        """Bring the view back where it stood before the rebuild: the
        anchored row at the top of the viewport when it still exists, and
        otherwise the scrollbar where it was."""
        row = None
        if anchor is not None:
            kind, name = anchor
            row = groups.get(name) if kind == "group" else self._uuid_rows.get(name)
        bar = self.tree.verticalScrollBar()
        if row is None or row.isHidden():
            bar.setValue(scroll)
            return
        self.tree.scrollToItem(row, QAbstractItemView.ScrollHint.PositionAtTop)
        # The tree scrolls by whole rows; a cut row is brought back only where Qt scrolls by pixels
        if (
            offset
            and self.tree.verticalScrollMode()
            == QAbstractItemView.ScrollMode.ScrollPerPixel
        ):
            bar.setValue(bar.value() - offset)

    def _ordered_categories(self) -> list[dict[str, Any]]:
        raw = self.categories.get("categories", [])
        ordered = []
        seen: set[str] = set()
        for category in raw:
            name = str(category.get("name", "")).strip()
            if not name or name in seen:
                continue
            seen.add(name)
            ordered.append(
                {
                    "name": name,
                    "color": str(category.get("color", "") or "#93a4bd"),
                    "symbol": str(category.get("symbol", "") or ""),
                    "mods": [str(m).casefold() for m in category.get("mods", [])],
                }
            )
        return ordered

    def _make_group_row(self, category: dict[str, Any]) -> QTreeWidgetItem:
        group = QTreeWidgetItem()
        group.setText(1, self._category_label(category["name"]))
        # A divider takes drops: mods dragged onto it join its category
        group.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsDropEnabled)
        group.setData(COL_NAME, Qt.ItemDataRole.UserRole, "group")
        group.setData(COL_NAME, Qt.ItemDataRole.UserRole + 1, category["name"])
        color = QColor(category["color"])
        symbol = _category_symbol(category)
        if not mod_marks.symbols_are_shown(self.settings):
            symbol = ""
        # The block carries the category's color, or none where that color has moved to the symbol
        ink = None
        if mod_marks.color_moves_to_the_symbol(self.settings, bool(symbol)):
            ink = shown_color(color)
            color = _neutral_block(ink)
        group.setData(COL_NAME, Qt.ItemDataRole.UserRole + 4, color)
        group.setData(COL_NAME, _ROLE_GROUP_SYMBOL, symbol)
        group.setData(COL_NAME, _ROLE_GROUP_INK, ink)
        return group

    def _category_for(self, display_name: str, package_id: str) -> dict[str, Any]:
        key_name = display_name.casefold()
        key_pid = package_id.casefold()
        for category in self._cats:
            if key_name in category["mods"] or (
                key_pid and key_pid in category["mods"]
            ):
                return category
        return self._fallback_category

    def _type_indicators(self, uuid: str, mod: object) -> tuple[list[QIcon], list[str]]:
        """The icons beside a row's name and their hover texts, in the
        classic row's order: git / steamcmd first, then the source icon
        by mod type, then C#/XML last (when the type filter is on)."""
        icons: list[QIcon] = []
        tooltips: list[str] = []
        mod_type = getattr(mod, "mod_type", None)
        # The classic row's own hover texts, through its class
        if mod_type == ModType.GIT:
            icons.append(ModListIcons.git_icon())
            tooltips.append(
                QCoreApplication.translate(
                    "ModListItemInner", "Local mod that contains a git repository"
                )
            )
        elif mod_type == ModType.STEAM_CMD:
            icons.append(ModListIcons.steamcmd_icon())
            tooltips.append(
                QCoreApplication.translate(
                    "ModListItemInner", "Local mod that can be used with SteamCMD"
                )
            )
        elif mod_type == ModType.LUDEON:
            icons.append(ModListIcons.ludeon_icon())
            tooltips.append(
                QCoreApplication.translate(
                    "ModListItemInner", "Official RimWorld content by Ludeon Studios"
                )
            )
        elif mod_type == ModType.LOCAL:
            icons.append(ModListIcons.local_icon())
            tooltips.append(
                QCoreApplication.translate("ModListItemInner", "Installed locally")
            )
        elif mod_type == ModType.STEAM_WORKSHOP:
            icons.append(ModListIcons.steam_icon())
            tooltips.append(
                QCoreApplication.translate("ModListItemInner", "Subscribed via Steam")
            )
        if self.settings.mod_type_filter:
            # An unknown flag adds nothing yet; the background read stamps the row when it lands
            is_csharp = self._csharp_flags.get(uuid)
            if is_csharp is True:
                icons.append(ModListIcons.csharp_icon())
                tooltips.append(
                    QCoreApplication.translate(
                        "ModListItemInner",
                        "Contains custom C# assemblies (custom code)",
                    )
                )
            elif is_csharp is False:
                icons.append(ModListIcons.xml_icon())
                tooltips.append(
                    QCoreApplication.translate(
                        "ModListItemInner", "Contains custom content (textures / XML)"
                    )
                )
        return [shown_icon(icon) for icon in icons], tooltips

    def _apply_type_indicators(
        self,
        row: QTreeWidgetItem,
        uuid: str,
        mod: object,
        data: object | None = None,
    ) -> None:
        icons, tooltips = self._type_indicators(uuid, mod)
        # The mod's symbol leads the row, before the icons of its type
        if data is None:
            data = row.data(COL_NAME, _ROLE_METADATA)
        symbol = str(getattr(data, "mod_symbol", "") or "")
        leading = (
            symbol_icon(symbol, self._symbol_color(data, uuid), 20)
            if symbol and mod_marks.symbols_are_shown(self.settings)
            else None
        )
        if leading is not None:
            icons.insert(0, leading)
            tooltips.insert(
                0, self.tr("Symbol: {name}").format(name=symbol_label(symbol))
            )
        row.setIcon(COL_NAME, self._combine_icons(icons) if icons else QIcon())
        # One hover text per icon in their combined order; the mod's own covers the rest
        row.setData(COL_NAME, Qt.ItemDataRole.UserRole + 3, tooltips)

    def _symbol_color(self, data: object, uuid: str) -> QColor:
        """The theme's text color for a row's symbol, or the mod's own
        color where Colored Symbols has moved it onto the symbol. A color
        of the mod's own that the settings hide leaves the symbol to the
        row's category."""
        if mod_marks.color_moves_to_the_symbol(self.settings, True):
            color = mod_marks.color_on_the_symbol(self.settings, data)
            if color is None and self._own_color_is_hidden(data):
                # A row the Modern UI has not painted takes its category's color, as any member does
                category = self.resolve_category(uuid)
                if category["name"] != UNCATEGORIZED:
                    color = QColor(category["color"])
            if color is not None:
                return shown_color(color)
        return QColor(current_palette().text)

    def _own_color_is_hidden(self, data: object) -> bool:
        """Whether the mod carries a color of its own that the settings
        hide: the color stays stored, and the row reads as its category's."""
        return bool(
            getattr(data, "mod_color_hand_picked", False)
        ) and not mod_marks.classic_colors_are_shown(self.settings)

    def _queue_csharp_scan(self) -> None:
        """Ask the background pass for every row whose C# flag has not
        been read since the last metadata refresh."""
        mods: dict[str, object] = {}
        for uuid in self._uuid_rows:
            if uuid in self._csharp_scan_requested:
                continue
            self._csharp_scan_requested.add(uuid)
            mod = self.mods_panel.metadata_controller.get_mod(uuid)
            if mod is not None:
                mods[uuid] = mod
        if not mods:
            return
        self._csharp_scan_seq += 1
        self._csharp_scan_worker.requested.emit(self._csharp_scan_seq, mods)

    def _on_csharp_scan_result(self, _request_id: int, flags: dict[str, bool]) -> None:
        self._csharp_flags.update(flags)
        if self.settings.mod_type_filter:
            for uuid in flags:
                row = self._uuid_rows.get(uuid)
                if row is not None:
                    mod = self.mods_panel.metadata_controller.get_mod(uuid)
                    self._apply_type_indicators(row, uuid, mod)
        if self.filter_button.filter_panel.filter_state.mod_type != "all":
            # Rows the popup's C# / XML choice hides may only be known now
            self._apply_search(self.search_box.text())

    def _make_mod_row(
        self,
        uuid: str,
        source_item: CustomListWidgetItem,
        is_active: bool,
        display_name: str,
        category: dict[str, Any],
    ) -> QTreeWidgetItem:
        group = self._current_groups[category["name"]]
        row = QTreeWidgetItem(group)
        row.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsUserCheckable
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsDragEnabled
        )
        row.setCheckState(
            COL_CHECK, Qt.CheckState.Checked if is_active else Qt.CheckState.Unchecked
        )
        row.setText(COL_NAME, display_name)
        mod = self.mods_panel.metadata_controller.get_mod(uuid)
        data = source_item.data(Qt.ItemDataRole.UserRole)
        self._apply_type_indicators(row, uuid, mod, data)
        # The classic row's hover text
        row.setToolTip(
            COL_NAME,
            self._build_name_tooltip(uuid, data, mod),
        )
        # Each data column shows its metadata field and carries a sort key for the header click
        for column_name in _DATA_COLUMNS:
            for column in self._slot_columns_of.get(column_name, ()):
                text, sort_key = self._column_text(uuid, column_name, data, mod)
                row.setText(column, text)
                row.setData(column, Qt.ItemDataRole.UserRole + 2, sort_key)
        # The delegate reads what it needs from its own index's roles, so each column stores them
        for column in self._default_columns:
            row.setData(column, Qt.ItemDataRole.UserRole, uuid)
            row.setData(column, Qt.ItemDataRole.UserRole + 1, source_item)
            row.setData(column, _ROLE_METADATA, data)
        self._apply_row_marks(row, is_active, data, category)
        # The slot shows RimSort's bundled status, the classic row's warning and error indicators
        if self._default_columns:
            data = source_item.data(Qt.ItemDataRole.UserRole)
            if data is not None:
                self._apply_status_icons(row, data)
        row.setData(COL_NAME, Qt.ItemDataRole.UserRole, uuid)
        row.setData(COL_NAME, Qt.ItemDataRole.UserRole + 1, source_item)
        row.setData(COL_NAME, _ROLE_METADATA, data)
        return row

    def _apply_row_marks(
        self,
        row: QTreeWidgetItem,
        is_active: bool,
        data: object | None,
        category: dict[str, Any],
    ) -> None:
        """What a row says beyond its text. A color the user picked for
        the mod colors its name and stands over its category's color
        while Classic Color Visibility shows it; an inactive mod's name
        is italic and muted where no color of its own is shown."""
        # Where the color moves onto a symbol or colors are hidden, the row itself paints none
        own_color = None
        if (
            getattr(data, "mod_color_hand_picked", False)
            and mod_marks.classic_colors_are_shown(self.settings)
            and mod_marks.color_stays_on_the_row(
                self.settings, bool(getattr(data, "mod_symbol", "") or "")
            )
        ):
            own_color = mod_marks.color_on_the_symbol(self.settings, data)
        if own_color is not None:
            row.setForeground(COL_NAME, QBrush(shown_color(own_color)))
        elif not is_active:
            font = QFont(self.tree.font())
            font.setItalic(True)
            row.setFont(COL_NAME, font)
            row.setForeground(COL_NAME, QBrush(QColor(current_palette().muted)))
        category_column = self._slot_col_index.get("Category")
        if category_column is None:
            return
        # The Category slot holds the name in the category's color, the mod's own color over it
        row.setText(category_column, self._category_label(category["name"]))
        if mod_marks.color_stays_on_the_row(
            self.settings, bool(_category_symbol(category))
        ):
            color = (
                shown_color(own_color)
                if own_color is not None
                else shown_color(QColor(category["color"]))
            )
            row.setForeground(category_column, QBrush(color))
        row.setToolTip(
            category_column,
            self.tr("Category: {name}").format(
                name=self._category_label(category["name"])
            ),
        )

    def _apply_status_icons(
        self, row: QTreeWidgetItem, data: CustomListWidgetItemMetadata
    ) -> None:
        """The Default column's indicator pair for one mod. A toggled
        warning hides the warning side; error indicators stay, so
        invalid mods never go silent."""
        if not self._default_columns:
            return
        if not (
            data.errors_warnings
            or data.errors
            or data.warnings
            or data.invalid
            or data.mismatch
        ):
            return
        icons = []
        tooltip_parts = []
        if data.invalid or data.errors:
            icons.append(shown_icon(ModListIcons.error_icon()))
            tooltip_parts.append(data.errors or data.errors_warnings)
        show_warning = (data.mismatch or data.warnings) and not data.warning_toggled
        if show_warning:
            icons.append(shown_icon(ModListIcons.warning_icon()))
            tooltip_parts.append(data.warnings or self.tr("Version mismatch detected"))
        if icons:
            combined = self._combine_icons(icons)
            for column in self._default_columns:
                row.setIcon(column, combined)
                row.setToolTip(column, "\n".join(tooltip_parts))

    def _column_text(
        self, uuid: str, column_name: str, data: object, mod: object
    ) -> tuple[str, int | str]:
        """(display text, sort key) for a data column. Sort keys are
        numeric where the field is numeric (timestamps, bytes)."""
        if column_name == "Mod/Game Version":
            mod_ver = str(
                getattr(mod, "mod_version", "") or getattr(mod, "version", "") or "-"
            )
            supported = getattr(mod, "supported_versions", None) or set()
            game = max(supported) if supported else "-"
            # The game version sorts first
            return f"{mod_ver} / {game}", f"{game}|{mod_ver}".casefold()
        if column_name == "Author":
            authors = getattr(mod, "authors", None) or []
            text = ", ".join(str(a) for a in authors)
            return (text or "-"), text.casefold()
        if column_name in ("Modified Time", "Workshop Updated"):
            # The folder's own change time, and the Workshop's last update
            if column_name == "Workshop Updated":
                ts = getattr(data, "updated_timestamp", None)
            else:
                ts = getattr(mod, "internal_time_touched", -1)
            ts = int(ts) if ts else -1
            if ts < 0:
                return "-", -1
            text = datetime.fromtimestamp(ts).strftime(  # noqa: DTZ006
                "%Y-%m-%d %H:%M"
            )
            return text, ts
        if column_name == "Folder Size":
            size = self._folder_sizes.get(uuid)
            if size is None:
                return "-", -1
            return self._human_size(size), size
        if column_name == "PackageId":
            text = str(getattr(mod, "package_id", "") or "-")
            return text, text.casefold()
        return "-", 0

    @staticmethod
    def _human_size(num_bytes: int) -> str:
        value = float(num_bytes)
        for unit in ("B", "KB", "MB", "GB"):
            if value < 1024 or unit == "GB":
                return f"{value:.1f} {unit}"
            value /= 1024
        return f"{value:.1f} GB"

    def _apply_group_sort(self, group: QTreeWidgetItem | None) -> None:
        """Sort one group's children by the active sort column, within the
        group only (the right panel's order never moves)."""
        if group is None:
            return
        column = self._sort_column

        def sort_key(child: QTreeWidgetItem) -> tuple[int, str, float]:
            if column == COL_NAME:
                return (0, child.text(COL_NAME).casefold(), 0.0)
            value = child.data(column, Qt.ItemDataRole.UserRole + 2)
            if isinstance(value, (int, float)):
                return (1, "", float(value))
            if isinstance(value, str) and value:
                return (0, value.casefold(), 0.0)
            return (0, child.text(column).casefold(), 0.0)

        self._sort_children(group, key=sort_key, reverse=self._sort_descending)

    def _sort_children(
        self,
        group: QTreeWidgetItem,
        key: Callable[[QTreeWidgetItem], Any],
        reverse: bool = False,
    ) -> None:
        """Order a group's rows by `key`, with the rows that were selected
        still selected: a row leaving the tree loses its selection."""
        rows = [group.child(index) for index in range(group.childCount())]
        selected = {
            _row_uuid(row) for row in rows if row is not None and row.isSelected()
        }
        children = group.takeChildren()
        children.sort(key=key, reverse=reverse)
        group.addChildren(children)
        for child in children:
            if _row_uuid(child) in selected:
                child.setSelected(True)

    def _apply_manual_order(self, group: QTreeWidgetItem, order: list[str]) -> None:
        """Keep the place the rows were dragged to; rows the order does not
        name follow in their computed order."""
        rank = {uuid: index for index, uuid in enumerate(order)}
        self._sort_children(group, key=lambda row: rank.get(_row_uuid(row), len(rank)))

    def _on_header_clicked(self, column: int) -> None:
        # Judged by the slot the column holds, not by its header text: the text is translated
        slot = self._slot_columns[column - 2] if column >= 2 else ""
        if column != COL_CHECK and slot not in (ALERTS, "Category"):
            # A sort puts every group back in the computed order
            self._manual_order.clear()
            if column == self._sort_column:
                self._sort_descending = not self._sort_descending
            else:
                self._sort_column = column
                self._sort_descending = False
            for index in range(self.tree.topLevelItemCount()):
                self._apply_group_sort(self.tree.topLevelItem(index))
        # The header moves its arrow to any clicked section, so it is set back to the sorted one
        self._show_sort()

    def _show_sort(self) -> None:
        self.tree.header().setSortIndicator(
            self._sort_column,
            (
                Qt.SortOrder.DescendingOrder
                if self._sort_descending
                else Qt.SortOrder.AscendingOrder
            ),
        )

    def _queue_folder_sizes(self) -> None:
        if "Folder Size" not in self._slot_col_index:
            return
        for uuid in self._uuid_rows:
            if uuid in self._folder_size_requested:
                continue
            self._folder_size_requested.add(uuid)
            self._folder_size_seq += 1
            self._folder_size_worker.requested.emit(uuid, self._folder_size_seq)

    def _on_folder_size_result(self, uuid: str, _request_id: int, size: object) -> None:
        size = int(cast("int", size) or 0)
        self._folder_sizes[uuid] = size
        row = self._uuid_rows.get(uuid)
        column = self._slot_col_index.get("Folder Size")
        if row is None or column is None:
            return
        row.setText(column, self._human_size(size))
        row.setData(column, Qt.ItemDataRole.UserRole + 2, size)

    def _build_name_tooltip(self, uuid: str, data: object, mod: object) -> str:
        """The classic row's hover text, as
        ModListItemInner.get_tool_tip_text builds it, without reading
        the disk."""
        not_specified = self.tr("Not specified")
        name = getattr(mod, "name", None) or not_specified
        tags = getattr(data, "mod_tags", None) or []
        tags_text = ", ".join(str(t) for t in tags) if tags else self.tr("None")
        authors = getattr(mod, "authors", None) or []
        authors_text = ", ".join(str(a) for a in authors) if authors else not_specified
        package_id = str(getattr(mod, "package_id", "") or not_specified)
        mod_version = str(getattr(mod, "mod_version", "") or not_specified)
        supported = getattr(mod, "supported_versions", None) or set()
        supported_text = (
            ", ".join(sorted(str(s) for s in supported)) if supported else not_specified
        )
        mod_path = str(getattr(mod, "mod_path", "") or not_specified)
        folder_size = self._folder_sizes.get(uuid)
        size_text = (
            self._human_size(folder_size)
            if folder_size is not None
            else self.tr("Not available")
        )
        # The info panel's labels are read through its class
        rows = [
            (self.tr("Mod:"), name),
            (QCoreApplication.translate("ModInfoPanel", "Tags:"), tags_text),
            (QCoreApplication.translate("ModInfoPanel", "Authors:"), authors_text),
            (QCoreApplication.translate("ModInfoPanel", "PackageID:"), package_id),
            (QCoreApplication.translate("ModInfoPanel", "Mod Version:"), mod_version),
            (self.tr("Supported Versions:"), supported_text),
            (QCoreApplication.translate("ModInfoPanel", "Path:"), mod_path),
            (QCoreApplication.translate("ModInfoPanel", "Folder Size:"), size_text),
        ]
        return "\n".join(f"{label} {value}" for label, value in rows)

    @staticmethod
    def _combine_icons(icons: list[QIcon]) -> QIcon:
        """Several icons painted side by side as one icon."""
        size = 20
        pixmap = QPixmap(size * len(icons), size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        for offset, icon in enumerate(icons):
            icon.paint(painter, offset * size, 0, size, size)
        painter.end()
        return QIcon(pixmap)

    def _update_counts(self, active_count: int) -> None:
        total = len(self._uuid_rows)
        self.count_label.setText(
            self.tr("{active} active of {total}").format(
                active=active_count, total=total
            )
        )
        self.active_count_changed.emit(active_count)

    # Interaction

    def _on_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._populating or self._moving_selection or column != COL_CHECK:
            return
        uuid = item.data(COL_NAME, Qt.ItemDataRole.UserRole)
        if not uuid:
            return
        source_item = _live_source_item(
            item.data(COL_NAME, Qt.ItemDataRole.UserRole + 1)
        )
        if source_item is None:
            return
        want_active = item.checkState(COL_CHECK) == Qt.CheckState.Checked
        data = item.data(COL_NAME, _ROLE_METADATA)
        if data is None:
            return
        is_active = data.list_type == "Active"
        if want_active == is_active:
            return
        # The toggled checkbox applies to the whole selection: the other selected mods move too
        self._move_mod(uuid, source_item, to_active=want_active)
        others = [
            (selected_row, row_uuid, row_source, row_data)
            for selected_row, row_uuid, row_source in self._selected_center_rows()
            if selected_row is not item
            and (row_data := row_source.data(Qt.ItemDataRole.UserRole)) is not None
            and (row_data.list_type == "Active") != want_active
        ]
        # Each checkbox set would re-enter the handler, so the rows are moved under one guard
        self._moving_selection = True
        try:
            for selected_row, row_uuid, row_source, _row_data in others:
                selected_row.setCheckState(
                    COL_CHECK,
                    Qt.CheckState.Checked if want_active else Qt.CheckState.Unchecked,
                )
                self._move_mod(row_uuid, row_source, to_active=want_active)
        finally:
            self._moving_selection = False

    def _move_mod(self, uuid: str, source_item: object, to_active: bool) -> None:
        active = self.mods_panel.active_mods_list
        inactive = self.mods_panel.inactive_mods_list
        src, dst = (inactive, active) if to_active else (active, inactive)
        if uuid not in src.paths:
            return
        index = src.paths.index(uuid)
        item = src.takeItem(index)
        src.paths.pop(index)
        dst.addItem(item)
        data = item.data(Qt.ItemDataRole.UserRole)
        if data is not None:
            data["list_type"] = "Active" if to_active else "Inactive"
            item.setData(Qt.ItemDataRole.UserRole, data)
        if to_active:
            self.mods_panel.update_count(list_type="Active")
        else:
            self.mods_panel.update_count(list_type="Inactive")
        self._update_counts(len(active.paths))

    def _on_current_changed(
        self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None
    ) -> None:
        if current is None or self._populating:
            return
        uuid = current.data(COL_NAME, Qt.ItemDataRole.UserRole)
        if not uuid or uuid == "group":
            # A group row holds its category's name, and the info panel takes list items only
            return
        source_item = _live_source_item(
            current.data(COL_NAME, Qt.ItemDataRole.UserRole + 1)
        )
        if source_item is not None:
            self.mod_info_signal.emit(uuid, source_item)

    def _search_text_for(self, uuid: str, row: QTreeWidgetItem) -> str:
        """The mod's text for the chosen search field, from real metadata."""
        key = self._search_key
        if key == "name":
            return row.text(COL_NAME)
        if key == "tags":
            data = row.data(COL_NAME, _ROLE_METADATA)
            tags = getattr(data, "mod_tags", None) or []
            return " ".join(str(t) for t in tags)
        mod = self.mods_panel.metadata_controller.get_mod(uuid)
        if mod is None:
            return ""
        value = getattr(mod, key, None)
        if isinstance(value, (list, set, tuple)):
            return " ".join(str(item) for item in value)
        return str(value or "")

    def _on_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        if item.data(COL_NAME, Qt.ItemDataRole.UserRole) == "group":
            item.setExpanded(not item.isExpanded())

    def _apply_search(self, text: str) -> None:
        needle = text.casefold().strip()
        filter_state = self.filter_button.filter_panel.filter_state
        sources_locked = filter_state.sources != FilterState.ALL_SOURCES
        type_locked = filter_state.mod_type != "all"
        if type_locked:
            self._queue_csharp_scan()
        for uuid, row in self._uuid_rows.items():
            haystack = self._search_text_for(uuid, row)
            hidden = bool(needle) and needle not in haystack.casefold()
            if not hidden and (sources_locked or type_locked):
                mod = self.mods_panel.metadata_controller.get_mod(uuid)
                type_fails = False
                if type_locked:
                    # A flag still being read keeps its row visible until the read lands
                    is_csharp = self._csharp_flags.get(uuid)
                    type_fails = is_csharp is not None and _type_rule_fails(
                        is_csharp, filter_state
                    )
                if (
                    sources_locked
                    and _source_filter_fails(mod, filter_state)
                    or type_fails
                ):
                    hidden = True
            if not hidden:
                data = row.data(COL_NAME, _ROLE_METADATA)
                mod_tags = set(getattr(data, "mod_tags", None) or [])
                hidden = not filter_state.matches_tags(mod_tags)
            row.setHidden(hidden)
        for index in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(index)
            if group is None:
                continue
            any_visible = any(
                (child := group.child(i)) is not None and not child.isHidden()
                for i in range(group.childCount())
            )
            group.setHidden(bool(needle) and not any_visible)

    def _selected_center_rows(
        self,
    ) -> Iterator[tuple[QTreeWidgetItem, str, Any]]:
        """(tree row, uuid, source list item) for every selected mod
        row; group rows and rows without a live backing item are
        skipped."""
        for selected_row in self.tree.selectedItems():
            row_uuid = selected_row.data(COL_NAME, Qt.ItemDataRole.UserRole)
            if not row_uuid or row_uuid == "group":
                continue
            row_source = _live_source_item(
                selected_row.data(COL_NAME, Qt.ItemDataRole.UserRole + 1)
            )
            if row_source is None:
                continue
            yield selected_row, str(row_uuid), row_source

    def _on_context_menu(self, pos: QPoint) -> None:
        """The center's menu is the clicked row's list's own menu, without
        its divider entry and with the center's category actions in a
        submenu after it. A chosen classic action is asked for once and run
        on each list's part of the selection."""
        item = self.tree.itemAt(pos)
        if item is None:
            return
        uuid = item.data(COL_NAME, Qt.ItemDataRole.UserRole)
        is_group = uuid == "group"
        if is_group:
            category_name = item.data(COL_NAME, Qt.ItemDataRole.UserRole + 1)
        else:
            # A mod row holds its source item in this role; the category's name is on its group row
            parent = item.parent()
            category_name = (
                parent.data(COL_NAME, Qt.ItemDataRole.UserRole + 1)
                if parent is not None
                else None
            )
        # A right click outside the selection leaves it, so the clicked row is selected alone first
        if not is_group and item not in self.tree.selectedItems():
            self.tree.clearSelection()
            item.setSelected(True)

        if is_group or not uuid:
            menu = QMenu()
            actions = self._category_actions(menu, category_name)
            chosen = menu.exec(QCursor.pos())
            if chosen in actions:
                self._run_category_action(*actions[chosen])
            return

        source_item = _live_source_item(
            item.data(COL_NAME, Qt.ItemDataRole.UserRole + 1)
        )
        if source_item is None:
            return
        source_list = source_item.listWidget()
        if not isinstance(source_list, ModListWidget):
            return
        # Each list's own selection is made to match, since its deletion actions read that
        by_list: dict[ModListWidget, list[CustomListWidgetItem]] = {}
        for _row, _row_uuid, row_source in self._selected_center_rows():
            list_widget = row_source.listWidget()
            if isinstance(list_widget, ModListWidget):
                by_list.setdefault(list_widget, []).append(row_source)
        for list_widget in (
            self.mods_panel.active_mods_list,
            self.mods_panel.inactive_mods_list,
        ):
            list_widget.clearSelection()
            for row_source in by_list.get(list_widget, []):
                row_source.setSelected(True)
        every = [row_source for part in by_list.values() for row_source in part]

        menu, action_ids = source_list.build_context_menu(by_list.get(source_list, []))
        for action, action_id in list(action_ids.items()):
            # Dividers belong to the right panel
            if action_id == ContextAction.ADD_DIVIDER:
                menu.removeAction(action)
                del action_ids[action]
        category_actions = self._append_center_actions(menu, category_name)
        chosen = menu.exec(QCursor.pos())
        if chosen is None:
            return
        if chosen in category_actions:
            kind, payload = category_actions[chosen]
            if kind == "assign":
                self._move_mods_to_category(
                    [row_uuid for _row, row_uuid, _src in self._selected_center_rows()],
                    payload or "",
                )
            else:
                self._run_category_action(kind, payload)
            return
        action_id = action_ids[chosen]
        if action_id.startswith(DELETION_ACTION_PREFIX):
            # The clicked row's list ran its own deletion; the other list's part follows
            for list_widget, part in by_list.items():
                if list_widget is not source_list:
                    list_widget.run_context_action(action_id, part)
            return
        answer = source_list.ask_context_action(action_id, every)
        for list_widget, part in by_list.items():
            list_widget.run_context_action(action_id, part, answer)
        if action_id in _MARK_ACTIONS:
            # The rows' colors and icons follow what the mods now carry
            self.schedule_refresh()

    def _category_actions(
        self, menu: QMenu, category_name: str | None
    ) -> dict[QAction, tuple[str, str | None]]:
        """Fill a menu with the category actions, each mapped to the kind of
        action it is and what it acts on. The two change actions rest on the
        fallback divider, which is no category of the user's."""
        actions: dict[QAction, tuple[str, str | None]] = {
            menu.addAction(self.tr("Add category divider")): ("divider", None),
            menu.addAction(self.tr("Change category divider color")): (
                "color",
                category_name,
            ),
            menu.addAction(self.tr("Match colors to categories")): ("match", None),
            menu.addAction(self.tr("Change category symbol")): (
                "symbol",
                category_name,
            ),
            menu.addAction(self.tr("Match symbols to categories")): (
                "match_symbols",
                None,
            ),
        }
        if category_name is None or category_name == UNCATEGORIZED:
            for action, (kind, _payload) in actions.items():
                if kind in ("color", "symbol"):
                    action.setEnabled(False)
        return actions

    def _run_category_action(self, kind: str, payload: str | None) -> None:
        if kind == "divider":
            self._add_category_divider()
        elif kind == "color":
            self._change_category_color(payload)
        elif kind == "match":
            self._match_colors_to_categories()
        elif kind == "symbol":
            self._change_category_symbol(payload)
        elif kind == "match_symbols":
            self._match_symbols_to_categories()

    def _append_center_actions(
        self, menu: QMenu, category_name: str | None
    ) -> dict[QAction, tuple[str, str | None]]:
        """Add the center's own entries after the classic ones: a Categories
        menu with the category actions, each mapped to the kind of action
        it is and what it acts on."""
        actions: dict[QAction, tuple[str, str | None]] = {}
        menu.addSeparator()
        categories_menu = menu.addMenu(self.tr("Categories"))
        assign_menu = categories_menu.addMenu(self.tr("Add mod to category"))
        for category in self.categories.get("categories", []):
            name = str(category.get("name", ""))
            if not name:
                continue
            actions[assign_menu.addAction(name)] = ("assign", name)
        categories_menu.addSeparator()
        actions.update(self._category_actions(categories_menu, category_name))
        return actions

    def _dragged_rows(self, mime: QMimeData) -> list[QTreeWidgetItem]:
        """The dragged mods' rows, when they all sit in one group."""
        rows: list[QTreeWidgetItem] = []
        for uuid in _dragged_uuids(mime):
            row = self._uuid_rows.get(uuid)
            if row is None:
                return []
            rows.append(row)
        if not rows or any(row.parent() is not rows[0].parent() for row in rows):
            return []
        return rows

    def _can_drop_rows(
        self, mime: QMimeData, target: QTreeWidgetItem, where: str
    ) -> bool:
        """A drop lands on another category's divider, or next to a row of
        the group the dragged mods already sit in."""
        dragged = self._dragged_rows(mime)
        if not dragged:
            return False
        group = dragged[0].parent()
        if _is_group_row(target):
            if where == "on":
                return _group_name(target) != _group_name(group)
            return target is group
        return target.parent() is group and target not in dragged

    def _drop_rows(self, mime: QMimeData, target: QTreeWidgetItem, where: str) -> None:
        dragged = self._dragged_rows(mime)
        if not dragged:
            return
        if _is_group_row(target) and where == "on":
            self._move_mods_to_category(_dragged_uuids(mime), _group_name(target))
            return
        group = dragged[0].parent()
        if group is None:
            return
        # The dragged rows leave first, so the target's place is counted among the rows that stay
        for row in dragged:
            group.removeChild(row)
        if _is_group_row(target):
            index = 0 if where == "above" else group.childCount()
        else:
            index = group.indexOfChild(target) + (1 if where == "below" else 0)
        for offset, row in enumerate(dragged):
            group.insertChild(index + offset, row)
        self._manual_order[_group_name(group)] = [
            _row_uuid(group.child(row)) for row in range(group.childCount())
        ]

    def _move_mods_to_category(self, uuids: list[str], category_name: str) -> None:
        """Put the dragged mods in the category whose divider they landed
        on, and save the categories file once."""
        moved = False
        for uuid in uuids:
            mod = self.mods_panel.metadata_controller.get_mod(uuid)
            moved = (
                self._assign_to_category(
                    category_name,
                    str(getattr(mod, "package_id", "") or ""),
                    str(getattr(mod, "name", "") or ""),
                )
                or moved
            )
        if moved:
            self._save_categories()

    def _assign_mod_to_category(
        self, category_name: str | None, package_id: str, display_name: str = ""
    ) -> None:
        if self._assign_to_category(category_name, package_id, display_name):
            self._save_categories()

    def _assign_to_category(
        self, category_name: str | None, package_id: str, display_name: str = ""
    ) -> bool:
        """Record one mod's membership in the categories data and return
        whether anything changed."""
        if not category_name or not package_id:
            return False
        # Membership may be a package id or a name, so both are cleared from the other categories
        stale = {package_id.casefold(), display_name.casefold()} - {""}
        changed = False
        for category in self.categories.get("categories", []):
            mods = category.setdefault("mods", [])
            if str(category.get("name", "")) == category_name:
                # A mod belongs to one category: the destination gains it
                if not any(str(m).casefold() in stale for m in mods):
                    mods.append(package_id)
                    changed = True
            else:
                # Every other category loses it, or _category_for keeps the older first match
                kept = [m for m in mods if str(m).casefold() not in stale]
                changed = changed or len(kept) != len(mods)
                category["mods"] = kept
        return changed

    def _save_categories(self) -> None:
        if save_categories(self.settings.categories_file, self.categories):
            self.refresh()

    def _add_category_divider(self) -> None:
        name, ok = QInputDialog.getText(
            self, self.tr("Add category divider"), self.tr("Category name:")
        )
        name = (name or "").strip()
        if not ok or not name:
            return
        existing = {
            str(c.get("name", "")).casefold()
            for c in self.categories.get("categories", [])
        }
        if name.casefold() in existing:
            return
        self.categories.setdefault("categories", []).append(
            {"name": name, "color": "#5e6f88", "mods": []}
        )
        if save_categories(self.settings.categories_file, self.categories):
            self.refresh()

    def _change_category_color(self, category_name: str | None) -> None:
        if not category_name or category_name == UNCATEGORIZED:
            return
        color = QColorDialog.getColor(parent=self)
        if not color.isValid():
            return
        for category in self.categories.get("categories", []):
            if str(category.get("name", "")) == category_name:
                category["color"] = color.name()
                break
        if save_categories(self.settings.categories_file, self.categories):
            self._sweep_category_color(category_name, color)
            self.refresh()

    def _iter_list_mods(
        self,
    ) -> Iterator[tuple[str, CustomListWidgetItemMetadata, dict[str, Any]]]:
        """(uuid, metadata, category) for every mod in both lists,
        with the category resolved from package id and display name."""
        for list_widget in (
            self.mods_panel.active_mods_list,
            self.mods_panel.inactive_mods_list,
        ):
            for item in list_widget.get_all_mod_list_items():
                data = item.data(Qt.ItemDataRole.UserRole)
                if data is None:
                    continue
                uuid = data.path
                yield uuid, data, self.resolve_category(uuid)

    def resolve_category(self, uuid: str) -> dict[str, Any]:
        """The category a mod belongs to, by its metadata lookup."""
        mod = self.mods_panel.metadata_controller.get_mod(uuid)
        display_name = getattr(mod, "name", None) or uuid
        package_id = str(getattr(mod, "package_id", "") or "")
        return self._category_for(display_name, package_id)

    def _sweep_category_color(self, category_name: str, color: QColor) -> None:
        """Recolor every member of the category that takes its color from
        it: the metadata in memory is updated and the classic rows are
        rebuilt, and nothing is stored, since the color comes from the
        category."""
        matched: dict[str, CustomListWidgetItemMetadata] = {}
        for uuid, data, category in self._iter_list_mods():
            if category["name"] != category_name:
                continue
            # A member with a hand-picked color keeps it, and the value stored with it
            if getattr(data, "mod_color_hand_picked", False):
                continue
            data.mod_color = QColor(color)
            matched[uuid] = data

        self._apply_mod_colors({uuid: QColor(color) for uuid in matched}, matched)

    def _match_colors_to_categories(self) -> None:
        """Every mod in both lists takes its category's color, and a mod
        outside every category returns to the default styling.
        Hand-picked colors are released, so the categories own the
        colors from here on."""
        colors: dict[str, QColor | None] = {}
        datas: dict[str, CustomListWidgetItemMetadata] = {}
        released: set[str] = set()
        for uuid, data, category in self._iter_list_mods():
            if getattr(data, "mod_color_hand_picked", False):
                data.mod_color_hand_picked = False
                released.add(uuid)
            if category["name"] == UNCATEGORIZED:
                color = None
            else:
                color = QColor(category["color"])
            data.mod_color = color
            colors[uuid] = color
            datas[uuid] = data

        self._apply_mod_colors(colors, datas, clear_overrides=released)

    def _apply_mod_colors(
        self,
        colors: dict[str, QColor | None],
        datas: dict[str, CustomListWidgetItemMetadata],
        clear_overrides: set[str] | None = None,
    ) -> None:
        """Rebuild the classic rows of the mods whose colors were changed
        in memory, releasing the given overrides in the auxiliary
        database first. Only releases reach the database: a stored color
        reads back as hand-picked after the next refresh, and a
        category's color is never stored."""
        if not colors:
            return
        if clear_overrides:
            auxdb_update_all_mod_colors(
                self.settings, {uuid: None for uuid in clear_overrides}
            )
        self._rebuild_rows(datas.values())

    def _rebuild_rows(self, datas: Iterable[CustomListWidgetItemMetadata]) -> None:
        """Rebuild the classic row widgets of the given mods and refresh
        the center, so both profiles show what their metadata now says."""
        for data in datas:
            if data is None:
                continue
            source_list = (
                self.mods_panel.active_mods_list
                if data.list_type == "Active"
                else self.mods_panel.inactive_mods_list
            )
            source_list.rebuild_item_widget_from_uuid(uuid=data.path)
        self.schedule_refresh()

    def _change_category_symbol(self, category_name: str | None) -> None:
        """Give the category a symbol of its own, or take it away for the
        choice of no symbol."""
        if not category_name or category_name == UNCATEGORIZED:
            return
        symbol = SymbolDialog.get_symbol(self)
        if symbol is None:
            return
        for category in self.categories.get("categories", []):
            if str(category.get("name", "")) == category_name:
                if symbol:
                    category["symbol"] = symbol
                else:
                    category.pop("symbol", None)
                break
        if save_categories(self.settings.categories_file, self.categories):
            self._sweep_category_symbol(category_name, symbol)
            self.refresh()

    def _sweep_category_symbol(self, category_name: str, symbol: str) -> None:
        """Give every member of the category that carries no symbol of
        its own the category's new symbol, in memory. Nothing is
        persisted, because the symbol derives from the category."""
        changed = [
            data
            for _uuid, data, category in self._iter_list_mods()
            if category["name"] == category_name
            and self._take_category_symbol(data, symbol)
        ]
        self._rebuild_rows(changed)

    @staticmethod
    def _take_category_symbol(data: CustomListWidgetItemMetadata, symbol: str) -> bool:
        """Give the metadata a category's symbol unless it carries one of
        its own; True when it changed."""
        if getattr(data, "mod_symbol_hand_picked", False):
            return False
        wanted = symbol or None
        if getattr(data, "mod_symbol", None) == wanted:
            return False
        data.mod_symbol = wanted
        return True

    def _match_symbols_to_categories(self) -> None:
        """Every mod takes its category's symbol across both lists, and
        one outside every category loses its symbol. Hand-picked symbols
        are released, so the categories own them from here on."""
        changed: list[CustomListWidgetItemMetadata] = []
        released: list[CustomListWidgetItemMetadata] = []
        for _uuid, data, category in self._iter_list_mods():
            if getattr(data, "mod_symbol_hand_picked", False):
                # Released first, so the category's symbol can take its place
                data.mod_symbol_hand_picked = False
                released.append(data)
            if self._take_category_symbol(data, _category_symbol(category)):
                changed.append(data)
        if released:
            auxdb_update_mod_symbols(
                self.settings, {data.path: None for data in released}
            )
        self._rebuild_rows([*changed, *released])
