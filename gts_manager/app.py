import os, io, socket, json, zipfile, asyncio, datetime
import requests, websockets
from dash_gen import build_dashboard
from flask import Flask, render_template, request, jsonify, send_file

app = Flask(__name__)
SUPERVISOR_TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")
HA_WS_URL = "ws://supervisor/core/websocket"

GTS_CARD_JS = """
class GtsControlCard extends HTMLElement {
  setConfig(config) {
    this.config = config;
    if (!this.content) {
      const card = document.createElement('ha-card');
      card.style.cssText = 'background:linear-gradient(135deg,#0f172a 0%,#1e293b 100%);border:1px solid #334155;border-radius:16px;padding:18px;color:#f8fafc;box-shadow:0 10px 25px -5px rgba(0,0,0,0.4);';
      card.innerHTML = '<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">' +
        '<div style="display:flex;align-items:center;gap:12px;">' +
          '<div style="background:#0284c7;width:44px;height:44px;border-radius:12px;display:flex;align-items:center;justify-content:center;font-weight:900;font-size:16px;letter-spacing:1px;color:#fff;box-shadow:0 4px 12px rgba(2,132,199,0.4);">GTS</div>' +
          '<div>' +
            '<div style="font-size:18px;font-weight:bold;letter-spacing:0.5px;color:#f8fafc;">' + (config.title || 'GTS Smart Home') + '</div>' +
            '<div id="gts-sub" style="font-size:12px;color:#94a3b8;margin-top:2px;">Inicjalizacja systemu...</div>' +
          '</div>' +
        '</div>' +
        '<button id="gts-alloff" style="background:linear-gradient(135deg,#dc2626 0%,#991b1b 100%);color:#fff;border:none;padding:10px 18px;border-radius:10px;font-weight:bold;font-size:13px;cursor:pointer;box-shadow:0 4px 12px rgba(220,38,38,0.35);">WYŁĄCZ CAŁY DOM</button>' +
      '</div>';
      this.appendChild(card);
      this.content = this.querySelector("#gts-sub");
      this.querySelector("#gts-alloff").addEventListener("click", () => this.turnAllOff());
    }
  }
  set hass(hass) {
    this._hass = hass;
    if (!this.content) return;
    const entities = this.config.entities || [];
    let onCount = 0;
    entities.forEach(eid => { if (hass.states[eid] && hass.states[eid].state === "on") onCount++; });
    this.content.innerHTML = onCount > 0
      ? '<span style="color:#4ade80;font-weight:bold;">● Włączonych obwodów: ' + onCount + '</span> z ' + entities.length
      : '<span style="color:#94a3b8;">● Wszystkie obwody wyłączone (' + entities.length + ')</span>';
  }
  turnAllOff() {
    if (!this._hass) return;
    (this.config.entities || []).forEach(eid => {
      if (this._hass.states[eid] && this._hass.states[eid].state === "on") {
        this._hass.callService(eid.split(".")[0], "turn_off", { entity_id: eid });
      }
    });
  }
  getCardSize() { return 2; }
}
customElements.define("gts-control-card", GtsControlCard);
"""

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
        aid = await get_or_create_area(out.get("area", "").strip())
        for ent in entities:
            if ent.get("unique_id") == uid:
                await ws.send(json.dumps({"id": msg_id, "type": "config/entity_registry/update", "entity_id": ent["entity_id"], "name": out.get("name", "").strip(), "area_id": aid, "icon": out.get("icon") or None}))
                await ws.recv()
                msg_id += 1
                updated += 1
                break

    for idx, th in enumerate(cfg.get("thermos", [])):
        uid = f"{device_id}_th_{idx + 1}"
        aid = await get_or_create_area(th.get("area", "").strip())
        for ent in entities:
            if ent.get("unique_id") == uid:
                await ws.send(json.dumps({"id": msg_id, "type": "config/entity_registry/update", "entity_id": ent["entity_id"], "name": th.get("name", "").strip(), "area_id": aid}))
                await ws.recv()
                msg_id += 1
                updated += 1
                break
    return {"status": "ok", "updated": updated}

async def install_card_and_dashboard(ws, title="GTS Smart Home"):
    os.makedirs("/config/www", exist_ok=True)
    with open("/config/www/gts-card.js", "w", encoding="utf-8") as f:
        f.write(GTS_CARD_JS)

    await ws.send(json.dumps({"id": 10, "type": "lovelace/resources"}))
    res_list = json.loads(await ws.recv()).get("result", list())
    if not any("/local/gts-card.js" in r.get("url", "") for r in res_list):
        await ws.send(json.dumps({"id": 11, "type": "lovelace/resources/create", "res_type": "module", "url": "/local/gts-card.js?v=2"}))
        await ws.recv()

    await ws.send(json.dumps({"id": 1, "type": "config/area_registry/list"}))
    areas = json.loads(await ws.recv()).get("result", list())
    await ws.send(json.dumps({"id": 2, "type": "config/entity_registry/list"}))
    entities = json.loads(await ws.recv()).get("result", list())
    await ws.send(json.dumps({"id": 5, "type": "config/device_registry/list"}))
    devices = json.loads(await ws.recv()).get("result", list())
    dev_area = {d.get("id"): d.get("area_id") for d in devices}

    gts_entities = list()
    all_switchable = list()
    for e in entities:
        if e.get("platform") == "mqtt" and not e.get("disabled_by"):
            gts_entities.append(e)
            if e["entity_id"].startswith(("light.", "switch.")):
                all_switchable.append(e["entity_id"])

    sections = list()
    sections.append({
        "type": "grid",
        "column_span": 3,
        "cards": list([{
            "type": "custom:gts-control-card",
            "title": title,
            "entities": all_switchable
        }])
    })

    placed = set()
    for area in areas:
        aid, aname = area["area_id"], area["name"]
        cards = list([{"type": "heading", "heading": aname, "heading_style": "title"}])
        for e in gts_entities:
            eff_area = e.get("area_id") or dev_area.get(e.get("device_id"))
            if eff_area == aid:
                eid = e["entity_id"]
                if eid.startswith("climate."):
                    cards.append({"type": "thermostat", "entity": eid})
                    placed.add(eid)
                elif eid.startswith(("light.", "switch.")):
                    cards.append({"type": "tile", "entity": eid})
                    placed.add(eid)
        if len(cards) > 1:
            sections.append({"type": "grid", "cards": cards})

    unplaced_cards = list([{"type": "heading", "heading": "Pozostałe obwody GTS", "heading_style": "title"}])
    for e in gts_entities:
        eid = e["entity_id"]
        if eid not in placed and eid.startswith(("light.", "switch.", "climate.")):
            unplaced_cards.append({"type": "thermostat" if eid.startswith("climate.") else "tile", "entity": eid})
    if len(unplaced_cards) > 1:
        sections.append({"type": "grid", "cards": unplaced_cards})

    dash_config = {"views": list([{"title": "Sterowanie GTS", "type": "sections", "max_columns": 3, "sections": sections}])}
    await ws.send(json.dumps({"id": 30, "type": "lovelace/dashboards/create", "url_path": "gts-control", "title": "Sterowanie GTS", "icon": "mdi:home-automation", "show_in_sidebar": True}))
    await ws.recv()
    await ws.send(json.dumps({"id": 31, "type": "lovelace/config/save", "url_path": "gts-control", "config": dash_config}))
    res = json.loads(await ws.recv())
    return {"status": "ok" if res.get("success") else "err", "sections": len(sections) - 1, "entities": len(all_switchable)}

@app.route("/")
def index():
    return render_template("index.html")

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

@app.route("/api/module/<ip>/alloff")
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
    cfg = request.json
    r = requests.post(f"http://{ip}/api/config", json=cfg, timeout=3)
    sync_res = asyncio.run(ha_ws_call(lambda ws: sync_ha_entities(ws, cfg)))
    return jsonify({"board": r.text, "ha_sync": sync_res})

@app.route("/api/module/<ip>/ota", methods=["POST"])
def api_ota(ip):
    f = request.files["file"]
    r = requests.post(f"http://{ip}/api/ota", files={"update": (f.filename, f.stream, "application/octet-stream")}, timeout=30)
    return jsonify({"ok": r.ok, "status": r.text})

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
    data = request.json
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
    title = (request.get_json(silent=True) or {}).get("title", "GTS Smart Home")
    res = asyncio.run(ha_ws_call(lambda ws: build_dashboard(ws, title)))
    return jsonify(res)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8099)
