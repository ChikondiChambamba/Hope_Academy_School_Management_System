"""A frame that scrolls vertically when its content is taller than the window.

Usage::

    area = ScrollableFrame(parent)
    area.pack(fill='both', expand=True)
    ttk.Label(area.inner, text="...").pack()      # build content in .inner

When there is room, the content is stretched to fill the space (so tables with
expand=True still grow); when there is not, a scrollbar appears and the mouse
wheel scrolls the page. Tables, lists and text boxes under the pointer keep
their own wheel scrolling while they have something to scroll.
"""
import tkinter as tk
from tkinter import ttk

_SELF_SCROLLING = (ttk.Treeview, tk.Listbox, tk.Text)
_WHEEL_CONSUMERS = (ttk.Combobox, ttk.Spinbox, tk.Spinbox, ttk.Scale, tk.Scale)


class ScrollableFrame(ttk.Frame):
    def __init__(self, parent, **kwargs):
        super().__init__(parent, **kwargs)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        self.vbar = ttk.Scrollbar(self, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.canvas.pack(side='left', fill='both', expand=True)
        self.canvas.scrollable_owner = self
        self.inner = ttk.Frame(self.canvas)
        self._window = self.canvas.create_window(0, 0, window=self.inner, anchor='nw')
        self._bar_shown = False
        self._last = None
        self.canvas.bind('<Configure>', self._sync, add='+')
        self.inner.bind('<Configure>', self._sync, add='+')
        _install_wheel_handler(self)
        self.after(300, self._watch)

    def overflows(self):
        return self.inner.winfo_reqheight() > self.canvas.winfo_height() + 1

    def _sync(self, _event=None):
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if width <= 1 or height <= 1:
            return
        needed = self.inner.winfo_reqheight()
        state = (width, height, needed)
        if state == self._last:
            return
        self._last = state
        content_height = max(height, needed)
        self.canvas.itemconfigure(self._window, width=width, height=content_height)
        self.canvas.configure(scrollregion=(0, 0, width, content_height))
        show = needed > height + 1
        if show != self._bar_shown:
            self._bar_shown = show
            if show:
                self.vbar.pack(side='right', fill='y', before=self.canvas)
            else:
                self.vbar.pack_forget()
                self.canvas.yview_moveto(0)

    def _watch(self):
        # Content can grow without a <Configure> (the window item has a fixed
        # height), so re-check now and then while the page is on screen.
        try:
            if self.winfo_ismapped():
                self._sync()
            self.after(400, self._watch)
        except tk.TclError:
            pass  # destroyed

    def scroll(self, steps):
        if self.overflows():
            self.canvas.yview_scroll(steps, 'units')


def _can_scroll_itself(widget, steps):
    try:
        first, last = widget.yview()
    except (tk.TclError, AttributeError, ValueError):
        return False
    return (steps < 0 and first > 0) or (steps > 0 and last < 1)


def _on_wheel(event):
    if getattr(event, 'num', None) in (4, 5):
        steps = -1 if event.num == 4 else 1
    else:
        delta = getattr(event, 'delta', 0) or 0
        if not delta:
            return
        steps = -max(1, abs(delta) // 120) if delta > 0 else max(1, abs(delta) // 120)
    try:
        widget = event.widget.winfo_containing(event.x_root, event.y_root)
    except (tk.TclError, AttributeError, KeyError):
        return
    while widget is not None:
        if isinstance(widget, _WHEEL_CONSUMERS):
            return
        if isinstance(widget, _SELF_SCROLLING) and _can_scroll_itself(widget, steps):
            return  # the table/list scrolls itself
        owner = getattr(widget, 'scrollable_owner', None)
        if owner is not None and owner.overflows():
            owner.scroll(steps)
            return
        if isinstance(widget, tk.Canvas) and owner is None and _can_scroll_itself(widget, steps):
            return
        widget = widget.master


def _install_wheel_handler(widget):
    root = widget._root()
    if getattr(root, '_hope_wheel_installed', False):
        return
    root._hope_wheel_installed = True
    for sequence in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
        root.bind_all(sequence, _on_wheel, add='+')
