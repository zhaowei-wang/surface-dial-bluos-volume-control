#!/usr/bin/python3

import os
import re
import asyncio
from evdev import InputDevice
import requests
import time
import xmltodict

def epoch_ms():
    return round(time.time() * 1000)

def get_surface_dial_evdev(device_name="Surface Dial System Multi Axis"):
    proc_path = "/proc/bus/input/devices"
    
    if not os.path.exists(proc_path):
        print(f"Error: {proc_path} does not exist. Are you running on Linux?")
        return None

    with open(proc_path, "r") as f:
        # Split the file by double newlines to isolate each device block
        device_blocks = f.read().split("\n\n")

    for block in device_blocks:
        # Check if the target device name exists in the Name (N:) line of this block
        # We use quotes around the name to ensure an exact match
        if f'Name="{device_name}"' in block:
            # Look for the Handlers (H:) line inside this specific block
            # Example: H: Handlers=js0 event4 mouse0
            match = re.search(r"H:\s*Handlers=.*?(event\d+)", block)
            if match:
                event_node = match.group(1)
                return os.path.join("/dev/input", event_node)
                
    return None

class BluOSDevice(object):
    def __init__(self, ip, port, max_volume_level=70, step=2, dead_time_ms=50):
        # 0 to 100.
        self._max_volume_level = max_volume_level
        self._url = 'http://' + ip + ':' + str(port) + '/'
        self._step = step
        self._dead_time_ms = dead_time_ms
        
        r = requests.get(self._url + 'Status')
        r = xmltodict.parse(r.content)
        self._current_volume = int(r['status']['volume'])
        self._time_since_last_action = epoch_ms()
        self._is_muted = False

    def toggle_mute(self):
        mute_value = 0 if self._is_muted else 1
        url = self._url + 'Volume?mute=' + str(mute_value)
        r = requests.get(url)
        r = xmltodict.parse(r.content)
        self._is_muted = True if int(r['volume']['@mute']) == 1 else False

    def increase_volume(self):
        self._change_volume(self._step)

    def decrease_volume(self):
        self._change_volume(-self._step)

    def _change_volume(self, delta_volume):
        current_time = epoch_ms()
        if current_time - self._time_since_last_action < self._dead_time_ms:
            return
        else:
            self._time_since_last_action = current_time
        
        new_volume = self._current_volume + delta_volume
        if delta_volume > 0 and new_volume > self._max_volume_level:
            print('Exceeded max volume', self._max_volume_level)
            return
        
        url = self._url + 'Volume?level=' + str(new_volume)
        r = requests.get(url)
        r = xmltodict.parse(r.content)
        self._current_volume = int(r['volume']['#text'])

        print('Volume level', self._current_volume)

def button_pressed(event):
    return event.type == 1 and event.code == 256 and event.value == 1

def button_released(event):
    return event.type == 1 and event.code == 256 and event.value == 0

def rotated_clockwise(event):
    return event.type == 2 and event.code == 7 and event.value > 0

def rotated_counter_clockwise(event):
    return event.type == 2 and event.code == 7 and event.value < 0

async def volume_control(surface_dial_device, blu_os_device):
    button_held = False
    mute_detection_time_ms = 250
    last_button_release = epoch_ms()
    async for event in surface_dial_device.async_read_loop():
        print(repr(event))
        if button_pressed(event):
            print('Button pressed.')
            button_held = True
        elif button_released(event):
            print('Button released.')
            button_held = False
            if epoch_ms() - last_button_release < mute_detection_time_ms:
                blu_os_device.toggle_mute()
            last_button_release = epoch_ms()
        elif rotated_clockwise(event):
            print('Rotated CW.')
            if button_held:
                  blu_os_device.increase_volume()
        elif rotated_counter_clockwise(event):
            print('Rotated CCW.')
            if button_held:
                  blu_os_device.decrease_volume()
            
        

def main():
    while True:
        try:
            evdev_path = get_surface_dial_evdev()
            if evdev_path:
                print('Creating surface dial volume control at evdev', evdev_path)
                surface_dial_device = InputDevice(evdev_path)
                break
        except:
            pass
        print('Could not find surface dial evdev device!')
        time.sleep(3)
    blu_os_device = BluOSDevice(ip='192.168.1.32', port=11000)
    
    loop = asyncio.get_event_loop()
    loop.run_until_complete(volume_control(surface_dial_device, blu_os_device))

if __name__ == '__main__':
    main()
