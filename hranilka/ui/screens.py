"""Доступность экранов для окон Qt и диагностика изменений дисплеев."""
import logging

from PySide6.QtCore import QEventLoop, QObject, QRect, Signal, Slot
from PySide6.QtGui import QGuiApplication, QScreen
from shiboken6 import isValid

logger = logging.getLogger(__name__)


def primary_screen() -> QScreen | None:
    # При создании окна Qt требует действующий основной экран даже для подсказки.
    screen = QGuiApplication.primaryScreen()
    return screen if isinstance(screen, QScreen) and isValid(screen) else None


def available_areas() -> list[QRect]:
    """Снимок областей в логических координатах Qt, основной экран первым."""
    primary = primary_screen()
    if primary is None:
        return []
    areas = [primary.availableGeometry()]
    for screen in QGuiApplication.screens():
        if screen is not primary and isinstance(screen, QScreen) and isValid(screen):
            areas.append(screen.availableGeometry())
    return areas


class ScreenMonitor(QObject):
    changed = Signal()

    def __init__(self, app, parent):
        super().__init__(parent)
        self._tooltip_suppressed = False
        app.screenAdded.connect(self._added)
        app.screenRemoved.connect(self._removed)
        app.primaryScreenChanged.connect(self._primary_changed)
        self._log_state("Запуск")

    def wait_until_available(self) -> bool:
        """Перед обязательным окном ждём экран или завершение приложения."""
        if primary_screen() is not None:
            return True
        loop = QEventLoop()

        def resume():
            if primary_screen() is not None:
                loop.exit(1)

        available = self.changed.connect(resume)
        stopping = QGuiApplication.instance().aboutToQuit.connect(loop.quit)
        try:
            while primary_screen() is None:
                if loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents) != 1:
                    return False
        finally:
            QObject.disconnect(available)
            QObject.disconnect(stopping)
        return True

    def _log_state(self, event):
        available = primary_screen() is not None
        logger.info("%s. Экранов: %d, основной доступен: %s",
                    event, len(QGuiApplication.screens()), available)
        if available:
            self._tooltip_suppressed = False

    def _changed(self, event):
        self._log_state(event)
        self.changed.emit()

    @Slot()
    def _added(self):
        self._changed("Добавлен экран")

    @Slot()
    def _removed(self):
        self._changed("Отключён экран")

    @Slot()
    def _primary_changed(self):
        self._changed("Сменился основной экран")

    def suppress_tooltip(self) -> bool:
        if primary_screen() is not None:
            self._tooltip_suppressed = False
            return False
        if not self._tooltip_suppressed:
            self._log_state("Подсказка пропущена")
            self._tooltip_suppressed = True
        return True
