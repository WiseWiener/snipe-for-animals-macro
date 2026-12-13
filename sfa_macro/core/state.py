"""Engine status and recognised game states."""
from __future__ import annotations

from enum import Enum


class EngineStatus(str, Enum):
    STOPPED = "Stopped"
    RUNNING = "Running"
    WAITING = "Waiting"      # running, but nothing to watch (no window / minimized / loading)
    PAUSED = "Paused"
    STOPPING = "Stopping"
    ERROR = "Error"


class GameState(str, Enum):
    UNKNOWN = "Unknown"
    NO_WINDOW = "Roblox not found"
    MINIMIZED = "Roblox minimized"
    LOADING = "Loading"
    DISCONNECTED = "Disconnected"
    DIALOG = "Watched image on screen"
    TRAINING = "Training"
    TRAINING_STALLED = "Range not increasing"
    RANGE_NOT_VISIBLE = "Range bar not visible"
    IN_GAME = "In game"


class StopRequested(Exception):
    """Raised inside a module to unwind because the user paused/stopped."""


class InputBlocked(Exception):
    """Safety layer refused to send an input (focus lost, outside window, ...)."""


class UserOverride(InputBlocked):
    """The user moved the mouse: hand control back immediately."""


class PauseRequested(Exception):
    """A module wants the engine paused and the user notified."""

    def __init__(self, reason: str, notify: bool = True):
        super().__init__(reason)
        self.reason = reason
        self.notify = notify


class ModuleStuck(PauseRequested):
    """A module could not reach its expected state; diagnostics are saved."""
