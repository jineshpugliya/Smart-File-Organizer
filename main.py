"""Smart File Organizer - entry point."""

from __future__ import annotations

import logging
import os
import sys
import threading
import traceback

# Keep Tesseract (OpenMP) from spawning one thread per core in every worker.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")

from core import __version__, config  # noqa: E402
from core.utils import setup_logging  # noqa: E402

log = logging.getLogger("main")
_MUTEX_HANDLE = None


def acquire_single_instance() -> bool:
    """Named mutex so two instances never write history at the same time."""
    global _MUTEX_HANDLE
    if os.name != "nt":
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        _MUTEX_HANDLE = kernel32.CreateMutexW(None, False, f"Local\\{config.APP_ID}_Instance")
        return kernel32.GetLastError() != 183      # ERROR_ALREADY_EXISTS
    except (AttributeError, OSError):
        return True


def set_app_user_model_id() -> None:
    """Gives the window its own taskbar icon instead of python.exe's."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(  # type: ignore
                f"{config.APP_ID}.App")
        except (AttributeError, OSError):
            pass


def install_exception_hooks() -> None:
    def handle(exc_type, exc, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        log.critical("Unhandled exception:\n%s", "".join(traceback.format_exception(exc_type,
                                                                                   exc, tb)))
    sys.excepthook = handle
    threading.excepthook = lambda args: handle(args.exc_type, args.exc_value,
                                               args.exc_traceback)


def main() -> int:
    log_file = setup_logging()
    install_exception_hooks()
    log.info("Starting %s %s (Python %s)", config.APP_NAME, __version__, sys.version.split()[0])

    if "--self-test" in sys.argv[1:]:
        # Headless diagnostics. The packaged exe has no console, so results also go
        # to the log and to self-test.txt next to it; the exit code is 0 / 1.
        from core.selftest import run_self_test
        ok, lines = run_self_test()
        report = "\n".join(lines)
        log.info("Self-test:\n%s", report)
        try:
            (log_file.parent / "self-test.txt").write_text(report + "\n", encoding="utf-8")
        except OSError:
            pass
        if sys.stdout is not None:
            print(report)
        return 0 if ok else 1

    if not acquire_single_instance():
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(config.APP_NAME, f"{config.APP_NAME} is already running.")
        root.destroy()
        return 0

    set_app_user_model_id()
    from ui.app_window import App

    app = App()

    def report_callback_exception(exc_type, exc, tb) -> None:
        log.error("UI callback error:\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))
        try:
            app.toast.show(f"Unexpected error: {exc}. Details in {log_file.name}.", "error", 6000)
        except Exception:  # noqa: BLE001
            pass

    app.report_callback_exception = report_callback_exception
    app.mainloop()
    log.info("Exited cleanly")
    return 0


if __name__ == "__main__":
    sys.exit(main())
