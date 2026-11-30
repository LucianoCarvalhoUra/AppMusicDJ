"""Diálogos nativos do Windows (seletor de pasta)."""
from typing import Optional


def pick_folder(title: str, initial: Optional[str] = None) -> str:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        selected = filedialog.askdirectory(initialdir=initial or None, title=title)
    finally:
        root.destroy()
    return selected.replace("/", "\\") if selected else ""
