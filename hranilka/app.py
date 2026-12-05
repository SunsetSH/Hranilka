"""Bootstrap приложения (этап 6 реструктуризации): QApplication, иконка,
qasync-цикл asyncio+Qt, показ главного окна. Вынесен из main.py — корневой
main.py остался тонкой точкой входа (python main.py и PyInstaller)."""
import asyncio
import logging
import os
import sys
import threading
import traceback
from logging.handlers import RotatingFileHandler

import qasync
from PySide6.QtCore import QObject, Qt, QtMsgType, Signal, Slot, qInstallMessageHandler
from PySide6.QtGui import QIcon, QImageReader
from PySide6.QtWidgets import QApplication, QMessageBox

from hranilka import __version__
from hranilka.core import diagnostics
from hranilka.core.paths import BASE_DIR, RESOURCE_DIR
from hranilka.services import update_install
from hranilka.ui.main_window import MainWindow
from hranilka.ui import screens
from hranilka.ui.retro_style import RetroStyle


LOG_FILE_NAME = "hranilka.log"
_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_handling_error = False
_error_relay = None
_QT_LOG_LEVELS = {
    QtMsgType.QtInfoMsg: logging.INFO,
    QtMsgType.QtWarningMsg: logging.WARNING,
    QtMsgType.QtCriticalMsg: logging.ERROR,
    QtMsgType.QtFatalMsg: logging.CRITICAL,
}


def _on_qt_message(msg_type, _context, message) -> None:
    """Сообщения Qt — в общий лог: в сборке без консоли они иначе теряются."""
    level = _QT_LOG_LEVELS.get(msg_type)
    if level is not None:
        logging.log(level, "Qt: %s", message)


def setup_logging(log_dir=None) -> None:
    """Консоль + ротируемый файл (3 x 512 КБ) в BASE_DIR. Секреты в лог не
    пишутся: только сообщения и трейсбеки."""
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter(_LOG_FORMAT)
    if not any(isinstance(h, logging.StreamHandler)
               and not isinstance(h, RotatingFileHandler) for h in root.handlers):
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    path = (log_dir or BASE_DIR) / LOG_FILE_NAME
    try:
        fh = RotatingFileHandler(path, maxBytes=512 * 1024, backupCount=3,
                                 encoding="utf-8")
    except OSError as e:
        logging.warning("Лог-файл недоступен (%s): %s", path, e)
        return
    fh.setFormatter(fmt)
    root.addHandler(fh)


class _ErrorRelay(QObject):
    requested = Signal(str)

    def __init__(self, app):
        super().__init__(app)
        self.requested.connect(self.show_error, Qt.QueuedConnection)

    @Slot(str)
    def show_error(self, message):
        _show_error(message)


def _report_uncaught(exc_type, exc, tb) -> None:
    """Залогировать необработанное исключение и показать диалог."""
    if issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
        return
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    logging.critical("Необработанное исключение:\n%s", text)
    app = QApplication.instance()
    if _handling_error or app is None:
        return
    message = (f"{exc_type.__name__}: {exc}\n\nПодробности записаны в "
               f"{LOG_FILE_NAME} (рядом с программой).")
    if threading.current_thread() is not threading.main_thread():
        # Виджеты нельзя создавать вне GUI-потока: показываем диалог в нём.
        if _error_relay is not None:
            try:
                _error_relay.requested.emit(message)
            except RuntimeError:
                pass  # QApplication уже уничтожено, исключение записано выше.
        return
    _show_error(message)


def _show_error(message: str) -> None:
    global _handling_error
    if _handling_error or QApplication.closingDown() or screens.primary_screen() is None:
        return
    _handling_error = True
    try:
        QMessageBox.critical(None, "Хранилка: непредвиденная ошибка", message)
    except Exception:                                   # noqa: BLE001
        logging.exception("Не удалось показать диалог ошибки")
    finally:
        _handling_error = False


def install_excepthooks() -> None:
    sys.excepthook = _report_uncaught
    threading.excepthook = lambda a: _report_uncaught(
        a.exc_type, a.exc_value, a.exc_traceback)


def main() -> int:
    """Запуск приложения. Возвращает код выхода процесса."""
    setup_logging()
    diagnostics.enable_fault_log(BASE_DIR)
    install_excepthooks()
    diagnostics.install_hooks()
    qInstallMessageHandler(_on_qt_message)
    logging.info("Хранилка %s, Python %s, PID %d, сборка: %s", __version__,
                 sys.version.split()[0], os.getpid(), bool(getattr(sys, "frozen", False)))
    try:
        exit_code = _run()
        logging.info("Завершение, код %s", exit_code)
        return exit_code
    except SystemExit as e:           # StartupAborted из MainWindow.__init__
        code = e.code
        logging.info("Запуск прерван: %s (код %s)",
                     getattr(e, "reason", "") or "без причины", code)
        return code if isinstance(code, int) else (0 if code is None else 1)
    except Exception:                                   # noqa: BLE001
        _report_uncaught(*sys.exc_info())
        return 1


def _run() -> int:
    global _error_relay
    app = QApplication(sys.argv)
    _error_relay = _ErrorRelay(app)
    app.setStyle(RetroStyle("Fusion"))

    app_icon = QIcon()
    for size in (16, 32, 48, 64, 128, 256):
        app_icon.addFile(str(RESOURCE_DIR / "assets" / f"icon_{size}.png"))
    app.setWindowIcon(app_icon)

    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Hranilka.App")
    # Backstop против «decompression bomb» при декодировании (M3-05): ограничиваем
    # объём памяти на одно изображение. 256 МБ вмещают допустимые ~50 Мп (RGBA
    # ≈200 МБ), но отсекают аномально большие картинки из БД/бэкапа.
    QImageReader.setAllocationLimit(256)

    # Гибридный событийный цикл asyncio+Qt (qasync): asyncio-операции (async-доступ
    # к БД через db.run_async, фоновая загрузка картинок) выполняются в том же
    # цикле, что и Qt, поэтому UI остаётся отзывчивым. Цикл крутится до aboutToQuit
    # (закрытие последнего окна / app.quit()).
    event_loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(event_loop)
    event_loop.set_exception_handler(diagnostics.log_loop_exception)
    app_close_event = asyncio.Event()
    app.aboutToQuit.connect(app_close_event.set)

    update_install.confirm_startup(sys.argv)
    diagnostics.startup_stage("создание главного окна")
    window = MainWindow()
    if screens.primary_screen() is None:
        diagnostics.pause_watchdog()
        if not window._screens.wait_until_available():
            window.close()
            return 0
    window.show()
    window.register_session_notifications()
    diagnostics.startup_finished()

    with event_loop:
        event_loop.run_until_complete(app_close_event.wait())
    return update_install.finish_pending()
