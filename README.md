# OmaMouse

Mouse click and scroll wheel sounds for the Omarchy Quattro shell.

![OmaMouse panel](preview.png)

OmaMouse plays recorded click, release, middle-click, side-button, and scroll-wheel feedback across 11 mouse profiles — from ergonomic and gaming mice to standard, budget, and silent models. Each bundled profile has distinct left/right button voicing and its own dedicated scroll wheel recording.

No `input` group membership, no desktop-user `/dev/input` access, and no compiled binary. Follows Omarchy's active theme and all 50 Omarchy languages live.

## Requirements & Permissions

- **Omarchy 4 (Quattro)** with `omarchy-shell`
- **Python 3** (standard library only — no third-party Python packages and no compiled binaries)
- **`libpulse-simple.so.0`** (provided by PipeWire on Omarchy)
- **`ffmpeg`** (optional, already shipped with Omarchy, used only if custom user soundpacks contain OGG/MP3/FLAC)
- **Sandboxed read-only pointer relay (`omamouse-input.service`)**: a dedicated unprivileged system account (`omamouse`, never your login user) receives read-only (`r--`) POSIX ACL access to non-keyboard pointer `evdev` nodes and forwards only abstract click/scroll names over `/run/omamouse/events.sock` to the active `seat0` user UID (`SO_PEERCRED`):

```sh
sudo groupadd -rf omamouse
id omamouse >/dev/null 2>&1 || sudo useradd -r -M -s /usr/bin/nologin -g omamouse omamouse
sudo install -Dm755 \
  ~/.config/omarchy/plugins/io.github.muadzhdz.omamouse/system/omamouse_input.py \
  /usr/local/libexec/omamouse-input
sudo install -Dm644 \
  ~/.config/omarchy/plugins/io.github.muadzhdz.omamouse/system/omamouse-input.service \
  /etc/systemd/system/omamouse-input.service
sudo install -Dm644 \
  ~/.config/omarchy/plugins/io.github.muadzhdz.omamouse/udev/70-omamouse-readonly.rules \
  /etc/udev/rules.d/70-omamouse-readonly.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=input
sudo systemctl daemon-reload
sudo systemctl enable --now omamouse-input.service
```

Fresh installs take effect immediately without adding your user to any group or rebooting.

### Upgrading from `1.0.0` & Verifying Permissions

If you previously installed the legacy `1.0.0` `uaccess` rule or added your login user to the `omamouse` group, remove both before enabling the sandboxed relay, then **replug external mice and reboot** (for built-in touchpads/internal pointers) so `systemd-udev` recreates the device nodes and clears any sticky `uaccess` tag from `/run/udev/data/`:

```sh
sudo rm -f /etc/udev/rules.d/70-omamouse-uaccess.rules
sudo gpasswd -d "$USER" omamouse 2>/dev/null || true
sudo groupadd -rf omamouse
id omamouse >/dev/null 2>&1 || sudo useradd -r -M -s /usr/bin/nologin -g omamouse omamouse
sudo install -Dm755 \
  ~/.config/omarchy/plugins/io.github.muadzhdz.omamouse/system/omamouse_input.py \
  /usr/local/libexec/omamouse-input
sudo install -Dm644 \
  ~/.config/omarchy/plugins/io.github.muadzhdz.omamouse/system/omamouse-input.service \
  /etc/systemd/system/omamouse-input.service
sudo install -Dm644 \
  ~/.config/omarchy/plugins/io.github.muadzhdz.omamouse/udev/70-omamouse-readonly.rules \
  /etc/udev/rules.d/70-omamouse-readonly.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=input
sudo systemctl daemon-reload
sudo systemctl enable --now omamouse-input.service
```

After replugging/rebooting, verify that your login user is not in `omamouse` or `input`, `omamouse-input.service` is active, and every connected non-keyboard pointer node shows `group:omamouse:r--`, `other::---`, **no** `user:<your-user>:rw-`, and **no** `uaccess` in `TAGS`:

```sh
id -nG
systemctl is-active omamouse-input.service
for dev in /dev/input/event*; do
  props=$(udevadm info -q property "$dev" 2>/dev/null)
  case "$props" in
    *ID_INPUT_KEYBOARD=1*|*ID_INPUT_JOYSTICK=1*) continue ;;
    *ID_INPUT_MOUSE=1*|*ID_INPUT_TOUCHPAD=1*)
      printf '%s\n' "$props" | grep -E '^(DEVNAME|TAGS)='
      getfacl -p "$dev"
      ;;
  esac
done
```

### Privilege Boundary & Privacy

- Your desktop user account never has read or write access to `/dev/input/event*` and cannot write to pointer devices or call `EVIOCGRAB` from any session.
- `udev/70-omamouse-readonly.rules` restricts matching to `seat0`, enforces `ENV{ID_INPUT_KEYBOARD}!="1"` and `ENV{ID_INPUT_JOYSTICK}!="1"`, drops `uaccess` (`TAG-="uaccess"`), and replaces the device ACL with `u::rw,g::rw,g:omamouse:r,o::-` for the dedicated system service user `omamouse` only.
- `/usr/local/libexec/omamouse-input` is installed root-owned (`0755`) outside the user checkout and runs under `omamouse-input.service` as unprivileged `User=omamouse` with `python3 -I`, `DevicePolicy=closed`, `DeviceAllow=char-input r`, `PrivateNetwork=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `NoNewPrivileges=yes`, `MemoryDenyWriteExecute=yes`, and empty capability sets. It verifies each device's seat (`seat0` and active session `DEVICES`), opens pointers `O_RDONLY` without `EVIOCGRAB`, checks peer eligibility (`SO_PEERCRED` UID, active graphical session cgroup, `quickshell` parent, `omamouse` `engine.py` cmdline, and post-query re-verified `logind` lock state where any positive lock observation immediately revokes leases) before reserving any connection slot, requires a short-TTL (`1.0s`) session-bound unlock lease from the verified shell peer that is revoked immediately on stock `omarchy.lock` transitions (`inotify` on the parent `quickshell` instance log), `logind` D-Bus lock/sleep signals, Hyprland events, unknown lock state, disconnect, expiry, or session change and always requires a fresh combined compositor + shell lock check (`engine.py --check-lock`) before reauthorizing, and delivers only abstract click/scroll names over `/run/omamouse/events.sock`.
- `Service.qml` discovers soundpacks through a bounded `engine.py --list-packs` helper (`max 128 packs / 512 scanned entries`), reads `config.json` asynchronously with `timeout 2 head -c 65537`, and `Model.js` enforces strict output-byte, pack-count, config-size, event-key, and entry limits before passing data to the engine.
- `engine.py` never opens `/dev/input/*`, disconnects from `/run/omamouse/events.sock` while paused/locked, runs as a supervised child of `omarchy-shell` (`python3 -I`), confines custom sound files through pack-directory-anchored `openat` traversal (`O_DIRECTORY | O_NOFOLLOW | O_NONBLOCK`) with regular-file verification, standalone audio allowlisting (`.wav`/`.ogg`/`.opus`/`.flac`/`.mp3` with magic-byte validation, explicit `ffmpeg` demuxer `-f`, and `-protocol_whitelist pipe` over `pipe:0` so secondary file/network opens are denied), enforces file size, duration, memory, and decode-time limits, and decodes soundpacks off the IPC loop so lock-screen pauses remain immediately responsive.
- No events, coordinates, or analytics are ever logged to disk or sent over the network.
- While the Omarchy session is locked (`omarchy-hyprland-session-locked`), `engine.py` pauses playback automatically.

## Install

```sh
omarchy plugin add https://github.com/muadzhdz/omamouse.git --enable
```

Then install the pointer-only `udev` rule shown in [Requirements & Permissions](#requirements--permissions).

## Usage

- **Left-click** the mouse icon in the top bar to open or close the OmaMouse panel.
- **Right-click** the icon to mute or unmute immediately (the icon dims while muted).
- Select any soundpack to switch immediately and hear a click-and-scroll preview.
- Toggle **Mute scroll** to silence scroll-wheel sounds and hide the scroll slider while keeping clicks active.
- Adjust **Click** and **Scroll** volumes independently (`0–100%`).
- Keyboard navigation inside the panel: `↑` / `↓` to move, `←` / `→` on sliders, `Enter` to select, `Esc` to close.

## Configure

Move the widget to another bar section:

```sh
omarchy bar move io.github.muadzhdz.omamouse --section right
```

Edit settings from the CLI (written inline to `~/.config/omarchy/shell.json`):

```sh
omarchy bar set io.github.muadzhdz.omamouse soundpack razer-orochi-v2
omarchy bar set io.github.muadzhdz.omamouse scrollEnabled true
omarchy bar set io.github.muadzhdz.omamouse clickVolume 80
omarchy bar set io.github.muadzhdz.omamouse scrollVolume 65
```

Or drive the service via IPC:

```sh
omarchy-shell omamouse status
omarchy-shell omamouse toggle
omarchy-shell omamouse toggleScroll
omarchy-shell omamouse setScroll false
omarchy-shell omamouse soundpack logitech-mx-master-3
omarchy-shell omamouse clickVolume 80
omarchy-shell omamouse scrollVolume 65
omarchy-shell omamouse preview
omarchy-shell omamouse refresh
```

Summon or hide the panel directly:

```sh
omarchy-shell shell summon io.github.muadzhdz.omamouse '{}'
omarchy-shell shell hide io.github.muadzhdz.omamouse
```

## Bundled Soundpacks

1. `logitech-mx-master-3` — Logitech MX Master 3
2. `logitech-mx-ergo` — Logitech MX Ergo
3. `logitech-mx-620` — Logitech MX 620
4. `logitech-g305` — Logitech G305
5. `razer-orochi-v2` — Razer Orochi V2
6. `steelseries-rival-3` — SteelSeries Rival 3
7. `compact-microswitch` — Compact Microswitch
8. `asus-standard` — ASUS Standard
9. `classic-office` — Classic Office
10. `budget-generic` — Budget Generic
11. `silent-mouse` — Silent Mouse

### Custom Soundpacks

Drop any folder containing a `config.json` and `.wav`/`.ogg`/`.mp3` files into:

```text
~/.local/share/omamouse/soundpacks/<pack-name>/
```

Reopen the panel (or run `omarchy-shell omamouse refresh`) to load it automatically.

## Remove

```sh
omarchy plugin remove io.github.muadzhdz.omamouse
```

Optionally remove the pointer relay service, `udev` rule, and `omamouse` system account as well:

```sh
sudo systemctl disable --now omamouse-input.service 2>/dev/null || true
sudo rm -f /etc/systemd/system/omamouse-input.service /usr/local/libexec/omamouse-input /etc/udev/rules.d/70-omamouse-readonly.rules /etc/udev/rules.d/70-omamouse-uaccess.rules
sudo systemctl daemon-reload
sudo setfacl -x g:omamouse /dev/input/event* 2>/dev/null || true
sudo udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=input
sudo userdel omamouse 2>/dev/null || true
sudo groupdel omamouse 2>/dev/null || true
```

## License

MIT License — see [LICENSE](LICENSE). All bundled audio recordings are MIT, CC0 Public Domain, or CC BY 4.0 — see [NOTICE](NOTICE) for full attributions.
