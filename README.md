# Chess Titans Timelapse Companion

A lightweight, non-invasive Windows companion app that automatically records your **Chess Titans** matches into clean, silent timelapse videos—capturing every move, capture, undo, and redo while skipping idle thinking time and piece animations.

Because it works entirely by observing the game window on screen, it **never modifies** `chess.exe`, `chess.dll`, or any game files, and has zero impact on game stability.

---

## Features

- **Smart Move Detection:** Samples the game window and saves a frame only when the board changes and settles—ignoring thinking pauses, hover states, and piece movement animations.
- **Captures Undos & Redos:** Every board state change is preserved in chronological order, making it easy to review mistakes and alternate lines.
- **Automatic Game-End Detection:** Automatically detects when a **Checkmate**, **Draw**, or **Stalemate** dialog appears, holds the final position on screen, and saves the video.
- **Early-Exit Protection:** If Chess Titans (or the companion app) is closed before the game finishes, you are prompted to either keep the partial timelapse or discard it cleanly.
- **GUI + Global Hotkeys:** Control recordings via the companion window buttons or `F9` / `F10` hotkeys from inside the game.

---

## Requirements

- **OS:** Windows (Windows 7, 10, or 11) with **Chess Titans** installed
- **Python:** Python 3.9 or newer ([python.org](https://www.python.org/downloads/))
- **Dependencies:**
  - `mss` (fast screen capture)
  - `pywin32` (Windows window & dialog detection)
  - `numpy` & `pillow` (frame comparison and resizing)
  - `imageio` & `imageio-ffmpeg` (VP9 WebM video encoding)
  - `keyboard` *(optional, enables global `F9`/`F10` hotkeys)*

---

## Installation

1. Clone or download this repository.
2. Open **Command Prompt** or **PowerShell** in the project folder and install the required packages:

```bash
py -m pip install mss pywin32 numpy pillow imageio imageio-ffmpeg keyboard
```

---

## How to Use

1. Launch **Chess Titans** and keep its window visible on your screen.
2. Start the companion script:

```bash
py chess_timelapse_companion_v3.py
```

3. Click **Start Recording** (or press **`F9`**) to begin tracking the match.
4. Play your game normally—use Undo (`Ctrl+Z`) or Redo whenever you like.
5. **Finishing a game:**
   - **Automatic:** When Checkmate, Draw, or Stalemate occurs, the app detects the result dialog and saves the timelapse automatically.
   - **Manual:** Click **Finish & Save** (or press **`F10`**) at any time to save immediately.
   - **Discard:** Click **Discard Recording** to cancel and delete the current recording.

> **Tip:** If `F9` and `F10` do not respond while Chess Titans is focused, run your terminal as **Administrator**, or simply click the buttons in the companion window.

---

## What to Expect

### While Running
- A compact control window displays the current status, saved frame count, output file path, and game-end detection state.
- **Keep Chess Titans visible and uncovered:** Because the recorder captures the game's screen region, minimizing the game pauses capture and covering it with other windows will record whatever overlaps it.
- Temporary recordings are written safely to a `.part.webm` file until finalized.

### After the Game Ends
- Your completed timelapse is saved in a `ChessTimelapses/` folder created automatically next to the script, named with a timestamp (e.g., `chess_titans_20261210_194001_123456.webm`).
- **Video Format:** Silent `.webm` (VP9, up to `960px` wide) playing at **3 moves per second**, with a **2-second freeze** on the final board and result dialog.
- **Playback:** Open the `.webm` file directly in any modern web browser (Chrome, Edge, Firefox) or media player such as VLC.

---

## Configuration

You can customize behavior by editing the constants at the top of `chess_timelapse_companion_v3.py`:

| Setting | Default | Description |
| :--- | :--- | :--- |
| `HOTKEY_START` / `HOTKEY_FINISH` | `"f9"` / `"f10"` | Global keyboard shortcuts to start and finish recording. |
| `OUTPUT_FPS` | `3` | Playback speed in saved board positions per second. |
| `FINAL_HOLD_SECONDS` | `2` | How long the final checkmate/draw frame stays visible. |
| `OUTPUT_MAX_WIDTH` | `960` | Maximum video width in pixels (aspect ratio is preserved). |
| `WEBM_CRF` | `32` | Video quality (`0–63`; lower = sharper quality, larger file). |
| `SETTLE_TIME` | `0.22` | Seconds a board change must stay still before being saved. |
| `ENABLE_LOGGING` | `False` | Set to `True` to write diagnostic logs to `chess_timelapse.log`. |

---

## Known Limitations

- **Visual detection:** Because detection is based on screen pixels rather than internal game memory, pausing for a long time with a piece highlighted may occasionally save an extra frame.
- **Client-area capture:** The entire Chess Titans window (including the border and end-of-game popup) is recorded intentionally so the final result remains visible in the video.