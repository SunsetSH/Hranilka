"""Подсказки дерева, восстановление экрана и время жизни окна настроек."""
import logging

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QRect, QTimer
from PySide6.QtGui import QGuiApplication, QHelpEvent
from PySide6.QtWidgets import QApplication, QDialog, QTreeWidgetItem, QToolTip

from hranilka.core import config
from hranilka.ui import main_window, screens, theme
from hranilka.ui.dialogs.settings.dialog import SettingsDialog


@pytest.fixture
def window(qapp, tmp_path, monkeypatch, dispose_window):
    settings = tmp_path / "config.json"
    settings.write_text('{"welcome_shown": true}', encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_FILE", settings)
    monkeypatch.setattr(main_window, "BASE_DIR", tmp_path)
    win = main_window.MainWindow()
    win.show()
    qapp.processEvents()
    # В общем QApplication могут остаться окна других тестов.
    # Учитываем только модальные диалоги проверяемого экземпляра.
    active_modal = QApplication.activeModalWidget

    def window_modal():
        modal = active_modal()
        owner = modal
        while owner is not None and owner is not win:
            owner = owner.parentWidget()
        return modal if owner is win else None

    monkeypatch.setattr(QApplication, "activeModalWidget", window_modal)
    yield win
    dispose_window(win)
    QCoreApplication.sendPostedEvents(win, QEvent.DeferredDelete)


def test_tree_tooltip_survives_missing_screen(window, monkeypatch, caplog):
    tree = window.tree
    item = QTreeWidgetItem(tree, ["sample"])
    item.setToolTip(0, "tree tooltip")
    viewport = tree.viewport()
    pos = tree.visualItemRect(item).center()

    def hover():
        event = QHelpEvent(QEvent.ToolTip, pos, viewport.mapToGlobal(pos))
        QApplication.sendEvent(viewport, event)

    with monkeypatch.context() as patch:
        patch.setattr(screens, "primary_screen", lambda: None)
        with caplog.at_level(logging.INFO):
            hover()
            hover()
        assert QToolTip.text() != "tree tooltip"
        assert caplog.text.count("Подсказка пропущена") == 1
    hover()
    assert QToolTip.text() == "tree tooltip"
    QToolTip.hideText()


def test_invalid_screen_objects(qapp, monkeypatch):
    actual = qapp.primaryScreen()
    other = QObject()
    monkeypatch.setattr(QGuiApplication, "screens", lambda: [other, actual])
    assert screens.available_areas() == [actual.availableGeometry()]
    for primary in (None, other):
        monkeypatch.setattr(QGuiApplication, "primaryScreen", lambda p=primary: p)
        assert not screens.available_areas()
    monkeypatch.setattr(QGuiApplication, "primaryScreen", lambda: actual)
    monkeypatch.setattr(screens, "isValid", lambda _: False)
    assert not screens.available_areas()


def test_settings_uses_parents_monitor_and_retains_geometry(window, monkeypatch):
    center = window.frameGeometry().center()
    left = QRect(center.x() - 1500, center.y() - 100, 800, 700)
    current = QRect(center - QPoint(100, 100), window.size())
    monkeypatch.setattr(screens, "available_areas", lambda: [left, current])
    dialog = SettingsDialog(window.config, window)
    assert dialog._available_geometry() == current
    monkeypatch.setattr(screens, "available_areas", lambda: [])
    assert dialog._available_geometry() == current
    dialog.force_close()


def test_deferred_settings_is_coalesced_and_cancelled_on_lock(window, monkeypatch):
    opened = []

    def run(dialog):
        opened.append(True)
        dialog.force_close()

    monkeypatch.setattr(window, "_run_settings_dialog", run)
    with monkeypatch.context() as patch:
        patch.setattr(screens, "primary_screen", lambda: None)
        for _ in range(3):
            window.open_settings()
        assert not window.findChildren(SettingsDialog)
    window._screens.changed.emit()
    window._screens.changed.emit()
    QApplication.processEvents()
    assert opened == [True]
    with monkeypatch.context() as patch:
        patch.setattr(screens, "primary_screen", lambda: None)
        window.open_settings()
        window._screens.changed.emit()  # восстановление уже в очереди Qt
        window._on_session_event()
    QApplication.processEvents()
    assert opened == [True]


def test_deferred_settings_survives_another_modal(window, monkeypatch):
    opened = []
    monkeypatch.setattr(window, "_run_settings_dialog", lambda dlg: opened.append(dlg))
    with monkeypatch.context() as patch:
        patch.setattr(screens, "primary_screen", lambda: None)
        window.open_settings()
    modal = QDialog(window)
    modal.open()
    window._screens.changed.emit()
    QApplication.processEvents()
    assert not opened and window._settings_pending
    modal.reject()
    QApplication.processEvents()
    assert len(opened) == 1 and not window._settings_pending


def test_required_window_waits_through_screen_changes(window, monkeypatch):
    actual = screens.primary_screen()
    screen = [None]
    monkeypatch.setattr(screens, "primary_screen", lambda: screen[0])

    def restore():
        screen[0] = actual
        window._screens.changed.emit()

    QTimer.singleShot(0, window._screens, window._screens.changed.emit)
    QTimer.singleShot(10, window._screens, restore)
    assert window._screens.wait_until_available() and screen[0] is actual


def test_reunlock_waits_for_screen_and_releases_password_dialog(window, monkeypatch):
    from hranilka.ui.dialogs.unlock import UnlockDialog

    password = "test-password"
    window.db.enable_encryption(password, "fast")
    window.db.lock()
    actual = screens.primary_screen()
    screen = [None]
    monkeypatch.setattr(screens, "primary_screen", lambda: screen[0])

    def restore():
        screen[0] = actual
        window._screens.changed.emit()

    execute = UnlockDialog.exec

    def enter_password(dialog):
        assert screen[0] is actual
        dialog._field.setText(password)
        QTimer.singleShot(0, dialog, dialog._attempt)
        QTimer.singleShot(5000, dialog, dialog.reject)
        return execute(dialog)

    monkeypatch.setattr(UnlockDialog, "exec", enter_password)
    QTimer.singleShot(0, window, restore)
    assert window._open_database(window)
    QCoreApplication.sendPostedEvents(window.findChild(UnlockDialog), QEvent.DeferredDelete)
    assert not window.findChildren(UnlockDialog)


def test_disposed_dialog_cancels_queued_layout(window, monkeypatch):
    dialog = theme.ThemedDialog(window.config, window)
    calls = []
    monkeypatch.setattr(dialog, "_relayout_after_show", lambda: calls.append(True))
    dialog.show()
    dialog.deleteLater()
    QCoreApplication.sendPostedEvents(dialog, QEvent.DeferredDelete)
    QApplication.processEvents()
    assert calls == []


def test_input_disposes_dialog_after_reading_result(window, monkeypatch):
    execute = theme.ThemedDialog.exec

    def accept(dialog):
        QTimer.singleShot(0, dialog, dialog.accept)
        return execute(dialog)

    monkeypatch.setattr(theme.ThemedDialog, "exec", accept)
    assert theme.themed_input(window.config, window, "Ввод", "Имя", "Иван") == ("Иван", True)
    dialog = window.findChild(theme.ThemedDialog)
    QCoreApplication.sendPostedEvents(dialog, QEvent.DeferredDelete)
    assert not window.findChildren(theme.ThemedDialog)


def test_closed_export_and_bin_dialogs_release_widgets(window, monkeypatch):
    execute = theme.ThemedDialog.exec

    def cancel(dialog):
        QTimer.singleShot(0, dialog, dialog.reject)
        return execute(dialog)

    monkeypatch.setattr(theme.ThemedDialog, "exec", cancel)
    node = {"type": "folder", "id": 1, "name": "Папка"}
    for action in (window.export_all, lambda: window.open_export(node),
                   lambda: window.open_selected_export([node]), window.open_bin):
        action()
        dialog = window.findChild(theme.ThemedDialog)
        QCoreApplication.sendPostedEvents(dialog, QEvent.DeferredDelete)
        assert not window.findChildren(theme.ThemedDialog)


def test_welcome_waits_when_screen_disappears_before_first_show(window, monkeypatch):
    from PySide6.QtTest import QTest
    from hranilka.ui.welcome import WelcomeDialog

    window.config.set("welcome_shown", False)
    with monkeypatch.context() as patch:
        patch.setattr(screens, "primary_screen", lambda: None)
        window._maybe_show_welcome()
        assert not window.findChildren(WelcomeDialog)
        assert not window.config.get("welcome_shown")
    for _ in range(60):
        if window.findChild(WelcomeDialog) is not None:
            break
        QTest.qWait(50)
    assert window.config.get("welcome_shown")
    window.findChild(WelcomeDialog).force_close()


def test_repeated_settings_dialogs_are_disposed(window, monkeypatch):
    before = len(window.findChildren(SettingsDialog))
    closed = []
    actions = ("_apply_settings", "reject", "close")
    execute = SettingsDialog.exec

    def open_and_close(dialog):
        action = actions[len(closed) % len(actions)]
        QTimer.singleShot(0, dialog, getattr(dialog, action))
        result = execute(dialog)
        closed.append(action)
        return result

    monkeypatch.setattr(SettingsDialog, "exec", open_and_close)
    for _ in range(20):
        window.open_settings()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert len(window.findChildren(SettingsDialog)) == before
    assert len(closed) == 20


@pytest.mark.parametrize("method", ["_setup_ui", "set_db"])
def test_settings_setup_error_releases_dialog_and_preview(window, monkeypatch, method):
    def fail(*args):
        raise RuntimeError("test setup")

    monkeypatch.setattr(SettingsDialog, method, fail)
    with pytest.raises(RuntimeError, match="test setup"):
        window.open_settings()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not window.findChildren(SettingsDialog)
    assert window.config._preview_committed is None
