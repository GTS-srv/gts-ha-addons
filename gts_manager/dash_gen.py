import os, json

async def build_dashboard(ws, title="GTS Smart Home"):
    await ws.send(json.dumps({"id": 1, "type": "config/area_registry/list"}))
    areas = json.loads(await ws.recv()).get("result", list())
    await ws.send(json.dumps({"id": 2, "type": "config/entity_registry/list"}))
    entities = json.loads(await ws.recv()).get("result", list())
    await ws.send(json.dumps({"id": 5, "type": "config/device_registry/list"}))
    devices = json.loads(await ws.recv()).get("result", list())
    dev_area = {d.get("id"): d.get("area_id") for d in devices}

    mqtt_ents = list()
    switchable = list()
    for e in entities:
        if e.get("platform") == "mqtt" and not e.get("disabled_by"):
            mqtt_ents.append(e)
            if e.get("entity_id", "").startswith(("light.", "switch.")):
                switchable.append(e.get("entity_id"))

    view_cards = list()
    view_cards.append({
        "type": "markdown",
        "content": "## ⚡ " + title + "\nSystem automatyki budynkowej **GTS-STR0808T** • Aktywne obwody: **{{ states.light | selectattr('state','eq','on') | list | count + states.switch | selectattr('state','eq','on') | list | count }}**"
    })

    placed = set()
    room_count = 0

    for area in areas:
        aid, aname = area.get("area_id"), area.get("name")
        room_ents = list()
        for e in mqtt_ents:
            eff_area = e.get("area_id") or dev_area.get(e.get("device_id"))
            if eff_area == aid:
                eid = e.get("entity_id", "")
                if eid.startswith(("light.", "switch.", "climate.")):
                    room_ents.append(eid)
                    placed.add(eid)
        if room_ents:
            view_cards.append({"type": "grid", "title": aname, "columns": 3, "square": False, "cards": list([{"type": "thermostat", "entity": eid} if eid.startswith("climate.") else {"type": "button", "entity": eid, "show_name": True, "show_icon": True, "tap_action": {"action": "toggle"}} for eid in room_ents])})
            room_count += 1

    rest_ents = list()
    for e in mqtt_ents:
        eid = e.get("entity_id", "")
        if eid not in placed and eid.startswith(("light.", "switch.", "climate.")):
            rest_ents.append(eid)
    if rest_ents:
        view_cards.append({"type": "entities", "title": "Pozostałe obwody GTS", "show_header_toggle": True, "entities": rest_ents})
        room_count += 1

    dash = {"views": list([{"title": "Sterowanie GTS", "path": "home", "cards": view_cards}])}

    await ws.send(json.dumps({"id": 29, "type": "lovelace/dashboards/list"}))
    d_list = json.loads(await ws.recv()).get("result", list())
    for d in d_list:
        if d.get("url_path") == "gts-control":
            await ws.send(json.dumps({"id": 30, "type": "lovelace/dashboards/delete", "dashboard_id": d.get("id")}))
            await ws.recv()

    await ws.send(json.dumps({"id": 31, "type": "lovelace/dashboards/create", "url_path": "gts-control", "title": "Sterowanie GTS", "icon": "mdi:home-automation", "show_in_sidebar": True}))
    await ws.recv()
    await ws.send(json.dumps({"id": 32, "type": "lovelace/config/save", "url_path": "gts-control", "config": dash}))
    res = json.loads(await ws.recv())
    return {"status": "ok" if res.get("success") else "err", "sections": room_count, "entities": len(switchable)}
