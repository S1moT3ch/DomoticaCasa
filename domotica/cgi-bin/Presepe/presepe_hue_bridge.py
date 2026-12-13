# -*- coding: utf-8 -*-
"""
Emulatore Philips Hue Bridge v1 <-> MQTT per Controller Presepe 2026 (ESP32)
Permette ad Amazon Alexa (in LAN 192.168.1.x) di scoprire e controllare localmente
senza limiti di dispositivi e senza cloud esterni:
  1. Luci Presepe (On/Off, Luminosita, Colore RGB / xy / Temperatura colore)
  2. Rele 1 Presepe (GPIO 25 - ch 0)
  3. Rele 2 Presepe (GPIO 26 - ch 1)
  4. Rele 3 Presepe (GPIO 27 - ch 2)
  5. Tutto il Presepe (LED + 3 Rele)
  6. Sequenza Presepe (Effetto Custom mode 15)

Base topic MQTT ESP32: Presepe.home
"""
import asyncio
import colorsys
import json
import os
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import paho.mqtt.client as mqtt
from sinric import SinricPro, SinricProConstants

# --- CONFIGURAZIONE ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.abspath(os.path.join(BASE_DIR, "..", "..", "bot", ".env"))


def load_env_file(path, override=False):
    if not os.path.exists(path):
        return
    try:
        from dotenv import load_dotenv
        load_dotenv(path, override=override)
    except ImportError:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line_str = line.strip()
                if "=" in line_str and not line_str.startswith("#"):
                    k, v = line_str.split("=", 1)
                    val = v.strip().strip('"').strip("'")
                    if override:
                        os.environ[k.strip()] = val
                    else:
                        os.environ.setdefault(k.strip(), val)


load_env_file(ENV_FILE)

MQTT_BROKER = os.getenv("MQTT_BROKER", "localhost").strip()
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USERNAME", "").strip() or None
MQTT_PASS = os.getenv("MQTT_PASSWORD", "").strip() or None
BASE_TOPIC = os.getenv("PRESEPE_MQTT_TOPIC", "Presepe.home").strip()

HUE_HOST_IP = os.getenv("PRESEPE_HUE_IP", "192.168.1.163").strip()
HUE_HTTP_PORT = int(os.getenv("PRESEPE_HUE_PORT", "80"))
HUE_PORT_SUFFIX = "" if HUE_HTTP_PORT == 80 else f":{HUE_HTTP_PORT}"
BRIDGE_MAC = "00:17:88:20:26:01"
BRIDGE_SERIAL = "001788202601"
BRIDGE_ID = "001788FFFE202601"
BRIDGE_UUID = f"2f402f80-da50-11e1-9b23-{BRIDGE_SERIAL}"

# --- STATO CONDIVISO ---
state_lock = threading.Lock()
_shelly_status_event = threading.Event()
mqtt_client = None
sinric_client = None
last_sinric_cmd_ts = 0.0
last_reported_to_sinric = {}

# Stato interno sincronizzato con ESP32
esp_state = {
    "led_on": False,
    "bri_255": 200,
    "r": 220,
    "g": 101,
    "b": 24,
    "hue": 5000,
    "sat": 220,
    "ct": 370,
    "relays": [False, False, False],
    "effect_mode": 0,
    "twinkle": False,
    "palette_first": "#DC6518",
    "shelly_on": None,
}

# Definizione luci virtuali esposte ad Alexa (Hue + WeMo fallback)
VIRTUAL_LIGHTS = {
    "1": {"name": "Luci Presepe", "role": "led", "color": True, "uid": "00:17:88:01:00:26:01:01-0b", "wemo_port": 52001},
    "2": {"name": "Rele 1 Presepe", "role": "relay_0", "color": False, "uid": "00:17:88:01:00:26:01:02-0b", "wemo_port": 52002},
    "3": {"name": "Rele 2 Presepe", "role": "relay_1", "color": False, "uid": "00:17:88:01:00:26:01:03-0b", "wemo_port": 52003},
    "4": {"name": "Rele 3 Presepe", "role": "relay_2", "color": False, "uid": "00:17:88:01:00:26:01:04-0b", "wemo_port": 52004},
    "5": {"name": "Tutto il Presepe", "role": "all", "color": False, "uid": "00:17:88:01:00:26:01:05-0b", "wemo_port": 52005},
    "6": {"name": "Sequenza Presepe", "role": "custom", "color": False, "uid": "00:17:88:01:00:26:01:06-0b", "wemo_port": 52006},
    "7": {"name": "Fisso", "role": "effect_0", "color": False, "uid": "00:17:88:01:00:26:01:07-0b", "wemo_port": 52007},
    "8": {"name": "Colori per segmento", "role": "effect_1", "color": False, "uid": "00:17:88:01:00:26:01:08-0b", "wemo_port": 52008},
    "9": {"name": "Salita", "role": "effect_2", "color": False, "uid": "00:17:88:01:00:26:01:09-0b", "wemo_port": 52009},
    "10": {"name": "Discesa", "role": "effect_3", "color": False, "uid": "00:17:88:01:00:26:01:0a-0b", "wemo_port": 52010},
    "11": {"name": "Rimbalzo", "role": "effect_4", "color": False, "uid": "00:17:88:01:00:26:01:0b-0b", "wemo_port": 52011},
    "12": {"name": "Alternati", "role": "effect_5", "color": False, "uid": "00:17:88:01:00:26:01:0c-0b", "wemo_port": 52012},
    "13": {"name": "Arcobaleno segmenti", "role": "effect_6", "color": False, "uid": "00:17:88:01:00:26:01:0d-0b", "wemo_port": 52013},
    "14": {"name": "Luci Natale su colore", "role": "effect_7", "color": False, "uid": "00:17:88:01:00:26:01:0e-0b", "wemo_port": 52014},
    "15": {"name": "Albero di Natale", "role": "effect_8", "color": False, "uid": "00:17:88:01:00:26:01:0f-0b", "wemo_port": 52015},
    "16": {"name": "Fade In Fade Out", "role": "effect_9", "color": False, "uid": "00:17:88:01:00:26:01:10-0b", "wemo_port": 52016},
    "17": {"name": "Luci alternate", "role": "effect_10", "color": False, "uid": "00:17:88:01:00:26:01:11-0b", "wemo_port": 52017},
    "18": {"name": "Inseguimento", "role": "effect_11", "color": False, "uid": "00:17:88:01:00:26:01:12-0b", "wemo_port": 52018},
    "19": {"name": "Onda morbida", "role": "effect_12", "color": False, "uid": "00:17:88:01:00:26:01:13-0b", "wemo_port": 52019},
    "20": {"name": "Accensione LED uno ad uno", "role": "effect_13", "color": False, "uid": "00:17:88:01:00:26:01:14-0b", "wemo_port": 52020},
    "21": {"name": "Segmenti casuali", "role": "effect_14", "color": False, "uid": "00:17:88:01:00:26:01:15-0b", "wemo_port": 52021},
    "22": {"name": "Twinkle", "role": "twinkle", "color": False, "uid": "00:17:88:01:00:26:01:16-0b", "wemo_port": 52022},
    "23": {"name": "Salva Twinkle", "role": "save_twinkle", "color": False, "uid": "00:17:88:01:00:26:01:17-0b", "wemo_port": 52023},
    "24": {"name": "Presepe", "role": "presepe_smart", "color": False, "uid": "00:17:88:01:00:26:01:18-0b", "wemo_port": 52024},
}


# --- CONVERSIONI COLORE ---
def rgb_to_hue_sat(r, g, b):
    h, s, _ = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    return int(round(h * 65535)), int(round(s * 254))


def hue_sat_to_rgb(hue, sat):
    h = max(0.0, min(1.0, float(hue) / 65535.0))
    s = max(0.0, min(1.0, float(sat) / 254.0))
    r, g, b = colorsys.hsv_to_rgb(h, s, 1.0)
    return int(round(r * 255)), int(round(g * 255)), int(round(b * 255))


def xy_to_rgb(x, y, bri=254):
    """Converte coordinate CIE 1931 xy in RGB (0..255)."""
    x = max(0.0001, min(0.9999, float(x)))
    y = max(0.0001, min(0.9999, float(y)))
    z = 1.0 - x - y
    Y = max(0.05, min(1.0, float(bri) / 254.0))
    X = (Y / y) * x
    Z = (Y / y) * z

    r = X * 1.656492 - Y * 0.354851 - Z * 0.255038
    g = -X * 0.707196 + Y * 1.655397 + Z * 0.036152
    b = X * 0.051713 - Y * 0.121364 + Z * 1.011530

    def gamma(c):
        c = max(0.0, c)
        return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055

    r, g, b = gamma(r), gamma(g), gamma(b)
    max_v = max(r, g, b, 1e-6)
    if max_v > 1.0:
        r, g, b = r / max_v, g / max_v, b / max_v
    return (
        max(0, min(255, int(round(r * 255)))),
        max(0, min(255, int(round(g * 255)))),
        max(0, min(255, int(round(b * 255)))),
    )


def ct_mireds_to_rgb(ct):
    """Mappa Mireds (153=6500K .. 500=2000K) in RGB caldo/neutro/freddo."""
    ct_val = max(153, min(500, int(ct)))
    kelvin = 1000000.0 / ct_val
    # Tabella semplice e gradevole per striscia LED
    table = [
        (2200, (255, 138, 36)),
        (2700, (255, 168, 76)),
        (4000, (255, 228, 196)),
        (5500, (255, 248, 240)),
        (6500, (220, 235, 255)),
    ]
    closest = min(table, key=lambda item: abs(item[0] - kelvin))
    return closest[1]


# --- MQTT ---
def ensure_presepe_shelly_on():
    global mqtt_client
    if mqtt_client is None:
        return False
    try:
        rpc = json.dumps({"id": 1, "src": "presepe_hue_bridge", "method": "Switch.Set", "params": {"id": 0, "on": True}})
        info = mqtt_client.publish("Presepe.shelly/rpc", rpc)
        print(f"[Alexa -> Shelly] Presepe.shelly/rpc Switch.Set on=True (rc={info.rc})")
        return True
    except Exception as e:
        print(f"[Alexa -> Shelly] Errore invio su Presepe.shelly/rpc: {e}")
        return False


def mqtt_publish_after_shelly(subtopic, payload):
    ensure_presepe_shelly_on()
    with state_lock:
        is_online = esp_state.get("online", True)
    if is_online:
        return mqtt_publish(subtopic, payload)
    def _wait_and_pub():
        deadline = time.time() + 12.0
        while time.time() < deadline:
            with state_lock:
                if esp_state.get("online", False):
                    break
            time.sleep(0.25)
        time.sleep(0.3)
        mqtt_publish(subtopic, payload)
    threading.Thread(target=_wait_and_pub, daemon=True).start()
    return True


def mqtt_publish(subtopic, payload):
    global mqtt_client
    if mqtt_client is None:
        return False
    topic = f"{BASE_TOPIC}/{subtopic}" if subtopic else BASE_TOPIC
    msg = json.dumps(payload) if isinstance(payload, (dict, list)) else str(payload)
    try:
        info = mqtt_client.publish(topic, msg)
        print(f"[MQTT -> ESP32] {topic}: {msg} (rc={info.rc})")
        return True
    except Exception as e:
        print(f"[MQTT] Errore invio su {topic}: {e}")
        return False


def on_mqtt_connect(client, userdata, flags, rc, properties=None):
    is_ok = (rc == 0) or (getattr(rc, "value", None) == 0) or (str(rc).lower() in ["0", "success"])
    if is_ok:
        print(f"[MQTT] Connesso a {MQTT_BROKER}:{MQTT_PORT}")
        client.subscribe(f"{BASE_TOPIC}/state")
        client.subscribe(f"{BASE_TOPIC}/status")
        client.subscribe("Presepe.shelly/#")
        client.subscribe("presepe_hue_bridge/rpc")
        client.publish(f"{BASE_TOPIC}/cmd/state", "")
        client.publish("Presepe.shelly/rpc", json.dumps({"id": 99, "src": "presepe_hue_bridge", "method": "Switch.GetStatus", "params": {"id": 0}}))
    else:
        print(f"[MQTT] Connessione fallita: rc={rc}")


def on_mqtt_message(client, userdata, msg):
    topic = msg.topic
    payload = msg.payload.decode("utf-8", errors="ignore").strip()
    if topic in ("Presepe.shelly/status/switch:0", "Presepe.shelly/events/rpc", "presepe_hue_bridge/rpc") or topic.startswith("Presepe.shelly/"):
        try:
            sdata = json.loads(payload) if payload.startswith("{") else None
            if isinstance(sdata, dict):
                out_val = None
                if "output" in sdata:
                    out_val = bool(sdata["output"])
                elif isinstance(sdata.get("result"), dict) and "output" in sdata["result"]:
                    out_val = bool(sdata["result"]["output"])
                elif isinstance(sdata.get("params"), dict) and isinstance(sdata["params"].get("switch:0"), dict) and "output" in sdata["params"]["switch:0"]:
                    out_val = bool(sdata["params"]["switch:0"]["output"])
                if out_val is not None:
                    with state_lock:
                        esp_state["shelly_on"] = out_val
                    _shelly_status_event.set()
                    print(f"[Shelly] Presepe.shelly output = {out_val} (da {topic})")
        except Exception:
            pass
        return
    if topic == f"{BASE_TOPIC}/status":
        print(f"[ESP32] status = {payload}")
        is_onl = (payload.lower() == "online")
        with state_lock:
            esp_state["online"] = is_onl
            if not is_onl:
                esp_state["led_on"] = False
                esp_state["relays"] = [False, False, False]
                esp_state["twinkle"] = False
        if is_onl:
            client.publish(f"{BASE_TOPIC}/cmd/state", "")
    elif topic == f"{BASE_TOPIC}/state":
        with state_lock:
            esp_state["online"] = True
        try:
            data = json.loads(payload)
            if isinstance(data, dict):
                with state_lock:
                    if "on" in data:
                        esp_state["led_on"] = bool(data["on"])
                    if "brightness" in data and isinstance(data["brightness"], (int, float)):
                        esp_state["bri_255"] = max(1, min(255, int(data["brightness"])))
                    col = data.get("color")
                    if isinstance(col, dict):
                        r = int(col.get("r", esp_state["r"]))
                        g = int(col.get("g", esp_state["g"]))
                        b = int(col.get("b", esp_state["b"]))
                        esp_state["r"], esp_state["g"], esp_state["b"] = r, g, b
                        esp_state["hue"], esp_state["sat"] = rgb_to_hue_sat(r, g, b)
                    relays = data.get("relays")
                    if isinstance(relays, list) and len(relays) >= 3:
                        esp_state["relays"] = [bool(relays[0]), bool(relays[1]), bool(relays[2])]
                    eff = data.get("effect")
                    if isinstance(eff, dict) and "mode" in eff:
                        esp_state["effect_mode"] = int(eff["mode"])
                    tw = data.get("twinkle")
                    if isinstance(tw, dict) and "enabled" in tw:
                        esp_state["twinkle"] = bool(tw["enabled"])
                    pal = data.get("palette")
                    if isinstance(pal, str) and pal.strip():
                        first_c = pal.split(",")[0].strip()
                        if first_c.startswith("#"):
                            esp_state["palette_first"] = first_c
                _sync_led_to_sinric(data)
        except Exception as e:
            print(f"[MQTT] Errore parsing state: {e}")


def _sync_led_to_sinric(data):
    """Sincronizza stato LED da ESP32/WebUI verso SinricPro."""
    global sinric_client, last_reported_to_sinric
    led_id = os.getenv("SINRIC_PRESEPE_LED_ID", "").strip()
    if not led_id or not sinric_client or not getattr(sinric_client, "event_handler", None):
        return
    conn = getattr(sinric_client, "connection", None)
    if conn is None or not getattr(conn, "open", False):
        return
    if time.time() - last_sinric_cmd_ts < 2.5:
        return

    if "on" in data:
        p_str = "On" if bool(data["on"]) else "Off"
        if last_reported_to_sinric.get("power") != p_str:
            try:
                sinric_client.event_handler.raise_event(
                    led_id, SinricProConstants.SET_POWER_STATE, {"state": p_str}
                )
                last_reported_to_sinric["power"] = p_str
            except Exception as e:
                print(f"[SinricPro] Errore sync power LED: {e}")

    if "brightness" in data and isinstance(data["brightness"], (int, float)):
        bri_pct = max(1, min(100, round(float(data["brightness"]) * 100.0 / 255.0)))
        if last_reported_to_sinric.get("bri") != bri_pct:
            try:
                sinric_client.event_handler.raise_event(
                    led_id, SinricProConstants.SET_BRIGHTNESS, {"brightness": bri_pct}
                )
                last_reported_to_sinric["bri"] = bri_pct
            except Exception as e:
                print(f"[SinricPro] Errore sync brightness LED: {e}")


def start_mqtt():
    global mqtt_client
    try:
        mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, f"PresepeHueBridge_{os.getpid()}")
    except AttributeError:
        mqtt_client = mqtt.Client(f"PresepeHueBridge_{os.getpid()}")

    if MQTT_USER and MQTT_PASS:
        mqtt_client.username_pw_set(MQTT_USER, MQTT_PASS)
    mqtt_client.on_connect = on_mqtt_connect
    mqtt_client.on_message = on_mqtt_message

    while True:
        try:
            mqtt_client.connect(MQTT_BROKER, MQTT_PORT, 60)
            mqtt_client.loop_start()
            return
        except Exception as e:
            print(f"[MQTT] Broker non pronto ({e}). Riprovo tra 5s...")
            time.sleep(5)


# --- BUILD HUE JSON ---
def build_light_json(light_id):
    meta = VIRTUAL_LIGHTS[light_id]
    role = meta["role"]
    with state_lock:
        if role == "led":
            is_on = esp_state["led_on"]
            bri_hue = max(1, min(254, round(esp_state["bri_255"] * 254 / 255)))
            hue = esp_state["hue"]
            sat = esp_state["sat"]
            ct = esp_state["ct"]
        elif role.startswith("relay_"):
            ch = int(role.split("_")[1])
            is_on = esp_state["relays"][ch]
            bri_hue = 254 if is_on else 1
            hue, sat, ct = 0, 0, 370
        elif role in ("all", "presepe_smart"):
            is_on = esp_state["led_on"] or any(esp_state["relays"])
            bri_hue = 254 if is_on else 1
            hue, sat, ct = 0, 0, 370
        elif role == "custom":
            is_on = esp_state["led_on"] and (esp_state["effect_mode"] == 15)
            bri_hue = 254 if is_on else 1
            hue, sat, ct = 0, 0, 370
        elif role.startswith("effect_"):
            m = int(role.split("_")[1])
            is_on = esp_state["led_on"] and (esp_state["effect_mode"] == m)
            bri_hue = 254 if is_on else 1
            hue, sat, ct = 0, 0, 370
        elif role == "twinkle":
            is_on = esp_state["twinkle"]
            bri_hue = 254 if is_on else 1
            hue, sat, ct = 0, 0, 370
        elif role == "save_twinkle":
            is_on = False
            bri_hue, hue, sat, ct = 1, 0, 0, 370
        else:
            is_on = False
            bri_hue, hue, sat, ct = 1, 0, 0, 370

    if meta["color"]:
        return {
            "state": {
                "on": is_on,
                "bri": bri_hue,
                "hue": hue,
                "sat": sat,
                "effect": "none",
                "xy": [0.45, 0.41],
                "ct": ct,
                "alert": "none",
                "colormode": "hs",
                "mode": "homeautomation",
                "reachable": True,
            },
            "swupdate": {"state": "noupdates", "lastinstall": "2026-01-01T00:00:00"},
            "type": "Extended color light",
            "name": meta["name"],
            "modelid": "LCT015",
            "manufacturername": "Philips",
            "productname": "Hue color lamp",
            "capabilities": {
                "certified": True,
                "control": {
                    "mindimlevel": 1000,
                    "maxlumen": 800,
                    "colorgamuttype": "C",
                    "ct": {"min": 153, "max": 500},
                },
                "streaming": {"renderer": False, "proxy": False},
            },
            "config": {"archetype": "sultanbulb", "function": "mixed", "direction": "omnidirectional"},
            "uniqueid": meta["uid"],
            "swversion": "1.88.1",
        }
    else:
        return {
            "state": {
                "on": is_on,
                "bri": bri_hue,
                "alert": "none",
                "mode": "homeautomation",
                "reachable": True,
            },
            "swupdate": {"state": "noupdates", "lastinstall": "2026-01-01T00:00:00"},
            "type": "Dimmable light",
            "name": meta["name"],
            "modelid": "LWB010",
            "manufacturername": "Philips",
            "productname": "Hue white lamp",
            "capabilities": {"certified": True, "control": {}, "streaming": {"renderer": False, "proxy": False}},
            "config": {"archetype": "classicbulb", "function": "functional", "direction": "omnidirectional"},
            "uniqueid": meta["uid"],
            "swversion": "1.88.1",
        }


def apply_light_state(light_id, req_data):
    meta = VIRTUAL_LIGHTS[light_id]
    role = meta["role"]
    responses = []

    if role == "led":
        cmd_payload = {}
        with state_lock:
            if "on" in req_data:
                on_val = bool(req_data["on"])
                esp_state["led_on"] = on_val
                cmd_payload["on"] = on_val
                responses.append({"success": {f"/lights/{light_id}/state/on": on_val}})

            if "bri" in req_data:
                bri_hue = max(1, min(254, int(req_data["bri"])))
                bri_255 = max(1, min(255, round(bri_hue * 255 / 254)))
                esp_state["bri_255"] = bri_255
                cmd_payload["brightness"] = bri_255
                if "on" not in req_data:
                    esp_state["led_on"] = True
                    cmd_payload["on"] = True
                responses.append({"success": {f"/lights/{light_id}/state/bri": bri_hue}})

            if "xy" in req_data and isinstance(req_data["xy"], list) and len(req_data["xy"]) >= 2:
                r, g, b = xy_to_rgb(req_data["xy"][0], req_data["xy"][1])
                esp_state["r"], esp_state["g"], esp_state["b"] = r, g, b
                esp_state["hue"], esp_state["sat"] = rgb_to_hue_sat(r, g, b)
                cmd_payload["color"] = {"r": r, "g": g, "b": b}
                if "on" not in cmd_payload:
                    esp_state["led_on"] = True
                    cmd_payload["on"] = True
                responses.append({"success": {f"/lights/{light_id}/state/xy": req_data["xy"]}})

            elif "hue" in req_data or "sat" in req_data:
                hue = int(req_data.get("hue", esp_state["hue"]))
                sat = int(req_data.get("sat", esp_state["sat"]))
                esp_state["hue"], esp_state["sat"] = hue, sat
                r, g, b = hue_sat_to_rgb(hue, sat)
                esp_state["r"], esp_state["g"], esp_state["b"] = r, g, b
                cmd_payload["color"] = {"r": r, "g": g, "b": b}
                if "on" not in cmd_payload:
                    esp_state["led_on"] = True
                    cmd_payload["on"] = True
                if "hue" in req_data:
                    responses.append({"success": {f"/lights/{light_id}/state/hue": hue}})
                if "sat" in req_data:
                    responses.append({"success": {f"/lights/{light_id}/state/sat": sat}})

            elif "ct" in req_data:
                ct = max(153, min(500, int(req_data["ct"])))
                esp_state["ct"] = ct
                r, g, b = ct_mireds_to_rgb(ct)
                esp_state["r"], esp_state["g"], esp_state["b"] = r, g, b
                cmd_payload["color"] = {"r": r, "g": g, "b": b}
                if "on" not in cmd_payload:
                    esp_state["led_on"] = True
                    cmd_payload["on"] = True
                responses.append({"success": {f"/lights/{light_id}/state/ct": ct}})

        if cmd_payload:
            if cmd_payload.get("on") is True:
                mqtt_publish_after_shelly("cmd", cmd_payload)
            else:
                mqtt_publish("cmd", cmd_payload)

    elif role.startswith("relay_"):
        ch = int(role.split("_")[1])
        if "on" in req_data:
            on_val = bool(req_data["on"])
            with state_lock:
                esp_state["relays"][ch] = on_val
            if on_val:
                mqtt_publish_after_shelly("cmd/relay", {"ch": ch, "state": on_val})
            else:
                mqtt_publish("cmd/relay", {"ch": ch, "state": on_val})
            responses.append({"success": {f"/lights/{light_id}/state/on": on_val}})
        elif "bri" in req_data:
            bri_hue = int(req_data["bri"])
            on_val = bri_hue > 0
            with state_lock:
                esp_state["relays"][ch] = on_val
            if on_val:
                mqtt_publish_after_shelly("cmd/relay", {"ch": ch, "state": on_val})
            else:
                mqtt_publish("cmd/relay", {"ch": ch, "state": on_val})
            responses.append({"success": {f"/lights/{light_id}/state/bri": bri_hue}})

    elif role == "presepe_smart":
        if "on" in req_data:
            on_val = bool(req_data["on"])
            if on_val:
                if mqtt_client is not None:
                    _shelly_status_event.clear()
                    try:
                        mqtt_client.publish(
                            "Presepe.shelly/rpc",
                            json.dumps({"id": 100, "src": "presepe_hue_bridge", "method": "Switch.GetStatus", "params": {"id": 0}}),
                        )
                    except Exception:
                        pass
                    _shelly_status_event.wait(timeout=0.6)
                with state_lock:
                    shelly_is_on = esp_state.get("shelly_on")
                    esp_onl = esp_state.get("online", False)
                if shelly_is_on is None:
                    shelly_is_on = esp_onl
                if not shelly_is_on:
                    ensure_presepe_shelly_on()
                    with state_lock:
                        esp_state["shelly_on"] = True
                    print("[Alexa -> Presepe] Presepe.shelly SPENTO -> acceso solo Presepe.shelly.")
                else:
                    with state_lock:
                        esp_state["led_on"] = True
                        esp_state["relays"] = [True, True, True]
                    mqtt_publish("cmd", {"on": True, "relays": [True, True, True]})
                    print("[Alexa -> Presepe] Presepe.shelly gia ACCESO -> inviato ON a LED e 3 rele.")
            else:
                with state_lock:
                    esp_state["led_on"] = False
                    esp_state["relays"] = [False, False, False]
                mqtt_publish("cmd", {"on": False, "relays": [False, False, False]})
            responses.append({"success": {f"/lights/{light_id}/state/on": on_val}})

    elif role == "all":
        if "on" in req_data:
            on_val = bool(req_data["on"])
            with state_lock:
                esp_state["led_on"] = on_val
                esp_state["relays"] = [on_val, on_val, on_val]
            if on_val:
                mqtt_publish_after_shelly("cmd", {"on": on_val, "relays": [on_val, on_val, on_val]})
            else:
                mqtt_publish("cmd", {"on": on_val, "relays": [on_val, on_val, on_val]})
            responses.append({"success": {f"/lights/{light_id}/state/on": on_val}})

    elif role == "custom":
        if "on" in req_data:
            on_val = bool(req_data["on"])
            mode = 15 if on_val else 0
            with state_lock:
                esp_state["led_on"] = on_val
                esp_state["effect_mode"] = mode
            if on_val:
                mqtt_publish_after_shelly("cmd", {"on": on_val, "effect": {"mode": mode}})
            else:
                mqtt_publish("cmd", {"on": on_val, "effect": {"mode": mode}})
            responses.append({"success": {f"/lights/{light_id}/state/on": on_val}})

    elif role.startswith("effect_"):
        m = int(role.split("_")[1])
        if "on" in req_data:
            on_val = bool(req_data["on"])
            if on_val:
                with state_lock:
                    esp_state["led_on"] = True
                    esp_state["effect_mode"] = m
                    first_c = esp_state.get("palette_first", "#DC6518")
                if m == 0:
                    mqtt_publish_after_shelly("cmd", {"on": True, "effect": {"mode": 0}, "color": first_c})
                else:
                    mqtt_publish_after_shelly("cmd", {"on": True, "effect": {"mode": m}})
            else:
                if m == 0:
                    with state_lock:
                        esp_state["led_on"] = False
                    mqtt_publish("cmd/power", "OFF")
                else:
                    with state_lock:
                        esp_state["effect_mode"] = 0
                    mqtt_publish("cmd", {"effect": {"mode": 0}})
            responses.append({"success": {f"/lights/{light_id}/state/on": on_val}})

    elif role == "twinkle":
        if "on" in req_data:
            on_val = bool(req_data["on"])
            with state_lock:
                esp_state["twinkle"] = on_val
                if on_val:
                    esp_state["led_on"] = True
            if on_val:
                mqtt_publish_after_shelly("cmd", {"on": True, "twinkle": {"enabled": True}})
            else:
                mqtt_publish("cmd/twinkle", {"enabled": False})
            responses.append({"success": {f"/lights/{light_id}/state/on": on_val}})

    elif role == "save_twinkle":
        if "on" in req_data:
            on_val = bool(req_data["on"])
            if on_val:
                with state_lock:
                    cur_tw = bool(esp_state.get("twinkle", False))
                mqtt_publish("cmd/twinkle", {"enabled": cur_tw, "save": True})
            responses.append({"success": {f"/lights/{light_id}/state/on": on_val}})

    return responses


# --- HTTP SERVER HUE API ---
DESCRIPTION_XML = f"""<?xml version="1.0" encoding="UTF-8" ?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
  <specVersion>
    <major>1</major>
    <minor>0</minor>
  </specVersion>
  <URLBase>http://{HUE_HOST_IP}:{HUE_HTTP_PORT}/</URLBase>
  <device>
    <deviceType>urn:schemas-upnp-org:device:Basic:1</deviceType>
    <friendlyName>Philips hue ({HUE_HOST_IP})</friendlyName>
    <manufacturer>Royal Philips Electronics</manufacturer>
    <manufacturerURL>http://www.philips.com</manufacturerURL>
    <modelDescription>Philips hue Personal Wireless Lighting</modelDescription>
    <modelName>Philips hue bridge 2012</modelName>
    <modelNumber>929000226503</modelNumber>
    <modelURL>http://www.meethue.com</modelURL>
    <serialNumber>{BRIDGE_SERIAL}</serialNumber>
    <UDN>uuid:{BRIDGE_UUID}</UDN>
    <presentationURL>index.html</presentationURL>
  </device>
</root>
"""


class HueHTTPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        # Log compatto ma informativo per debug discovery Alexa
        print(f"[HueHTTP {self.client_address[0]}] {format % args}")

    def _send_json(self, data, status=200):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _send_xml(self, xml_str, status=200):
        body = xml_str.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="ignore").strip()
        try:
            return json.loads(raw) if raw else {}
        except Exception:
            return {}

    def _bridge_config_json(self):
        return {
            "name": "Philips hue",
            "datastoreversion": "60",
            "swversion": "01041302",
            "apiversion": "1.16.0",
            "mac": BRIDGE_MAC,
            "bridgeid": BRIDGE_ID,
            "factorynew": False,
            "replacesbridgeid": None,
            "modelid": "BSB001",
            "linkbutton": True,
        }

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/description.xml", "/upnp/amazon-ha-bridge/setup.xml"):
            self._send_xml(DESCRIPTION_XML)
            return

        parts = [p for p in path.split("/") if p]
        # /api/nouser/config o /api/config
        if len(parts) >= 2 and parts[0] == "api" and parts[-1] == "config":
            self._send_json(self._bridge_config_json())
            return

        # /api/<user>/lights/<id>
        if len(parts) == 4 and parts[0] == "api" and parts[2] == "lights":
            lid = parts[3]
            if lid in VIRTUAL_LIGHTS:
                self._send_json(build_light_json(lid))
            else:
                self._send_json([{"error": {"type": 3, "address": f"/lights/{lid}", "description": f"resource, /lights/{lid}, not available"}}], 404)
            return

        # /api/<user>/lights
        if len(parts) == 3 and parts[0] == "api" and parts[2] == "lights":
            lights_map = {lid: build_light_json(lid) for lid in VIRTUAL_LIGHTS}
            self._send_json(lights_map)
            return

        # /api/<user>/groups o /scenes
        if len(parts) == 3 and parts[0] == "api" and parts[2] in ("groups", "scenes", "schedules", "sensors", "rules"):
            self._send_json({})
            return

        # /api/<user> (full state)
        if len(parts) == 2 and parts[0] == "api":
            lights_map = {lid: build_light_json(lid) for lid in VIRTUAL_LIGHTS}
            self._send_json({
                "lights": lights_map,
                "groups": {},
                "config": self._bridge_config_json(),
                "schedules": {},
                "scenes": {},
                "sensors": {},
                "rules": {},
            })
            return

        self._send_json({"status": "Hue Emulator Presepe OK"})

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        _ = self._read_json_body()
        if path in ("/api", "/api/"):
            self._send_json([{"success": {"username": "presepehueuser123456"}}])
            return
        self._send_json([{"success": True}])

    def do_PUT(self):
        path = self.path.split("?", 1)[0]
        parts = [p for p in path.split("/") if p]
        req_data = self._read_json_body()

        # /api/<user>/lights/<id>/state
        if len(parts) == 5 and parts[0] == "api" and parts[2] == "lights" and parts[4] == "state":
            lid = parts[3]
            if lid in VIRTUAL_LIGHTS:
                print(f"[Alexa -> Hue] Light {lid} ({VIRTUAL_LIGHTS[lid]['name']}): {req_data}")
                resp = apply_light_state(lid, req_data)
                self._send_json(resp)
                return

        self._send_json([{"success": True}])


# --- WEMO EMULATOR (Per Echo che non accettano Hue v1 non-HTTPS) ---
def _get_light_is_on(light_id):
    role = VIRTUAL_LIGHTS[light_id]["role"]
    with state_lock:
        if role == "led":
            return esp_state["led_on"]
        if role.startswith("relay_"):
            return esp_state["relays"][int(role.split("_")[1])]
        if role in ("all", "presepe_smart"):
            return esp_state["led_on"] or any(esp_state["relays"])
        if role == "custom":
            return esp_state["led_on"] and (esp_state["effect_mode"] == 15)
        if role.startswith("effect_"):
            return esp_state["led_on"] and (esp_state["effect_mode"] == int(role.split("_")[1]))
        if role == "twinkle":
            return esp_state["twinkle"]
        if role == "save_twinkle":
            return False
    return False


def make_wemo_handler(light_id):
    meta = VIRTUAL_LIGHTS[light_id]
    serial = f"221517K01017{int(light_id):02d}"
    udn = f"Socket-1_0-{serial}"

    class WeMoHTTPHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            print(f"[WeMoHTTP:{meta['wemo_port']} {self.client_address[0]}] {format % args}")

        def _send_xml(self, xml_str, status=200):
            body = xml_str.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/xml; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/setup.xml":
                xml = f"""<?xml version="1.0"?>
<root>
  <device>
    <deviceType>urn:Belkin:device:controllee:1</deviceType>
    <friendlyName>{meta['name']}</friendlyName>
    <manufacturer>Belkin International Inc.</manufacturer>
    <modelName>Socket</modelName>
    <modelNumber>3.1415</modelNumber>
    <modelDescription>Belkin Plugin Socket 1.0</modelDescription>
    <UDN>uuid:{udn}</UDN>
    <serialNumber>{serial}</serialNumber>
    <binaryState>{1 if _get_light_is_on(light_id) else 0}</binaryState>
    <serviceList>
      <service>
        <serviceType>urn:Belkin:service:basicevent:1</serviceType>
        <serviceId>urn:Belkin:serviceId:basicevent1</serviceId>
        <controlURL>/upnp/control/basicevent1</controlURL>
        <eventSubURL>/upnp/event/basicevent1</eventSubURL>
        <SCPDURL>/eventservice.xml</SCPDURL>
      </service>
    </serviceList>
  </device>
</root>"""
                self._send_xml(xml)
                return
            if path == "/eventservice.xml":
                xml = """<?xml version="1.0"?>
<scpd xmlns="urn:Belkin:service-1-0">
  <actionList>
    <action><name>SetBinaryState</name></action>
    <action><name>GetBinaryState</name></action>
  </actionList>
</scpd>"""
                self._send_xml(xml)
                return
            self._send_xml("<ok/>")

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length).decode("utf-8", errors="ignore") if length > 0 else ""
            if "SetBinaryState" in body:
                is_on = "<BinaryState>1</BinaryState>" in body
                print(f"[Alexa -> WeMo] {meta['name']} -> {'ON' if is_on else 'OFF'}")
                apply_light_state(light_id, {"on": is_on})
                val = 1 if is_on else 0
                resp = f"""<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:SetBinaryStateResponse xmlns:u="urn:Belkin:service:basicevent:1"><BinaryState>{val}</BinaryState></u:SetBinaryStateResponse></s:Body></s:Envelope>"""
                self._send_xml(resp)
                return
            val = 1 if _get_light_is_on(light_id) else 0
            if "GetBinaryState" in body:
                print(f"[WeMo GetBinaryState] {meta['name']} -> {val}")
            resp = f"""<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:GetBinaryStateResponse xmlns:u="urn:Belkin:service:basicevent:1"><BinaryState>{val}</BinaryState></u:GetBinaryStateResponse></s:Body></s:Envelope>"""
            self._send_xml(resp)

    return WeMoHTTPHandler


# --- SSDP MULTICAST RESPONDER ---
def run_ssdp_server():
    ssdp_ip = "239.255.255.250"
    ssdp_port = 1900

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except Exception:
            pass

    sock.bind(("", ssdp_port))
    mreq = struct.pack("4s4s", socket.inet_aton(ssdp_ip), socket.inet_aton(HUE_HOST_IP))
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
    print(f"[SSDP] In ascolto multicast su {ssdp_ip}:{ssdp_port} (Hue + WeMo su {HUE_HOST_IP})")

    search_targets = [
        "upnp:rootdevice",
        f"uuid:{BRIDGE_UUID}",
        "urn:schemas-upnp-org:device:basic:1",
    ]

    while True:
        try:
            data, addr = sock.recvfrom(2048)
            msg = data.decode("utf-8", errors="ignore")
            if "M-SEARCH" in msg:
                upper_msg = msg.upper()
                if any(st in upper_msg for st in ("SSDP:ALL", "UPNP:ROOTDEVICE", "DEVICE:BASIC:1", "IPBRIDGE", "BELKIN")):
                    print(f"[SSDP] Discovery M-SEARCH da {addr[0]}:{addr[1]}")
                    if any(st in upper_msg for st in ("SSDP:ALL", "UPNP:ROOTDEVICE", "DEVICE:BASIC:1", "IPBRIDGE")):
                        for st in search_targets:
                            usn = f"uuid:{BRIDGE_UUID}" if st.startswith("uuid:") else f"uuid:{BRIDGE_UUID}::{st}"
                            resp = (
                                "HTTP/1.1 200 OK\r\n"
                                f"HOST: {ssdp_ip}:{ssdp_port}\r\n"
                                "CACHE-CONTROL: max-age=100\r\n"
                                "EXT:\r\n"
                                f"LOCATION: http://{HUE_HOST_IP}{HUE_PORT_SUFFIX}/description.xml\r\n"
                                "SERVER: Linux/3.14.0 UPnP/1.0 IpBridge/1.24.0\r\n"
                                f"hue-bridgeid: {BRIDGE_ID}\r\n"
                                f"ST: {st}\r\n"
                                f"USN: {usn}\r\n"
                                "\r\n"
                            )
                            sock.sendto(resp.encode("utf-8"), addr)

                    if any(st in upper_msg for st in ("SSDP:ALL", "UPNP:ROOTDEVICE", "BELKIN")):
                        for lid, meta in VIRTUAL_LIGHTS.items():
                            serial = f"221517K01017{int(lid):02d}"
                            udn = f"Socket-1_0-{serial}"
                            st_belkin = "urn:Belkin:device:**"
                            w_resp = (
                                "HTTP/1.1 200 OK\r\n"
                                "CACHE-CONTROL: max-age=86400\r\n"
                                "EXT:\r\n"
                                f"LOCATION: http://{HUE_HOST_IP}:{meta['wemo_port']}/setup.xml\r\n"
                                'OPT: "http://schemas.upnp.org/upnp/1/0/"; ns=01\r\n'
                                f"01-NLS: {udn}\r\n"
                                "SERVER: Unspecified, UPnP/1.0, Unspecified\r\n"
                                "X-User-Agent: redsonic\r\n"
                                f"ST: {st_belkin}\r\n"
                                f"USN: uuid:{udn}::{st_belkin}\r\n"
                                "\r\n"
                            )
                            sock.sendto(w_resp.encode("utf-8"), addr)
                            time.sleep(0.01)
        except Exception as e:
            print(f"[SSDP] Errore ricezione/risposta: {e}")
            time.sleep(1)


# --- SINRIC PRO SMART LIGHT RGB (Striscia LED Presepe) ---
def _sinric_on_power_state(device_id, state):
    global last_sinric_cmd_ts
    last_sinric_cmd_ts = time.time()
    is_on = (str(state).lower() == "on")
    print(f"[Alexa -> SinricPro] LED power={state}")
    last_reported_to_sinric["power"] = "On" if is_on else "Off"
    with state_lock:
        esp_state["led_on"] = is_on
    mqtt_publish("cmd/power", "ON" if is_on else "OFF")
    return True, state


def _sinric_on_set_brightness(device_id, brightness):
    global last_sinric_cmd_ts
    last_sinric_cmd_ts = time.time()
    bri_pct = max(0, min(100, int(brightness)))
    print(f"[Alexa -> SinricPro] LED brightness={bri_pct}%")
    last_reported_to_sinric["bri"] = bri_pct
    if bri_pct == 0:
        with state_lock:
            esp_state["led_on"] = False
        mqtt_publish("cmd/power", "OFF")
    else:
        bri_255 = max(1, min(255, round(bri_pct * 255 / 100)))
        with state_lock:
            esp_state["led_on"] = True
            esp_state["bri_255"] = bri_255
        mqtt_publish("cmd", {"on": True, "brightness": bri_255})
    return True, bri_pct


def _sinric_on_adjust_brightness(device_id, brightness):
    return _sinric_on_set_brightness(device_id, brightness)


def _sinric_on_set_color(device_id, r, g, b):
    global last_sinric_cmd_ts
    last_sinric_cmd_ts = time.time()
    r_i, g_i, b_i = int(r), int(g), int(b)
    print(f"[Alexa -> SinricPro] LED color=RGB({r_i},{g_i},{b_i})")
    with state_lock:
        esp_state["led_on"] = True
        esp_state["r"], esp_state["g"], esp_state["b"] = r_i, g_i, b_i
        esp_state["hue"], esp_state["sat"] = rgb_to_hue_sat(r_i, g_i, b_i)
    mqtt_publish("cmd", {"on": True, "color": {"r": r_i, "g": g_i, "b": b_i}})
    return True


def _sinric_on_set_color_temp(device_id, color_temp):
    global last_sinric_cmd_ts
    last_sinric_cmd_ts = time.time()
    kelvin = int(color_temp)
    table = [
        (2200, (255, 138, 36)),
        (2700, (255, 168, 76)),
        (4000, (255, 228, 196)),
        (5500, (255, 248, 240)),
        (7000, (220, 235, 255)),
    ]
    r_i, g_i, b_i = min(table, key=lambda item: abs(item[0] - kelvin))[1]
    print(f"[Alexa -> SinricPro] LED colorTemp={kelvin}K -> RGB({r_i},{g_i},{b_i})")
    with state_lock:
        esp_state["led_on"] = True
        esp_state["r"], esp_state["g"], esp_state["b"] = r_i, g_i, b_i
        esp_state["hue"], esp_state["sat"] = rgb_to_hue_sat(r_i, g_i, b_i)
    mqtt_publish("cmd", {"on": True, "color": {"r": r_i, "g": g_i, "b": b_i}})
    return True


def _sinric_on_inc_color_temp(device_id, value):
    _sinric_on_set_color_temp(device_id, 5500)
    return True, 5500


def _sinric_on_dec_color_temp(device_id, value):
    _sinric_on_set_color_temp(device_id, 2700)
    return True, 2700


def run_sinric_led_loop():
    global sinric_client
    sinric_callbacks = {
        SinricProConstants.SET_POWER_STATE: _sinric_on_power_state,
        SinricProConstants.SET_BRIGHTNESS: _sinric_on_set_brightness,
        SinricProConstants.ADJUST_BRIGHTNESS: _sinric_on_adjust_brightness,
        SinricProConstants.SET_COLOR: _sinric_on_set_color,
        SinricProConstants.SET_COLOR_TEMPERATURE: _sinric_on_set_color_temp,
        SinricProConstants.INCREASE_COLOR_TEMPERATURE: _sinric_on_inc_color_temp,
        SinricProConstants.DECREASE_COLOR_TEMPERATURE: _sinric_on_dec_color_temp,
    }

    while True:
        load_env_file(ENV_FILE, override=True)
        app_key = os.getenv("SINRIC_APP_KEY", "").strip()
        app_secret = os.getenv("SINRIC_APP_SECRET", "").strip()
        led_id = os.getenv("SINRIC_PRESEPE_LED_ID", "").strip()

        if not app_key or not app_secret or not led_id:
            print("[SinricPro] In attesa di SINRIC_PRESEPE_LED_ID in .env (controllo ogni 20s)...")
            time.sleep(20)
            continue

        print(f"[SinricPro] Avvio connessione Smart Light RGB per LED Presepe (ID: {led_id})...")
        loop = None
        try:
            sinric_client = SinricPro(
                app_key,
                [led_id],
                sinric_callbacks,
                enable_log=True,
                restore_states=False,
                secret_key=app_secret,
            )
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            loop.run_until_complete(sinric_client.connect())
            print("[SinricPro] Connessione chiusa. Riconnessione tra 10s...")
        except Exception as e:
            print(f"[SinricPro] Errore connessione: {e}. Riconnessione tra 10s...")
        finally:
            sinric_client = None
            if loop is not None:
                try:
                    loop.close()
                except Exception:
                    pass
        time.sleep(10)


def main():
    print("=" * 60)
    print(" PRESEPE 2026 - HUE/WEMO + SINRICPRO RGB BRIDGE AVVIATO")
    print("=" * 60)

    start_mqtt()
    # SinricPro unificato in samsung_tv_manager.py per evitare conflitto doppia sessione APP_KEY

    for lid, meta in VIRTUAL_LIGHTS.items():
        w_srv = ThreadingHTTPServer((HUE_HOST_IP, meta["wemo_port"]), make_wemo_handler(lid))
        threading.Thread(target=w_srv.serve_forever, daemon=True, name=f"WeMo_{lid}").start()
        print(f"[WeMoHTTP] '{meta['name']}' in ascolto su {HUE_HOST_IP}:{meta['wemo_port']}")

    t_ssdp = threading.Thread(target=run_ssdp_server, daemon=True, name="SSDPThread")
    t_ssdp.start()

    server = ThreadingHTTPServer((HUE_HOST_IP, HUE_HTTP_PORT), HueHTTPHandler)
    print(f"[HueHTTP] Server API Philips Hue avviato su {HUE_HOST_IP}:{HUE_HTTP_PORT}")
    print(f"[Hue] Dispositivi esposti ad Alexa: {[v['name'] for v in VIRTUAL_LIGHTS.values()]}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("[Hue] Arresto richiesto.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
