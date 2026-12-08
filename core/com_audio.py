"""Thread-safe CoreAudio COM helper running all pycaw/comtypes calls on one persistent thread.

Calling ``comtypes.CoUninitialize()`` on short-lived worker threads leaves live COM
interface pointers whose delayed ``IUnknown::Release()`` during GC triggers an
access violation (``0xc0000005``) in ``_ctypes.pyd``. Initializing COM once on a
dedicated single-thread executor eliminates that crash completely.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
from typing import Any, Callable, TypeVar

_T = TypeVar("_T")

_EXECUTOR_LOCK = threading.Lock()
_COM_EXECUTOR: ThreadPoolExecutor | None = None
_TLS = threading.local()


def _get_executor() -> ThreadPoolExecutor:
    global _COM_EXECUTOR
    with _EXECUTOR_LOCK:
        if _COM_EXECUTOR is None:
            _COM_EXECUTOR = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="nuvos-com"
            )
        return _COM_EXECUTOR


def _ensure_com_initialized() -> None:
    if getattr(_TLS, "initialized", False):
        return
    import comtypes

    try:
        comtypes.CoInitialize()
    except OSError:
        # Apartment already initialized on this thread.
        pass
    _TLS.initialized = True


def run_in_com_thread(fn: Callable[[], _T], default: _T) -> _T:
    """Execute *fn* on the dedicated persistent COM worker thread."""
    def _task() -> _T:
        _ensure_com_initialized()
        return fn()

    try:
        fut = _get_executor().submit(_task)
        return fut.result(timeout=5.0)
    except Exception:
        return default


def _get_endpoint_volume(is_capture: bool) -> Any:
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, EDataFlow, ERole, IAudioEndpointVolume

    flow = EDataFlow.eCapture.value if is_capture else EDataFlow.eRender.value
    enum = AudioUtilities.GetDeviceEnumerator()
    dev = enum.GetDefaultAudioEndpoint(flow, ERole.eConsole.value)
    iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return iface.QueryInterface(IAudioEndpointVolume)


def get_default_mic_status() -> dict[str, Any]:
    """Return mute and volume state of the default Windows capture endpoint."""
    def _do() -> dict[str, Any]:
        vol = _get_endpoint_volume(is_capture=True)
        return {
            "muted": bool(vol.GetMute()),
            "volume_percent": int(round(float(vol.GetMasterVolumeLevelScalar()) * 100)),
        }

    return run_in_com_thread(_do, default={"muted": None, "volume_percent": None})


def unmute_default_mic() -> bool:
    """Unmute the default Windows capture endpoint and return whether it is now unmuted."""
    def _do() -> bool:
        vol = _get_endpoint_volume(is_capture=True)
        vol.SetMute(0, None)
        if float(vol.GetMasterVolumeLevelScalar()) == 0.0:
            vol.SetMasterVolumeLevelScalar(0.75, None)
        return int(vol.GetMute()) == 0

    return run_in_com_thread(_do, default=False)


def get_speaker_volume_state() -> tuple[int, bool]:
    """Return ``(volume_percent, is_muted)`` for the default Windows render endpoint."""
    def _do() -> tuple[int, bool]:
        vol = _get_endpoint_volume(is_capture=False)
        scalar = float(vol.GetMasterVolumeLevelScalar())
        muted = bool(vol.GetMute())
        return (round(scalar * 100), muted)

    return run_in_com_thread(_do, default=(-1, False))


def set_speaker_volume_level(level: int) -> bool:
    """Set master render volume (0-100) and unmute when level > 0."""
    clamped = max(0, min(100, int(level)))

    def _do() -> bool:
        vol = _get_endpoint_volume(is_capture=False)
        vol.SetMasterVolumeLevelScalar(clamped / 100.0, None)
        if clamped > 0 and vol.GetMute():
            vol.SetMute(0, None)
        return True

    return run_in_com_thread(_do, default=False)


def set_speaker_mute(mute: bool | None = None) -> tuple[bool, bool]:
    """Mute, unmute, or toggle the default render endpoint; returns ``(ok, final_muted)``."""
    def _do() -> tuple[bool, bool]:
        vol = _get_endpoint_volume(is_capture=False)
        current = bool(vol.GetMute())
        target = (not current) if mute is None else bool(mute)
        vol.SetMute(1 if target else 0, None)
        return (True, target)

    return run_in_com_thread(_do, default=(False, False))
