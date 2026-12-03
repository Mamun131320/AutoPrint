"""Windows system-tray host, request notifications, and sign-in startup setting."""

from __future__ import annotations

import logging
import os
import queue
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

from services import database as db

logger = logging.getLogger("auto_print.tray")
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_VALUE = "Auto Print"
_LEGACY_RUN_VALUE = "City Computer"


def _startup_command() -> str:
    if getattr(sys, "frozen", False):
        return subprocess.list2cmdline([sys.executable])

    pythonw = Path(sys.executable).with_name("pythonw.exe")
    executable = pythonw if pythonw.is_file() else Path(sys.executable)
    app_path = Path(__file__).resolve().parent.parent / "app.py"
    return subprocess.list2cmdline([str(executable), str(app_path)])


def set_startup_enabled(enabled: bool) -> None:
    """Add or remove the current user's Windows sign-in startup entry."""
    if os.name != "nt":
        raise OSError("Automatic startup is only available on Windows.")

    import winreg

    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE
    ) as key:
        try:
            winreg.DeleteValue(key, _LEGACY_RUN_VALUE)
        except FileNotFoundError:
            pass
        if enabled:
            winreg.SetValueEx(key, _RUN_VALUE, 0, winreg.REG_SZ, _startup_command())
        else:
            try:
                winreg.DeleteValue(key, _RUN_VALUE)
            except FileNotFoundError:
                pass


def run_tray(server, port: int) -> None:
    """Run the Windows tray message loop while serving HTTP on a worker thread."""
    import win32api
    import win32con
    import win32gui

    tray_message = win32con.WM_APP + 1
    notify_message = win32con.WM_APP + 2
    menu_open = 1001
    menu_exit = 1002
    taskbar_created = win32gui.RegisterWindowMessage("TaskbarCreated")
    pending_notifications: queue.Queue[tuple[str, str]] = queue.Queue()
    stop_event = threading.Event()
    server_stopped = False
    icon_path = Path(__file__).resolve().parent.parent / "assets" / "city_computer.ico"
    icon = win32gui.LoadImage(
        None,
        str(icon_path),
        win32con.IMAGE_ICON,
        0,
        0,
        win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE,
    )
    if not icon:
        raise OSError(f"Could not load the tray icon from {icon_path}.")
    instance = win32api.GetModuleHandle(None)
    class_name = "AutoPrintTrayWindow"

    def stop_server() -> None:
        nonlocal server_stopped
        if not server_stopped:
            server_stopped = True
            server.close()

    def show_notification(title: str, message: str) -> None:
        data = (
            hwnd,
            0,
            win32gui.NIF_INFO,
            0,
            icon,
            "",
            message[:255],
            title[:63],
            8000,
            win32gui.NIIF_INFO,
        )
        win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, data)

    def open_admin() -> None:
        try:
            webbrowser.open(f"http://127.0.0.1:{port}/admin")
        except webbrowser.Error:
            logger.exception("Could not open the Admin Panel in a browser.")

    def window_proc(window, message, wparam, lparam):
        if message == taskbar_created:
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, icon_data)
            return 0
        if message == tray_message:
            if lparam in (win32con.WM_LBUTTONUP, win32con.WM_LBUTTONDBLCLK):
                open_admin()
            elif lparam == win32con.WM_RBUTTONUP:
                menu = win32gui.CreatePopupMenu()
                win32gui.AppendMenu(menu, win32con.MF_STRING, menu_open, "Open Admin Panel")
                win32gui.AppendMenu(menu, win32con.MF_STRING, menu_exit, "Exit Auto Print")
                win32gui.SetForegroundWindow(window)
                win32gui.TrackPopupMenu(
                    menu,
                    win32con.TPM_LEFTALIGN,
                    win32gui.GetCursorPos()[0],
                    win32gui.GetCursorPos()[1],
                    0,
                    window,
                    None,
                )
                win32gui.PostMessage(window, win32con.WM_NULL, 0, 0)
            return 0
        if message == notify_message:
            while True:
                try:
                    title, text = pending_notifications.get_nowait()
                except queue.Empty:
                    break
                show_notification(title, text)
            return 0
        if message == win32con.WM_COMMAND:
            command = win32api.LOWORD(wparam)
            if command == menu_open:
                open_admin()
            elif command == menu_exit:
                stop_event.set()
                win32gui.DestroyWindow(window)
            return 0
        if message == win32con.WM_DESTROY:
            win32gui.Shell_NotifyIcon(
                win32gui.NIM_DELETE,
                (window, 0),
            )
            stop_event.set()
            stop_server()
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(window, message, wparam, lparam)

    window_class = win32gui.WNDCLASS()
    window_class.hInstance = instance
    window_class.lpszClassName = class_name
    window_class.lpfnWndProc = window_proc
    win32gui.RegisterClass(window_class)
    hwnd = win32gui.CreateWindow(
        class_name, "Auto Print", 0, 0, 0, 0, 0, 0, 0, instance, None
    )
    icon_data = (
        hwnd,
        0,
        win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
        tray_message,
        icon,
        "Auto Print Print Server",
    )
    try:
        win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, icon_data)
    except win32gui.error:
        win32gui.DestroyIcon(icon)
        raise

    def watch_new_jobs() -> None:
        try:
            jobs = db.list_jobs("all")
            last_job_id = max((job["id"] for job in jobs), default=0)
        except Exception:
            logger.exception("Could not initialize print-request notifications.")
            last_job_id = 0

        while not stop_event.wait(2.0):
            try:
                jobs = db.list_jobs("all")
                new_jobs = sorted(
                    (job for job in jobs if job["id"] > last_job_id),
                    key=lambda job: job["id"],
                )
                for job in new_jobs:
                    if job.get("upload_kind") == "photo":
                        photo_labels = {
                            "passport": "Passport photo",
                            "stamp": "Stamp photo",
                            "ask_admin": "Photo request",
                        }
                        message = (
                            f"Token #{job['token_number']}: "
                            f"{photo_labels.get(job.get('photo_kind'), 'Photo request')} - "
                            "download and prepare manually."
                        )
                    else:
                        message = f"Token #{job['token_number']}: {job['original_filename']}"
                    pending_notifications.put(
                        (
                            "New photo request" if job.get("upload_kind") == "photo" else "New print request",
                            message,
                        )
                    )
                    win32gui.PostMessage(hwnd, notify_message, 0, 0)
                    last_job_id = max(last_job_id, job["id"])
            except Exception:
                logger.exception("Print-request notification polling failed.")

    server_thread = threading.Thread(target=server.run, daemon=True, name="cc-http-server")
    server_thread.start()
    threading.Thread(target=watch_new_jobs, daemon=True, name="cc-tray-notifier").start()
    threading.Timer(1.5, open_admin).start()
    try:
        win32gui.PumpMessages()
    finally:
        stop_event.set()
        stop_server()
        server_thread.join(timeout=5)
        win32gui.DestroyIcon(icon)
