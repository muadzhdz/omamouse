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
(
  set -e
  plugin_dir="$HOME/.config/omarchy/plugins/io.github.muadzhdz.omamouse"
  if [ -n "${OMAMOUSE_COMMIT:-}" ] && [ -d "$plugin_dir/.git" ]; then
    head_rev=$(git -C "$plugin_dir" rev-parse --verify HEAD)
    if [ "$head_rev" != "$OMAMOUSE_COMMIT" ]; then
      echo "Checkout HEAD ($head_rev) does not match OMAMOUSE_COMMIT ($OMAMOUSE_COMMIT); aborting." >&2
      exit 1
    fi
  fi
  stage=$(sudo mktemp -d /run/omamouse-install.XXXXXX)
  trap 'sudo rm -rf "$stage"' EXIT
  sudo chmod 700 "$stage"
  sudo install -m 600 -- "$plugin_dir/system/omamouse_input.py" "$stage/omamouse-input"
  sudo install -m 600 -- "$plugin_dir/system/omamouse-input.service" "$stage/omamouse-input.service"
  sudo install -m 600 -- "$plugin_dir/udev/70-omamouse-readonly.rules" "$stage/70-omamouse-readonly.rules"
  sudo sha256sum -c <<EOF
aaadf956bba9cd76685361f98088aefad8b4546d11bcd4c4bd8336b01b3397b5  $stage/omamouse-input
e9d1f9d4075ef43a8d60f4458af712075589b3f82e83d93114f58a21ab690e4b  $stage/omamouse-input.service
6fe7df09c5973abe9f94e2706295f6a2605344942e9204a993972df1f05a7b3f  $stage/70-omamouse-readonly.rules
EOF
  sudo install -d -m 755 /var/lib/omamouse
  if ! getent group omamouse >/dev/null; then
    sudo groupadd -r omamouse
    om_gid=$(getent group omamouse | cut -d: -f3)
    printf 'group=%s\n' "$om_gid" | sudo tee -a /var/lib/omamouse/managed-principals >/dev/null
  else
    om_gid=$(getent group omamouse | cut -d: -f3)
    members=$(getent group omamouse | cut -d: -f4)
    primary_others=$(getent passwd | awk -F: -v g="$om_gid" '$4==g && $1!="omamouse" {print $1}')
    if [ "$om_gid" -ge 1000 ] || [ -n "$members" ] || [ -n "$primary_others" ]; then
      echo "Refusing to reuse existing omamouse group (gid=$om_gid)." >&2
      exit 1
    fi
  fi
  if ! getent passwd omamouse >/dev/null; then
    sudo useradd -r -M -d /nonexistent -s /usr/bin/nologin -g omamouse -c "OmaMouse input relay" omamouse
    om_uid=$(getent passwd omamouse | cut -d: -f3)
    printf 'user=%s\n' "$om_uid" | sudo tee -a /var/lib/omamouse/managed-principals >/dev/null
  else
    uid=$(getent passwd omamouse | cut -d: -f3)
    pgid=$(getent passwd omamouse | cut -d: -f4)
    gecos=$(getent passwd omamouse | cut -d: -f5)
    shell=$(getent passwd omamouse | cut -d: -f7)
    if [ "$uid" -ge 1000 ] || [ "$pgid" != "$om_gid" ] || [ "$gecos" != "OmaMouse input relay" ] || [ "$shell" != "/usr/bin/nologin" ]; then
      echo "Refusing to reuse existing omamouse user; verify ownership before continuing." >&2
      exit 1
    fi
  fi
  sudo install -Dm755 "$stage/omamouse-input" /usr/local/libexec/omamouse-input
  sudo install -Dm644 "$stage/omamouse-input.service" /etc/systemd/system/omamouse-input.service
  sudo install -Dm644 "$stage/70-omamouse-readonly.rules" /etc/udev/rules.d/70-omamouse-readonly.rules
  sudo udevadm control --reload-rules
  sudo udevadm trigger --subsystem-match=input
  sudo systemctl daemon-reload
  sudo systemctl enable --now omamouse-input.service
)
```

Fresh installs take effect immediately without adding your user to any group or rebooting. Setup copies the three privileged files into a root-owned `0700` staging directory, verifies their exact SHA-256 digests (and `OMAMOUSE_COMMIT` when set on a git checkout) before installing or activating them, verifies actual group membership (both supplementary members and primary GIDs across `getent passwd`) before reusing an existing `omamouse` account/group, refuses unrelated principals, and records created UID/GID values in `/var/lib/omamouse/managed-principals` so removal only deletes principals created by OmaMouse.

### Upgrading from `1.0.0` & Verifying Permissions

If you previously installed the legacy `1.0.0` `uaccess` rule or added your login user to the `omamouse` group, remove the legacy rule and group membership first, remove the legacy per-user ACL only on `seat0` non-keyboard/non-joystick pointer devices while preserving existing ACL masks (`setfacl -n`), verify ownership of any existing `omamouse` account (adopt an earlier OmaMouse system user with `sudo usermod -c "OmaMouse input relay" omamouse` after inspecting `getent passwd omamouse`), then re-run the setup block above and **replug external mice and reboot** (for built-in touchpads/internal pointers) so `systemd-udev` clears any sticky `uaccess` tag left by the removed `1.0.0` rule:

```sh
if [ -f /etc/udev/rules.d/70-omamouse-uaccess.rules ]; then
  sudo rm -f /etc/udev/rules.d/70-omamouse-uaccess.rules
  for dev in /dev/input/event*; do
    [ -c "$dev" ] || continue
    props=$(udevadm info -q property "$dev" 2>/dev/null)
    seat=$(printf '%s\n' "$props" | awk -F= '$1=="ID_SEAT" {print $2; exit}')
    [ -z "$seat" ] || [ "$seat" = "seat0" ] || continue
    case "$props" in
      *ID_INPUT_KEYBOARD=1*|*ID_INPUT_JOYSTICK=1*) continue ;;
      *ID_INPUT_MOUSE=1*|*ID_INPUT_TOUCHPAD=1*)
        if getfacl -cp "$dev" 2>/dev/null | grep -q "^user:$USER:"; then
          sudo setfacl -n -x "u:$USER" -- "$dev"
        fi
        ;;
    esac
  done
fi
if getent group omamouse 2>/dev/null | cut -d: -f4 | tr ',' '\n' | grep -qx "$USER"; then
  sudo gpasswd -d "$USER" omamouse
fi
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
- `udev/70-omamouse-readonly.rules` restricts matching to `seat0`, enforces `ENV{ID_INPUT_KEYBOARD}!="1"` and `ENV{ID_INPUT_JOYSTICK}!="1"`, and adds only `g:omamouse:r` via `setfacl -n -m g:omamouse:r -- %N` without recalculating the ACL mask, preserving all existing device ACL grants, masks, and effective permissions so removal (`setfacl -n -x g:omamouse`) is cleanly reversible.
- `/usr/local/libexec/omamouse-input` is installed root-owned (`0755`) outside the user checkout and runs under `omamouse-input.service` as unprivileged `User=omamouse` with `python3 -I`, `DevicePolicy=closed`, `DeviceAllow=char-input r`, `PrivateNetwork=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `NoNewPrivileges=yes`, `MemoryDenyWriteExecute=yes`, and empty capability sets. It verifies each device's seat (`seat0` and active session `DEVICES`), opens pointers `O_RDONLY` without `EVIOCGRAB`, checks peer eligibility (`SO_PEERCRED` UID, active graphical session cgroup, `quickshell` parent, `omamouse` `engine.py` cmdline, and post-query re-verified `logind` lock state where any positive lock observation immediately revokes leases) before reserving any connection slot, requires a short-TTL (`1.0s`) session-bound unlock lease from the verified shell peer that is revoked immediately on stock `omarchy.lock` transitions (`inotify` on the parent `quickshell` instance log), `logind` D-Bus lock/sleep signals, Hyprland events, unknown lock state, disconnect, expiry, or session change and always requires a fresh combined compositor + shell lock check (`engine.py --check-lock`) before reauthorizing, and delivers only abstract click/scroll names over `/run/omamouse/events.sock`.
- `Service.qml` discovers soundpacks through a bounded `engine.py --list-packs` helper (`max 128 packs / 512 scanned entries`), reads `config.json` asynchronously with `timeout 2 head -c 65537`, and `Model.js` enforces strict output-byte, pack-count, config-size, event-key, and entry limits before passing data to the engine.
- `engine.py` never opens `/dev/input/*`, disconnects from `/run/omamouse/events.sock` while paused/locked, runs as a supervised child of `omarchy-shell` (`python3 -I`), confines custom sound files through pack-directory-anchored `openat` traversal (`O_DIRECTORY | O_NOFOLLOW | O_NONBLOCK`) with regular-file verification, standalone audio allowlisting (`.wav`/`.ogg`/`.opus`/`.flac`/`.mp3` with magic-byte validation, explicit `ffmpeg` demuxer `-f`, and `-protocol_whitelist pipe` over `pipe:0` so secondary file/network opens are denied), enforces file size, duration, memory, and decode-time limits, and decodes soundpacks off the IPC loop so lock-screen pauses remain immediately responsive.
- No events, coordinates, or analytics are ever logged to disk or sent over the network.
- While the Omarchy session is locked (`omarchy-hyprland-session-locked`), `engine.py` pauses playback automatically.

## Install

Install from the verified Omarchy plugin marketplace snapshot, or if installing directly from git, pin your checkout to the reviewed commit SHA listed in the marketplace before running the privileged setup:

```sh
omarchy plugin add https://github.com/muadzhdz/omamouse.git --enable
OMAMOUSE_COMMIT="<reviewed-commit-sha>"
git -C ~/.config/omarchy/plugins/io.github.muadzhdz.omamouse checkout --detach "$OMAMOUSE_COMMIT"
```

Then run the verified setup block in [Requirements & Permissions](#requirements--permissions), which checks `OMAMOUSE_COMMIT` (when set) and validates the root-staged SHA-256 checksums of `omamouse-input`, `omamouse-input.service`, and `70-omamouse-readonly.rules` before installing or activating them.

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

Optionally remove the pointer relay service, `udev` rule, OmaMouse ACL entry (limited to `seat0` non-keyboard/non-joystick pointer devices that carry `group:omamouse:`, preserving unrelated ACL grants and masks via `setfacl -n`), and only the `omamouse` principals whose exact UID/GID was recorded as created by setup:

```sh
sudo systemctl disable --now omamouse-input.service 2>/dev/null || true
had_omamouse_rule=0
[ -f /etc/udev/rules.d/70-omamouse-readonly.rules ] && had_omamouse_rule=1
sudo rm -f /etc/systemd/system/omamouse-input.service /usr/local/libexec/omamouse-input /etc/udev/rules.d/70-omamouse-readonly.rules
sudo systemctl daemon-reload
if [ "$had_omamouse_rule" = 1 ] || [ -f /var/lib/omamouse/managed-principals ]; then
  for dev in /dev/input/event*; do
    [ -c "$dev" ] || continue
    props=$(udevadm info -q property "$dev" 2>/dev/null)
    seat=$(printf '%s\n' "$props" | awk -F= '$1=="ID_SEAT" {print $2; exit}')
    [ -z "$seat" ] || [ "$seat" = "seat0" ] || continue
    case "$props" in
      *ID_INPUT_KEYBOARD=1*|*ID_INPUT_JOYSTICK=1*) continue ;;
      *ID_INPUT_MOUSE=1*|*ID_INPUT_TOUCHPAD=1*)
        if getfacl -cp "$dev" 2>/dev/null | grep -q "^group:omamouse:"; then
          sudo setfacl -n -x g:omamouse -- "$dev"
        fi
        ;;
    esac
  done
fi
sudo udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=input
if [ -f /var/lib/omamouse/managed-principals ]; then
  managed_uid=$(awk -F= '$1=="user" {print $2; exit}' /var/lib/omamouse/managed-principals)
  managed_gid=$(awk -F= '$1=="group" {print $2; exit}' /var/lib/omamouse/managed-principals)
  if [ -n "$managed_uid" ] && getent passwd omamouse >/dev/null; then
    cur_uid=$(getent passwd omamouse | cut -d: -f3)
    cur_gecos=$(getent passwd omamouse | cut -d: -f5)
    if [ "$cur_uid" = "$managed_uid" ] && [ "$cur_gecos" = "OmaMouse input relay" ]; then
      sudo userdel omamouse
    fi
  fi
  if [ -n "$managed_gid" ] && getent group omamouse >/dev/null; then
    cur_gid=$(getent group omamouse | cut -d: -f3)
    cur_members=$(getent group omamouse | cut -d: -f4)
    cur_primary=$(getent passwd | awk -F: -v g="$cur_gid" '$4==g {print $1}')
    if [ "$cur_gid" = "$managed_gid" ] && [ -z "$cur_members" ] && [ -z "$cur_primary" ]; then
      sudo groupdel omamouse
    fi
  fi
  sudo rm -rf /var/lib/omamouse
fi
```

## License

MIT License — see [LICENSE](LICENSE). All bundled audio recordings are MIT, CC0 Public Domain, or CC BY 4.0 — see [NOTICE](NOTICE) for full attributions.
