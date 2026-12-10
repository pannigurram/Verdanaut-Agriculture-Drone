SMART FARMING ASSISTANT — RASPBERRY PI 3B+
=============================================

FILES
- smart_farming_assistant.py: integrated Flask dashboard, Picamera2 live feed,
  OpenCV colour-pattern analysis, sensor polling, optional DHT22/I2C LCD,
  relay control, estimated NPK placeholder values.

IMPORTANT HARDWARE NOTES
1. Raspberry Pi GPIO is 3.3V only. Never feed a 5V signal into GPIO.
2. The current soil moisture connection uses DO (digital threshold), so the
   displayed percentage is only an approximate demo value, not a measurement.
   For real percentage, use AO through an ADC (e.g. MCP3008) and calibrate it.
3. NPK values 120/60/80 are illustrative estimates. No actual NPK reading is
   possible until the sensor and its interface/register map are connected.
4. OpenCV colour rules are a demonstration, not reliable disease diagnosis.
5. Relay is configured active-low by default. Change RELAY_ACTIVE_LOW if your
   relay board behaves differently. Test first with the pump power disconnected.
6. Rain sensor logic polarity can differ by module; check RAIN_DETECTED_LEVEL.
7. LCD I2C address defaults to 0x27. If i2cdetect reports 0x3f, change the
   address in setup_gpio(). Verify SDA/SCL pull-ups are 3.3V-safe.

INSTALL (Raspberry Pi OS)
Run these commands on the Raspberry Pi terminal:

sudo apt update
sudo apt install -y python3-flask python3-opencv python3-numpy python3-picamera2 python3-rpi.gpio python3-smbus i2c-tools python3-pip

For optional DHT22 support, install the Adafruit CircuitPython DHT library using
the method recommended for your Raspberry Pi OS release. On recent Raspberry Pi
OS releases, use a virtual environment with system packages enabled if pip
reports an externally-managed-environment error. The script will still run
without the DHT library, but temperature/humidity will be demo values.

For optional LCD support, install RPLCD in the Python environment used to run
the script. If RPLCD is unavailable, the dashboard still works; only LCD output
is disabled.

ENABLE I2C
sudo raspi-config
Choose Interface Options -> I2C -> Enable, then reboot.
Check the LCD address:
sudo i2cdetect -y 1

RUN
Save smart_farming_assistant.py on the Raspberry Pi, then:
python3 smart_farming_assistant.py

On the Pi, open:
http://127.0.0.1:5000

From another device on the same Wi-Fi, find the Pi IP:
hostname -I
Then open:
http://<PI_IP>:5000

CAMERA
Since rpicam-hello works, test Picamera2 with:
python3 -c "from picamera2 import Picamera2; print('Picamera2 OK')"
If the dashboard says Picamera2 is unavailable, install it with apt:
sudo apt install -y python3-picamera2

PIN MAP USED IN SCRIPT (BCM numbering)
- Soil moisture DO: GPIO27, physical pin 13
- Rain sensor DO: GPIO4, physical pin 7
- DHT22 DATA: GPIO22, physical pin 15 (board.D22)
- Relay IN: GPIO17, physical pin 11
- LCD SDA: GPIO2, physical pin 3
- LCD SCL: GPIO3, physical pin 5
- NPK: USB-to-RS485 adapter, if using an RS485 Modbus sensor

DASHBOARD FEATURES
- Live camera feed with OpenCV leaf colour percentages
- Heuristic leaf-condition label and treatment suggestion
- Moisture, temperature, humidity and rain status cards
- NPK placeholder with “Waiting for NPK to respond”
- Estimated N/P/K values clearly labelled as estimates
- Sensor trend line chart
- Manual pump ON/OFF and AUTO controls
- Optional 16x2 I2C LCD output

Chart.js is loaded from a CDN, so the trend chart needs internet access in the
browser. The rest of the dashboard is served locally by Flask.
