"""Windows hardware, audio, wireless, battery, and power controls."""

from __future__ import annotations

import ctypes
import logging
import subprocess

import psutil
import screen_brightness_control as sbc

from core.com_audio import (
    get_speaker_volume_state,
    set_speaker_mute,
    set_speaker_volume_level,
)
from tools.registry import ToolDefinition

logger = logging.getLogger("nuvos.tools.system")


def get_brightness() -> str:
    """Return current screen brightness percentage."""
    try:
        levels = sbc.get_brightness()
        if isinstance(levels, list) and levels:
            return f"Screen brightness is currently {levels[0]}%."
        return f"Screen brightness is currently {levels}%."
    except Exception as exc:
        # WMI fallback
        try:
            ps = (
                "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness)"
                ".CurrentBrightness"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=5,
            )
            val = res.stdout.strip()
            if res.returncode == 0 and val:
                return f"Screen brightness is currently {val}%."
        except Exception:
            pass
        return f"Unable to read screen brightness: {exc}"


def set_brightness(level: int) -> str:
    """Set screen brightness (0-100%)."""
    clamped = max(0, min(100, int(level)))
    try:
        sbc.set_brightness(clamped)
        return f"Screen brightness set to {clamped}%."
    except Exception as exc:
        try:
            ps = (
                f"(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods)"
                f".WmiSetBrightness(1, {clamped})"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=6,
            )
            if res.returncode == 0:
                return f"Screen brightness set to {clamped}%."
        except Exception:
            pass
        return f"Failed to set screen brightness: {exc}"


def get_volume() -> str:
    """Get current system master volume percentage and mute status."""
    pct, muted = get_speaker_volume_state()
    if pct < 0:
        return "Failed to read volume."
    state = "muted" if muted else "unmuted"
    return f"System volume is {pct}% ({state})."


def set_volume(level: int) -> str:
    """Set system master volume (0-100%)."""
    clamped = max(0, min(100, int(level)))
    if set_speaker_volume_level(clamped):
        return f"System volume set to {clamped}%."
    return "Failed to set volume."


def toggle_mute(mute: bool | None = None) -> str:
    """Mute, unmute, or toggle system audio."""
    ok, target = set_speaker_mute(mute)
    if not ok:
        return "Failed to change mute state."
    return "System audio muted." if target else "System audio unmuted."


def toggle_wireless(radio: str, state: str) -> str:
    """Turn Wi-Fi or Bluetooth on or off using Windows WinRT Radio API."""
    radio_norm = radio.strip().lower()
    state_norm = state.strip().lower()
    if radio_norm not in {"wifi", "wi-fi", "bluetooth"}:
        return "Radio must be 'wifi' or 'bluetooth'."
    if state_norm not in {"on", "off"}:
        return "State must be 'on' or 'off'."

    kind = "WiFi" if "wi" in radio_norm else "Bluetooth"
    target_state = "On" if state_norm == "on" else "Off"

    ps_script = f"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
}})[0]
function Await($WinRtTask, $ResultType) {{
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}}
[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioState,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
$access = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$target = $radios | Where-Object {{ $_.Kind -eq '{kind}' }} | Select-Object -First 1
if (-not $target) {{ Write-Output "NOT_FOUND"; exit 2 }}
$res = Await ($target.SetStateAsync([Windows.Devices.Radios.RadioState]::{target_state})) ([Windows.Devices.Radios.RadioAccessStatus])
Write-Output "$($target.Kind):$($target.State):$res"
"""
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=12,
        )
        out = (proc.stdout or "").strip()
        if proc.returncode == 0 and kind in out:
            return f"{kind} turned {state_norm}."
        if "NOT_FOUND" in out:
            return f"No {kind} radio adapter was found on this device."
    except Exception as exc:
        logger.warning("WinRT radio toggle failed: %s", exc)

    # Fallback for Wi-Fi using netsh
    if kind == "WiFi":
        action_flag = "enabled" if state_norm == "on" else "disabled"
        res = subprocess.run(
            ["netsh", "interface", "set", "interface", "name=Wi-Fi", f"admin={action_flag}"],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if res.returncode == 0:
            return f"Wi-Fi {action_flag}."
        return f"Could not toggle Wi-Fi (may require administrator privileges): {res.stderr.strip()}"

    return f"Could not toggle {kind} {state_norm}."


def get_battery_status() -> str:
    """Return battery percentage, charging state, and remaining time."""
    batt = psutil.sensors_battery()
    if batt is None:
        return "No battery sensor detected (desktop or AC-only power)."
    pct = round(batt.percent)
    plugged = "plugged in and charging" if batt.power_plugged else "on battery power"
    if not batt.power_plugged and batt.secsleft not in (-1, -2, None):
        mins = max(1, int(batt.secsleft // 60))
        hrs, rem = divmod(mins, 60)
        eta = f" ({hrs}h {rem}m remaining)" if hrs else f" ({rem}m remaining)"
    else:
        eta = ""
    return f"Battery is at {pct}%, {plugged}{eta}."


def lock_screen() -> str:
    """Lock the Windows workstation immediately."""
    ok = ctypes.windll.user32.LockWorkStation()
    return "Screen locked." if ok else "Failed to lock screen."


def system_power(action: str) -> str:
    """Perform a Windows power action: sleep, shutdown, or restart."""
    act = action.strip().lower()
    if act == "sleep":
        subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
        return "Putting laptop to sleep."
    if act == "shutdown":
        subprocess.Popen(["shutdown", "/s", "/t", "3"])
        return "Shutting down Windows in 3 seconds."
    if act == "restart":
        subprocess.Popen(["shutdown", "/r", "/t", "3"])
        return "Restarting Windows in 3 seconds."
    return "Unsupported power action. Use 'sleep', 'shutdown', or 'restart'."


def build_system_tools() -> list[ToolDefinition]:
    """Build ToolDefinition list for system controls."""
    return [
        ToolDefinition(
            name="get_brightness",
            description="Get the current laptop screen brightness percentage (0-100).",
            parameters={"type": "object", "properties": {}},
            handler=get_brightness,
        ),
        ToolDefinition(
            name="set_brightness",
            description="Set the laptop screen brightness to an exact percentage (0-100).",
            parameters={
                "type": "object",
                "properties": {
                    "level": {
                        "type": "integer",
                        "description": "Target brightness percentage from 0 to 100.",
                    }
                },
                "required": ["level"],
            },
            handler=set_brightness,
        ),
        ToolDefinition(
            name="get_volume",
            description="Get the current Windows master audio volume and mute state.",
            parameters={"type": "object", "properties": {}},
            handler=get_volume,
        ),
        ToolDefinition(
            name="set_volume",
            description="Set the Windows master audio volume to an exact percentage (0-100).",
            parameters={
                "type": "object",
                "properties": {
                    "level": {
                        "type": "integer",
                        "description": "Target volume percentage from 0 to 100.",
                    }
                },
                "required": ["level"],
            },
            handler=set_volume,
        ),
        ToolDefinition(
            name="toggle_mute",
            description="Mute, unmute, or toggle Windows system audio.",
            parameters={
                "type": "object",
                "properties": {
                    "mute": {
                        "type": "boolean",
                        "description": "True to mute, False to unmute, or omit to toggle.",
                    }
                },
            },
            handler=toggle_mute,
        ),
        ToolDefinition(
            name="toggle_wireless",
            description="Turn Wi-Fi or Bluetooth radio on or off.",
            parameters={
                "type": "object",
                "properties": {
                    "radio": {
                        "type": "string",
                        "enum": ["wifi", "bluetooth"],
                        "description": "Wireless radio to control.",
                    },
                    "state": {
                        "type": "string",
                        "enum": ["on", "off"],
                        "description": "Target power state.",
                    },
                },
                "required": ["radio", "state"],
            },
            handler=toggle_wireless,
        ),
        ToolDefinition(
            name="get_battery_status",
            description="Check battery percentage, charging status, and estimated remaining time.",
            parameters={"type": "object", "properties": {}},
            handler=get_battery_status,
        ),
        ToolDefinition(
            name="lock_screen",
            description="Lock the Windows workstation screen immediately.",
            parameters={"type": "object", "properties": {}},
            handler=lock_screen,
        ),
        ToolDefinition(
            name="system_power",
            description="Put the laptop to sleep, shut down, or restart Windows.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["sleep", "shutdown", "restart"],
                        "description": "Power action to perform.",
                    }
                },
                "required": ["action"],
            },
            handler=system_power,
        ),
    ]
