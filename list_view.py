"""Backup list drawn as pre-rendered card images on one canvas.

Two problems live in a Tk list of widget rows, and both are structural:

* each CTkFrame/CTkButton/CTkLabel is a child window, so while a canvas holding
  them scrolls the OS moves and repaints those windows asynchronously — a card is
  briefly visible at its old and at its new place;
* even a canvas of plain items repaints all of them on every scroll step, which
  measures ~10 ms for a screen of cards. With a 12 ms frame budget the window sits
  half-painted most of the time, which is the smear the eye catches.

So a card is rendered once into a bitmap and the canvas only ever holds image
items: a scroll is a blit (~1.7 ms), never a repaint of the card contents. The
app still describes rows as plain dicts and clicks come back through
owner.on_row_action(row_id, action).
"""

import os
import sys
import tkinter as tk
from tkinter import font as tkfont

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFont, ImageTk

FONT_DIR = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")


def _font_file(bold):
    return os.path.join(FONT_DIR, "segoeuib.ttf" if bold else "segoeui.ttf")


class _Text:
    """CTk font sizes are pixels, so PIL and Tk must both use pixels here."""

    def __init__(self, spec, scale):
        family = spec[0]
        pixels = max(6, int(round(abs(spec[1]) * scale)))
        bold = "bold" in spec[2:]
        self.img = ImageFont.truetype(_font_file(bold), pixels)
        self.tk = tkfont.Font(family=family, size=-pixels,
                              weight="bold" if bold else "normal")
        self.linespace = self.tk.metrics("linespace")
        self.ascent = self.tk.metrics("ascent")

    def measure(self, text):
        return self.tk.measure(text)


class BackupList(tk.Frame):
    PAD = 8
    GAP = 10
    CARD_PAD_X = 16
    CARD_PAD_Y = 13
    SOURCES_TOP = 45
    LINE_PITCH = 28
    BOTTOM_PAD = 16
    RADIUS = 12
    BTN_H = 34
    BTN_RADIUS = 9
    CHECK = 18
    CHECK_RADIUS = 5
    FRAME_MS = 12
    EASE = 0.5
    MAX_STEP = 18
    MIN_STEP = 1.5

    def __init__(self, master, owner, colors, fonts, **kwargs):
        tk.Frame.__init__(self, master, bg=colors["card"], highlightthickness=0, **kwargs)
        self._owner = owner
        self._c = colors
        try:
            scale = max(1.0, float(ctk.ScalingTracker.get_widget_scaling(self)))
        except Exception:
            scale = max(1.0, self.winfo_fpixels("1i") / 96.0)
        self._scale = scale
        self._t = {key: _Text(spec, scale) for key, spec in fonts.items()}

        self._rows = []
        self._detail = {}
        self._items = {}
        self._photos = {}
        self._selected = set()
        self._hits = []
        self._hover = None
        self._width = 1
        self._scroll_target = None
        self._scroll_job = None
        self._last_seen = 0.0
        self._rebuild_job = None
        self._pending_draw = 0

        self.canvas = tk.Canvas(self, bg=colors["card"], highlightthickness=0, bd=0,
                                yscrollincrement=1, takefocus=0)
        self.scrollbar = ctk.CTkScrollbar(
            self, orientation="vertical", command=self._on_scrollbar,
            fg_color=colors["card"], button_color=colors["border"],
            button_hover_color=colors["subtle"], width=14)
        self.scrollbar.pack(side="right", fill="y", padx=(0, 2), pady=6)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        self.canvas.bind("<Configure>", self._on_configure)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Leave>", self._on_leave)
        self._top = self.winfo_toplevel()
        self._wheel_bind = self._top.bind("<MouseWheel>", self._on_wheel, add="+")
        self.bind("<Destroy>", self._on_destroy)

    # ------------------------------------------------------------------ api
    def set_rows(self, rows, selected=frozenset(), detail=None):
        self._rows = list(rows)
        self._selected = set(selected)
        self._detail = dict(detail or {})
        self.reset_scroll()
        self._pending_draw = 0
        self._draw()

    def set_selected(self, selected):
        self._selected = set(selected)
        if self._rows:
            self._draw()

    def set_detail(self, backup_id, text, color=None):
        self._detail[backup_id] = (text, color or self._c["subtle"])
        row = next((r for r in self._rows if r["id"] == backup_id), None)
        if row is None or backup_id not in self._items:
            return
        top = self._items[backup_id]["top"]
        old_height = self._items[backup_id]["height"]
        height = self._paint_row(row, top)
        if height - top != old_height:
            self._draw()

    def show_empty(self, title, subtitle, button_label, action="new"):
        width = self.canvas.winfo_width()
        if width <= 1:
            self._pending_draw += 1
            if self._pending_draw <= 20:
                self.after(25, lambda: self.show_empty(title, subtitle, button_label,
                                                       action))
                return
        self._pending_draw = 0
        self.reset_scroll()
        self._rows = []
        self._items = {}
        self._photos = {}
        self._hits = []
        self.canvas.delete("all")
        width = max(width, 320)
        cy = self._scaled(110)
        photo = self._render_empty(width, title, subtitle, button_label)
        self._photos["empty"] = ImageTk.PhotoImage(photo)
        self.canvas.create_image(0, cy, image=self._photos["empty"], anchor="nw")
        bw, bh = self._scaled(190), self._scaled(40)
        x = (width - bw) / 2
        y = cy + self._scaled(96)
        self._hit(x, y, x + bw, y + bh,
                  lambda: self._fire("", action), "hand2")
        self.canvas.configure(scrollregion=(0, 0, width, cy + photo.height + self._scaled(30)))
        self._update_scrollbar()

    def reset_scroll(self):
        self._cancel_scroll()
        self._scroll_target = None
        self._last_seen = 0.0

    # ------------------------------------------------------------- geometry
    def _scaled(self, value):
        return int(round(value * self._scale))

    def _metrics(self):
        try:
            x1, y1, x2, y2 = [float(v) for v in self.canvas.cget("scrollregion").split()]
        except (ValueError, tk.TclError):
            return None
        total = y2 - y1
        view = self.canvas.winfo_height()
        if total <= view or view <= 1:
            return None
        return total, total - view

    def _on_configure(self, event=None):
        width = self.canvas.winfo_width()
        if width == self._width:
            return
        self._width = width
        if self._rebuild_job is not None:
            try:
                self.after_cancel(self._rebuild_job)
            except tk.TclError:
                pass
        self._rebuild_job = self.after(30, self._rebuild)

    def _rebuild(self):
        self._rebuild_job = None
        if self._rows:
            self._draw()

    # -------------------------------------------------------------- drawing
    def _draw(self):
        width = self.canvas.winfo_width()
        if width <= 1:
            if self._pending_draw < 20:
                self._pending_draw += 1
                self.after(25, self._draw)
            return
        self.canvas.delete("all")
        self._items = {}
        self._photos = {}
        self._hits = []
        self._hover = None
        self._width = width
        self._pending_draw = 0
        if not self._rows:
            self.canvas.configure(scrollregion=(0, 0, width, 1))
            self._update_scrollbar()
            return
        top = self._scaled(self.PAD)
        for row in self._rows:
            top = self._paint_row(row, top) + self._scaled(self.GAP)
        self.canvas.configure(scrollregion=(0, 0, width, top))
        self._update_scrollbar()

    def _paint_row(self, row, top, hover=None):
        photo, height, hits = self._render_row(row, self._width, top, hover)
        key = row["id"]
        previous = self._items.get(key, {}).get("item")
        if previous is not None:
            self.canvas.delete(previous)
        self._photos[key] = ImageTk.PhotoImage(photo)
        item = self.canvas.create_image(0, top, image=self._photos[key], anchor="nw")
        self._hits = [h for h in self._hits if h.get("row") != key] + hits
        self._items[key] = {"item": item, "top": top, "height": height}
        return top + height

    def _render_row(self, row, width, top, hover=None):
        c = self._c
        s = self._scaled
        pad_x, pad_y = s(self.CARD_PAD_X), s(self.CARD_PAD_Y)
        btn_h, gap, check = s(self.BTN_H), s(8), s(self.CHECK)
        left = s(self.PAD)
        right = max(left + s(360), width - s(self.PAD) - 2)
        selected = row["id"] in self._selected

        badge_text, badge_fg, badge_text_color = row["badge"]
        name_font = self._t["name"]
        badge_font = self._t["badge"]
        small = self._t["small"]
        badge_w = badge_font.measure(badge_text) + s(18)

        info_x = left + pad_x + check + s(12)
        actions_x = right - pad_x
        start_w = s(row["start"].get("width", 100))
        settings_w = s(112)
        download = row.get("download")
        download_w = s(122) if download else 0
        info_right = actions_x - start_w - gap - settings_w - gap
        if download:
            info_right -= download_w + gap
        info_w = max(s(120), info_right - s(4) - info_x)

        shown_name = self._clip(row["name"], name_font, info_w - badge_w - s(14))
        sources_lines = self._wrap(row["sources"], small, info_w)
        detail_text, detail_color = self._detail.get(row["id"],
                                                    (row["target"], c["subtle"]))
        detail_lines = self._wrap(detail_text, small, info_w)

        line_pitch = s(self.LINE_PITCH)
        sources_top = s(self.SOURCES_TOP)
        detail_top = sources_top + len(sources_lines) * line_pitch
        height = max(detail_top + len(detail_lines) * line_pitch + s(self.BOTTOM_PAD),
                     btn_h + 2 * pad_y)
        photo = Image.new("RGB", (max(right + s(2), 1), height), c["card"])
        draw = ImageDraw.Draw(photo)

        draw.rounded_rectangle([left, 0, right, height - 1], s(self.RADIUS),
                               fill=c["card_sel"] if selected else c["card_hover"],
                               outline=c["accent"] if selected else c["border"])

        hits = []
        btn_y = max(pad_y, (height - btn_h) // 2)
        bx = actions_x - start_w
        self._button(draw, photo.size[0], bx, btn_y, start_w, btn_h,
                     row["start"], lambda: self._fire(row["id"], row["start"]["action"]),
                     hits, row["id"], top, hover=hover)
        bx -= settings_w + gap
        self._button(draw, photo.size[0], bx, btn_y, settings_w, btn_h,
                     {"label": row["settings"], "fill": "", "hover": c["card_sel"],
                      "text": c["muted"], "outline": c["border"], "font": "small"},
                     lambda: self._fire(row["id"], "settings"), hits, row["id"], top,
                     action_key="settings", hover=hover)
        bx -= download_w + gap if download else 0
        if download:
            self._button(draw, photo.size[0], bx, btn_y, download_w, btn_h,
                         {"label": download["label"], "fill": "",
                          "hover": c["card_sel"], "text": download["color"],
                          "outline": c["border"], "font": "small",
                          "enabled": download.get("enabled", True)},
                         lambda: self._fire(row["id"], download["action"]), hits,
                         row["id"], top, action_key="download", hover=hover)

        draw.rounded_rectangle([left + pad_x, btn_y + (btn_h - check) // 2,
                                left + pad_x + check, btn_y + (btn_h - check) // 2 + check],
                               s(self.CHECK_RADIUS),
                               fill=c["accent"] if selected else c["card_hover"],
                               outline=c["accent"] if selected else c["border"])
        if selected:
            draw.line([(left + pad_x + check * 0.28, btn_y + (btn_h - check) // 2 + check * 0.52),
                       (left + pad_x + check * 0.45, btn_y + (btn_h - check) // 2 + check * 0.7),
                       (left + pad_x + check * 0.75, btn_y + (btn_h - check) // 2 + check * 0.3)],
                      fill=c["on_accent"], width=max(2, s(2)))
        hits.append({"x1": left + pad_x, "y1": top + btn_y, "x2": left + pad_x + check,
                     "y2": top + btn_y + btn_h,
                     "action": lambda bid=row["id"]: self._fire(bid, "select"),
                     "cursor": "hand2", "row": row["id"]})

        self._text(draw, info_x, s(self.CARD_PAD_Y) - s(1), shown_name, name_font,
                   c["text"])
        badge_left = info_x + name_font.measure(shown_name) + s(10)
        badge_top = s(self.CARD_PAD_Y) - s(2)
        draw.rounded_rectangle([badge_left, badge_top, badge_left + badge_w,
                                badge_top + s(22)], s(6), fill=badge_fg)
        self._text(draw, badge_left + badge_w / 2, badge_top + s(11), badge_text,
                   badge_font, badge_text_color, center=True)

        y = s(self.SOURCES_TOP)
        for line in sources_lines:
            self._text(draw, info_x, y, line, small, row["sources_color"])
            y += line_pitch
        y = detail_top
        for line in detail_lines:
            self._text(draw, info_x, y, line, small, detail_color)
            y += line_pitch
        return photo, height, hits

    def _render_empty(self, width, title, subtitle, button_label):
        c = self._c
        s = self._scaled
        title_font, small_font = self._t["panel"], self._t["small"]
        lines = self._wrap(subtitle, small_font, int(width * 0.75))
        height = s(34) + len(lines) * small_font.linespace + s(96) + s(40) + s(16)
        photo = Image.new("RGB", (max(width, 64), height), c["card"])
        draw = ImageDraw.Draw(photo)
        self._text(draw, width / 2, 0, title, title_font, c["text"], center=True)
        y = s(34)
        for line in lines:
            self._text(draw, width / 2, y, line, small_font, c["muted"], center=True)
            y += small_font.linespace
        bw, bh = s(190), s(40)
        x = (width - bw) / 2
        draw.rounded_rectangle([x, y + s(30), x + bw, y + s(30) + bh], s(10),
                               fill=c["accent"])
        self._text(draw, x + bw / 2, y + s(30) + bh / 2, button_label,
                   self._t["button"], c["on_accent"], center=True)
        return photo

    def _button(self, draw, width, x, y, w, h, spec, action, hits, row_id, top,
                action_key=None, hover=None):
        c = self._c
        s = self._scaled
        enabled = spec.get("enabled", True)
        fill = spec.get("fill") or c["card_hover"]
        if hover is not None and hover.get("row") == row_id and \
                hover.get("hover_key") == (action_key or spec.get("action")):
            fill = spec.get("hover") or fill
        outline = spec.get("outline") or None
        text_color = spec.get("text") or c["text"]
        if not enabled:
            text_color = c["subtle"]
        draw.rounded_rectangle([x, y, x + w, y + h], s(self.BTN_RADIUS),
                               fill=fill, outline=outline)
        self._text(draw, x + w / 2, y + h / 2, spec["label"],
                   self._t[spec.get("font", "small")], text_color, center=True)
        if enabled:
            hits.append({"x1": x, "y1": top + y, "x2": x + w, "y2": top + y + h,
                         "action": action, "cursor": "hand2", "row": row_id,
                         "hover_key": action_key or spec.get("action"),
                         "rect": [x, y, x + w, y + h], "fill": fill,
                         "hover": spec.get("hover") or fill})

    def _text(self, draw, x, y, text, font, color, center=False):
        if center:
            draw.text((x, y), text, font=font.img, fill=color, anchor="mm")
        else:
            draw.text((x, y), text, font=font.img, fill=color, anchor="la")

    # ------------------------------------------------------------ hit tests
    def _hit(self, x1, y1, x2, y2, action, cursor):
        self._hits.append({"x1": x1, "y1": y1, "x2": x2, "y2": y2, "action": action,
                           "cursor": cursor, "row": None})

    def _hit_at(self, x, y):
        for hit in reversed(self._hits):
            if hit["x1"] <= x <= hit["x2"] and hit["y1"] <= y <= hit["y2"]:
                return hit
        return None

    def _on_motion(self, event):
        hit = self._hit_at(self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))
        previous = self._hover
        self._hover = hit
        self.canvas.configure(cursor=hit["cursor"] if hit is not None else "")
        if (hit or previous) and self._hover_key(hit) != self._hover_key(previous):
            self._repaint_hover(previous, hit)

    @staticmethod
    def _hover_key(hit):
        return (hit.get("row"), hit.get("hover_key")) if hit else None

    def _repaint_hover(self, previous, current):
        rows = {row["id"]: row for row in self._rows}
        for hit in (previous, current):
            if not hit:
                continue
            row_id = hit.get("row")
            if row_id in rows and row_id in self._items:
                hover = current if current and current.get("row") == row_id else None
                self._paint_row(rows[row_id], self._items[row_id]["top"], hover=hover)

    def _on_leave(self, event=None):
        self._hover = None
        self.canvas.configure(cursor="")

    def _on_click(self, event):
        hit = self._hit_at(self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))
        if hit is not None:
            hit["action"]()

    def _fire(self, backup_id, action):
        try:
            self._owner.on_row_action(backup_id, action)
        except Exception:
            pass

    # ------------------------------------------------------------- scrolling
    def _on_scrollbar(self, *args):
        self.reset_scroll()
        self.canvas.yview(*args)

    def _on_wheel(self, event):
        widget = getattr(event, "widget", None)
        if widget is not None:
            try:
                if widget.winfo_toplevel() is not self._top:
                    return
            except (tk.TclError, AttributeError):
                return
        self.wheel_pixels(-event.delta if sys.platform == "darwin" else -event.delta / 6.0)

    def wheel_pixels(self, pixels):
        self._add_wheel(pixels)

    def _add_wheel(self, pixels):
        metrics = self._metrics()
        if metrics is None:
            return
        total, limit = metrics
        current = self.canvas.yview()[0] * total
        if self._scroll_job is None or self._scroll_target is None:
            self._scroll_target = current
        elif abs(current - self._last_seen) > 1.5:
            self._scroll_target = current
        self._scroll_target = max(0.0, min(limit, self._scroll_target + pixels))
        self._last_seen = current
        if self._scroll_job is None:
            self._scroll_job = self.after(self.FRAME_MS, self._scroll_tick)

    def _scroll_tick(self):
        self._scroll_job = None
        metrics = self._metrics()
        if metrics is None:
            self._scroll_target = None
            return
        total, limit = metrics
        target = max(0.0, min(limit, self._scroll_target or 0.0))
        current = self.canvas.yview()[0] * total
        delta = target - current
        if abs(delta) < self.MIN_STEP:
            try:
                self.canvas.yview_moveto(target / total)
            except tk.TclError:
                return
            self._scroll_target = None
            self._last_seen = target
            return
        step = max(-self.MAX_STEP, min(self.MAX_STEP, delta * self.EASE))
        if abs(step) < self.MIN_STEP:
            step = self.MIN_STEP if delta > 0 else -self.MIN_STEP
        try:
            self.canvas.yview_moveto((current + step) / total)
        except tk.TclError:
            return
        self._last_seen = current + step
        self._scroll_job = self.after(self.FRAME_MS, self._scroll_tick)

    def _cancel_scroll(self):
        if self._scroll_job is not None:
            try:
                self.after_cancel(self._scroll_job)
            except tk.TclError:
                pass
            self._scroll_job = None

    def _update_scrollbar(self):
        needed = self._metrics() is not None
        if not needed:
            if self.scrollbar.winfo_manager():
                self.scrollbar.pack_forget()
            try:
                self.canvas.yview_moveto(0)
            except tk.TclError:
                pass
        elif not self.scrollbar.winfo_manager():
            self.scrollbar.pack(side="right", fill="y", padx=(0, 2), pady=6,
                                before=self.canvas)

    def _on_destroy(self, event=None):
        if event is not None and getattr(event, "widget", None) is not self:
            return
        self._cancel_scroll()
        try:
            if getattr(self, "_wheel_bind", None):
                self._top.unbind("<MouseWheel>", self._wheel_bind)
                self._wheel_bind = None
        except tk.TclError:
            pass
        if self._rebuild_job is not None:
            try:
                self.after_cancel(self._rebuild_job)
            except tk.TclError:
                pass
            self._rebuild_job = None

    def _clip(self, text, font, width):
        if font.measure(text) <= width:
            return text
        cut = text
        while cut and font.measure(cut + "…") > width:
            cut = cut[:-1]
        return (cut + "…") if cut else "…"

    def _wrap(self, text, font, width):
        words = str(text).split(" ")
        lines, line = [], ""
        for word in words:
            candidate = (line + " " + word).strip()
            if font.measure(candidate) <= width or not line:
                line = candidate
            else:
                lines.append(line)
                line = word
        if line:
            lines.append(line)
        return lines or [""]
