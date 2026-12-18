# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

NeMo (Network Monitor): a curses TUI that wraps `nmap` to watch a network for hosts coming up/down and ports opening/closing (with optional email alerts), and to analyze single hosts (services, versions, OS, UDP). Linux only; standard library only (no pip deps). `req.txt` in the working tree is untracked and unrelated to this project.

## Running

```
python Nemo.py                 # curses UI; asks which local network (from `ip addr`) to use
sudo python Nemo.py            # needed for OS detection (-O), UDP scans (-sU), MAC/vendor info
python Nemo.py --informer --network 192.168.1.0/24 [--scan-period N] [--port-scan-type simple|version] [--port-stress normal|fast|full | --ports 22 80,443 8000-8100]
```

`--informer` runs the periodic port scan without curses (plain stdout). `--nofancy` and `--daemon` are declared but intentionally error out as unimplemented.

There is no test suite, linter, or build step. Verify changes by running the tool against a network you are allowed to scan (`127.0.0.1/32` is safe), at 80×24 and on a wide terminal; `python -m py_compile *.py` is a quick syntax check.

## Architecture

- **[Nemo.py](Nemo.py)** — entry point. `ParseArguments()` returns a positional `mode` tuple `(mode, network, scan_type, scan_period, port_stress, ports)` consumed by `Nemo.__init__` by index. `StartNemo()` builds `NetworkStatus` + `NetworkScanner`, then runs `CliInformer` (informer CLI mode, plain stdout, progress on stderr) or `RunTui` (curses: `ChooseNetwork`, then `MainMenu`).
- **`Nemo` object** — passed everywhere as the shared context (`nemo.proman`, `nemo.network_scanner`, `nemo.network_status`, `nemo.progress_state`, settings). Settings live both as attributes and in `settings_bindings`; change them via `SetSetting`/`SetSettings`, which normalize typed-in strings (`NormalizeSetting`) and call `UpdateNmapOptions()`. `nmap_options` is a list **shared by reference** with `NetworkScanner` and mutated in place (`[:] =`) — don't rebind it.
- **[Engine.py](Engine.py)** — scanning logic without UI: `Discover`, `ScanPorts` (returns a `PortResult` with the opened/closed ports since the saved state), `DetectOs`, `Wait`, and the thread-safe `EventLog`. Both the curses views and the CLI mode use it.
- **[Ui.py](Ui.py)** — curses framework and neon theme (256 colors, falls back to 8). Only the main thread draws: `App.Run(view)` redraws the view ~10×/s and passes keys to `view.HandleKey`, which returns `Ui.CONTINUE` or a result that ends `Run`. Worker threads only update data. `Canvas` does clipped drawing (boxes, gradients, badges); `App` draws the top bar (breadcrumbs from `app.Section(...)`, network, ROOT/USER, clock) and the footer (from `view.Keys()`). Generic views: `MenuView`, `TableView` (with `/` filter), `TaskView` (`app.RunTask` runs a function in a thread with a progress panel; `q` stops it), `ConfirmView`.
- **[Views.py](Views.py)** — NeMo's screens: the monitor dashboards (`Dashboard` base: worker thread, tiles, status strip, card grid, event log; `NetworkView`, `PortsView`, `HostStatusView`, `HostPortsView`), `AnalyzerResultView`, `OptionsView` (the `SETTINGS` list), pickers and input views.
- **[informer.py](informer.py) / [analyzer.py](analyzer.py)** — the two main-menu modes: menus that open the views. They do not import `Nemo`; keep it that way, since `Nemo.py` runs as `__main__` and importing it loads a second copy of the module.
- **[NetworkScanner.py](NetworkScanner.py)** — builds nmap command lists (always `-oX -` for XML on stdout) and parses the XML with `NmapParser`, which populates `NetworkStatus.hosts` (`Host` objects) and tracks newly connected/disconnected hosts.
  All nmap calls go through `NetworkScanner.RunScan(cmd, label, kind)`: it adds `--stats-every 1s`, reads the output line by line (`ProMan.RunProcessWait(line_callback=...)`) and feeds `<taskprogress>` reports to a `Progress.ScanProgress` estimator (`kind` picks the phase weights in `Progress.PHASES`); a ticker thread animates it. The callback set in `StartNemo` stores the snapshot in `nemo.progress_state` (the views draw it) or writes it to stderr in CLI mode.
- **[Host.py](Host.py)** — `Host`/`Port` models plus persistence: each host's ports are saved to `Networks/{tcp,udp}/host<ip>.json` relative to the **current working directory**; `CheckChanges` diffs a new scan against that JSON, sends mail and returns `{proto: (opened, closed)}`. Mail uses `SendMail(subject, message)` from a git-ignored `SendMail.py` (falls back to a no-op if missing). `Networks/`, `SendMail.py`, `TelegramBot.py` are git-ignored.
- **[ProMan.py](ProMan.py)** — process/thread manager for nmap processes. Stopping a scan = set `network_status.stopped` (a `threading.Event`), kill the processes until the thread ends, then clear the event (`Ui.StopThread`). Scan loops must check `stopped` so they exit promptly.
- **[LocalNetworks.py](LocalNetworks.py)** — the startup network list: interface networks plus networks from routes in all routing tables (`ip -j -4 route show table all`, with a text-output fallback for old `ip`). Values must be CIDR strings: the netmask is read from after the `/`.
- **[Progress.py](Progress.py)** — whole-scan progress/ETA estimator and its rendering as styled segments.

Keybindings, settings semantics, and CLI options are documented in [readme.md](readme.md); keep it in sync when changing them.
