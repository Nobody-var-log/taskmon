# taskmon

A terminal task manager for Linux with live performance graphs, in the spirit of
the Windows Task Manager and `htop`.

It uses **only the Python standard library** (`curses` for the interface and
`/proc` for the data), so there is nothing to install: no `pip`, no virtualenv.

## Features

- **Processes tab:** sortable, filterable process list showing PID, name, user,
  CPU, memory, threads, state and full command line.
- **Performance tab:** live graphs for CPU utilisation, CPU frequency, memory,
  swap, disk read/write and network download/upload, plus per-core usage bars
  and a details panel (CPU model, load average, temperature, totals).
- **Process control:** terminate (`SIGTERM`) or force kill (`SIGKILL`) the
  selected process, with a confirmation prompt.
- Adapts to the terminal size and works on non-UTF-8 terminals (ASCII fallback).
- Light on resources (about 0.4 % of one CPU core at a 1 s refresh).

## Requirements

- Linux (reads `/proc` and `/sys`)
- Python 3.8 or newer (developed and tested on 3.12)
- A terminal of at least 60x12 characters; 120x40 or larger is recommended for
  the Performance tab. Colours and graphs look best in a modern terminal with
  256-colour support and a font that has block characters.

## Usage

```bash
python3 main.py
```

Options:

```bash
python3 main.py --interval 0.5    # refresh every 0.5 seconds (default 1.0)
python3 main.py --history 300     # keep 300 samples in the graphs (default 120)
```

To terminate processes owned by other users, run it with `sudo`.

## Keys

| Key            | Action                                            |
|----------------|---------------------------------------------------|
| `1` / `2`      | Processes / Performance tab (`Tab` toggles)       |
| Up / Down      | Move selection (also PgUp, PgDn, Home, End)       |
| `/`            | Filter by name, user, PID or command (`Esc` clears) |
| `s`            | Cycle sort column (CPU, Memory, PID, Name, Threads) |
| `r`            | Reverse sort order                                |
| `k`            | Terminate the selected process                    |
| `K`            | Force kill the selected process                   |
| `p`            | Pause / resume sampling                           |
| `i`            | Cycle refresh interval (0.5 / 1 / 2 / 5 s)        |
| `q`            | Quit                                              |

## Project layout

```
main.py          entry point and command-line options
ui.py            curses interface: tabs, tables, graphs, key handling
collectors.py    reads CPU, memory, disk, network and process data from /proc
procview.py      sorting and filtering of the process list
formatting.py    number formatting and the block-character graph renderer
```

`collectors.py`, `procview.py` and `formatting.py` have no dependency on the
interface, so they can be reused or tested on their own.

## Notes

- CPU per process is normalised to the whole machine, so all processes together
  add up to at most 100 %, like in the Windows Task Manager.
- CPU frequency and temperature are shown only if the system exposes them
  (some virtual machines and containers do not); otherwise they read `n/a`.

## Credits

Written with the help of Claude (Anthropic).
