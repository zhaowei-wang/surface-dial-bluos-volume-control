# surface-dial-bluos-volume-control

Simple device driver for the Microsoft Surface Dial to control the BluOS NAD C658
pre-amplifier volume.

The Dial connects over Bluetooth as a HID device. `surface_dial.py` reads its
rotation and button events directly from `/dev/input/event*` and translates them
into BluOS HTTP API volume calls. It runs as a systemd service so it starts at
boot.

## Behaviour

| Dial input | Action |
| --- | --- |
| Rotate clockwise, button held | Increase volume by `step` |
| Rotate counter-clockwise, button held | Decrease volume by `step` |
| Double click | Toggle mute |

Volume changes are rate-limited by `dead_time_ms` and capped at
`max_volume_level` to protect the amplifier and speakers.

## Requirements

- Raspberry Pi (developed on a Pi 4 Model B) running Raspberry Pi OS. A 64-bit
  image is recommended for new installs.
- A Microsoft Surface Dial.
- A BluOS device (NAD C658) reachable over the network on port 11000.
- Python 3.7 or newer.

---

# Agent setup instructions

Instructions for an AI agent (or human) performing a clean install on a fresh OS.
Run every command as the service user (default `pi`), and run the verification
step in each section before continuing. Steps are idempotent — re-running them on
a partially configured system is safe.

Replace these placeholders throughout:

| Placeholder | Meaning | How to find it |
| --- | --- | --- |
| `<SERVICE_USER>` | User the service runs as | Usually `pi`; `whoami` |
| `<REPO_DIR>` | Absolute path to this checkout | `pwd` after cloning |
| `<BLUOS_IP>` | BluOS device IP | BluOS app, or router DHCP leases |
| `<DIAL_MAC>` | Surface Dial Bluetooth MAC | Step 3 discovers this |

### 1. Install dependencies

The script imports `evdev`, `requests` and `xmltodict`. Install them from apt,
**not** pip: Debian 12 (bookworm) and newer mark the system Python as
externally managed (PEP 668), so `pip install` fails without
`--break-system-packages`. All three are packaged in bookworm and trixie.

```bash
sudo apt-get update
sudo apt-get install -y git python3-evdev python3-requests python3-xmltodict bluez
```

**Verify** — this must print `deps OK` and exit 0:

```bash
python3 -c "import evdev, requests, xmltodict; print('deps OK')"
```

If a package is genuinely unavailable on the target release, fall back to a
virtualenv rather than `--break-system-packages`, and point `ExecStart` in step 6
at the venv's interpreter.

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

### 3. Pair the Surface Dial over Bluetooth

Press and hold the Dial's pairing button (underneath, beside the battery
compartment) until its LED blinks, then:

```bash
bluetoothctl
# in the bluetoothctl prompt:
power on
agent on
default-agent
scan on
# wait for: [NEW] Device <DIAL_MAC> Surface Dial
scan off
pair <DIAL_MAC>
trust <DIAL_MAC>
connect <DIAL_MAC>
quit
```

**`trust` is not optional.** Without it, BlueZ will not auto-reconnect the Dial
after it sleeps or the Pi reboots, and the service will sit in its retry loop
forever.

**Verify** — both lines must read `yes`:

```bash
bluetoothctl info <DIAL_MAC> | grep -E "Paired|Trusted"
```

### 4. Grant input device access

The script reads `/dev/input/event*`, which is owned by `root:input` with mode
`0660`. The service user must be in the `input` group or every read fails with
`PermissionError`.

```bash
sudo usermod -aG input <SERVICE_USER>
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

### 5. Configure the BluOS target

Connection settings are currently **hardcoded** in `main()` in
`surface_dial.py`. Edit them to match the deployment:

```python
blu_os_device = BluOSDevice(ip='<BLUOS_IP>', port=11000)
```

`BluOSDevice.__init__` also accepts tunables, defaulting to
`max_volume_level=70`, `step=2`, `dead_time_ms=50`. Raise `max_volume_level`
only deliberately — it is a hardware safety limit.

**Verify** — the BluOS API must answer `200` before starting the service:

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://<BLUOS_IP>:11000/Status
```

### 6. Install the systemd service

```bash
sudo tee /etc/systemd/system/surface_dial_volume_control.service > /dev/null <<'EOF'
[Unit]
Description=Surface Dial BluOS Volume Control
After=multi-user.target bluetooth.target

[Service]
Type=exec
User=<SERVICE_USER>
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

- `Restart=always` with `RestartSec=10` is deliberate. The Dial is a Bluetooth
  device that sleeps when idle, so the process is expected to exit and be
  restarted over the device's lifetime.
- `main()` additionally retries internally every 3 seconds until the Dial's
  event node appears, so the service can start before Bluetooth is ready.
- Install to `/etc/systemd/system/`, not `/lib/systemd/system/` — the latter is
  owned by the package manager.

### 7. Enable and start

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now surface_dial_volume_control.service
```

**Verify** — must print `enabled` then `active`:

```bash
systemctl is-enabled surface_dial_volume_control.service
systemctl is-active surface_dial_volume_control.service
```

### 8. Confirm end to end

```bash
journalctl -u surface_dial_volume_control.service -n 20 --no-pager
```

A healthy start logs `Creating surface dial volume control at evdev
/dev/input/eventN`. Then hold the Dial's button and rotate it: the log should
show `Rotated CW.` / `Rotated CCW.` and the BluOS volume should track the
rotation.

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `Could not find surface dial evdev device!` repeating | Dial not connected or not trusted | Step 3; confirm `Trusted: yes` |
| `status=203/EXEC` | Missing executable bit | `chmod +x surface_dial.py` |
| `PermissionError` on `/dev/input/eventN` | User not in `input` group | Step 4, then reboot |
| `ModuleNotFoundError` | Deps missing, or venv not used by `ExecStart` | Step 1 |
| Service active, volume never changes | Wrong `<BLUOS_IP>`, or button not held while rotating | Step 5 verification |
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
