# surface-dial-bluos-volume-control

Simple device driver for the Microsoft Surface Dial to control the volume of a
BluOS pre-amplifier (developed against an NAD C658, currently running against an
NAD M66 — any BluOS device exposing the port 11000 HTTP API works).

The Dial connects over Bluetooth as a HID-over-GATT device. `surface_dial.py`
reads its rotation and button events directly from `/dev/input/event*` and
translates them into BluOS HTTP API volume calls. It runs as a systemd service
so it starts at boot.

## Behaviour

| Dial input | Action |
| --- | --- |
| Rotate clockwise, **button held** | Increase volume by `step` |
| Rotate counter-clockwise, **button held** | Decrease volume by `step` |
| Double click (two releases under 250 ms) | Toggle mute |
| Rotate without holding the button | Nothing — events are logged and ignored |

Both directions require the button to be held. Volume changes are rate-limited
by `dead_time_ms` and capped at `max_volume_level` to protect the amplifier and
speakers.

## Requirements

- Raspberry Pi (developed on a Pi 4 Model B) running a **64-bit** Raspberry Pi
  OS. 32-bit `armhf` works but is a dead end — see the note at the end.
- A Microsoft Surface Dial.
- A BluOS device reachable over the network on port 11000.
- Python 3.9 or newer.

---

# Agent setup instructions

Instructions for an AI agent (or human) performing a clean install on a fresh OS.
Run every command as the service user (default `pi`), and run the verification
step in each section before continuing. Steps are idempotent — re-running them on
a partially configured system is safe.

**Sections 4 and 5 are where real installs fail.** A fresh Raspberry Pi OS image
ships Bluetooth rfkill-blocked and not pairable, with no pairing agent, and none
of the three failures name their own cause. Do not skip the verification
commands there.

Replace these placeholders throughout:

| Placeholder | Meaning | How to find it |
| --- | --- | --- |
| `<SERVICE_USER>` | User the service runs as | Usually `pi`; `whoami` |
| `<REPO_DIR>` | Absolute path to this checkout | `pwd` after cloning |
| `<BLUOS_IP>` | BluOS device IP | BluOS app, or router DHCP leases |
| `<DIAL_MAC>` | Surface Dial Bluetooth MAC | Section 5 discovers this |

### 1. Install dependencies

The script imports `evdev`, `requests` and `xmltodict`. Install them from apt,
**not** pip: Debian 12 (bookworm) and newer mark the system Python as
externally managed (PEP 668), so `pip install` fails without
`--break-system-packages`. All three are packaged in bookworm and trixie, and
`bluez-tools` provides the pairing agent needed in section 5.

```bash
sudo apt-get update
sudo apt-get install -y git python3-evdev python3-requests python3-xmltodict \
                        bluez bluez-tools rfkill
```

**Verify** — this must print `deps OK` and exit 0:

```bash
python3 -c "import evdev, requests, xmltodict; print('deps OK')"
```

If a package is genuinely unavailable on the target release, fall back to a
virtualenv rather than `--break-system-packages`, and point `ExecStart` in
section 7 at the venv's interpreter.

### 2. Clone the repository

```bash
mkdir -p ~/git && cd ~/git
git clone https://github.com/zhaowei-wang/surface-dial-bluos-volume-control.git surface-dial
cd surface-dial
chmod +x surface_dial.py
```

`surface_dial.py` is launched directly via its `#!/usr/bin/python3` shebang, so
the executable bit is **required** — the service fails with `203/EXEC` without it.

**Verify**:

```bash
test -x surface_dial.py && python3 -m py_compile surface_dial.py && echo OK
```

### 3. Configure the BluOS target

Connection settings are **hardcoded** in `main()` in `surface_dial.py`. Edit
them to match the deployment:

```python
blu_os_device = BluOSDevice(ip='<BLUOS_IP>', port=11000)
```

`BluOSDevice.__init__` also accepts tunables, defaulting to
`max_volume_level=70`, `step=2`, `dead_time_ms=50`. Raise `max_volume_level`
only deliberately — it is a hardware safety limit.

**Verify** — the BluOS API must answer `200`, and `SyncStatus` confirms you have
the right device:

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://<BLUOS_IP>:11000/Status
curl -s http://<BLUOS_IP>:11000/SyncStatus | head -c 200
```

### 4. Bring up the Bluetooth adapter

**A fresh Raspberry Pi OS install can ship with Bluetooth rfkill soft-blocked.**
The symptom is misleading: `bluetoothctl power on` reports only
`org.bluez.Error.Failed`, naming nothing. `hciconfig` gives the real reason.

```bash
sudo rfkill unblock bluetooth
sudo hciconfig hci0 up
bluetoothctl power on
```

Diagnose with `sudo hciconfig hci0 up`: `Operation not possible due to RF-kill
(132)` confirms the block. `rfkill list bluetooth` showing `Soft blocked: yes`
with `Hard blocked: no` is the same finding. A soft block clears from software;
a hard block means a physical switch.

The unblock persists across reboots via `systemd-rfkill`, which saves state to
`/var/lib/systemd/rfkill/`.

**Verify** — `Powered: yes` and both blocks `no`:

```bash
bluetoothctl show | grep -E "Powered|Pairable"
rfkill list bluetooth
```

### 5. Pair the Surface Dial

Two prerequisites that a fresh install does **not** satisfy, and that
`bluetoothctl pair` will not tell you about when it fails with
`org.bluez.Error.AuthenticationFailed`:

**a. The controller must be pairable.** It defaults to `Pairable: no`. Make it
permanent by setting `AlwaysPairable = true` under `[General]` in
`/etc/bluetooth/main.conf`, otherwise it reverts on reboot. This keeps the
controller pairable but **not** discoverable, so a device must already know its
address.

```bash
sudo sed -i 's/^#AlwaysPairable = false/AlwaysPairable = true/' /etc/bluetooth/main.conf
sudo systemctl restart bluetooth.service
bluetoothctl pairable on
```

**b. A pairing agent must be registered and must stay registered.** The Dial
requests a passkey confirmation; with nothing to answer it, `bluetoothd` logs
`No agent available for request type 2` followed by `device_confirm_passkey:
Operation not permitted`, and pairing fails. Passing `--agent` to a one-shot
`bluetoothctl` command does **not** work — the client exits before the request
arrives, taking the agent with it. Use the standing daemon from `bluez-tools`,
installed as a service in section 6.

Then put the Dial in pairing mode — hold the button underneath, beside the
battery compartment, until the LED blinks — and pair **promptly**, because the
pairing window expires in roughly a minute:

```bash
(timeout 30 bluetoothctl --timeout 28 scan on >/dev/null 2>&1) &
sleep 6
bluetoothctl devices | grep -i "Surface Dial"     # confirm it is advertising
bluetoothctl pair <DIAL_MAC>
bluetoothctl trust <DIAL_MAC>
bluetoothctl connect <DIAL_MAC>
```

**`trust` is not optional.** Without it, BlueZ will not auto-reconnect the Dial
after it sleeps or the Pi reboots, and the service will sit in its retry loop
forever.

**Verify** — all four must read `yes`:

```bash
bluetoothctl info <DIAL_MAC> | grep -E "Paired|Bonded|Trusted|Connected"
```

`Paired: no` with `Connected: yes` means bonding failed and only a bare
connection exists. That is **not** sufficient: the Dial speaks HID-over-GATT,
which exposes an input device only once bonding completes. Clear the half-bond
with `bluetoothctl remove <DIAL_MAC>` and retry from a clean state.

The long-term key is written to
`/var/lib/bluetooth/<CONTROLLER_MAC>/<DIAL_MAC>/info`, so the bond survives
reboots. The Dial is a sleeping peripheral and reconnects when you next touch
it, so `Connected: no` on an idle system is normal.

### 6. Install the pairing agent service

Keeps an agent registered across reboots, so future pairing works without
repeating section 5b.

```bash
sudo tee /etc/systemd/system/bt-agent.service > /dev/null <<'EOF'
[Unit]
Description=Bluetooth pairing agent (NoInputNoOutput)
Documentation=man:bt-agent(1)
After=bluetooth.service
Requires=bluetooth.service

[Service]
Type=simple
ExecStart=/usr/bin/bt-agent -c NoInputNoOutput
Restart=always
RestartSec=5
# bt-agent does not exit on SIGTERM (it logs "SIGUSR1 received" and stays up),
# so systemd would wait out the stop timeout on every restart and shutdown.
KillSignal=SIGKILL
TimeoutStopSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now bt-agent.service
```

**Verify** — must print `active`, and a restart must return promptly rather than
hanging for the stop timeout:

```bash
systemctl is-active bt-agent.service
time sudo systemctl restart bt-agent.service
```

### 7. Grant input device access

The script reads `/dev/input/event*`, which is owned by `root:input` with mode
`0660`. The service user must be in the `input` group or every read fails with
`PermissionError`. Recent Raspberry Pi OS images already include `pi`, so check
before changing anything.

```bash
id -nG <SERVICE_USER> | tr ' ' '\n' | grep -qx input || sudo usermod -aG input <SERVICE_USER>
```

A group change only takes effect on a new login session. The systemd service
picks it up on next boot, or immediately after `sudo systemctl restart`.

**Verify** — must print `input`, and the device node must be listed:

```bash
id -nG <SERVICE_USER> | tr ' ' '\n' | grep -x input
grep -A4 'Name="Surface Dial System Multi Axis"' /proc/bus/input/devices | grep Handlers
```

The event number is **not** stable across reboots or reconnects. The script
resolves it at runtime by name via `get_surface_dial_evdev()`, so do not
hardcode it anywhere.

### 8. Install the systemd service

```bash
sudo tee /etc/systemd/system/surface_dial_volume_control.service > /dev/null <<'EOF'
[Unit]
Description=Surface Dial BluOS Volume Control
After=multi-user.target bluetooth.target

[Service]
Type=exec
User=<SERVICE_USER>
Environment=PYTHONUNBUFFERED=1
ExecStart=<REPO_DIR>/surface_dial.py
RestartSec=10
Restart=always

[Install]
WantedBy=multi-user.target
EOF
```

Substitute `<SERVICE_USER>` and `<REPO_DIR>` with literal values — systemd does
not expand placeholders, `~`, or shell variables in `ExecStart`.

Notes on this unit:

- **`Environment=PYTHONUNBUFFERED=1` is load-bearing for diagnostics.** Python
  block-buffers stdout when it is a pipe, so without it the journal stays
  completely empty and the service looks dead even while running correctly.
- `Restart=always` with `RestartSec=10` is deliberate. The Dial is a Bluetooth
  device that sleeps when idle, so the process is expected to exit and be
  restarted over the device's lifetime.
- `main()` additionally retries internally every 3 seconds until the Dial's
  event node appears, so the service can start before Bluetooth is ready.
- Install to `/etc/systemd/system/`, not `/lib/systemd/system/` — the latter is
  owned by the package manager.

### 9. Enable and start

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now surface_dial_volume_control.service
```

**Verify** — must print `enabled` then `active`:

```bash
systemctl is-enabled surface_dial_volume_control.service
systemctl is-active surface_dial_volume_control.service
```

### 10. Confirm end to end

```bash
journalctl -u surface_dial_volume_control.service -n 20 --no-pager
```

A healthy start logs `Creating surface dial volume control at evdev
/dev/input/eventN`. Before the Dial connects you will see `Could not find
surface dial evdev device!` every 3 seconds — that is the retry loop working,
not an error.

Then **hold the Dial's button and rotate**. The log should show `Button
pressed.` followed by `Rotated CW.` / `Rotated CCW.`, and the BluOS volume
should track the rotation. Rotating without holding the button logs rotation
events but deliberately changes nothing.

Confirm the amplifier actually moved, rather than trusting the log alone:

```bash
curl -s http://<BLUOS_IP>:11000/Status | grep -oE "<volume>[0-9]+</volume>"
```

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `org.bluez.Error.Failed` on `power on` | Bluetooth rfkill soft-blocked | Section 4 |
| `AuthenticationFailed` on `pair` | Not pairable, or no agent registered | Section 5, then 6 |
| `Paired: no` but `Connected: yes` | Half-bond; HID-over-GATT needs a bond | `bluetoothctl remove`, retry section 5 |
| `Could not find surface dial evdev device!` repeating | Dial not connected, not bonded, or not trusted | Sections 5 and 7 |
| Journal completely empty while service runs | Python stdout buffering | `Environment=PYTHONUNBUFFERED=1` |
| `status=203/EXEC` | Missing executable bit | `chmod +x surface_dial.py` |
| `PermissionError` on `/dev/input/eventN` | User not in `input` group | Section 7, then reboot |
| `ModuleNotFoundError` | Deps missing, or venv not used by `ExecStart` | Section 1 |
| `systemctl restart bt-agent` hangs ~90 s | `KillSignal=SIGKILL` missing from the unit | Section 6 |
| Service active, volume never changes | Wrong `<BLUOS_IP>`, or button not held while rotating | Section 3 verification |
| Volume stops rising partway | `max_volume_level` cap reached | Raise it in `main()`, deliberately |

Useful commands:

```bash
systemctl status surface_dial_volume_control.service
journalctl -u surface_dial_volume_control.service -f
sudo systemctl restart surface_dial_volume_control.service
```

To run in the foreground for debugging, stop the service first — two processes
reading the same event device will fight over input:

```bash
sudo systemctl stop surface_dial_volume_control.service
./surface_dial.py
```

## A note on 32-bit

This runs on 32-bit `armhf` Raspberry Pi OS, but that platform is a dead end:
Debian 10 (buster) repositories are offline, and `apt` cannot upgrade across to
`arm64` — it is a different architecture, not a newer release. Reinstalling from
a 64-bit image is the only route, and the Pi 3 and later are all 64-bit capable.
Prefer a 64-bit image for new installs.
