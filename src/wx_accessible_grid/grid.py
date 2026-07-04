"""``AccessibleGrid`` — a native, screen-reader-first data grid widget.

It wraps a ``wx.dataview.DataViewListCtrl``, which is a real native control on
every platform: ``NSTableView`` on macOS (so VoiceOver reads the table, its rows,
and each cell value out of the box, e.g. "Frequency, 146.520"), and the native
list view on Windows/GTK for NVDA and Orca. The screen reader does cell
navigation itself, so there is nothing to announce manually and no WebView.

(The earlier ``wx.ListCtrl`` report-mode version of this library was silent under
VoiceOver on macOS: `wx.ListCtrl` falls back to wx's generic custom-drawn
implementation there, which exposes nothing to NSAccessibility. DataViewListCtrl
wraps NSTableView instead, which carries Apple's accessibility for free.)

Add :attr:`control` to a sizer like any wx window. Editing and row actions are
host-driven: read the selection with :meth:`selected_rows`, act through your own
model, then call :meth:`refresh_rows` (or :meth:`refresh`) to repaint.
"""

from __future__ import annotations

from typing import Callable

import wx
import wx.dataview as dv

from wx_accessible_grid.model import GridModel, clamp_column

# Width hints -> pixel widths.
_WIDTH = {"narrow": 90, "wide": 200, "auto": 130}


class AccessibleGrid:
    """An accessible, native data grid backed by a :class:`GridModel`.

    Parameters
    ----------
    parent:
        Parent wx window.
    model:
        Your :class:`GridModel` subclass.
    label:
        Accessible name for the grid (set as the control's name).
    announce:
        Optional ``callable(str)`` that enables an app-level cell cursor. When
        given, the moved-to cell is voiced as ``"<value>, <column label>"`` (and,
        with ``cell_cursor``, rows as ``"<row label>, <value>"``) through this
        callback. This is for platforms where the native control does not
        announce a per-cell cursor itself (Windows/NVDA, where DataViewCtrl is
        wx's generic control; and macOS, where plain Left/Right reach the
        NSTableView and nothing native reads the cell).
    cell_cursor:
        When ``True`` (and ``announce`` is given), the grid owns **all four**
        arrow keys, keeping its own ``(row, column)`` cursor: Up/Down move by row
        and speak ``"<row label>, <current-column value>"`` — column-locked, so
        moving down a column reads only the row header plus that one cell, not
        the whole row. Crucially, arrowing does **not** change the native
        selection, so the screen reader does not fire its automatic full-row
        read; the host syncs selection to the cursor at action time via
        :meth:`sync_selection_to_cursor`. When ``False`` (the default), only
        Left/Right are owned (the row axis stays native), which is the original
        behavior.
    """

    def __init__(
        self,
        parent: wx.Window,
        model: GridModel,
        label: str = "Grid",
        announce: Callable[[str], None] | None = None,
        cell_cursor: bool = False,
    ) -> None:
        self._model = model
        self._columns = list(model.columns())
        self._announce = announce
        self._cell_cursor = cell_cursor and announce is not None
        self._current_col = 0
        self._cur_row = 0
        self._list = dv.DataViewListCtrl(parent, style=dv.DV_MULTIPLE | dv.DV_ROW_LINES)
        self._list.SetName(label)
        self._populate()
        if announce is not None:
            self._list.Bind(wx.EVT_KEY_DOWN, self._on_key_down)

    def _populate(self) -> None:
        """Rebuild columns and rows from the model. DataViewListCtrl is not a
        virtual control, so it stores the rows; for very large data, switch to a
        DataViewCtrl + custom model (out of scope here)."""
        self._list.ClearColumns()
        self._list.DeleteAllItems()
        for col in self._columns:
            self._list.AppendTextColumn(col.label, width=_WIDTH.get(col.width_hint, 130))
        for r in range(self._model.row_count()):
            self._list.AppendItem([self._model.cell_text(r, c.name) for c in self._columns])

    # -- access --------------------------------------------------------
    @property
    def control(self) -> dv.DataViewListCtrl:
        """The underlying ``wx.dataview.DataViewListCtrl``; add this to a sizer."""
        return self._list

    @property
    def model(self) -> GridModel:
        return self._model

    # -- cell cursor (opt-in, via announce) ----------------------------
    def current_column(self) -> int:
        """The 0-based index of the column the cell cursor is on (0 when the
        cursor is disabled)."""
        return self._current_col

    def current_cell(self) -> tuple[int, int] | None:
        """``(row, column_index)`` for the cell cursor, or ``None`` if no row is
        focused. Lets the host wire a per-cell action to the cursor position."""
        row = self._cursor_row()
        return None if row is None else (row, self._current_col)

    def _cursor_row(self) -> int | None:
        """The row the cursor is on: the app-owned row in ``cell_cursor`` mode
        (Up/Down don't move native selection there), else the native focused
        row (Left/Right-only mode, where the row axis is native)."""
        if self._cell_cursor:
            return self._cur_row if 0 <= self._cur_row < self._model.row_count() else None
        return self.focused_row()

    def _on_key_down(self, event: wx.KeyEvent) -> None:
        key = event.GetKeyCode()
        if key in (wx.WXK_LEFT, wx.WXK_RIGHT) and not event.HasAnyModifiers():
            delta = -1 if key == wx.WXK_LEFT else 1
            self._current_col = clamp_column(self._current_col, delta, len(self._columns))
            self._speak_current_cell()
            return  # consume: don't let the control do anything with Left/Right
        if (self._cell_cursor and key in (wx.WXK_UP, wx.WXK_DOWN)
                and not event.HasAnyModifiers()):
            self._move_row(-1 if key == wx.WXK_UP else 1)
            return  # consume: we scroll + speak without moving the native selection
        event.Skip()

    def _move_row(self, delta: int) -> None:
        """Move the app row cursor by ``delta``, scroll to it WITHOUT selecting,
        and speak the column-locked row text. Only in ``cell_cursor`` mode."""
        n = self._model.row_count()
        if n == 0:
            return
        self._cur_row = clamp_column(self._cur_row, delta, n)  # same clamp math
        self._list.EnsureVisible(self._list.RowToItem(self._cur_row))
        self._speak_row()

    def _speak_current_cell(self) -> None:
        """Left/Right: name the moved-to cell as ``"<value>, <column>"``."""
        if self._announce is None:
            return
        row = self._cursor_row()
        if row is None or not self._columns:
            return
        col = self._columns[self._current_col]
        value = self._model.cell_text(row, col.name)
        self._announce(f"{value if value else 'blank'}, {col.label}")

    def _speak_row(self) -> None:
        """Up/Down (column-locked): ``"<row label>, <current-column value>"`` —
        or just the row label when the cursor is on the row-header column, so it
        isn't said twice."""
        if self._announce is None or not self._columns:
            return
        label = self._model.row_label(self._cur_row)
        col = self._columns[self._current_col]
        if col.is_row_header:
            self._announce(label)
            return
        value = self._model.cell_text(self._cur_row, col.name)
        self._announce(f"{label}, {value if value else 'blank'}")

    def sync_selection_to_cursor(self) -> None:
        """Point the native current item at the cursor row, so a host action
        (edit / delete / context menu) targets what the user last arrowed to.
        Call this at action time: it moves the native selection, which the screen
        reader may read — acceptable then, unlike during arrowing. No-op unless in
        ``cell_cursor`` mode."""
        if not self._cell_cursor:
            return
        if 0 <= self._cur_row < self._model.row_count():
            self._list.SetCurrentItem(self._list.RowToItem(self._cur_row))

    # -- structure -----------------------------------------------------
    def set_columns(self) -> None:
        """Rebuild the columns and rows from the model. Use when the dataset's
        column *shape* changes (e.g. a different radio with a different feature
        set)."""
        self._columns = list(self._model.columns())
        self._current_col = 0
        self._cur_row = 0
        self._populate()

    # -- refresh -------------------------------------------------------
    def refresh(self) -> None:
        """Update every cell in place from the model, keeping the control and the
        screen reader's focus. Falls back to a full rebuild if the row count
        changed."""
        n = self._model.row_count()
        if n != self._list.GetItemCount():
            self._populate()
            self._cur_row = max(0, min(self._cur_row, max(0, n - 1)))  # keep in range
            return
        for r in range(n):
            for ci, col in enumerate(self._columns):
                self._list.SetTextValue(self._model.cell_text(r, col.name), r, ci)

    def refresh_rows(self, rows: list[int]) -> None:
        """Update just ``rows`` (their item indexes) in place after an edit."""
        n = self._list.GetItemCount()
        for r in rows:
            if 0 <= r < n:
                for ci, col in enumerate(self._columns):
                    self._list.SetTextValue(self._model.cell_text(r, col.name), r, ci)

    # -- selection / focus ---------------------------------------------
    def _current_row(self) -> int | None:
        item = self._list.GetCurrentItem()
        if not item.IsOk():
            return None
        row = self._list.ItemToRow(item)
        return row if row != wx.NOT_FOUND else None

    def selected_rows(self) -> list[int]:
        """Selected row indexes; falls back to the focused row when none are
        selected, so a single-row action still has a target."""
        rows = []
        for item in self._list.GetSelections():
            row = self._list.ItemToRow(item)
            if row != wx.NOT_FOUND:
                rows.append(row)
        if not rows:
            cur = self._cursor_row()  # cursor in cell_cursor mode, else native
            if cur is not None:
                rows = [cur]
        return sorted(rows)

    def focused_row(self) -> int | None:
        """The current row. In ``cell_cursor`` mode this is the app cursor (which
        Up/Down move without touching the native selection); otherwise it's the
        native current item."""
        if self._cell_cursor:
            n = self._model.row_count()
            return self._cur_row if 0 <= self._cur_row < n else None
        return self._current_row()

    def select_rows(self, rows: list[int]) -> None:
        """Replace the selection with exactly ``rows``."""
        self._list.UnselectAll()
        n = self._list.GetItemCount()
        for r in rows:
            if 0 <= r < n:
                self._list.SelectRow(r)

    def focus_row(self, row: int) -> None:
        """Move the focused (current) row to ``row``, make it visible, and ensure
        it is read.

        Sets the current item *before* taking focus: if focus arrived first the
        screen reader would announce the stale current row, then announce again
        after the move, a double/wrong announcement on go-to / find / post-edit.
        """
        if not (0 <= row < self._list.GetItemCount()):
            return
        # Keep the app cursor with an explicit focus move (go-to / find /
        # post-edit), so column-locked arrowing continues from the new row.
        self._cur_row = row
        item = self._list.RowToItem(row)
        self._list.SetCurrentItem(item)
        self._list.EnsureVisible(item)
        if wx.Window.FindFocus() is not self._list:
            self._list.SetFocus()
