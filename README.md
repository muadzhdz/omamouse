# OmaMouse

Mouse click and scroll wheel sounds for the Omarchy Quattro shell.

![OmaMouse panel](preview.png)

OmaMouse plays recorded click, release, middle-click, side-button, and scroll-wheel feedback across 11 mouse profiles — from ergonomic and gaming mice to standard, budget, and silent models. Each bundled profile has distinct left/right button voicing and its own dedicated scroll wheel recording.

No `input` group membership, no desktop-user `/dev/input` access, and no compiled binary. Follows Omarchy's active theme and all 50 Omarchy languages live.

## Requirements & Permissions

- **Omarchy 4 (Quattro)** with `omarchy-shell`. The stock `omarchy.lock` plugin and lock plugins cloned from it are both supported
- **Python 3** (standard library only — no third-party Python packages and no compiled binaries)
- **`libpulse-simple.so.0`** (provided by PipeWire on Omarchy)
- **`ffmpeg`** (optional, already shipped with Omarchy, used only if custom user soundpacks contain OGG/MP3/FLAC)
- **Sandboxed read-only pointer relay (`omamouse-input.service` + `omamouse-lock.service`)**: a dedicated unprivileged system account (`omamouse`, never your login user) receives tracked read-only (`r--`) POSIX ACL access to non-keyboard pointer `evdev` nodes and forwards only abstract click/scroll names over a one-way `/run/omamouse/events.sock` stream to the active `seat0` user UID (`SO_PEERCRED`) only while `omamouse-lock.service` independently verifies the session is unlocked:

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
  sudo install -m 600 -- "$plugin_dir/system/omamouse_lock.py" "$stage/omamouse-lock"
  sudo install -m 600 -- "$plugin_dir/system/omamouse-input.service" "$stage/omamouse-input.service"
  sudo install -m 600 -- "$plugin_dir/system/omamouse-lock.service" "$stage/omamouse-lock.service"
  sudo install -m 600 -- "$plugin_dir/udev/70-omamouse-readonly.rules" "$stage/70-omamouse-readonly.rules"
  sudo sha256sum -c <<EOF
2d8d7e430b20e281bc40ec3d57facf2580c93ae733fe8b5ecaac2b685ea53645  $stage/omamouse-input
bfe0960d4235b8101f0850ae3c39f19345b1ee885701015a21f9c9814132ba02  $stage/omamouse-lock
ffd4b1a5c0af60a1896941fe5eed0bd1821ce85e93949b6b550ac90b7ab45728  $stage/omamouse-input.service
c2b353d104166466f863a1f23456d38e96e16bafbb84af4f1cd9bb38c6bfcaba  $stage/omamouse-lock.service
7ec8b4b52e129b5187bda722707e912996abc376c2bbf152404caac7e3b90fcf  $stage/70-omamouse-readonly.rules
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
  prev_lock_inv=$(systemctl show -p InvocationID --value omamouse-lock.service 2>/dev/null || true)
  prev_input_inv=$(systemctl show -p InvocationID --value omamouse-input.service 2>/dev/null || true)
  sudo install -Dm755 "$stage/omamouse-input" /usr/local/libexec/omamouse-input
  sudo install -Dm755 "$stage/omamouse-lock" /usr/local/libexec/omamouse-lock
  sudo install -Dm644 "$stage/omamouse-input.service" /etc/systemd/system/omamouse-input.service
  sudo install -Dm644 "$stage/omamouse-lock.service" /etc/systemd/system/omamouse-lock.service
  sudo install -Dm644 "$stage/70-omamouse-readonly.rules" /etc/udev/rules.d/70-omamouse-readonly.rules
  sudo udevadm control --reload-rules
  sudo udevadm trigger --subsystem-match=input
  sudo systemctl daemon-reload
  sudo systemctl enable omamouse-lock.service omamouse-input.service
  sudo systemctl restart omamouse-lock.service omamouse-input.service
  for unit in omamouse-lock.service omamouse-input.service; do
    state=$(systemctl show -p ActiveState --value "$unit")
    sub=$(systemctl show -p SubState --value "$unit")
    pid=$(systemctl show -p MainPID --value "$unit")
    inv=$(systemctl show -p InvocationID --value "$unit")
    if [ "$unit" = "omamouse-lock.service" ]; then prev_inv="$prev_lock_inv"; else prev_inv="$prev_input_inv"; fi
    if [ "$state" != "active" ] || [ "$sub" != "running" ] || [ -z "$pid" ] || [ "$pid" -le 0 ] 2>/dev/null || [ -z "$inv" ] || [ "$inv" = "$prev_inv" ]; then
      echo "$unit did not restart cleanly (state=$state/$sub pid=$pid)." >&2
      exit 1
    fi
  done
)
```

Fresh installs and upgrades take effect immediately without adding your user to any group or rebooting. Setup copies the five privileged files into a root-owned `0700` staging directory, verifies their exact SHA-256 digests (and `OMAMOUSE_COMMIT` when set on a git checkout) before installing or activating them, verifies actual group membership (both supplementary members and primary GIDs across `getent passwd`) before reusing an existing `omamouse` account/group, refuses unrelated principals, records created UID/GID values in `/var/lib/omamouse/managed-principals` so removal only deletes principals created by OmaMouse, enables and restarts both `omamouse-lock.service` and `omamouse-input.service`, and confirms a new active running `InvocationID` and `MainPID` for each unit.

### Upgrading from `1.0.0` & Verifying Permissions

If you previously installed the legacy `1.0.0` `uaccess` rule or added your login user to the `omamouse` group, remove the legacy rule and group membership first, verify ownership of any existing `omamouse` account (adopt an earlier OmaMouse system user with `sudo usermod -c "OmaMouse input relay" omamouse` after inspecting `getent passwd omamouse`), then re-run the setup block above and **replug external mice and reboot** (for built-in touchpads/internal pointers) so `systemd-udev` clears only the `uaccess`-managed grant without disturbing any independently managed per-user ACLs:

```sh
if [ -f /etc/udev/rules.d/70-omamouse-uaccess.rules ]; then
  sudo rm -f /etc/udev/rules.d/70-omamouse-uaccess.rules
  sudo udevadm control --reload-rules
fi
if getent group omamouse 2>/dev/null | cut -d: -f4 | tr ',' '\n' | grep -qx "$USER"; then
  sudo gpasswd -d "$USER" omamouse
fi
```

After replugging/rebooting, verify that your login user is not in `omamouse` or `input`, both `omamouse-lock.service` and `omamouse-input.service` are active, and every connected non-keyboard pointer node shows `group:omamouse:r--`, `other::---`, **no** `user:<your-user>:rw-`, and **no** `uaccess` in `TAGS`:

```sh
id -nG
systemctl is-active omamouse-lock.service omamouse-input.service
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
- `udev/70-omamouse-readonly.rules` restricts matching to `seat0`, enforces `ENV{ID_INPUT_KEYBOARD}!="1"` and `ENV{ID_INPUT_JOYSTICK}!="1"`, invokes `/usr/local/libexec/omamouse-input --grant-acl %N` on `add|change`, and invokes `--forget-acl %N` on `remove`. Before adding `g:omamouse:r` via `setfacl -n -m g:omamouse:r -- %N` (without recalculating the ACL mask), it checks whether the node already carries an unrelated `group:omamouse:` ACL and skips modifying or recording it if so; every OmaMouse-created grant is recorded with its `st_dev`, `st_ino`, `major:minor`, post-grant `st_ctime_ns`, exact `group:omamouse:r--` entry, and `getfacl` SHA-256 digest under `/run/omamouse-grants` so `--revoke-acls` removes only unmodified grants on the exact original device node while preserving replacement devices and administrator-modified ACLs.
- Session lock verification runs outside the desktop user's UID in a separate unprivileged service (`omamouse-lock.service`, `/usr/local/libexec/omamouse-lock`, `User=omamouse`, `Group=omamouse`) with `DevicePolicy=closed` (zero `/dev/input` access), `InaccessiblePaths=/home /root`, and only `CAP_SETUID`/`CAP_SETGID` (`CapabilityBoundingSet` + `AmbientCapabilities`) to fork a privilege-dropped child (`setgroups([])`, `setgid`, `setuid`, `PR_CAP_AMBIENT_CLEAR_ALL`, `capset(0)`, `PR_SET_NO_NEW_PRIVS`, with verified zero effective/permitted/ambient capabilities — and the same capability drop before helper `loginctl`/`busctl` subprocesses). It reads `seat0` and `logind` `LockedHint`, resolves the `logind` session `CONTROLLER` PID on the system bus, verifies that the compositor peer matches the root-owned `/usr/bin/Hyprland` binary (`(st_dev, st_ino)`, `TracerPid == 0`, `SO_PEERCRED`), queries `j/monitors` and `j/layers`, verifies the `omarchy-shell` peer against the installed root-owned `/usr/bin/quickshell` binary, root-owned `/usr/share/omarchy/shell/shell.qml`, exact `-p /usr/share/omarchy/shell` invocation without loader/QML override env vars, `TracerPid == 0`, matching session cgroup, verified `/usr/bin/bash /usr/share/omarchy/bin/omarchy-launch-shell` parent spawned by `Hyprland`, and compositor-attested `omarchy-*` Wayland layer ownership, falls back to quickshell's own IPC socket (`/run/user/<uid>/quickshell/by-pid/<shell-pid>/ipc.sock`) only when the shell socket replies `SKIP` (a lock plugin cloned from `omarchy.lock` whose plain `IpcHandler` is not registered on that socket), authenticating that socket's peer with `SO_PEERCRED` against the verified shell PID and UID before sending a bounded `lock isLocked` call and accepting only an exact `true`/`false` reply, watches its instance log via `inotify` for immediate lock transitions, re-checks `seat0` after probing, and streams verified lock state over `/run/omamouse-lock/status.sock` (`omamouse:omamouse 0660`) strictly to `omamouse-input.service`.
- `/usr/local/libexec/omamouse-input` is installed root-owned (`0755`) outside the user checkout and runs under `omamouse-input.service` as unprivileged `User=omamouse` with `python3 -I`, `DevicePolicy=closed`, `DeviceAllow=char-input r`, `PrivateNetwork=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `NoNewPrivileges=yes`, `MemoryDenyWriteExecute=yes`, and empty capability sets. It verifies each device's seat (`seat0` and non-empty active session `DEVICES=`, failing closed whenever `DEVICES=` is missing or empty), opens pointers `O_RDONLY` without `EVIOCGRAB`, enforces `SO_PEERCRED` UID matching against the active `seat0` session only while `omamouse-lock.service` reports a fresh (`<= 1.0s`), session-bound verified unlocked state, and serves a strictly one-way stream of abstract click/scroll names on `/run/omamouse/events.sock` (dropping any client that attempts to write to it).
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

Then run the verified setup block in [Requirements & Permissions](#requirements--permissions), which checks `OMAMOUSE_COMMIT` (when set) and validates the root-staged SHA-256 checksums of `omamouse-input`, `omamouse-lock`, `omamouse-input.service`, `omamouse-lock.service`, and `70-omamouse-readonly.rules` before installing or activating them.

## Usage

- **Left-click** the mouse icon in the top bar to open or close the OmaMouse panel.
- **Right-click** the icon to mute or unmute immediately (the icon dims while muted).
- Select any soundpack to switch immediately and hear a click-and-scroll preview.
- Toggle **Mute scroll** to silence scroll-wheel sounds and hide the scroll slider while keeping clicks active.
- Adjust **Click** and **Scroll** volumes independently (`0–100%`).
- If the panel shows **Needs pointer relay setup**, the lock verifier could not confirm the session is unlocked, so the relay stays off. Re-run the verified setup block in [Requirements & Permissions](#requirements--permissions) to install the current privileged files and restart both services, then reopen the panel.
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

Optionally remove both relay services, the `udev` rule, only the `group:omamouse:` ACL entries recorded as created by OmaMouse (`--revoke-acls`, preserving independently managed ACLs and masks via `setfacl -n`), and only the `omamouse` principals whose exact UID/GID was recorded as created by setup:

```sh
sudo systemctl disable --now omamouse-input.service omamouse-lock.service 2>/dev/null || true
if [ -x /usr/local/libexec/omamouse-input ]; then
  sudo /usr/local/libexec/omamouse-input --revoke-acls
fi
sudo rm -f /etc/systemd/system/omamouse-input.service /etc/systemd/system/omamouse-lock.service /usr/local/libexec/omamouse-input /usr/local/libexec/omamouse-lock /etc/udev/rules.d/70-omamouse-readonly.rules
sudo systemctl daemon-reload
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
