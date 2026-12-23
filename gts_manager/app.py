import os, io, socket, json, zipfile, asyncio, datetime
import requests, websockets
from flask import Flask, render_template, request, jsonify, send_file
from dash_gen import build_dashboard

app = Flask(__name__)
SUPERVISOR_TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")
HA_WS_URL = "ws://supervisor/core/websocket"

def get_addon_version():
    try:
        with open("/config.yaml", "r", encoding="utf-8") as f:
            for line in f:
                if line.strip().startswith("version:"):
                    return line.split(":", 1)[1].strip().strip('"').strip("'")
    except Exception:
        pass
    return "PRO"

def discover_gts_modules():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(1.0)
    sock.sendto(b"DISCOVER_GTS", ("255.255.255.255", 4210))
    modules, seen_ips = [], set()
    try:
        while True:
            data, addr = sock.recvfrom(1024)
            msg = json.loads(data.decode("utf-8"))
            if addr[0] not in seen_ips:
                seen_ips.add(addr[0])
                msg["ip"] = addr[0]
                try:
                    msg["state"] = requests.get(f"http://{addr[0]}/api/state", timeout=0.6).json()
                except Exception:
                    msg["state"] = None
                modules.append(msg)
    except socket.timeout:
        pass
    finally:
        sock.close()
    return modules

def get_hidden_thermo_uids():
    hidden_uids = set()
    for m in discover_gts_modules():
        try:
            cfg = requests.get(f"http://{m['ip']}/api/config", timeout=1.5).json()
            dev_id = cfg.get("deviceId") or m.get("id", "")
            if not dev_id:
                continue
            for idx, th in enumerate(cfg.get("thermos", [])):
                if th.get("en"):
                    rel = th.get("relay")
                    if isinstance(rel, int) and rel >= 0:
                        hidden_uids.add(f"{dev_id}_out_{rel + 1}")
                else:
                    hidden_uids.add(f"{dev_id}_th_{idx + 1}")
        except Exception:
            pass
    return hidden_uids

async def ha_ws_call(commands_fn):
    if not SUPERVISOR_TOKEN:
        return {"status": "no_token"}
    async with websockets.connect(HA_WS_URL) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": SUPERVISOR_TOKEN}))
        await ws.recv()
        return await commands_fn(ws)

async def sync_ha_entities(ws, cfg):
    device_id = cfg.get("deviceId", "")
    await ws.send(json.dumps({"id": 1, "type": "config/area_registry/list"}))
    areas_resp = json.loads(await ws.recv())
    area_map = {a["name"].lower(): a["area_id"] for a in areas_resp.get("result", [])}
    await ws.send(json.dumps({"id": 2, "type": "config/entity_registry/list"}))
    entities = json.loads(await ws.recv()).get("result", [])
    msg_id, updated = 10, 0

    thermo_relays = {
        th.get("relay")
        for th in cfg.get("thermos", [])
        if th.get("en") and isinstance(th.get("relay"), int) and th.get("relay") >= 0
    }

    async def get_or_create_area(area_name):
        nonlocal msg_id
        if not area_name:
            return None
        aid = area_map.get(area_name.lower())
        if not aid:
            await ws.send(json.dumps({"id": msg_id, "type": "config/area_registry/create", "name": area_name}))
            res = json.loads(await ws.recv())
            msg_id += 1
            if res.get("success"):
                aid = res["result"]["area_id"]
                area_map[area_name.lower()] = aid
        return aid

    for idx, out in enumerate(cfg.get("outputs", [])):
        uid = f"{device_id}_out_{idx + 1}"
        is_thermo_relay = idx in thermo_relays
        aid = None if is_thermo_relay else await get_or_create_area(out.get("area", "").strip())
        matches = [e for e in entities if e.get("unique_id") == uid]
        for i_m, ent in enumerate(matches):
            if i_m == 0:
                await ws.send(json.dumps({
                    "id": msg_id, "type": "config/entity_registry/update",
                    "entity_id": ent["entity_id"],
                    "name": out.get("name", "").strip(),
                    "area_id": aid,
                    "icon": out.get("icon") or None,
                    "hidden_by": "user" if is_thermo_relay else None
                }))
                await ws.recv()
                msg_id += 1
                updated += 1
            else:
                await ws.send(json.dumps({"id": msg_id, "type": "config/entity_registry/remove", "entity_id": ent["entity_id"]}))
                await ws.recv()
                msg_id += 1

    for idx, th in enumerate(cfg.get("thermos", [])):
        uid = f"{device_id}_th_{idx + 1}"
        is_enabled = bool(th.get("en"))
        aid = await get_or_create_area(th.get("area", "").strip()) if is_enabled else None
        for ent in entities:
            if ent.get("unique_id") == uid:
                await ws.send(json.dumps({
                    "id": msg_id, "type": "config/entity_registry/update",
                    "entity_id": ent["entity_id"],
                    "name": th.get("name", "").strip(),
                    "area_id": aid,
                    "hidden_by": None if is_enabled else "user"
                }))
                await ws.recv()
                msg_id += 1
                updated += 1
                break

    return {"status": "ok", "updated": updated}

@app.route("/")
def index():
    return render_template("index.html", version=get_addon_version())

@app.route("/api/ha_areas")
def api_ha_areas():
    async def get_areas(ws):
        await ws.send(json.dumps({"id": 1, "type": "config/area_registry/list"}))
        res = json.loads(await ws.recv())
        return [a.get("name") for a in res.get("result", []) if a.get("name")]
    return jsonify(asyncio.run(ha_ws_call(get_areas)))

@app.route("/api/scan")
def api_scan():
    return jsonify(discover_gts_modules())

@app.route("/api/module/<ip>/state")
def api_state(ip):
    return jsonify(requests.get(f"http://{ip}/api/state", timeout=1.5).json())

@app.route("/api/module/<ip>/toggle/<int:ch>")
def api_toggle(ip, ch):
    requests.get(f"http://{ip}/api/toggle?ch={ch}", timeout=1.5)
    return jsonify({"ok": True})

@app.route("/api/module/<ip>/restart")
def api_restart(ip):
    try:
        requests.get(f"http://{ip}/api/restart", timeout=1.5)
    except Exception:
        pass
    return jsonify({"ok": True})


def api_alloff(ip):
    requests.get(f"http://{ip}/api/alloff", timeout=1.5)
    return jsonify({"ok": True})

@app.route("/api/module/<ip>/ds_scan")
def api_ds_scan(ip):
    return jsonify(requests.get(f"http://{ip}/api/ds_scan", timeout=4).json())

@app.route("/api/module/<ip>/config", methods=["GET", "POST"])
def api_module_config(ip):
    if request.method == "GET":
        return jsonify(requests.get(f"http://{ip}/api/config", timeout=3).json())
    cfg = request.get_json(silent=True) or {}
    r = requests.post(f"http://{ip}/api/config", json=cfg, timeout=3)
    sync_res = asyncio.run(ha_ws_call(lambda ws: sync_ha_entities(ws, cfg)))
    return jsonify({"board": r.text, "ha_sync": sync_res})

@app.route("/api/module/<ip>/ota", methods=["POST"])
def api_ota(ip):
    f = request.files["file"]
    r = requests.post(f"http://{ip}/api/ota", files={"update": (f.filename, f.stream, "application/octet-stream")}, timeout=30)
    return jsonify({"ok": r.ok, "status": r.text})

@app.route("/api/upload_logo", methods=["POST"])
def api_upload_logo():
    if "file" not in request.files:
        return jsonify({"ok": False, "err": "Brak pliku"})
    f = request.files["file"]
    os.makedirs("/config/www", exist_ok=True)
    f.save("/config/www/gts_logo.png")
    return jsonify({"ok": True})

@app.route("/api/backup_all")
def api_backup_all():
    mods = discover_gts_modules()
    mem_zip = io.BytesIO()
    with zipfile.ZipFile(mem_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for m in mods:
            try:
                cfg = requests.get(f"http://{m['ip']}/api/config", timeout=2).json()
                zf.writestr(f"{m.get('id', 'gts')}_{m['ip']}.json", json.dumps(cfg, indent=2, ensure_ascii=False))
            except Exception:
                pass
    mem_zip.seek(0)
    return send_file(mem_zip, mimetype="application/zip", as_attachment=True, download_name=f"GTS_Backup_{datetime.datetime.now().strftime('%Y%m%d_%H%M')}.zip")

@app.route("/api/clone", methods=["POST"])
def api_clone():
    data = request.get_json(silent=True) or {}
    src_cfg = requests.get(f"http://{data['src_ip']}/api/config", timeout=3).json()
    results = []
    for tip in data["targets"]:
        try:
            t_cfg = requests.get(f"http://{tip}/api/config", timeout=2).json()
            t_cfg["mqtt"] = src_cfg.get("mqtt", t_cfg.get("mqtt"))
            t_cfg["zones"] = src_cfg.get("zones", t_cfg.get("zones"))
            t_cfg["memState"] = src_cfg.get("memState", True)
            requests.post(f"http://{tip}/api/config", json=t_cfg, timeout=3)
            results.append({"ip": tip, "ok": True})
        except Exception as e:
            results.append({"ip": tip, "ok": False, "err": str(e)})
    return jsonify(results)

@app.route("/api/create_dashboard", methods=["POST"])
def api_create_dashboard():
    data = request.get_json(silent=True) or {}
    title = data.get("title", "GTS Smart Home")
    hidden_uids = get_hidden_thermo_uids()
    res = asyncio.run(ha_ws_call(lambda ws: build_dashboard(ws, title, hidden_uids)))
    return jsonify(res)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8099)
