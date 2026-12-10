"""Chess Titans Timelapse Companion v3 (Windows)

A separate companion application: it captures the visible Chess Titans window
and does not modify the game's EXE/DLL files, inject code, or read game memory.

Controls
--------
- Start Recording button / F9: begin a new recording.
- Finish & Save button / F10: manually finish and save the WebM.
- Discard Recording: discard the current recording.
- Checkmate / Draw / Stalemate dialog: save automatically when Windows exposes
  a recognized dialog title or its accessible text.
- If Chess Titans closes before a recognized ending is detected, choose whether
  to keep or discard the partial recording.

Install (Windows, Python 3.9+)
------------------------------
    py -m pip install mss pywin32 numpy pillow imageio imageio-ffmpeg keyboard

Run
---
    py chess_timelapse_companion_v3.py

Important limitations
---------------------
- Capture is screen-based. Keep Chess Titans visible and unobstructed.
- The whole Chess Titans client area is captured, including the board and any
  result dialog. This is intentional so the final result remains visible.
- Move detection is visual, not chess-aware. It can occasionally save a
  selection/highlight as an extra position and cannot guarantee detection of
  a position that appears for less than the stability interval.
- The result dialog detection is best-effort and depends on Windows exposing
  its title or text. F10 is always available as a manual fallback.
- Videos are silent WebM/VP9 files. Audio is not recorded.
"""

from __future__ import annotations

import datetime as dt
import os
import queue
import re
import time
from pathlib import Path
from typing import Optional

import imageio.v2 as imageio
import numpy as np
from PIL import Image

try:
    import mss
except ImportError:
    mss = None

try:
    import win32gui
    import win32process
except ImportError:
    win32gui = None
    win32process = None

try:
    import keyboard  # Optional global hotkeys; GUI buttons work without it.
except ImportError:
    keyboard = None

import tkinter as tk
from tkinter import messagebox


# ---------------------------------------------------------------- SETTINGS --
WINDOW_TITLE_PART = "Chess Titans"
HOTKEY_START = "f9"
HOTKEY_FINISH = "f10"

# Capture/detection tuning. 12.5 samples/second and a short settling interval
# improve the chance of retaining quick moves and undo/redo positions.
CAPTURE_INTERVAL = 0.08       # seconds between screen checks (~12.5 FPS)
SETTLE_TIME = 0.22            # a changed position must be still this long
PIXEL_DELTA = 25              # grayscale pixel difference threshold (0..255)
CHANGE_FRACTION = 0.007       # fraction of changed comparison pixels vs last saved frame
MOTION_FRACTION = 0.001       # fraction changed vs previous sample = still moving
COMPARISON_SIZE = (192, 144)  # small image used only for inexpensive comparisons

# Timelapse encoding. Each saved position is shown for 1/OUTPUT_FPS seconds.
OUTPUT_FPS = 3
FINAL_HOLD_SECONDS = 2
OUTPUT_MAX_WIDTH = 960
WEBM_CRF = 32                 # VP9 quality: lower = better quality/larger file (0..63)

# The sample clip visibly shows a top-level dialog titled "Checkmate".
# Draw/stalemate endings are included as title candidates too. We also inspect
# dialog text as a fallback in case the title is generic or unavailable.
GAME_OVER_DIALOG_TITLES = (
    "checkmate",
    "draw",
    "stalemate",
    "game over",
    "victory",
    "defeat",
)
GAME_OVER_TEXT_PHRASES = (
    "checkmate",
    "stalemate",
    "draw",
    "game over",
    "you win",
    "you lose",
    "victory",
    "defeat",
)
GAME_OVER_CONFIRM_SECONDS = 0.75
WINDOW_MISSING_CONFIRM_SECONDS = 1.2

# We intentionally capture the full client area. The uploaded clip shows the
# result dialog over the board, so including the full area preserves that view.
AUTO_DETECT_GAME_OVER = True
OUTPUT_DIR = Path(__file__).resolve().parent / "ChessTimelapses"
LOG_PATH = Path(__file__).resolve().parent / "chess_timelapse.log"
ENABLE_LOGGING = False  # Set True when testing/troubleshooting; False prevents log growth.
# ---------------------------------------------------------------------------


def log(message: str) -> None:
    """Write a timestamped diagnostic line when logging is enabled."""
    if not ENABLE_LOGGING:
        return
    line = f"{dt.datetime.now().isoformat(timespec='seconds')}  {message}"
    try:
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def comparison_image(rgb: np.ndarray) -> np.ndarray:
    """Downscale and grayscale a screenshot for cheap position comparisons."""
    image = Image.fromarray(rgb).convert("L")
    width, height = image.size
    max_width, max_height = COMPARISON_SIZE
    scale = min(max_width / max(width, 1), max_height / max(height, 1))
    resized_size = (max(1, int(width * scale)), max(1, int(height * scale)))
    resampling = getattr(Image, "Resampling", Image).BILINEAR
    image = image.resize(resized_size, resampling)
    return np.asarray(image, dtype=np.int16)


def fraction_changed(first: np.ndarray, second: np.ndarray) -> float:
    """Fraction of comparison pixels whose grayscale value changed enough."""
    if first is None or second is None or first.shape != second.shape:
        return 1.0
    return float(np.mean(np.abs(first - second) > PIXEL_DELTA))


class Recorder:
    """Collect visually distinct stable positions and encode a silent WebM."""

    def __init__(self, output_path: Path):
        self.output_path = output_path
        self.temp_path = output_path.with_name(output_path.stem + ".part.webm")
        self.writer = None
        self.output_size: Optional[tuple[int, int]] = None
        self.reference: Optional[np.ndarray] = None  # last committed position
        self.previous: Optional[np.ndarray] = None
        self.last_motion_at = 0.0
        self.pending_change = False
        self.pending_since: Optional[float] = None
        self.last_frame: Optional[np.ndarray] = None
        self.saved_frames = 0

    def _prepare_frame(self, rgb: np.ndarray) -> np.ndarray:
        if self.output_size is None:
            height, width = rgb.shape[:2]
            scale = min(1.0, OUTPUT_MAX_WIDTH / max(width, 1))
            out_width = max(2, int(width * scale) // 2 * 2)
            out_height = max(2, int(height * scale) // 2 * 2)
            self.output_size = (out_width, out_height)

        resampling = getattr(Image, "Resampling", Image).LANCZOS
        resized = Image.fromarray(rgb).resize(self.output_size, resampling)
        return np.asarray(resized, dtype=np.uint8)

    def _open_writer(self) -> None:
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.writer = imageio.get_writer(
            str(self.temp_path),
            format="FFMPEG",
            fps=OUTPUT_FPS,
            codec="libvpx-vp9",
            macro_block_size=2,
            pixelformat="yuv420p",
            ffmpeg_params=[
                "-crf", str(WEBM_CRF),
                "-b:v", "0",
                "-deadline", "good",
                "-cpu-used", "4",
                "-an",
            ],
        )

    def _write_frame(self, rgb: np.ndarray) -> None:
        frame = self._prepare_frame(rgb)
        if self.writer is None:
            self._open_writer()
        self.writer.append_data(frame)
        self.saved_frames += 1

    def feed(self, rgb: np.ndarray, now: float) -> bool:
        """Consume a screenshot; return True when a new position is committed."""
        small = comparison_image(rgb)
        self.last_frame = rgb

        if self.reference is None:
            self._write_frame(rgb)
            self.reference = small
            self.previous = small
            self.last_motion_at = now
            return True

        if fraction_changed(small, self.previous) > MOTION_FRACTION:
            self.last_motion_at = now
        self.previous = small

        changed_from_saved = fraction_changed(small, self.reference) > CHANGE_FRACTION
        if changed_from_saved:
            if not self.pending_change:
                self.pending_since = now
            self.pending_change = True
        else:
            # The image returned to the last committed state (e.g. a click or
            # a temporary animation); do not save it as a new position.
            self.pending_change = False
            self.pending_since = None

        still_long_enough = now - self.last_motion_at >= SETTLE_TIME
        pending_long_enough = (
            self.pending_since is not None and now - self.pending_since >= SETTLE_TIME
        )
        if self.pending_change and still_long_enough and pending_long_enough:
            # Save the settled screenshot, not the first animation frame.
            self._write_frame(rgb)
            self.reference = small
            self.pending_change = False
            self.pending_since = None
            log(f"Committed visual position {self.saved_frames}.")
            return True
        return False

    def finish(self, final_rgb: Optional[np.ndarray] = None) -> Optional[Path]:
        """Close WebM, append a final hold, then atomically publish the file."""
        if self.writer is None:
            return None

        if final_rgb is not None:
            final_small = comparison_image(final_rgb)
            if self.reference is None or fraction_changed(final_small, self.reference) > CHANGE_FRACTION:
                self._write_frame(final_rgb)
                self.reference = final_small
                self.last_frame = final_rgb

        last = final_rgb if final_rgb is not None else self.last_frame
        if last is not None:
            for _ in range(max(1, int(FINAL_HOLD_SECONDS * OUTPUT_FPS))):
                self._write_frame(last)

        self.writer.close()
        self.writer = None
        os.replace(self.temp_path, self.output_path)
        log(f"Saved WebM: {self.output_path} ({self.saved_frames} frames).")
        return self.output_path

    def discard(self) -> None:
        """Close the encoder and delete its temporary WebM, if present."""
        close_error = None
        if self.writer is not None:
            try:
                self.writer.close()
            except Exception as exc:
                close_error = exc
            finally:
                self.writer = None
        try:
            self.temp_path.unlink(missing_ok=True)
        except OSError as exc:
            log(f"Could not remove temporary recording: {exc}")
        log("Recording discarded.")
        if close_error is not None:
            raise RuntimeError(f"Video encoder did not close cleanly: {close_error}")


# ---------------------------------------------------------- WINDOWS HELPERS --


def enable_dpi_awareness() -> None:
    """Align Windows client coordinates with actual screen pixels when possible."""
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def visible_windows() -> list[int]:
    handles: list[int] = []

    def callback(hwnd: int, _extra: object) -> None:
        if win32gui.IsWindowVisible(hwnd):
            handles.append(hwnd)

    win32gui.EnumWindows(callback, None)
    return handles


def window_area(hwnd: int) -> int:
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        return max(0, right - left) * max(0, bottom - top)
    except Exception:
        return 0


def find_game_window() -> Optional[int]:
    matches = [
        hwnd for hwnd in visible_windows()
        if WINDOW_TITLE_PART.casefold() in win32gui.GetWindowText(hwnd).casefold()
    ]
    return max(matches, key=window_area) if matches else None


def capture_region(hwnd: int) -> Optional[dict]:
    """Return the full client area in screen coordinates, or None if unavailable."""
    try:
        if win32gui.IsIconic(hwnd):
            return None
        left, top, right, bottom = win32gui.GetClientRect(hwnd)
        width, height = right - left, bottom - top
        screen_x, screen_y = win32gui.ClientToScreen(hwnd, (0, 0))
        if width < 50 or height < 50:
            return None
        return {"left": screen_x, "top": screen_y, "width": width, "height": height}
    except Exception as exc:
        log(f"Could not determine capture region: {exc}")
        return None


def grab_screen(mss_context, region: dict) -> np.ndarray:
    screenshot = mss_context.grab(region)
    # MSS returns BGRA; convert to RGB for Pillow and imageio.
    return np.asarray(screenshot)[:, :, :3][:, :, ::-1].copy()


def normalise_title(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()


def matching_game_over_title(title: str) -> bool:
    normalised = normalise_title(title)
    if not normalised:
        return False
    return any(
        normalised == candidate or normalised.startswith(candidate + " ")
        for candidate in GAME_OVER_DIALOG_TITLES
    )


def window_text(hwnd: int) -> str:
    """Read a top-level title plus accessible child-control captions."""
    texts = [win32gui.GetWindowText(hwnd)]

    def callback(child: int, _extra: object) -> None:
        try:
            child_text = win32gui.GetWindowText(child)
            if child_text:
                texts.append(child_text)
        except Exception:
            pass

    try:
        win32gui.EnumChildWindows(hwnd, callback, None)
    except Exception:
        pass
    return " ".join(text for text in texts if text).strip()


def game_over_dialog_detected(main_hwnd: int) -> tuple[bool, str]:
    """Detect a result dialog by title first, then by exposed dialog text.

    The uploaded game clip shows a separate visible dialog titled "Checkmate".
    We therefore inspect visible top-level windows belonging to the same process
    and prioritize their window captions. Draw and stalemate titles are supported
    as equivalent result states.
    """
    try:
        main_pid = win32process.GetWindowThreadProcessId(main_hwnd)[1]
    except Exception:
        return False, ""

    for hwnd in visible_windows():
        if hwnd == main_hwnd:
            continue
        try:
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if pid != main_pid:
                continue
            title = win32gui.GetWindowText(hwnd).strip()
            if matching_game_over_title(title):
                return True, title

            # Fallback for a generic/empty dialog caption where the result label
            # is exposed as a child control. Restrict this to same-process windows.
            exposed = window_text(hwnd)
            lowered = normalise_title(exposed)
            if any(normalise_title(phrase) in lowered for phrase in GAME_OVER_TEXT_PHRASES):
                return True, exposed[:240]
        except Exception:
            continue

    # Some versions may expose result text as children of the main window.
    try:
        exposed = window_text(main_hwnd)
        lowered = normalise_title(exposed)
        if any(normalise_title(phrase) in lowered for phrase in GAME_OVER_TEXT_PHRASES):
            return True, exposed[:240]
    except Exception:
        pass

    return False, ""


# --------------------------------------------------------------- APPLICATION --


def main() -> None:
    if mss is None or win32gui is None or win32process is None:
        raise SystemExit(
            "This companion app requires Windows capture dependencies. Install with:\n"
            "  py -m pip install mss pywin32 numpy pillow imageio imageio-ffmpeg keyboard"
        )

    enable_dpi_awareness()
    commands: queue.Queue[str] = queue.Queue()

    root = tk.Tk()
    root.title("Chess Titans Timelapse Companion")
    root.geometry("470x285")
    root.resizable(False, False)

    status_var = tk.StringVar(value="Ready. Open Chess Titans to begin.")
    detail_var = tk.StringVar(value=f"Start: {HOTKEY_START.upper()}    Finish: {HOTKEY_FINISH.upper()}")
    dialog_var = tk.StringVar(value="Game-end detection: waiting for a result dialog.")

    tk.Label(root, text="Chess Titans Timelapse", font=("Segoe UI", 15, "bold")).pack(pady=(14, 5))
    tk.Label(root, textvariable=status_var, wraplength=430, justify="center").pack(padx=16, pady=5)
    tk.Label(root, textvariable=detail_var, fg="#555555", wraplength=430, justify="center").pack(padx=12, pady=3)
    tk.Label(root, textvariable=dialog_var, fg="#245b3b", wraplength=430, justify="center").pack(padx=12, pady=3)

    button_row = tk.Frame(root)
    button_row.pack(pady=8)
    start_button = tk.Button(button_row, text="Start Recording", width=16)
    finish_button = tk.Button(button_row, text="Finish & Save", width=16, state="disabled")
    start_button.grid(row=0, column=0, padx=5)
    finish_button.grid(row=0, column=1, padx=5)

    discard_button = tk.Button(root, text="Discard Recording", state="disabled", width=18)
    discard_button.pack(pady=4)

    tk.Label(
        root,
        text="Keep Chess Titans visible and unobstructed. Recordings are silent WebM files.",
        fg="#666666",
        wraplength=430,
        justify="center",
    ).pack(pady=(7, 0))

    state = {
        "recorder": None,
        "window_missing_since": None,
        "game_over_since": None,
        "game_over_label": "",
        "last_status_update": 0.0,
    }

    with mss.mss() as screen_capture:

        def update_controls() -> None:
            recording = state["recorder"] is not None
            start_button.configure(state="disabled" if recording else "normal")
            finish_button.configure(state="normal" if recording else "disabled")
            discard_button.configure(state="normal" if recording else "disabled")

        def make_output_path() -> Path:
            stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            return OUTPUT_DIR / f"chess_titans_{stamp}.webm"

        def start_recording() -> None:
            if state["recorder"] is not None:
                return
            hwnd = find_game_window()
            if hwnd is None:
                messagebox.showwarning(
                    "Chess Titans not found",
                    "Open Chess Titans first. Its window title must contain 'Chess Titans'.",
                    parent=root,
                )
                return
            region = capture_region(hwnd)
            if region is None:
                messagebox.showwarning(
                    "Game unavailable",
                    "The Chess Titans window is minimized or its client area is unavailable.",
                    parent=root,
                )
                return

            output_path = make_output_path()
            state["recorder"] = Recorder(output_path)
            state["window_missing_since"] = None
            state["game_over_since"] = None
            state["game_over_label"] = ""
            dialog_var.set("Game-end detection: watching for Checkmate, Draw or Stalemate.")
            status_var.set("Recording… play your game normally.")
            detail_var.set(f"Output: {output_path}")
            update_controls()
            log(f"Recording started. HWND={hwnd}, output={output_path}")

        def finish_recording(show_message: bool = True, reason: str = "Manual finish") -> bool:
            recorder: Optional[Recorder] = state["recorder"]
            if recorder is None:
                return True

            final_image = None
            hwnd = find_game_window()
            if hwnd is not None:
                region = capture_region(hwnd)
                if region is not None:
                    try:
                        final_image = grab_screen(screen_capture, region)
                    except Exception as exc:
                        log(f"Final screenshot unavailable: {exc}")

            try:
                path = recorder.finish(final_image)
            except Exception as exc:
                log(f"WebM finalization failed: {exc}")
                status_var.set(f"Could not finalize the WebM: {exc}")
                messagebox.showerror(
                    "Save failed",
                    f"The WebM could not be finalized. The temporary recording may still exist.\n\n{exc}",
                    parent=root,
                )
                return False

            state["recorder"] = None
            state["window_missing_since"] = None
            state["game_over_since"] = None
            update_controls()

            if path is None:
                status_var.set("No video frames were recorded.")
                detail_var.set("Try starting again while the game is visible.")
                log("Finish requested, but no video frames existed.")
                return True

            size_mb = path.stat().st_size / (1024 * 1024)
            status_var.set(f"Timelapse saved ({reason}).")
            detail_var.set(f"{path}  ({size_mb:.2f} MB)")
            log(f"Recording finished: reason={reason}, path={path}")
            if show_message:
                messagebox.showinfo(
                    "Timelapse saved",
                    f"Saved WebM:\n{path}\n\nSize: {size_mb:.2f} MB\n\nReason: {reason}",
                    parent=root,
                )
            return True

        def discard_recording() -> None:
            recorder: Optional[Recorder] = state["recorder"]
            if recorder is None:
                return
            try:
                recorder.discard()
            except Exception as exc:
                log(f"Discard failed: {exc}")
                messagebox.showerror("Discard failed", str(exc), parent=root)
                return
            state["recorder"] = None
            state["window_missing_since"] = None
            state["game_over_since"] = None
            status_var.set("Recording discarded.")
            detail_var.set(f"Start: {HOTKEY_START.upper()}    Finish: {HOTKEY_FINISH.upper()}")
            dialog_var.set("Game-end detection: waiting for a result dialog.")
            update_controls()

        def on_game_closed() -> None:
            recorder: Optional[Recorder] = state["recorder"]
            if recorder is None:
                return
            keep = messagebox.askyesno(
                "Chess Titans closed",
                "Chess Titans closed before a recognized game-end dialog was detected.\n\n"
                "Keep this partial timelapse?",
                default="no",
                parent=root,
            )
            if keep:
                if finish_recording(show_message=False, reason="Partial game kept"):
                    status_var.set("Partial timelapse saved.")
            else:
                discard_recording()

        def process_hotkeys() -> None:
            while True:
                try:
                    command = commands.get_nowait()
                except queue.Empty:
                    break
                if command == "start":
                    start_recording()
                elif command == "finish":
                    finish_recording(reason="Manual F10")

        def poll_game() -> None:
            process_hotkeys()
            recorder: Optional[Recorder] = state["recorder"]
            if recorder is not None:
                hwnd = find_game_window()
                now = time.monotonic()

                if hwnd is None:
                    if state["window_missing_since"] is None:
                        state["window_missing_since"] = now
                    elif now - state["window_missing_since"] >= WINDOW_MISSING_CONFIRM_SECONDS:
                        on_game_closed()
                else:
                    state["window_missing_since"] = None
                    region = capture_region(hwnd)
                    if region is None:
                        status_var.set("Chess Titans is minimized; capture is paused.")
                    else:
                        try:
                            frame = grab_screen(screen_capture, region)
                            added = recorder.feed(frame, now)
                            if now - state["last_status_update"] >= 0.5:
                                status_var.set(
                                    f"Recording… {recorder.saved_frames} video frames saved."
                                )
                                state["last_status_update"] = now
                        except Exception as exc:
                            log(f"Screen capture warning: {exc}")
                            status_var.set(f"Screen capture warning: {exc}")
                            frame = None

                        if AUTO_DETECT_GAME_OVER and frame is not None:
                            detected, label = game_over_dialog_detected(hwnd)
                            if detected:
                                if state["game_over_since"] is None:
                                    state["game_over_since"] = now
                                    state["game_over_label"] = label or "Game ending dialog"
                                    dialog_var.set(f"Result dialog detected: {state['game_over_label']}")
                                    log(f"Potential game-end dialog detected: {label!r}")
                                elif now - state["game_over_since"] >= GAME_OVER_CONFIRM_SECONDS:
                                    reason = f"Automatic game-end detection: {state['game_over_label']}"
                                    finish_recording(reason=reason)
                            else:
                                state["game_over_since"] = None
                                state["game_over_label"] = ""
                                dialog_var.set("Game-end detection: watching for Checkmate, Draw or Stalemate.")

            root.after(max(40, int(CAPTURE_INTERVAL * 1000)), poll_game)

        start_button.configure(command=start_recording)
        finish_button.configure(command=lambda: finish_recording(reason="Manual button"))
        discard_button.configure(command=discard_recording)

        registered_hotkeys = []
        if keyboard is not None:
            try:
                registered_hotkeys.append(
                    keyboard.add_hotkey(HOTKEY_START, lambda: commands.put("start"))
                )
                registered_hotkeys.append(
                    keyboard.add_hotkey(HOTKEY_FINISH, lambda: commands.put("finish"))
                )
            except Exception as exc:
                log(f"Global hotkey registration failed: {exc}")
                detail_var.set(f"Buttons work; global hotkeys unavailable: {exc}")
        else:
            detail_var.set("Buttons work. Install 'keyboard' to enable F9/F10 shortcuts.")

        def close_application() -> None:
            recorder: Optional[Recorder] = state["recorder"]
            if recorder is not None:
                keep = messagebox.askyesno(
                    "Recording in progress",
                    "A recording is still in progress.\n\nKeep the partial WebM before closing?",
                    default="no",
                    parent=root,
                )
                if keep:
                    if not finish_recording(show_message=False, reason="App closed; partial kept"):
                        return  # leave the app open so the user can retry
                else:
                    discard_recording()

            if keyboard is not None:
                for hotkey in registered_hotkeys:
                    try:
                        keyboard.remove_hotkey(hotkey)
                    except Exception:
                        pass
            root.destroy()

        root.protocol("WM_DELETE_WINDOW", close_application)
        root.after(100, poll_game)
        root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Interrupted. Close the companion window normally to keep or discard the active recording.")
