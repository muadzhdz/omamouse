# OmaMouse

Mouse click and scroll wheel sounds for the Omarchy Quattro shell.

![OmaMouse panel](preview.png)

OmaMouse plays recorded click, release, middle-click, side-button, and scroll-wheel feedback across 11 mouse profiles — from ergonomic and gaming mice to standard, budget, and silent models. Each bundled profile has distinct left/right button voicing and its own dedicated scroll wheel recording.

No `input` group membership, no systemd daemon, and no compiled binary. Follows Omarchy's active theme and all 50 Omarchy languages live.

## Requirements & Permissions

- **Omarchy 4 (Quattro)** with `omarchy-shell`
- **Python 3** (standard library only — no third-party Python packages and no compiled binaries)
- **`libpulse-simple.so.0`** (provided by PipeWire on Omarchy)
- **`ffmpeg`** (optional, already shipped with Omarchy, used only if custom user soundpacks contain OGG/MP3/FLAC)
- **Pointer-only read-only `udev` ACL rule** so a dedicated `omamouse` group receives read-only (`r--`) access to mouse and touchpad `evdev` nodes while denying write access and keeping all keyboards locked to `root:input`:

```sh
sudo groupadd -rf omamouse
sudo usermod -aG omamouse "$USER"
sudo install -Dm644 \
  ~/.config/omarchy/plugins/io.github.muadzhdz.omamouse/udev/70-omamouse-readonly.rules \
  /etc/udev/rules.d/70-omamouse-readonly.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=input
```

Log out and back in once so your session picks up the new `omamouse` group membership.

### Upgrading from `1.0.0` & Verifying Permissions

If you previously installed the legacy `1.0.0` `uaccess` rule, remove it and install the new read-only rule, then **replug external mice and reboot** (for built-in touchpads/internal pointers) so `systemd-udev` recreates the device nodes and clears the sticky `uaccess` tag from `/run/udev/data/`:

```sh
sudo rm -f /etc/udev/rules.d/70-omamouse-uaccess.rules
sudo groupadd -rf omamouse
sudo usermod -aG omamouse "$USER"
sudo install -Dm644 \
  ~/.config/omarchy/plugins/io.github.muadzhdz.omamouse/udev/70-omamouse-readonly.rules \
  /etc/udev/rules.d/70-omamouse-readonly.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=input
```

After replugging/rebooting, verify effective permissions and udev tags on every connected non-keyboard pointer node — each must show `group:omamouse:r--`, `other::---`, **no** `user:<your-user>:rw-` entry, and **no** `uaccess` in `TAGS`:

```sh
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

- `udev/70-omamouse-readonly.rules` enforces `ENV{ID_INPUT_KEYBOARD}!="1"` and `ENV{ID_INPUT_JOYSTICK}!="1"`, drops `uaccess` (`TAG-="uaccess"`), and replaces the device ACL with a strict read-only POSIX ACL (`u::rw,g::rw,g:omamouse:r,o::-`) via `setfacl --set=...`, so keyboard devices stay inaccessible and pointer devices cannot be written to.
- `Service.qml` discovers only regular `config.json` files (`-type f`) and reads them asynchronously with a 2-second timeout and 64 KiB byte cap (`timeout 2 head -c 65537`), and `Model.js` enforces strict pack-count, config-size, event-key, and entry limits before passing sound maps to the engine so oversized or non-regular configs cannot stall lock-screen pause handling on the shell thread.
- `engine.py` opens pointer nodes `O_RDONLY`, confines custom sound files to their soundpack directory via `realpath` containment, enforces file size, duration, memory, and decode-time limits, and decodes soundpacks off the IPC loop so lock-screen pauses remain immediately responsive.
- `engine.py` runs as a supervised child of `omarchy-shell` (no standalone daemon) and exits when the plugin is disabled or the shell closes.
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

Optionally remove the pointer read-only `udev` rule and `omamouse` group as well:

```sh
sudo rm -f /etc/udev/rules.d/70-omamouse-readonly.rules /etc/udev/rules.d/70-omamouse-uaccess.rules
sudo setfacl -x g:omamouse /dev/input/event* 2>/dev/null || true
sudo udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=input
sudo gpasswd -d "$USER" omamouse 2>/dev/null || true
sudo groupdel omamouse 2>/dev/null || true
```

## License

MIT License — see [LICENSE](LICENSE). All bundled audio recordings are MIT, CC0 Public Domain, or CC BY 4.0 — see [NOTICE](NOTICE) for full attributions.
