#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""The list is drawn on one canvas: no child windows, and the wheel glides."""

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tkinter as tk

import customtkinter as ctk

import list_view


COLORS = {
    "card": "#141518", "card_hover": "#1e2126", "card_sel": "#242a33",
    "border": "#2b3038", "text": "#e6e8ec", "muted": "#9aa0aa",
    "subtle": "#6b7280", "accent": "#3b82f6", "accent_hover": "#2563eb",
    "on_accent": "#ffffff",
}
FONTS = {
    "name": ("Segoe UI", 15, "bold"), "small": ("Segoe UI", 12),
    "badge": ("Segoe UI", 11, "bold"), "button": ("Segoe UI", 13, "bold"),
    "panel": ("Segoe UI", 14, "bold"),
}


class _Owner:
    def __init__(self):
        self.actions = []

    def on_row_action(self, backup_id, action):
        self.actions.append((backup_id, action))


def _row(index, **overrides):
    row = {
        "id": f"b{index}",
        "name": f"Backup {index}",
        "badge": ("Ready · 2 days ago", "#12351f", "#4ade80"),
        "sources": "3 sources: Obrazy, cursor +1",
        "sources_color": "#9aa0aa",
        "target": "→  Backups/Backup.zip  ·  137,9 MB",
        "start": {"label": "Start", "action": "run", "fill": "#3b82f6",
                  "hover": "#2563eb", "text": "#ffffff", "outline": ""},
        "settings": "Open settings",
        "download": {"label": "Download", "action": "download",
                     "color": "#93c5fd", "enabled": True},
    }
    row.update(overrides)
    return row


class ListTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = ctk.CTk()
        except tk.TclError:
            raise unittest.SkipTest("brak okna")
        cls.root.geometry("900x420+40+40")
        cls.root.attributes("-alpha", 0.0)
        cls.root.update()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def _list(self, rows=8):
        owner = _Owner()
        widget = list_view.BackupList(self.root, owner, COLORS, FONTS)
        widget.pack(fill="both", expand=True)
        widget.set_rows([_row(i) for i in range(rows)])
        self.root.update()
        # the list waits for a real width before it draws
        end = time.perf_counter() + 0.5
        while time.perf_counter() < end and not widget._items:
            self.root.update()
            time.sleep(0.005)
        return widget, owner

    def _offset(self, widget):
        total = float(widget.canvas.cget("scrollregion").split()[3])
        return widget.canvas.yview()[0] * total

    def _pump(self, widget, seconds=0.5):
        offsets = []
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            self.root.update()
            offsets.append(self._offset(widget))
            time.sleep(0.004)
        return offsets

    def _tick_steps(self, widget, seconds=0.6):
        """Measure the movement of every single animation frame."""
        steps = []
        original = widget._scroll_tick

        def spy():
            total = float(widget.canvas.cget("scrollregion").split()[3])
            before = widget.canvas.yview()[0] * total
            original()
            steps.append(widget.canvas.yview()[0] * total - before)

        widget._scroll_tick = spy
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            self.root.update()
            time.sleep(0.003)
        widget._scroll_tick = original
        return steps

    def test_cards_are_images_on_one_canvas(self):
        """The bug was child windows; the fix is one bitmap per card, nothing to repaint."""
        widget, _ = self._list(rows=8)
        self.assertEqual(widget.canvas.winfo_children(), [],
                         "lista nie może trzymać widgetów-dzieci na canvasie")
        items = widget.canvas.find_all()
        self.assertEqual(len(items), 8, "jedna karta to jedna bitmapa")
        self.assertTrue(all(widget.canvas.type(i) == "image" for i in items),
                        "karty muszą być bitmapami, nie zbiorem elementów")
        widget.destroy()

    def test_one_notch_glides_to_twenty_pixels(self):
        widget, _ = self._list()
        widget.canvas.event_generate("<MouseWheel>", delta=-120, x=100, y=100)
        steps = [s for s in self._tick_steps(widget) if abs(s) > 0.01]
        self.assertGreaterEqual(len(steps), 2, "lista skoczyła jednym ruchem")
        self.assertLessEqual(max(abs(s) for s in steps),
                             list_view.BackupList.MAX_STEP + 0.01)
        self.assertAlmostEqual(self._offset(widget), 20.0, delta=1.5)
        widget.destroy()

    def test_fast_flick_is_a_continuous_glide(self):
        widget, _ = self._list()
        for _ in range(12):
            widget.canvas.event_generate("<MouseWheel>", delta=-120, x=100, y=100)
        steps = [s for s in self._tick_steps(widget, seconds=1.2) if abs(s) > 0.01]
        self.assertGreaterEqual(len(steps), 5)
        self.assertLessEqual(max(abs(s) for s in steps),
                             list_view.BackupList.MAX_STEP + 0.01)
        widget.destroy()

    def test_short_list_ignores_the_wheel(self):
        widget, _ = self._list(rows=1)
        widget.canvas.event_generate("<MouseWheel>", delta=-120, x=100, y=100)
        self._pump(widget, seconds=0.2)
        self.assertAlmostEqual(self._offset(widget), 0.0, delta=0.5)
        self.assertIsNone(widget._scroll_job)
        widget.destroy()

    def test_reset_scroll_stops_the_glide(self):
        widget, _ = self._list()
        for _ in range(6):
            widget.canvas.event_generate("<MouseWheel>", delta=-120, x=100, y=100)
        self.root.update()
        widget.reset_scroll()
        self.assertIsNone(widget._scroll_job)
        frozen = self._offset(widget)
        self._pump(widget, seconds=0.25)
        self.assertAlmostEqual(self._offset(widget), frozen, delta=0.5)
        widget.destroy()

    def test_clicking_start_reports_the_action(self):
        widget, owner = self._list()
        item = widget._items["b0"]
        hits = [h for h in widget._hits if h["action"] is not None]
        self.assertTrue(hits)
        # the first card's action buttons live in the top row, on the right
        row_hits = [h for h in widget._hits
                    if h["y1"] >= item["top"] and h["y2"] <= item["top"] + item["height"]]
        self.assertGreaterEqual(len(row_hits), 3, "karta ma trzy przyciski i checkbox")
        target = max(row_hits, key=lambda h: h["x1"])   # rightmost button is Start
        x = (target["x1"] + target["x2"]) / 2
        y = (target["y1"] + target["y2"]) / 2
        widget.canvas.event_generate("<Button-1>", x=x, y=y)
        self.root.update()
        self.assertEqual(owner.actions, [("b0", "run")])
        widget.destroy()

    def test_selected_row_keeps_the_scroll_position(self):
        widget, _ = self._list()
        for _ in range(4):
            widget.canvas.event_generate("<MouseWheel>", delta=-120, x=100, y=100)
        self._pump(widget, seconds=0.3)
        before = self._offset(widget)
        widget.set_selected({"b1"})
        self.root.update()
        self.assertAlmostEqual(self._offset(widget), before, delta=1.0)
        widget.destroy()


if __name__ == "__main__":
    unittest.main()
