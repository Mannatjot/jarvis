"""Only one JARVIS at a time. A second launch tells the running one to show itself, then exits.

The lock is a named Windows mutex (freed by Windows if JARVIS crashes); the "show yourself" message
goes over a local named pipe (QLocalServer), which only programs on this PC can reach.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

log = logging.getLogger(__name__)

MUTEX = "Local\\JarvisAssistant"
SERVER = "jarvis-assistant"
_held: dict[str, int] = {}


def acquire(name: str = MUTEX) -> bool:
    import win32api
    import win32event
    import winerror
    handle = win32event.CreateMutex(None, False, name)
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        win32api.CloseHandle(handle)
        return False
    _held[name] = handle
    return True


def release(name: str = MUTEX) -> None:
    import win32api
    handle = _held.pop(name, None)
    if handle is not None:
        win32api.CloseHandle(handle)


def notify_running(server: str = SERVER, timeout_ms: int = 1500, message: str = "show") -> bool:
    """Ask the running JARVIS to show itself (or, with message="quit", to quit). False if none is listening."""
    sock = QLocalSocket()
    sock.connectToServer(server)
    if not sock.waitForConnected(timeout_ms):
        return False
    sock.write(message.encode("ascii") + b"\n")
    sock.flush()
    sock.waitForBytesWritten(timeout_ms)
    # Hanging up at once can drop the connection before the running JARVIS accepts it: wait for it to
    # read the line and hang up itself.
    if sock.state() != QLocalSocket.UnconnectedState:
        sock.waitForDisconnected(timeout_ms)
    sock.abort()
    return True


class ShowServer(QObject):
    show_requested = Signal()
    quit_requested = Signal()
    dashboard_requested = Signal()

    def __init__(self, name: str = SERVER):
        super().__init__()
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.UserAccessOption)     # this Windows user only
        QLocalServer.removeServer(name)
        if not self._server.listen(name):
            log.warning("couldn't listen for show requests: %s", self._server.errorString())
        self._server.newConnection.connect(self._accept)

    def _accept(self) -> None:
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            # The sender waits for us to hang up after reading its line. (Nothing is read on
            # "disconnected": that also fires while the socket is being destroyed.)
            sock.readyRead.connect(lambda s=sock: self._read(s))
            sock.disconnected.connect(sock.deleteLater)
            self._read(sock)

    def _read(self, sock: QLocalSocket) -> None:
        if not sock.bytesAvailable():
            return
        data = bytes(sock.readAll())
        sock.disconnectFromServer()                        # tells the sender it was heard
        if b"quit" in data:
            self.quit_requested.emit()
        elif b"dashboard" in data:
            self.dashboard_requested.emit()
        elif b"show" in data:
            self.show_requested.emit()

    def close(self) -> None:
        self._server.close()
