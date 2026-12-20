# KineShoot BLE Control

The firmware now advertises only the custom control service used by the iPhone app. It no longer advertises a BLE HID keyboard or media remote.

## Device

```text
Name: KineShoot-Cam
Service: 6b1d0001-9a3f-4d2a-8f6f-6b1d00000001
Characteristic: 6b1d0002-9a3f-4d2a-8f6f-6b1d00000002
```

## Commands

```text
0x01 = start IMU capture only
0x02 = reserved for capture plus a phone-side video action
0x03, seconds = start capture with variable red-light/IMU duration
0x04, pair, phase = flash a fatigue shot marker; phase 0=start, 1=end
```

The iPhone app sends `0x03,7` for normal capture and `0x03,20` for a
fatigue burst. Normal capture uses:

```text
1 second blue light + 7 seconds red/IMU + 2 seconds green tail
```

Fatigue capture uses:

```text
1 second blue light + 20 seconds red/IMU + 2 seconds green tail
```

The fatigue marker command flashes the requested pair color for about
500 ms and then returns to red.

## Expected Serial Output

```text
BLE_CONTROL_READY,name=KineShoot-Cam,...
BLE_CONNECTED
BLE_COMMAND,capture_seconds,7
CAPTURE_BLUE,seconds=7
CAPTURE_START,file=/capture_001.csv,seconds=7
LED_MARKER_START,pair=1,phase=start,rgb=64,48,0,elapsed_ms=1234
CAPTURE_DONE,...
```

The BOOT button remains available as an offline capture trigger. It no longer sends a phone HID key.
