#!/usr/bin/env python3
"""
Smart Farming Assistant — Raspberry Pi 3B+
Camera: Raspberry Pi camera supported by Picamera2 (rpicam-hello compatible)
Leaf analysis: OpenCV colour-pattern demo rules (not a medical/agronomic diagnosis)
Sensors:
  - Soil moisture digital output: BCM GPIO27 (physical pin 13)
  - Rain sensor digital output: BCM GPIO4 (physical pin 7)
  - DHT22 data: BCM GPIO22 (physical pin 15), optional library
  - Relay input: BCM GPIO17 (physical pin 11), active-low by default
  - NPK: not connected yet; dashboard shows waiting + illustrative estimated values
LCD I2C wiring is unchanged but LCD code is not required for the web dashboard.
"""

import io
import os
import time
import threading
from collections import deque
from datetime import datetime

import cv2
import numpy as np
from flask import Flask, Response, jsonify, render_template_string, request

# ---------- Optional hardware libraries ----------
CAMERA_AVAILABLE = False
GPIO_AVAILABLE = False
DHT_AVAILABLE = False
LCD_AVAILABLE = False

try:
    from picamera2 import Picamera2
    CAMERA_AVAILABLE = True
except Exception as exc:
    print("Picamera2 unavailable:", exc)

try:
    import RPi.GPIO as GPIO
    GPIO_AVAILABLE = True
except Exception as exc:
    print("RPi.GPIO unavailable; running in simulation mode:", exc)

try:
    import board
    import adafruit_dht
    DHT_AVAILABLE = True
except Exception as exc:
    print("DHT22 library unavailable; temperature/humidity will be demo values:", exc)

try:
    from RPLCD.i2c import CharLCD
    LCD_AVAILABLE = True
except Exception as exc:
    print("I2C LCD library unavailable; LCD output disabled:", exc)

# ---------- Configuration ----------
HOST = "0.0.0.0"
PORT = 5000

SOIL_MOISTURE_PIN = 27   # BCM GPIO27, physical pin 13
RAIN_PIN = 4             # BCM GPIO4, physical pin 7
DHT_PIN_NAME = "D22"     # board.D22 = BCM GPIO25 on many Pi boards; see note below
RELAY_PIN = 17            # BCM GPIO17, physical pin 11

# Most relay boards are active-low. Change to False if your relay turns on with HIGH.
RELAY_ACTIVE_LOW = True

# Digital soil sensor: set this to the logic level that means DRY.
# Many LM393 soil modules are LOW when the threshold is crossed, but check yours.
SOIL_DRY_LEVEL = GPIO.LOW if GPIO_AVAILABLE else 0
# Rain module output polarity varies. This setting assumes LOW means rain detected.
RAIN_DETECTED_LEVEL = GPIO.LOW if GPIO_AVAILABLE else 0

# A digital moisture output only indicates a threshold crossing. These values are
# illustrative display estimates, not measured percentages.
DEMO_MOISTURE_WET_PERCENT = 62
DEMO_MOISTURE_DRY_PERCENT = 28

# If True, a dry digital sensor turns the pump on. Pump turns off when wet.
AUTO_IRRIGATION = True

app = Flask(__name__)
camera = None
camera_lock = threading.Lock()
state_lock = threading.Lock()
last_frame = None
last_jpeg = None
relay_on = False
camera_error = None
last_sensor_read = 0
dht_device = None
lcd = None
last_lcd_update = 0

history = deque(maxlen=30)
latest = {
    "timestamp": datetime.now().strftime("%H:%M:%S"),
    "soil_moisture_percent": DEMO_MOISTURE_WET_PERCENT,
    "soil_moisture_status": "Waiting for sensor",
    "soil_moisture_is_estimate": True,
    "temperature_c": 28.4,
    "humidity_percent": 72,
    "rain_detected": False,
    "rain_status": "No rain detected (demo)",
    "relay_on": False,
    "irrigation_mode": "AUTO",
    "leaf_detected": False,
    "green_percent": 0.0,
    "yellow_percent": 0.0,
    "brown_percent": 0.0,
    "leaf_condition": "Waiting for leaf",
    "possible_disease": "Place a leaf in front of the camera",
    "treatment": "The system will analyze visible colour patterns.",
    "npk_status": "Waiting for NPK to respond",
    "nitrogen": 120,
    "phosphorus": 60,
    "potassium": 80,
    "npk_is_estimate": True,
    "alerts": ["NPK sensor not connected — estimated values are illustrative only."]
}
history.append({
    "time": latest["timestamp"],
    "moisture": latest["soil_moisture_percent"],
    "temperature": latest["temperature_c"],
    "humidity": latest["humidity_percent"]
})


def setup_gpio():
    global dht_device, lcd
    if GPIO_AVAILABLE:
        GPIO.setwarnings(False)
        GPIO.setmode(GPIO.BCM)
        GPIO.setup(SOIL_MOISTURE_PIN, GPIO.IN, pull_up_down=GPIO.PUD_UP)
        GPIO.setup(RAIN_PIN, GPIO.IN, pull_up_down=GPIO.PUD_UP)
        GPIO.setup(RELAY_PIN, GPIO.OUT)
        set_relay(False)
    if DHT_AVAILABLE:
        try:
            # DHT22 DATA is wired to BCM GPIO22 / physical pin 15.
            # adafruit_dht uses board.D22 on Raspberry Pi boards.
            dht_device = adafruit_dht.DHT22(board.D22, use_pulseio=False)
        except Exception as exc:
            print("Could not initialize DHT22:", exc)
            dht_device = None
    if LCD_AVAILABLE:
        try:
            # Change address to 0x3F if i2cdetect reports 0x3f instead of 0x27.
            lcd = CharLCD("PCF8574", address=0x27, port=1, cols=16, rows=2,
                          charmap="A00", auto_linebreaks=False)
            lcd.clear()
            lcd.write_string("Smart Farming")
            lcd.cursor_pos = (1, 0)
            lcd.write_string("Starting...")
        except Exception as exc:
            print("Could not initialize I2C LCD (check address/wiring):", exc)
            lcd = None


def update_lcd():
    global last_lcd_update
    if lcd is None or time.time() - last_lcd_update < 2:
        return
    last_lcd_update = time.time()
    try:
        with state_lock:
            moisture = latest["soil_moisture_percent"]
            temp = latest["temperature_c"]
            humidity = latest["humidity_percent"]
            leaf = latest["leaf_condition"]
        line1 = f"Moist:{moisture:>3}% T:{temp:>4.1f}C"[:16]
        line2 = f"{leaf[:10]} H:{humidity:.0f}%"[:16]
        lcd.cursor_pos = (0, 0)
        lcd.write_string(line1.ljust(16))
        lcd.cursor_pos = (1, 0)
        lcd.write_string(line2.ljust(16))
    except Exception as exc:
        print("LCD update error:", exc)


def set_relay(on):
    """Set pump relay state. Safe default is OFF."""
    global relay_on
    relay_on = bool(on)
    if GPIO_AVAILABLE:
        try:
            if RELAY_ACTIVE_LOW:
                GPIO.output(RELAY_PIN, GPIO.LOW if relay_on else GPIO.HIGH)
            else:
                GPIO.output(RELAY_PIN, GPIO.HIGH if relay_on else GPIO.LOW)
        except Exception as exc:
            print("Relay control error:", exc)
    with state_lock:
        latest["relay_on"] = relay_on


def init_camera():
    global camera, camera_error
    if not CAMERA_AVAILABLE:
        camera_error = "Picamera2 not installed. Install it using apt (instructions below)."
        return
    try:
        camera = Picamera2()
        config = camera.create_video_configuration(
            main={"size": (640, 480), "format": "RGB888"},
            controls={}
        )
        camera.configure(config)
        camera.start()
        time.sleep(2)
        camera_error = None
        print("Camera started.")
    except Exception as exc:
        camera_error = str(exc)
        print("Camera initialization failed:", exc)
        camera = None


def get_frame():
    global last_frame, camera_error
    if camera is not None:
        try:
            with camera_lock:
                frame = camera.capture_array()
            # Picamera2 RGB888 frames are interpreted as RGB here.
            frame = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
            last_frame = frame
            camera_error = None
            return frame
        except Exception as exc:
            camera_error = f"Camera capture error: {exc}"
    # Keep the dashboard and video endpoint alive if camera is unavailable.
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    cv2.putText(frame, "CAMERA NOT AVAILABLE", (95, 210),
                cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 255), 2)
    cv2.putText(frame, "Check Picamera2 / camera cable", (95, 250),
                cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2)
    return frame


def analyze_leaf(frame):
    """
    Simple demo analysis. Analyses the central region, which should contain a
    leaf held close to the camera. It uses colour fractions only; it does not
    reliably identify a biological disease.
    """
    h, w = frame.shape[:2]
    # Central analysis region reduces influence from the far edges/background.
    x1, x2 = int(w * 0.18), int(w * 0.82)
    y1, y2 = int(h * 0.12), int(h * 0.88)
    roi = frame[y1:y2, x1:x2]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)

    # Broad colour ranges suitable for a classroom prototype; lighting changes
    # can strongly affect these values.
    green = cv2.inRange(hsv, np.array([30, 35, 25]), np.array([95, 255, 255]))
    yellow = cv2.inRange(hsv, np.array([15, 45, 35]), np.array([35, 255, 255]))
    brown = cv2.inRange(hsv, np.array([5, 35, 20]), np.array([25, 255, 180]))
    # Brown and yellow ranges overlap; remove green pixels from those masks.
    yellow = cv2.bitwise_and(yellow, cv2.bitwise_not(green))
    brown = cv2.bitwise_and(brown, cv2.bitwise_not(green))
    brown = cv2.bitwise_and(brown, cv2.bitwise_not(yellow))

    green_count = cv2.countNonZero(green)
    yellow_count = cv2.countNonZero(yellow)
    brown_count = cv2.countNonZero(brown)
    total_pixels = max(1, roi.shape[0] * roi.shape[1])
    green_pct = 100.0 * green_count / total_pixels
    yellow_pct = 100.0 * yellow_count / total_pixels
    brown_pct = 100.0 * brown_count / total_pixels

    # Basic presence heuristic: a meaningful green/yellow/brown region must be
    # present in the central ROI. This can mistake other coloured objects for leaves.
    coloured_pct = green_pct + yellow_pct + brown_pct
    leaf_detected = coloured_pct >= 8.0

    if not leaf_detected:
        condition = "Waiting for leaf"
        disease = "No clear leaf-like colour area detected"
        treatment = "Place one leaf close to the camera, centred, with good lighting."
    elif green_pct >= 45 and brown_pct < 8 and yellow_pct < 12:
        condition = "Mostly green"
        disease = "No strong colour warning (demo)"
        treatment = "Keep monitoring. Colour alone cannot confirm that the leaf is healthy."
    elif brown_pct >= 12:
        condition = "Brown spots / discoloration"
        disease = "Possible leaf spot pattern (demo rule)"
        treatment = "Remove badly affected leaves if appropriate; inspect for pests and consult a local plant expert."
    elif yellow_pct >= 15:
        condition = "Yellowing detected"
        disease = "Possible chlorosis / nutrient-stress pattern (demo rule)"
        treatment = "Check soil moisture and nutrient levels; verify pH and nutrient status before applying fertilizer."
    elif green_pct < 30:
        condition = "Low green-colour percentage"
        disease = "Possible leaf stress / discoloration (demo rule)"
        treatment = "Check lighting, watering, pests, and nutrients. This colour rule cannot identify a specific disease."
    else:
        condition = "Mixed colour pattern"
        disease = "Possible leaf discoloration (demo rule)"
        treatment = "Inspect the leaf closely and compare with a reliable crop-disease guide."

    return {
        "leaf_detected": leaf_detected,
        "green_percent": round(green_pct, 1),
        "yellow_percent": round(yellow_pct, 1),
        "brown_percent": round(brown_pct, 1),
        "leaf_condition": condition,
        "possible_disease": disease,
        "treatment": treatment,
        "roi": (x1, y1, x2, y2)
    }


def read_sensor_data():
    """Read available hardware. Missing sensors use clearly identified demo values."""
    global last_sensor_read
    now = time.time()
    if now - last_sensor_read < 1:
        return
    last_sensor_read = now

    # Start with demo fallback values so the dashboard remains usable if a sensor
    # library is missing. These are replaced when hardware readings are available.
    moisture_status = "Demo reading"
    moisture_pct = DEMO_MOISTURE_WET_PERCENT
    rain_detected = False
    rain_status = "No rain detected (demo)"
    temp = 28.4
    humidity = 72.0

    if GPIO_AVAILABLE:
        try:
            soil_level = GPIO.input(SOIL_MOISTURE_PIN)
            is_dry = (soil_level == SOIL_DRY_LEVEL)
            moisture_status = "DRY (digital threshold)" if is_dry else "WET (digital threshold)"
            moisture_pct = DEMO_MOISTURE_DRY_PERCENT if is_dry else DEMO_MOISTURE_WET_PERCENT

            rain_level = GPIO.input(RAIN_PIN)
            rain_detected = (rain_level == RAIN_DETECTED_LEVEL)
            rain_status = "Rain detected" if rain_detected else "No rain detected"
        except Exception as exc:
            print("GPIO sensor read error:", exc)

    if dht_device is not None:
        try:
            t = dht_device.temperature
            rh = dht_device.humidity
            if t is not None:
                temp = round(float(t), 1)
            if rh is not None:
                humidity = round(float(rh), 1)
        except Exception as exc:
            # DHT sensors occasionally return a checksum error; retry next cycle.
            print("DHT22 read retry:", exc)

    with state_lock:
        latest.update({
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "soil_moisture_percent": moisture_pct,
            "soil_moisture_status": moisture_status,
            "soil_moisture_is_estimate": True,
            "temperature_c": temp,
            "humidity_percent": humidity,
            "rain_detected": rain_detected,
            "rain_status": rain_status,
            "npk_status": "Waiting for NPK to respond",
            "nitrogen": 120,
            "phosphorus": 60,
            "potassium": 80,
            "npk_is_estimate": True,
        })

        alerts = []
        if moisture_status.startswith("DRY"):
            alerts.append("Soil moisture sensor indicates DRY.")
        if rain_detected:
            alerts.append("Rain detected.")
        if not DHT_AVAILABLE or dht_device is None:
            alerts.append("DHT22 unavailable: temperature/humidity are demo values.")
        if not GPIO_AVAILABLE:
            alerts.append("GPIO unavailable: sensor and relay values are in demo mode.")
        alerts.append("NPK sensor disconnected: N/P/K values are illustrative estimates.")
        latest["alerts"] = alerts

        latest["irrigation_mode"] = "AUTO" if AUTO_IRRIGATION else "MANUAL"

        history.append({
            "time": latest["timestamp"],
            "moisture": latest["soil_moisture_percent"],
            "temperature": latest["temperature_c"],
            "humidity": latest["humidity_percent"]
        })

    # Do relay writes outside state_lock because set_relay also updates latest.
    if AUTO_IRRIGATION and GPIO_AVAILABLE:
        try:
            is_dry = (GPIO.input(SOIL_MOISTURE_PIN) == SOIL_DRY_LEVEL)
            # Avoid irrigation during detected rain.
            set_relay(bool(is_dry and not rain_detected))
        except Exception as exc:
            print("Automatic irrigation error:", exc)
    with state_lock:
        latest["relay_on"] = relay_on


def camera_worker():
    global last_jpeg
    while True:
        frame = get_frame()
        result = analyze_leaf(frame)
        x1, y1, x2, y2 = result["roi"]
        # Analysis ROI
        cv2.rectangle(frame, (x1, y1), (x2, y2), (255, 180, 0), 1)
        label = result["leaf_condition"]
        color = (0, 180, 0) if result["leaf_detected"] and result["brown_percent"] < 12 and result["yellow_percent"] < 15 else (0, 0, 255)
        cv2.putText(frame, label[:52], (15, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.62, color, 2)
        cv2.putText(frame,
                    f"G {result['green_percent']}%  Y {result['yellow_percent']}%  B {result['brown_percent']}%",
                    (15, 55), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)

        with state_lock:
            for key in ("leaf_detected", "green_percent", "yellow_percent", "brown_percent",
                        "leaf_condition", "possible_disease", "treatment"):
                latest[key] = result[key]
            latest["timestamp"] = datetime.now().strftime("%H:%M:%S")

        ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        if ok:
            with camera_lock:
                last_jpeg = encoded.tobytes()
        read_sensor_data()
        update_lcd()
        time.sleep(0.08)


# ---------- Web dashboard ----------
HTML = r"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Smart Farming Assistant</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<style>
:root{--bg:#071421;--panel:#0d2235;--panel2:#102b42;--line:#1c5272;--blue:#1496ff;--cyan:#36d6e7;--green:#22c55e;--red:#fb4b5b;--yellow:#f5b942;--text:#e8f3ff;--muted:#9db5ca}
*{box-sizing:border-box}body{margin:0;background:linear-gradient(135deg,#06111d,#0a1e2f);font-family:Arial,Helvetica,sans-serif;color:var(--text)}
header{padding:20px 26px;border-bottom:1px solid #1b4058;display:flex;justify-content:space-between;align-items:center;gap:15px;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:12px}.logo{background:#075c42;border-radius:14px;padding:12px;font-size:25px}.brand h1{font-size:22px;margin:0}.brand p{margin:5px 0 0;color:var(--muted);font-size:12px}
.status{padding:9px 12px;border:1px solid #23634f;border-radius:22px;color:#7ef0b2;font-size:12px}
.layout{display:grid;grid-template-columns:205px 1fr;min-height:calc(100vh - 85px)}
nav{padding:20px 12px;border-right:1px solid #1b4058}nav a{display:block;padding:13px 14px;color:#a9c2d7;text-decoration:none;border-radius:9px;margin-bottom:5px;font-size:13px}nav a.active,nav a:hover{background:#103957;color:white}
main{padding:22px;min-width:0}.section-title{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:16px}.section-title h2{font-size:19px;margin:0}.small{font-size:12px;color:var(--muted)}
.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:13px;margin-bottom:17px}.card{background:linear-gradient(145deg,var(--panel2),var(--panel));border:1px solid #194765;border-radius:13px;padding:16px;min-width:0}.card .label{color:var(--muted);font-size:12px}.value{font-size:25px;font-weight:700;margin:10px 0 7px;overflow-wrap:anywhere}.sub{font-size:11px;color:var(--muted)}.grid2{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:16px;margin-bottom:17px}.grid3{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}.panel{background:var(--panel);border:1px solid #194765;border-radius:13px;padding:16px;min-width:0}.panel h3{font-size:15px;margin:0 0 13px}.camera{width:100%;aspect-ratio:4/3;object-fit:cover;background:#030a10;border-radius:9px;border:1px solid #1e526f}.pill{display:inline-block;padding:6px 9px;border-radius:7px;font-size:11px;font-weight:700;background:#143a50;color:#a7eaff}.pill.red{background:#4a202b;color:#ff9ca5}.pill.green{background:#143b2d;color:#8bf2b7}.pill.yellow{background:#4a3a1b;color:#ffda86}.row{display:flex;justify-content:space-between;gap:12px;padding:10px 0;border-bottom:1px solid #19384d;font-size:12px}.row:last-child{border-bottom:0}.row span:first-child{color:var(--muted)}.bar-bg{height:8px;background:#18374b;border-radius:10px;overflow:hidden;margin:8px 0 13px}.bar{height:100%;border-radius:10px;transition:width .3s}.notice{padding:11px;border-radius:9px;background:#332b18;color:#ffda86;font-size:12px;line-height:1.5;margin-top:10px}.alert{padding:10px;border-left:3px solid var(--yellow);background:#122a3b;border-radius:6px;font-size:12px;margin:8px 0;color:#d5e6f5}.button{border:0;border-radius:8px;padding:10px 13px;font-weight:700;cursor:pointer;background:#0879c9;color:white}.button.secondary{background:#30495d}.button.red{background:#b73545}.button-row{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}.chart-wrap{height:245px;position:relative}.footer{color:#7896ac;font-size:11px;text-align:center;padding:20px}
@media(max-width:1100px){.cards{grid-template-columns:repeat(2,minmax(0,1fr))}.layout{grid-template-columns:1fr}nav{display:flex;overflow:auto;border-right:0;border-bottom:1px solid #1b4058;padding:8px}nav a{white-space:nowrap;margin:0 3px}.grid2{grid-template-columns:1fr}}
@media(max-width:600px){main{padding:12px}.cards{grid-template-columns:repeat(2,minmax(0,1fr))}.grid3{grid-template-columns:1fr}.value{font-size:21px}header{padding:14px}}
</style>
</head>
<body>
<header>
 <div class="brand"><div class="logo">🌿</div><div><h1>Smart Farming Assistant</h1><p>Plant health monitoring · OpenCV · Smart irrigation</p></div></div>
 <div class="status">● Raspberry Pi dashboard <span id="updated">—</span></div>
</header>
<div class="layout">
<nav>
 <a class="active" href="#dashboard">▦ &nbsp; Dashboard</a>
 <a href="#crop">🌱 &nbsp; Crop Analysis</a>
 <a href="#sensors">⌁ &nbsp; Sensor Data</a>
 <a href="#alerts">⚠ &nbsp; Alerts</a>
 <a href="#settings">⚙ &nbsp; Settings</a>
</nav>
<main id="dashboard">
 <div class="section-title"><h2>Farm Overview</h2><span class="small">Live updates · refreshes automatically</span></div>
 <div class="cards">
  <div class="card"><div class="label">Soil Moisture</div><div class="value" id="moisture">—</div><div class="sub" id="moistureStatus">Waiting for sensor</div></div>
  <div class="card"><div class="label">Temperature</div><div class="value" id="temperature">—</div><div class="sub">DHT22 sensor</div></div>
  <div class="card"><div class="label">Humidity</div><div class="value" id="humidity">—</div><div class="sub">Relative humidity</div></div>
  <div class="card"><div class="label">Irrigation Pump</div><div class="value" id="pump">—</div><div class="sub" id="pumpMode">Mode: AUTO</div></div>
 </div>
 <div class="grid2" id="crop">
  <section class="panel"><h3>📷 Live Crop Analysis</h3><img class="camera" src="/video_feed" alt="Live Raspberry Pi camera feed"><div class="row"><span>Leaf status</span><strong id="leafCondition">Waiting for leaf</strong></div><div class="row"><span>Possible condition</span><strong id="disease">—</strong></div><div class="row"><span>Last update</span><strong id="time">—</strong></div><div class="notice">OpenCV demo: colour percentages and condition labels are heuristic estimates, not a confirmed plant-disease diagnosis.</div></section>
  <section class="panel"><h3>🧪 Leaf Colour Pattern</h3>
   <div class="row"><span>Green pixels</span><strong id="green">0%</strong></div><div class="bar-bg"><div id="greenBar" class="bar" style="width:0%;background:#22c55e"></div></div>
   <div class="row"><span>Yellow pixels</span><strong id="yellow">0%</strong></div><div class="bar-bg"><div id="yellowBar" class="bar" style="width:0%;background:#f5b942"></div></div>
   <div class="row"><span>Brown pixels</span><strong id="brown">0%</strong></div><div class="bar-bg"><div id="brownBar" class="bar" style="width:0%;background:#b97846"></div></div>
   <h3 style="margin-top:20px">Suggested next step</h3><p id="treatment" class="small" style="line-height:1.6">Place a leaf in front of the camera.</p>
  </section>
 </div>
 <div class="grid2" id="sensors">
  <section class="panel"><h3>📊 Sensor Trends</h3><div class="chart-wrap"><canvas id="trendChart"></canvas></div><p class="small">Moisture is an illustrative percentage derived from the digital wet/dry threshold until an ADC is added.</p></section>
  <section class="panel"><h3>🧬 NPK Sensor Readings</h3><div class="pill yellow" id="npkStatus">Waiting for NPK to respond</div><div class="grid3" style="margin-top:14px">
   <div class="card"><div class="label">Nitrogen (N)</div><div class="value" id="n">120</div><div class="sub">Estimated mg/kg*</div></div>
   <div class="card"><div class="label">Phosphorus (P)</div><div class="value" id="p">60</div><div class="sub">Estimated mg/kg*</div></div>
   <div class="card"><div class="label">Potassium (K)</div><div class="value" id="k">80</div><div class="sub">Estimated mg/kg*</div></div>
  </div><div class="notice">*Illustrative placeholder values only. No NPK sensor is connected, so these are NOT measured or calibrated soil values.</div>
  <h3 style="margin-top:20px">🌦 Environment</h3><div class="row"><span>Rain sensor</span><strong id="rain">—</strong></div><div class="row"><span>Soil status</span><strong id="soilState">—</strong></div></section>
 </div>
 <div class="grid2" id="alerts">
  <section class="panel"><h3>⚠ Alerts & Recommendations</h3><div id="alertList"><div class="alert">Waiting for readings…</div></div></section>
  <section class="panel" id="settings"><h3>💧 Irrigation Controls</h3><p class="small">Manual commands override automatic mode until Auto is selected. Ensure the pump power circuit is safely wired.</p>
   <div class="button-row"><button class="button" onclick="pumpAction('on')">Pump ON</button><button class="button red" onclick="pumpAction('off')">Pump OFF</button><button class="button secondary" onclick="pumpAction('auto')">AUTO Mode</button></div>
   <div class="row" style="margin-top:14px"><span>Control mode</span><strong id="modeText">AUTO</strong></div><div class="row"><span>Relay state</span><strong id="relayState">OFF</strong></div>
   <p class="small">Pump control is enabled only when GPIO libraries and hardware are available. Start with the pump power disconnected for the first test.</p>
  </section>
 </div>
 <div class="footer">Smart Farming Assistant · Raspberry Pi 3B+ · OpenCV colour-pattern demo</div>
</main>
</div>
<script>
let chart;
function initChart(){
 const ctx=document.getElementById('trendChart').getContext('2d');
 chart=new Chart(ctx,{type:'line',data:{labels:[],datasets:[
 {label:'Soil moisture (%)',data:[],borderColor:'#22c55e',backgroundColor:'#22c55e22',tension:.3},
 {label:'Temperature (°C)',data:[],borderColor:'#fb4b5b',backgroundColor:'#fb4b5b22',tension:.3},
 {label:'Humidity (%)',data:[],borderColor:'#329cff',backgroundColor:'#329cff22',tension:.3}
 ]},options:{responsive:true,maintainAspectRatio:false,animation:false,scales:{x:{ticks:{color:'#9db5ca',maxTicksLimit:8},grid:{color:'#18374b'}},y:{ticks:{color:'#9db5ca'},grid:{color:'#18374b'}}},plugins:{legend:{labels:{color:'#dceaf6',boxWidth:12}}}}});
}
async function pumpAction(action){
 try{const r=await fetch('/api/pump',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action})});const d=await r.json();if(!r.ok)alert(d.error||'Pump command failed');await updateData();}
 catch(e){alert('Could not reach Raspberry Pi dashboard.');}
}
async function updateData(){
 try{
  const r=await fetch('/api/data'); const d=await r.json();
  document.getElementById('updated').textContent='· '+d.timestamp;
  document.getElementById('time').textContent=d.timestamp;
  document.getElementById('moisture').textContent=d.soil_moisture_percent+'%'+(d.soil_moisture_is_estimate?' ~':'');
  document.getElementById('moistureStatus').textContent=d.soil_moisture_status+(d.soil_moisture_is_estimate?' · approximate':'');
  document.getElementById('temperature').textContent=d.temperature_c+' °C';
  document.getElementById('humidity').textContent=d.humidity_percent+'%';
  document.getElementById('pump').textContent=d.relay_on?'ON':'OFF';
  document.getElementById('pump').style.color=d.relay_on?'#22c55e':'#9db5ca';
  document.getElementById('pumpMode').textContent='Mode: '+d.irrigation_mode;
  document.getElementById('leafCondition').textContent=d.leaf_condition;
  document.getElementById('disease').textContent=d.possible_disease;
  document.getElementById('green').textContent=d.green_percent+'%';document.getElementById('greenBar').style.width=Math.min(100,d.green_percent)+'%';
  document.getElementById('yellow').textContent=d.yellow_percent+'%';document.getElementById('yellowBar').style.width=Math.min(100,d.yellow_percent)+'%';
  document.getElementById('brown').textContent=d.brown_percent+'%';document.getElementById('brownBar').style.width=Math.min(100,d.brown_percent)+'%';
  document.getElementById('treatment').textContent=d.treatment;
  document.getElementById('npkStatus').textContent=d.npk_status;
  document.getElementById('n').textContent=d.nitrogen;document.getElementById('p').textContent=d.phosphorus;document.getElementById('k').textContent=d.potassium;
  document.getElementById('rain').textContent=d.rain_status;document.getElementById('soilState').textContent=d.soil_moisture_status;
  document.getElementById('modeText').textContent=d.irrigation_mode;document.getElementById('relayState').textContent=d.relay_on?'ON':'OFF';
  const list=document.getElementById('alertList');list.innerHTML='';
  (d.alerts||[]).forEach(a=>{const el=document.createElement('div');el.className='alert';el.textContent=a;list.appendChild(el)});
  if(!(d.alerts||[]).length)list.innerHTML='<div class="alert">No active alerts.</div>';
  if(chart && d.history){
   chart.data.labels=d.history.map(x=>x.time);
   chart.data.datasets[0].data=d.history.map(x=>x.moisture);
   chart.data.datasets[1].data=d.history.map(x=>x.temperature);
   chart.data.datasets[2].data=d.history.map(x=>x.humidity);
   chart.update('none');
  }
 }catch(e){console.log('Dashboard update failed:',e)}
}
initChart();updateData();setInterval(updateData,2000);
</script>
</body>
</html>
"""


@app.route("/")
def index():
    return render_template_string(HTML)


@app.route("/api/data")
def api_data():
    read_sensor_data()
    with state_lock:
        data = dict(latest)
        data["history"] = list(history)
    data["camera_available"] = camera is not None
    data["camera_error"] = camera_error
    return jsonify(data)


@app.route("/api/pump", methods=["POST"])
def api_pump():
    global AUTO_IRRIGATION
    body = request.get_json(silent=True) or {}
    action = body.get("action")
    if action == "auto":
        AUTO_IRRIGATION = True
        read_sensor_data()
        return jsonify({"ok": True, "mode": "AUTO", "relay_on": relay_on})
    if action in ("on", "off"):
        AUTO_IRRIGATION = False
        set_relay(action == "on")
        with state_lock:
            latest["irrigation_mode"] = "MANUAL"
        if not GPIO_AVAILABLE:
            return jsonify({"ok": True, "mode": "MANUAL", "relay_on": relay_on,
                            "message": "Simulation only: RPi.GPIO is unavailable."})
        return jsonify({"ok": True, "mode": "MANUAL", "relay_on": relay_on})
    return jsonify({"error": "Use action on, off, or auto."}), 400


@app.route("/video_feed")
def video_feed():
    def generate():
        while True:
            with camera_lock:
                frame_bytes = last_jpeg
            if frame_bytes is None:
                # Give browser a brief wait while camera worker starts.
                time.sleep(0.2)
                continue
            yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame_bytes + b"\r\n")
            time.sleep(0.06)
    return Response(generate(), mimetype="multipart/x-mixed-replace; boundary=frame")


@app.route("/health")
def health():
    return jsonify({"ok": True, "camera_available": camera is not None,
                    "camera_error": camera_error})


def main():
    setup_gpio()
    init_camera()
    worker = threading.Thread(target=camera_worker, daemon=True)
    worker.start()
    print("\nSmart Farming Assistant is starting.")
    print(f"Open http://<RASPBERRY_PI_IP>:{PORT} from another device on the same Wi-Fi.")
    print("For local use: http://127.0.0.1:5000")
    try:
        app.run(host=HOST, port=PORT, debug=False, threaded=True, use_reloader=False)
    finally:
        set_relay(False)
        if camera is not None:
            try:
                camera.stop()
            except Exception:
                pass
        if dht_device is not None:
            try:
                dht_device.exit()
            except Exception:
                pass
        if lcd is not None:
            try:
                lcd.clear()
            except Exception:
                pass
        if GPIO_AVAILABLE:
            GPIO.cleanup()


if __name__ == "__main__":
    main()
