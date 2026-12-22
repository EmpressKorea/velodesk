"""VeloDesk Multi-IP Remote Device Hub (Cross-Subnet / LAN / Tailscale VPN).

Discover, register, authenticate, and control ANY IP device from VeloDesk voice or chat:
  1. Google TV / Android TV (any IP across subnets/VPN -> delegates to `tv_control.py`)
  2. Apple TV               (any IP via unicast `pyatv` -> delegates to `tv_control.py`)
  3. Remote VeloDesk PC     (another PC running VeloDesk Remote Agent on port 47835 with Bearer Token:
                             launch apps, open URL/YouTube, run OpenSky scripts, screenshot, OCR, volume, media)
  4. Samsung Smart TV       (Tizen WebSocket Remote on port 8001/8002)
  5. Roku TV / Stick        (ECP HTTP Remote on port 8060 — zero pairing!)
  6. Android ADB-over-TCP   (port 5555 — open URL/YouTube, remote keys, wake)
  7. Home Assistant Hub     (port 8123 REST API — lights, switches, climate, media_player, scenes)
  8. Generic HTTP/Webhook & Wake-on-LAN (turn on sleeping PCs/NAS/TVs by MAC address!)

Security:
  - Device registry & tokens are stored ONLY in user AppData (`remote-devices.json`), never in git.
  - Opt-in Remote Agent server (`47835`) is OFF by default and requires a 32-char Bearer token (`X-VeloDesk-Token`).
"""
from __future__ import annotations

import base64
import concurrent.futures
import hmac
import http.server
import json
import re
import secrets
import socket
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional

import win_native

_STORE_FILE = win_native.data_dir() / "remote-devices.json"
_AGENT_PORT = 47835
CREATE_NO_WINDOW = 0x08000000

# Port signature map for fast parallel IP probing
PROBE_PORTS: list[tuple[int, str, str]] = [
    (47835, "velodesk_pc", "VeloDesk Remote PC"),
    (6466, "google_tv", "Google TV / Android TV"),
    (6467, "google_tv", "Google TV (Pairing)"),
    (7000, "apple_tv", "Apple TV / AirPlay"),
    (8002, "samsung_tv", "Samsung Smart TV (TLS)"),
    (8001, "samsung_tv", "Samsung Smart TV"),
    (8060, "roku_tv", "Roku TV / Stick"),
    (3000, "lg_tv", "LG webOS TV"),
    (8123, "home_assistant", "Home Assistant Hub"),
    (5555, "android_adb", "Android ADB-TCP"),
]

# Roku ECP key names
ROKU_KEYS: dict[str, str] = {
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "ok": "Select", "select": "Select", "enter": "Select",
    "back": "Back", "home": "Home", "menu": "Info",
    "play": "Play", "pause": "Play", "play_pause": "Play",
    "rewind": "Rev", "fast_forward": "Fwd",
    "vol_up": "VolumeUp", "vol_down": "VolumeDown", "mute": "VolumeMute",
    "power": "Power", "power_on": "PowerOn", "power_off": "PowerOff",
}

# Samsung Tizen WebSocket key names
SAMSUNG_KEYS: dict[str, str] = {
    "up": "KEY_UP", "down": "KEY_DOWN", "left": "KEY_LEFT", "right": "KEY_RIGHT",
    "ok": "KEY_ENTER", "select": "KEY_ENTER", "enter": "KEY_ENTER",
    "back": "KEY_RETURN", "home": "KEY_HOME", "menu": "KEY_MENU",
    "play": "KEY_PLAY", "pause": "KEY_PAUSE", "play_pause": "KEY_PLAY",
    "rewind": "KEY_REWIND", "fast_forward": "KEY_FF",
    "vol_up": "KEY_VOLUP", "vol_down": "KEY_VOLDOWN", "mute": "KEY_MUTE",
    "power": "KEY_POWER", "power_on": "KEY_POWER", "power_off": "KEY_POWER",
}

# Android ADB KeyEvents
ADB_KEYS: dict[str, int] = {
    "up": 19, "down": 20, "left": 21, "right": 22,
    "ok": 23, "select": 23, "enter": 66,
    "back": 4, "home": 3, "menu": 82,
    "play": 126, "pause": 127, "play_pause": 85,
    "vol_up": 24, "vol_down": 25, "mute": 164, "power": 26,
}


def get_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def load_device_store() -> dict[str, Any]:
    if _STORE_FILE.exists():
        try:
            data = json.loads(_STORE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("devices", {})
                data.setdefault("host_token", "")
                return data
        except Exception:
            pass
    return {"devices": {}, "host_token": ""}


def save_device_store(store: dict[str, Any]) -> None:
    _STORE_FILE.parent.mkdir(parents=True, exist_ok=True)
    _STORE_FILE.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")


def _tcp_open(host: str, port: int, timeout: float = 0.45) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def probe_ip(host: str, timeout: float = 0.5) -> dict[str, Any]:
    """Probe a single IP across all supported smart device & remote PC ports in parallel (~400ms)."""
    ip = (host or "").strip()
    if not ip:
        return {"ok": False, "error": "IP 주소가 비어 있습니다."}
    open_ports: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(PROBE_PORTS)) as ex:
        futs = {ex.submit(_tcp_open, ip, port, timeout): (port, kind, label) for port, kind, label in PROBE_PORTS}
        for fut in concurrent.futures.as_completed(futs):
            port, kind, label = futs[fut]
            if fut.result():
                open_ports.append({"port": port, "kind": kind, "label": label})
    # Pick highest-priority detected device kind
    prio = ["velodesk_pc", "google_tv", "apple_tv", "samsung_tv", "roku_tv", "lg_tv", "home_assistant", "android_adb"]
    detected_kind = "unknown"
    for pkind in prio:
        if any(o["kind"] == pkind for o in open_ports):
            detected_kind = pkind
            break
    # Try reverse DNS / Roku XML / VeloDesk /health for friendly name
    friendly = ""
    if detected_kind == "velodesk_pc":
        try:
            import httpx
            r = httpx.get(f"http://{ip}:{_AGENT_PORT}/health", timeout=1.0)
            if r.status_code == 200:
                friendly = str(r.json().get("hostname") or "")
        except Exception:
            pass
    elif detected_kind == "roku_tv":
        try:
            import httpx
            r = httpx.get(f"http://{ip}:8060/query/device-info", timeout=1.0)
            m = re.search(r"<friendly-device-name>([^<]+)</friendly-device-name>", r.text)
            if m:
                friendly = m.group(1).strip()
        except Exception:
            pass
    elif detected_kind == "samsung_tv":
        try:
            import httpx
            r = httpx.get(f"http://{ip}:8001/api/v2/", timeout=1.0)
            if r.status_code == 200:
                friendly = str(((r.json().get("device") or {}).get("name")) or "")
        except Exception:
            pass

    return {
        "ok": True,
        "host": ip,
        "kind": detected_kind,
        "name": friendly or f"{detected_kind} ({ip})",
        "open_ports": sorted(open_ports, key=lambda x: x["port"]),
    }


def scan_lan_devices(timeout: float = 0.45) -> list[dict[str, Any]]:
    """Fast scan of active LAN IPs (from Windows ARP cache + mDNS TV discovery) in ~1.2s."""
    lan_ip = get_lan_ip()
    prefix = ".".join(lan_ip.split(".")[:3]) + "." if lan_ip.count(".") == 3 else ""
    arp_hosts: dict[str, str] = {}  # ip -> mac
    try:
        p = subprocess.run(["arp", "-a"], capture_output=True, timeout=4, creationflags=CREATE_NO_WINDOW)
        raw_out = (p.stdout or b"").decode("cp949", errors="ignore")
        for line in raw_out.splitlines():
            m = re.match(r"^\s*(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F\-]{17})\s+", line)
            if m:
                ip, mac = m.group(1), m.group(2).replace("-", ":").upper()
                if ip.endswith(".255") or ip == lan_ip or mac == "FF:FF:FF:FF:FF:FF":
                    continue
                if not prefix or ip.startswith(prefix):
                    arp_hosts[ip] = mac
    except Exception:
        pass

    results: list[dict[str, Any]] = []
    # Also include already-discovered TVs via mDNS
    tv_by_ip: dict[str, dict[str, Any]] = {}
    try:
        import tv_control
        for tv in tv_control.discover_tvs(timeout=1.6):
            tv_by_ip[str(tv.get("host") or "")] = tv
            arp_hosts.setdefault(str(tv.get("host") or ""), str(tv.get("mac") or ""))
    except Exception:
        pass

    ips = [ip for ip in arp_hosts.keys() if ip and not ip.endswith(".1")]
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, max(1, len(ips)))) as ex:
        futs = {ex.submit(probe_ip, ip, timeout): ip for ip in ips}
        for fut in concurrent.futures.as_completed(futs):
            ip = futs[fut]
            res = fut.result()
            if ip in tv_by_ip:
                tv = tv_by_ip[ip]
                res["kind"] = tv.get("kind", res["kind"])
                res["name"] = tv.get("name", res["name"])
                res["paired"] = bool(tv.get("paired"))
            res["mac"] = arp_hosts.get(ip, "")
            if res["kind"] != "unknown" or res["open_ports"]:
                results.append(res)

    results.sort(key=lambda x: x["host"])
    return results


def send_wake_on_lan(mac: str, broadcast: str = "255.255.255.255") -> dict[str, Any]:
    """Send Wake-on-LAN magic packet to wake up a sleeping PC / NAS / Smart TV."""
    clean = re.sub(r"[^0-9A-Fa-f]", "", mac or "")
    if len(clean) != 12:
        return {"ok": False, "error": f"유효하지 않은 MAC 주소: {mac}"}
    pkt = b"\xff" * 6 + bytes.fromhex(clean) * 16
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:
        s.sendto(pkt, (broadcast, 9))
        s.sendto(pkt, (broadcast, 7))
    finally:
        s.close()
    return {"ok": True, "action": "wol", "mac": mac}


def register_device(
    host: str,
    name: str = "",
    kind: str = "auto",
    token: str = "",
    mac: str = "",
    port: int = 0,
    webhook_url: str = "",
) -> dict[str, Any]:
    """Register ANY IP device (same LAN, other subnet, or VPN) by IP address."""
    ip = (host or "").strip()
    if not ip and not webhook_url:
        return {"ok": False, "error": "연결할 기기의 IP 주소를 알려주세요. (예: 192.168.1.50)"}

    detected = (kind or "auto").strip().lower()
    probed = probe_ip(ip, timeout=0.6) if ip and detected in ("auto", "") else {"kind": detected, "name": name, "open_ports": []}
    if detected in ("auto", ""):
        detected = str(probed.get("kind") or "unknown")
        if detected == "unknown" and webhook_url:
            detected = "webhook"
        elif detected == "unknown" and mac:
            detected = "wol"

    # If Google TV or Apple TV -> register directly in tv_control too (triggers PIN pairing if needed!)
    if detected in ("google_tv", "apple_tv", "google", "apple"):
        import tv_control
        tv_res = tv_control.execute_tv_action("add_ip", target=ip, app=detected, text=name)
        # Also mirror into remote-devices store for unified listing
        store = load_device_store()
        did = f"{detected}:{ip}"
        store["devices"][did] = {
            "id": did,
            "host": ip,
            "kind": "google_tv" if "google" in detected else "apple_tv",
            "name": name or probed.get("name") or f"{detected} ({ip})",
            "mac": mac,
        }
        save_device_store(store)
        return tv_res

    did = f"{detected}:{ip or secrets.token_hex(4)}"
    dev = {
        "id": did,
        "host": ip,
        "port": int(port or (
            _AGENT_PORT if detected == "velodesk_pc"
            else 8060 if detected == "roku_tv"
            else 8001 if detected == "samsung_tv"
            else 8123 if detected == "home_assistant"
            else 5555 if detected == "android_adb"
            else 80
        )),
        "kind": detected,
        "name": name or str(probed.get("name") or f"{detected} ({ip})"),
        "token": token.strip(),
        "mac": mac.strip(),
        "webhook_url": webhook_url.strip(),
    }
    store = load_device_store()
    store["devices"][did] = dev
    save_device_store(store)
    return {
        "ok": True,
        "registered": True,
        "device": {k: v for k, v in dev.items() if k != "token"},
        "has_token": bool(dev["token"]),
        "open_ports": probed.get("open_ports") or [],
        "message": f"'{dev['name']}' ({ip}, 유형: {detected}) 기기가 등록되었습니다.",
    }


def _find_registered_device(target: str) -> Optional[dict[str, Any]]:
    store = load_device_store()
    devs: dict[str, dict[str, Any]] = store.get("devices") or {}
    t = (target or "").strip().lower()
    if not t:
        return next(iter(devs.values()), None)
    for did, d in devs.items():
        if t in (did.lower(), str(d.get("host", "")).lower()) or t in str(d.get("name", "")).lower():
            return d
    return None


def _control_velodesk_pc(dev: dict[str, Any], command: str, payload: dict[str, Any]) -> dict[str, Any]:
    import httpx
    host = dev["host"]
    port = int(dev.get("port") or _AGENT_PORT)
    token = str(dev.get("token") or "")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-VeloDesk-Token"] = token
    r = httpx.post(
        f"http://{host}:{port}/rpc",
        headers=headers,
        json={"command": command, "payload": payload},
        timeout=15.0,
    )
    if r.status_code == 401:
        return {"ok": False, "error": f"{dev['name']}({host}) 인증 토큰이 일치하지 않습니다. `/device add {host} {dev['name']} <토큰>`으로 토큰을 등록해 주세요."}
    try:
        return r.json()
    except Exception:
        return {"ok": r.status_code == 200, "status": r.status_code, "text": r.text[:400]}


def _control_roku(dev: dict[str, Any], command: str, payload: dict[str, Any]) -> dict[str, Any]:
    import httpx
    base = f"http://{dev['host']}:{int(dev.get('port') or 8060)}"
    cmd = command.lower()
    if cmd in ("navigate", "keys", "key"):
        import tv_control
        seq = tv_control._parse_key_sequence(payload.get("keys") or payload.get("key") or payload.get("query") or "")
        sent = []
        for k in seq:
            rk = ROKU_KEYS.get(k)
            if rk:
                httpx.post(f"{base}/keypress/{rk}", timeout=3.0)
                sent.append(k)
                time.sleep(0.16)
        return {"ok": bool(sent), "device": dev["name"], "keys_sent": sent}
    if cmd == "type_text":
        txt = str(payload.get("text") or payload.get("query") or "")
        for ch in txt:
            httpx.post(f"{base}/keypress/Lit_{urllib.parse.quote(ch)}", timeout=2.0)
            time.sleep(0.06)
        if payload.get("submit", True):
            httpx.post(f"{base}/keypress/Enter", timeout=2.0)
        return {"ok": True, "device": dev["name"], "typed": txt}
    if cmd == "open_app":
        app = str(payload.get("app") or "").lower()
        app_ids = {"youtube": "837", "netflix": "12", "disney": "291097", "prime": "13", "appletv": "551012", "spotify": "22297"}
        aid = next((v for k, v in app_ids.items() if k in app), "")
        if aid:
            httpx.post(f"{base}/launch/{aid}", timeout=4.0)
            return {"ok": True, "device": dev["name"], "app": app, "app_id": aid}
        return {"ok": False, "error": f"Roku 앱 ID를 찾지 못했습니다: {app}"}
    rk = ROKU_KEYS.get(cmd)
    if rk:
        for _ in range(max(1, min(20, int(payload.get("count") or 1)))):
            httpx.post(f"{base}/keypress/{rk}", timeout=3.0)
            time.sleep(0.12)
        return {"ok": True, "device": dev["name"], "action": cmd}
    return {"ok": False, "error": f"지원하지 않는 Roku 명령: {cmd}"}


def _control_samsung(dev: dict[str, Any], command: str, payload: dict[str, Any]) -> dict[str, Any]:
    import asyncio
    import websockets
    import tv_control

    name_b64 = base64.b64encode(b"VeloDesk").decode()
    host = dev["host"]
    port = int(dev.get("port") or 8001)
    scheme = "wss" if port == 8002 else "ws"
    url = f"{scheme}://{host}:{port}/api/v2/channels/samsung.remote.control?name={name_b64}"
    if dev.get("token"):
        url += f"&token={urllib.parse.quote(str(dev['token']))}"

    seq = tv_control._parse_key_sequence(payload.get("keys") or command)
    if not seq and command in SAMSUNG_KEYS:
        seq = [command] * max(1, min(20, int(payload.get("count") or 1)))
    if not seq:
        return {"ok": False, "error": f"지원하지 않는 Samsung TV 명령: {command}"}

    async def _send() -> dict[str, Any]:
        import ssl
        ssl_ctx = ssl._create_unverified_context() if scheme == "wss" else None
        async with websockets.connect(url, ssl=ssl_ctx, open_timeout=5) as ws:
            try:
                hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=3))
                tok = str(((hello.get("data") or {}).get("token")) or "")
                if tok and tok != dev.get("token"):
                    store = load_device_store()
                    if dev["id"] in store["devices"]:
                        store["devices"][dev["id"]]["token"] = tok
                        save_device_store(store)
            except Exception:
                pass
            sent = []
            for k in seq:
                sk = SAMSUNG_KEYS.get(k)
                if not sk:
                    continue
                msg = {
                    "method": "ms.remote.control",
                    "params": {"Cmd": "Click", "DataOfCmd": sk, "Option": "false", "TypeOfRemote": "SendRemoteKey"},
                }
                await ws.send(json.dumps(msg))
                sent.append(k)
                await asyncio.sleep(0.18)
            return {"ok": bool(sent), "device": dev["name"], "keys_sent": sent}

    return asyncio.run(_send())


def _control_home_assistant(dev: dict[str, Any], command: str, payload: dict[str, Any]) -> dict[str, Any]:
    import httpx
    token = str(dev.get("token") or "")
    if not token:
        return {"ok": False, "error": "Home Assistant 장기 액세스 토큰이 필요합니다. `/device add <IP> 집 <토큰>`으로 등록해 주세요."}
    base = f"http://{dev['host']}:{int(dev.get('port') or 8123)}/api"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if command == "list":
        r = httpx.get(f"{base}/states", headers=headers, timeout=6.0)
        states = [{"entity_id": s["entity_id"], "state": s["state"], "name": (s.get("attributes") or {}).get("friendly_name", "")}
                  for s in r.json()[:30]]
        return {"ok": True, "count": len(states), "entities": states}
    domain = str(payload.get("domain") or "homeassistant")
    service = str(payload.get("service") or ("turn_on" if command in ("on", "power_on") else "turn_off" if command in ("off", "power_off") else command))
    entity_id = str(payload.get("entity_id") or payload.get("query") or "")
    body = {"entity_id": entity_id} if entity_id else dict(payload)
    r = httpx.post(f"{base}/services/{domain}/{service}", headers=headers, json=body, timeout=6.0)
    return {"ok": r.status_code in (200, 201), "status": r.status_code, "service": f"{domain}.{service}", "entity_id": entity_id}


def _control_adb(dev: dict[str, Any], command: str, payload: dict[str, Any]) -> dict[str, Any]:
    addr = f"{dev['host']}:{int(dev.get('port') or 5555)}"
    subprocess.run(["adb", "connect", addr], capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW)
    cmd = command.lower()
    if cmd in ("open_url", "play_youtube"):
        u = str(payload.get("url") or "")
        if not u and payload.get("query"):
            import tv_control
            vids = tv_control._search_youtube_compat(str(payload["query"]))
            u = vids[0]["url"] if vids else f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(str(payload['query']))}"
        p = subprocess.run(["adb", "-s", addr, "shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", u], capture_output=True, text=True, timeout=6, creationflags=CREATE_NO_WINDOW)
        return {"ok": p.returncode == 0, "device": dev["name"], "url": u}
    if cmd in ("navigate", "keys", "key"):
        import tv_control
        seq = tv_control._parse_key_sequence(payload.get("keys") or payload.get("query") or "")
        sent = []
        for k in seq:
            kc = ADB_KEYS.get(k)
            if kc is not None:
                subprocess.run(["adb", "-s", addr, "shell", "input", "keyevent", str(kc)], capture_output=True, timeout=4, creationflags=CREATE_NO_WINDOW)
                sent.append(k)
                time.sleep(0.15)
        return {"ok": bool(sent), "device": dev["name"], "keys_sent": sent}
    return {"ok": False, "error": f"지원하지 않는 ADB 명령: {cmd}"}


# ---------------- Opt-In Token-Protected VeloDesk Remote Agent Server ----------------

class _RemoteAgentManager:
    def __init__(self) -> None:
        self._server: Optional[http.server.ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._token: str = ""

    @property
    def is_running(self) -> bool:
        return self._server is not None

    def start(self, port: int = _AGENT_PORT) -> dict[str, Any]:
        if self._server is not None:
            return {"ok": True, "running": True, "host": get_lan_ip(), "port": port, "token": self._token}
        store = load_device_store()
        tok = str(store.get("host_token") or "").strip()
        if len(tok) < 16:
            tok = secrets.token_urlsafe(24)
            store["host_token"] = tok
            save_device_store(store)
        self._token = tok
        expected_tok = tok

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _send_json(self, code: int, obj: dict) -> None:
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/health":
                    self._send_json(200, {"ok": True, "service": "velodesk-remote-agent", "hostname": socket.gethostname()})
                    return
                self._send_json(404, {"ok": False, "error": "not found"})

            def do_POST(self):
                if self.path != "/rpc":
                    self._send_json(404, {"ok": False, "error": "not found"})
                    return
                auth = str(self.headers.get("X-VeloDesk-Token") or "").strip()
                if not auth:
                    bh = str(self.headers.get("Authorization") or "")
                    if bh.lower().startswith("bearer "):
                        auth = bh[7:].strip()
                if not hmac.compare_digest(auth, expected_tok):
                    try:
                        n = int(self.headers.get("Content-Length") or "0")
                        if n > 0:
                            self.rfile.read(min(n, 4096))
                    except Exception:
                        pass
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                    return
                try:
                    n = int(self.headers.get("Content-Length") or "0")
                    req = json.loads(self.rfile.read(min(n, 256_000)).decode("utf-8"))
                except Exception as e:
                    self._send_json(400, {"ok": False, "error": f"bad json: {e}"})
                    return
                cmd = str(req.get("command") or "").strip().lower()
                pl = req.get("payload") or {}
                res = _execute_local_whitelisted_rpc(cmd, pl)
                self._send_json(200 if res.get("ok") else 400, res)

        srv = http.server.ThreadingHTTPServer(("0.0.0.0", port), _Handler)
        srv.daemon_threads = True
        self._server = srv
        self._thread = threading.Thread(target=srv.serve_forever, name="velodesk-remote-agent", daemon=True)
        self._thread.start()
        return {
            "ok": True,
            "running": True,
            "host": get_lan_ip(),
            "port": port,
            "hostname": socket.gethostname(),
            "token": tok,
            "connect_command": f"/device add {get_lan_ip()} {socket.gethostname()} {tok}",
        }

    def stop(self) -> dict[str, Any]:
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
        return {"ok": True, "running": False}


def _execute_local_whitelisted_rpc(cmd: str, pl: dict[str, Any]) -> dict[str, Any]:
    """Execute ONLY safe whitelisted desktop actions on a remote VeloDesk PC (never arbitrary shell)."""
    import fast_actions

    if cmd == "launch":
        app = str(pl.get("app") or pl.get("query") or "").strip()
        ok, msg, _ = fast_actions.execute_fast_intent({"kind": "launch_app", "app": app, "display": app, "label": app})
        return {"ok": ok, "message": msg}
    if cmd == "open_url":
        url = str(pl.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        ok, msg, _ = fast_actions.execute_fast_intent({"kind": "open_url", "url": url, "use_mesh": False, "label": url})
        return {"ok": ok, "message": msg, "url": url}
    if cmd == "play_youtube":
        q = str(pl.get("query") or "").strip()
        ok, msg, _ = fast_actions.execute_fast_intent({"kind": "youtube_play", "query": q, "label": q})
        return {"ok": ok, "message": msg}
    if cmd in ("vol_up", "vol_down", "mute"):
        d = "up" if cmd == "vol_up" else ("down" if cmd == "vol_down" else "mute")
        ok, msg, _ = fast_actions.execute_fast_intent({"kind": "volume", "dir": d, "steps": int(pl.get("count") or 5), "label": d})
        return {"ok": ok, "message": msg}
    if cmd in ("play_pause", "next", "prev"):
        ok, msg, _ = fast_actions.execute_fast_intent({"kind": "media", "action": cmd, "label": cmd})
        return {"ok": ok, "message": msg}
    if cmd == "ocr":
        ok, msg, _ = fast_actions.execute_fast_intent({"kind": "ocr", "label": "ocr"})
        return {"ok": ok, "text": msg}
    if cmd == "script":
        script = str(pl.get("script") or pl.get("text") or "").strip()
        rc, out, err = fast_actions._run_opensky_quick(["do", script], timeout=20)
        return {"ok": rc == 0, "output": (out or err)[:1000]}
    return {"ok": False, "error": f"지원하지 않는 원격 PC 명령: {cmd}"}


_AGENT = _RemoteAgentManager()


# ---------------- Unified Public Execution Entrypoint ----------------

def execute_remote_device_action(
    action: str,
    target: str = "",
    host: str = "",
    name: str = "",
    kind: str = "auto",
    token: str = "",
    mac: str = "",
    command: str = "",
    payload: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    act = (action or "").strip().lower()
    pl = dict(payload or {})

    if act == "scan":
        devs = scan_lan_devices()
        saved = load_device_store().get("devices") or {}
        return {
            "ok": True,
            "lan_ip": get_lan_ip(),
            "discovered_count": len(devs),
            "discovered": devs,
            "registered": [{k: v for k, v in d.items() if k != "token"} for d in saved.values()],
        }

    if act == "list":
        saved = load_device_store().get("devices") or {}
        return {"ok": True, "devices": [{k: v for k, v in d.items() if k != "token"} for d in saved.values()]}

    if act == "probe":
        return probe_ip(host or target)

    if act == "add":
        return register_device(
            host=host or target,
            name=name,
            kind=kind,
            token=token,
            mac=mac,
            webhook_url=str(pl.get("webhook_url") or ""),
        )

    if act == "remove":
        store = load_device_store()
        dev = _find_registered_device(target or host)
        if not dev:
            return {"ok": False, "error": f"등록된 기기를 찾지 못했습니다: {target or host}"}
        store["devices"].pop(dev["id"], None)
        save_device_store(store)
        return {"ok": True, "removed": dev["name"]}

    if act == "host_start":
        return _AGENT.start()

    if act == "host_stop":
        return _AGENT.stop()

    if act == "wol":
        dev = _find_registered_device(target or host)
        use_mac = mac or (dev.get("mac") if dev else "")
        if not use_mac:
            return {"ok": False, "error": "깨울 기기의 MAC 주소가 등록되어 있지 않습니다."}
        return send_wake_on_lan(use_mac)

    if act == "control":
        dev = _find_registered_device(target or host)
        # Allow direct control by raw IP if user gave an unregistered IP like 192.168.1.50
        if not dev and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", (host or target).strip()):
            reg = register_device(host=host or target, name=name, kind=kind, token=token)
            if not reg.get("ok"):
                return reg
            if reg.get("status") == "pin_required":
                return reg
            dev = _find_registered_device(host or target)
        if not dev:
            return {"ok": False, "error": f"'{target or host}' 기기를 찾지 못했습니다. 먼저 `/device scan` 또는 `/device add <IP>`로 연결해 주세요."}

        dkind = dev["kind"]
        cmd = (command or str(pl.get("action") or "")).strip()
        if dkind in ("google_tv", "apple_tv"):
            import tv_control
            return tv_control.execute_tv_action(
                action=cmd or "status",
                target=dev["host"],
                app=str(pl.get("app") or ""),
                query=str(pl.get("query") or ""),
                keys=pl.get("keys"),
                text=str(pl.get("text") or ""),
                count=int(pl.get("count") or 1),
                url=str(pl.get("url") or ""),
            )
        if dkind == "velodesk_pc":
            return _control_velodesk_pc(dev, cmd, pl)
        if dkind == "roku_tv":
            return _control_roku(dev, cmd, pl)
        if dkind == "samsung_tv":
            return _control_samsung(dev, cmd, pl)
        if dkind == "home_assistant":
            return _control_home_assistant(dev, cmd, pl)
        if dkind == "android_adb":
            return _control_adb(dev, cmd, pl)
        if dkind == "webhook" and dev.get("webhook_url"):
            import httpx
            r = httpx.post(dev["webhook_url"], json={"command": cmd, "payload": pl}, timeout=6.0)
            return {"ok": r.status_code < 400, "status": r.status_code, "text": r.text[:300]}
        if dkind == "wol" and dev.get("mac"):
            return send_wake_on_lan(dev["mac"])
        return {"ok": False, "error": f"'{dev['name']}'({dkind}) 기기 제어 프로토콜이 설정되지 않았습니다."}

    return {"ok": False, "error": f"지원하지 않는 기기 작업: {act}"}


def handle_device_slash_command(arg_str: str) -> tuple[bool, str]:
    """Handle instant `/device ...` slash commands with 0ms LLM overhead."""
    raw = (arg_str or "").strip()
    if not raw or raw.lower() in ("scan", "스캔", "찾기"):
        res = execute_remote_device_action("scan")
        devs = res.get("discovered") or []
        regs = res.get("registered") or []
        lines = [f"🌐 내 LAN IP: `{res.get('lan_ip')}` · 제어 가능 기기 **{len(devs)}대** 발견 (등록됨 {len(regs)}대)"]
        for d in devs:
            ports = ",".join(str(p["port"]) for p in d.get("open_ports") or [])
            lines.append(f"• **{d['name']}** (`{d['host']}`) — `{d['kind']}`" + (f" [포트: {ports}]" if ports else ""))
        lines.append("\n다른 대역/원격 IP 추가: `/device add <IP> [이름] [토큰]` · 이 PC 원격 수신 열기: `/device host start`")
        return True, "\n".join(lines)

    parts = raw.split()
    sub = parts[0].lower()

    if sub in ("list", "목록"):
        res = execute_remote_device_action("list")
        devs = res.get("devices") or []
        if not devs:
            return True, "등록된 원격 기기가 없습니다. `/device scan` 또는 `/device add <IP>`로 추가해 보세요."
        lines = ["📡 등록된 원격 IP 기기:"]
        for d in devs:
            lines.append(f"• **{d['name']}** (`{d['host']}`) — `{d['kind']}`")
        return True, "\n".join(lines)

    if sub in ("host", "server", "호스트"):
        op = parts[1].lower() if len(parts) > 1 else "start"
        if op in ("stop", "끄기", "중지"):
            _AGENT.stop()
            return True, "원격 제어 수신 서버(포트 47835)를 중지했습니다."
        res = _AGENT.start()
        return True, (
            f"🔐 **VeloDesk 원격 수신 서버 시작됨** (`{res['host']}:{res['port']}`)\n"
            f"다른 PC의 VeloDesk에서 아래 한 줄을 입력하면 바로 연결됩니다:\n"
            f"`{res['connect_command']}`"
        )

    if sub in ("probe", "확인") and len(parts) >= 2:
        res = probe_ip(parts[1])
        ports = ", ".join(f"{p['port']}({p['label']})" for p in res.get("open_ports") or []) or "감지된 포트 없음"
        return True, f"🔍 `{res['host']}` → 유형: **{res['kind']}** · 이름: {res['name']} · 열린 포트: {ports}"

    if sub in ("add", "추가", "연결") and len(parts) >= 2:
        ip = parts[1]
        nm = parts[2] if len(parts) >= 3 else ""
        tok = parts[3] if len(parts) >= 4 else ""
        res = register_device(host=ip, name=nm, token=tok)
        return bool(res.get("ok")), str(res.get("message") or res.get("error") or res)

    if sub in ("remove", "삭제", "제거") and len(parts) >= 2:
        res = execute_remote_device_action("remove", target=parts[1])
        return bool(res.get("ok")), f"'{res.get('removed')}' 기기를 삭제했습니다." if res.get("ok") else str(res.get("error"))

    if sub == "wol" and len(parts) >= 2:
        res = execute_remote_device_action("wol", target=parts[1], mac=parts[1] if ":" in parts[1] or "-" in parts[1] else "")
        return bool(res.get("ok")), f"Wake-on-LAN 전원 패킷을 전송했습니다 ({res.get('mac')})." if res.get("ok") else str(res.get("error"))

    return False, "사용법: `/device scan` | `/device add <IP> [이름] [토큰]` | `/device probe <IP>` | `/device host start|stop` | `/device list` | `/device wol <이름/MAC>`"
