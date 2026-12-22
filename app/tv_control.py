"""VeloDesk Unified Smart TV Controller (Google TV / Android TV + Apple TV).

Zero-config LAN auto-discovery + one-time PIN pairing + instant voice/chat control:
  - Google TV / Android TV : `androidtvremote2` (Remote v2 + native IME text input + app deep-links)
  - Apple TV               : `pyatv` (Companion + AirPlay + keyboard + app launcher)

Capabilities:
  - Automatic mDNS LAN discovery (binds real LAN IPv4 NIC; immune to WSL/Hyper-V virtual adapters)
  - Persistent one-time PIN pairing (certs & credentials stored ONLY in user AppData)
  - Power On/Off, Volume Up/Down/Mute, Media Play/Pause/Rewind/Forward
  - App Launcher (YouTube, Netflix, Disney+, TVING, Coupang Play, Wavve, Watcha, Prime, Apple TV+, Spotify, Twitch)
  - Instant YouTube Search -> Direct Video Playback on TV
  - In-App / Global Search + Native IME text typing into any TV search box
  - Multi-step D-Pad Navigation ("오른쪽으로 3번, 아래로 1번 가서 틀어줘" -> right x3, down x1, ok)
"""
from __future__ import annotations

import asyncio
import json
import re
import socket
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional

import win_native

_DEVICES_FILE = win_native.data_dir() / "tv-devices.json"
_CERTS_DIR = win_native.data_dir() / "tv-certs"

# Normalized remote key aliases (English + Korean)
KEY_ALIASES: dict[str, str] = {
    "up": "up", "위": "up", "위로": "up", "상": "up",
    "down": "down", "아래": "down", "아래로": "down", "밑": "down", "하": "down",
    "left": "left", "왼쪽": "left", "왼쪽으로": "left", "좌": "left", "이전항목": "left",
    "right": "right", "오른쪽": "right", "오른쪽으로": "right", "우": "right", "다음항목": "right",
    "ok": "ok", "select": "ok", "enter": "ok", "center": "ok", "확인": "ok", "선택": "ok", "틀어": "ok", "클릭": "ok",
    "back": "back", "뒤로": "back", "뒤로가기": "back", "이전": "back", "이전으로": "back", "이전화면": "back", "취소": "back",
    "home": "home", "홈": "home", "홈으로": "home", "메인": "home",
    "menu": "menu", "메뉴": "menu", "설정": "menu",
    "search": "search", "검색": "search",
    "play": "play", "재생": "play",
    "pause": "pause", "일시정지": "pause", "멈춰": "pause", "정지": "pause",
    "play_pause": "play_pause", "재생정지": "play_pause",
    "stop": "stop", "중지": "stop",
    "rewind": "rewind", "뒤로감기": "rewind", "되감기": "rewind", "전": "rewind",
    "fast_forward": "fast_forward", "forward": "fast_forward", "ff": "fast_forward", "앞으로감기": "fast_forward", "빨리감기": "fast_forward", "후": "fast_forward",
    "next": "next", "다음": "next", "다음곡": "next", "다음영상": "next",
    "prev": "prev", "previous": "prev", "이전곡": "prev", "이전영상": "prev",
    "vol_up": "vol_up", "volume_up": "vol_up", "볼륨업": "vol_up", "소리올려": "vol_up", "크게": "vol_up",
    "vol_down": "vol_down", "volume_down": "vol_down", "볼륨다운": "vol_down", "소리내려": "vol_down", "작게": "vol_down",
    "mute": "mute", "음소거": "mute", "조용히": "mute",
    "power": "power", "전원": "power",
    "channel_up": "channel_up", "ch_up": "channel_up", "채널위": "channel_up",
    "channel_down": "channel_down", "ch_down": "channel_down", "채널아래": "channel_down",
}

# Android TV Remote v2 KeyCodes
ANDROID_KEYCODES: dict[str, str] = {
    "up": "DPAD_UP",
    "down": "DPAD_DOWN",
    "left": "DPAD_LEFT",
    "right": "DPAD_RIGHT",
    "ok": "DPAD_CENTER",
    "enter": "ENTER",
    "back": "BACK",
    "home": "HOME",
    "menu": "MENU",
    "search": "SEARCH",
    "play": "MEDIA_PLAY",
    "pause": "MEDIA_PAUSE",
    "play_pause": "MEDIA_PLAY_PAUSE",
    "stop": "MEDIA_STOP",
    "rewind": "MEDIA_REWIND",
    "fast_forward": "MEDIA_FAST_FORWARD",
    "next": "MEDIA_NEXT",
    "prev": "MEDIA_PREVIOUS",
    "vol_up": "VOLUME_UP",
    "vol_down": "VOLUME_DOWN",
    "mute": "MUTE",
    "power": "POWER",
    "channel_up": "CHANNEL_UP",
    "channel_down": "CHANNEL_DOWN",
}

# App catalog: canonical id -> (Android TV deep link / package, Apple TV bundle id, aliases)
APP_CATALOG: dict[str, dict[str, Any]] = {
    "youtube": {
        "name": "YouTube",
        "android_link": "https://www.youtube.com",
        "apple_id": "com.google.ios.youtube",
        "aliases": ["유튜브", "유투브", "yt", "youtube"],
    },
    "netflix": {
        "name": "Netflix",
        "android_link": "https://www.netflix.com/title",
        "apple_id": "com.netflix.Netflix",
        "aliases": ["넷플릭스", "넷플", "넷츨릭스", "netflix"],
    },
    "disney": {
        "name": "Disney+",
        "android_link": "https://www.disneyplus.com",
        "apple_id": "com.disney.disneyplus",
        "aliases": ["디즈니", "디즈니플러스", "disney", "disney+", "disneyplus"],
    },
    "tving": {
        "name": "TVING",
        "android_link": "net.cj.cjhv.gs.tving",
        "apple_id": "net.cj.cjhv.gs.tving",
        "aliases": ["티빙", "tving"],
    },
    "coupang": {
        "name": "Coupang Play",
        "android_link": "com.coupang.mobile.play",
        "apple_id": "com.coupang.coupangplay",
        "aliases": ["쿠팡플레이", "쿠팡", "coupang", "coupangplay"],
    },
    "wavve": {
        "name": "Wavve",
        "android_link": "kr.co.captv.pooqV2",
        "apple_id": "kr.co.captv.pooqV2",
        "aliases": ["웨이브", "wavve"],
    },
    "watcha": {
        "name": "Watcha",
        "android_link": "com.frograms.wplay",
        "apple_id": "com.frograms.wplay",
        "aliases": ["왓챠", "watcha"],
    },
    "prime": {
        "name": "Prime Video",
        "android_link": "https://app.primevideo.com",
        "apple_id": "com.amazon.aiv.AIVApp",
        "aliases": ["프라임비디오", "아마존프라임", "prime", "primevideo"],
    },
    "appletv": {
        "name": "Apple TV",
        "android_link": "https://tv.apple.com",
        "apple_id": "com.apple.TVWatchList",
        "aliases": ["애플티비", "애플tv", "appletv", "apple tv"],
    },
    "spotify": {
        "name": "Spotify",
        "android_link": "https://open.spotify.com",
        "apple_id": "com.spotify.client",
        "aliases": ["스포티파이", "spotify"],
    },
    "twitch": {
        "name": "Twitch",
        "android_link": "tv.twitch.android.app",
        "apple_id": "tv.twitch",
        "aliases": ["트위치", "twitch"],
    },
}


def _resolve_app(app_name: str) -> tuple[str, dict[str, Any]]:
    raw = (app_name or "").strip()
    low = raw.lower().replace(" ", "")
    for cid, spec in APP_CATALOG.items():
        if low == cid or any(low == a.replace(" ", "").lower() for a in spec["aliases"]):
            return cid, spec
    for cid, spec in APP_CATALOG.items():
        if any(a.replace(" ", "").lower() in low for a in spec["aliases"]):
            return cid, spec
    return raw, {"name": raw, "android_link": raw, "apple_id": raw, "aliases": []}


def _get_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "0.0.0.0"


def load_tv_store() -> dict[str, Any]:
    if _DEVICES_FILE.exists():
        try:
            data = json.loads(_DEVICES_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("devices", {})
                data.setdefault("default_id", "")
                return data
        except Exception:
            pass
    return {"devices": {}, "default_id": ""}


def save_tv_store(store: dict[str, Any]) -> None:
    _DEVICES_FILE.parent.mkdir(parents=True, exist_ok=True)
    _DEVICES_FILE.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")


def _android_cert_paths() -> tuple[str, str]:
    _CERTS_DIR.mkdir(parents=True, exist_ok=True)
    return str(_CERTS_DIR / "androidtv_cert.pem"), str(_CERTS_DIR / "androidtv_key.pem")


def _parse_key_sequence(keys: Any) -> list[str]:
    """Normalize flexible key inputs into a flat list of canonical key names.
    Accepts:
      - ['right', 'right', 'down', 'ok']
      - [{'key': 'right', 'count': 3}, {'key': 'ok'}]
      - 'right 3, down 2, ok' or '오른쪽 3번 아래 1번 확인'
    """
    out: list[str] = []
    if isinstance(keys, str):
        tokens = re.split(r"[,;\n>→]+", keys.strip())
        for tok in tokens:
            tok = tok.strip()
            if not tok:
                continue
            # Support "right 3" or "오른쪽 3번" or "right x3"
            m = re.match(r"^([A-Za-z가-힣_]+)\s*(?:x|\*)?\s*(\d+)\s*번?$", tok, re.I)
            if m:
                k = KEY_ALIASES.get(m.group(1).lower(), m.group(1).lower())
                cnt = max(1, min(20, int(m.group(2))))
                out.extend([k] * cnt)
            else:
                for sub in tok.split():
                    k = KEY_ALIASES.get(sub.lower(), "")
                    if k:
                        out.append(k)
        return out
    if isinstance(keys, list):
        for item in keys:
            if isinstance(item, str):
                out.extend(_parse_key_sequence(item))
            elif isinstance(item, dict):
                raw_k = str(item.get("key") or item.get("dir") or item.get("action") or "").strip().lower()
                k = KEY_ALIASES.get(raw_k, raw_k)
                cnt = max(1, min(20, int(item.get("count") or item.get("repeat") or 1)))
                if k:
                    out.extend([k] * cnt)
    return out


class _TVRuntime:
    """Persistent background asyncio loop keeping Google TV & Apple TV sessions warm."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="velodesk-tv-loop", daemon=True)
        self._thread.start()
        self._android_clients: dict[str, Any] = {}  # host -> AndroidTVRemote
        self._apple_clients: dict[str, Any] = {}    # id -> pyatv.interface.AppleTV
        self._pending_android_pair: dict[str, Any] = {}  # host -> AndroidTVRemote
        self._pending_apple_pair: dict[str, Any] = {}    # host -> (pairing_obj, conf, dev_meta)

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def run(self, coro, timeout: float = 20.0) -> Any:
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=timeout)

    # ---------------- Discovery ----------------

    async def async_discover(self, timeout: float = 2.6) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        lan_ip = _get_lan_ip()

        # 1. mDNS scan via zeroconf bound strictly to real LAN NIC
        try:
            from zeroconf import ServiceBrowser, ServiceListener, Zeroconf

            class _Listener(ServiceListener):
                def add_service(self, zc: Zeroconf, stype: str, name: str) -> None:
                    try:
                        info = zc.get_service_info(stype, name, timeout=900)
                        if not info:
                            return
                        addrs = info.parsed_addresses()
                        ipv4 = next((a for a in addrs if "." in a and not a.startswith("127.")), "")
                        if not ipv4:
                            return
                        friendly = name.split(".")[0]
                        props = {}
                        for k, v in (info.properties or {}).items():
                            try:
                                kk = k.decode("utf-8", errors="ignore") if isinstance(k, bytes) else str(k)
                                vv = v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else str(v)
                                props[kk] = vv
                            except Exception:
                                pass
                        if "_androidtvremote2." in stype:
                            did = f"gtv:{ipv4}"
                            found[did] = {
                                "id": did,
                                "kind": "google_tv",
                                "name": props.get("fn") or friendly,
                                "host": ipv4,
                                "port": int(info.port or 6466),
                                "mac": props.get("bt", ""),
                                "service": stype,
                            }
                        elif "_googlecast." in stype:
                            did = f"gtv:{ipv4}"
                            if did in found:
                                if props.get("fn"):
                                    found[did]["name"] = props["fn"]
                                if props.get("md"):
                                    found[did]["model"] = props["md"]
                            else:
                                found[did] = {
                                    "id": did,
                                    "kind": "google_tv",
                                    "name": props.get("fn") or friendly,
                                    "model": props.get("md", ""),
                                    "host": ipv4,
                                    "port": 6466,
                                    "service": stype,
                                }
                        elif "_companion-link." in stype or "_airplay." in stype:
                            model = props.get("model", "")
                            # Filter to Apple TV / tvOS devices (ignore random Macs/iPhones unless AppleTV)
                            if "appletv" in model.lower() or "apple tv" in friendly.lower() or "_airplay." in stype:
                                if model and not any(t in model.lower() for t in ("appletv", "tv")):
                                    return
                                did = f"atv:{ipv4}"
                                found[did] = {
                                    "id": did,
                                    "kind": "apple_tv",
                                    "name": friendly,
                                    "model": model,
                                    "host": ipv4,
                                    "port": int(info.port or 0),
                                    "service": stype,
                                }
                    except Exception:
                        pass

                def remove_service(self, zc, stype, name):
                    pass

                def update_service(self, zc, stype, name):
                    pass

            def _scan_blocking() -> None:
                ifaces = [lan_ip] if lan_ip and lan_ip != "0.0.0.0" else None
                zc = Zeroconf(interfaces=ifaces)
                try:
                    listener = _Listener()
                    ServiceBrowser(
                        zc,
                        [
                            "_androidtvremote2._tcp.local.",
                            "_googlecast._tcp.local.",
                            "_companion-link._tcp.local.",
                            "_airplay._tcp.local.",
                        ],
                        listener,
                    )
                    time.sleep(max(1.2, min(5.0, timeout)))
                finally:
                    zc.close()

            await asyncio.to_thread(_scan_blocking)
        except Exception:
            pass

        # 2. pyatv scan for Apple TVs (captures identifiers & Companion/AirPlay services)
        try:
            import pyatv

            atvs = await pyatv.scan(self._loop, timeout=int(max(2, round(timeout))))
            for conf in atvs:
                host = str(conf.address)
                did = f"atv:{host}"
                found[did] = {
                    "id": did,
                    "kind": "apple_tv",
                    "name": conf.name,
                    "model": str(getattr(conf.device_info, "model_str", "") or getattr(conf.device_info, "model", "")),
                    "host": host,
                    "identifier": str(conf.identifier or ""),
                    "protocols": [s.protocol.name for s in conf.services],
                }
        except Exception:
            pass

        # Merge saved pairing status into discovered list
        store = load_tv_store()
        saved = store.get("devices") or {}
        for did, dev in found.items():
            prev = saved.get(did) or {}
            dev["paired"] = bool(prev.get("paired"))
            if prev.get("credentials"):
                dev["has_credentials"] = True
            # Persist discovered metadata without clobbering pairing info
            merged = dict(prev)
            merged.update({k: v for k, v in dev.items() if k != "has_credentials"})
            saved[did] = merged
        store["devices"] = saved
        if not store.get("default_id") and found:
            store["default_id"] = next(iter(found.keys()))
        save_tv_store(store)
        return list(found.values())

    def _pick_device(self, target: str = "") -> Optional[dict[str, Any]]:
        store = load_tv_store()
        devices: dict[str, dict[str, Any]] = store.get("devices") or {}
        if not devices:
            return None
        t = (target or "").strip().lower()
        if t:
            for did, dev in devices.items():
                if (
                    t == did.lower()
                    or t == str(dev.get("host", "")).lower()
                    or t in str(dev.get("name", "")).lower()
                    or (t in ("google", "구글", "구글티비", "안드로이드", "android") and dev.get("kind") == "google_tv")
                    or (t in ("apple", "애플", "애플티비") and dev.get("kind") == "apple_tv")
                ):
                    return dev
        def_id = store.get("default_id", "")
        if def_id and def_id in devices:
            return devices[def_id]
        # Prefer paired device first
        paired = [d for d in devices.values() if d.get("paired")]
        return paired[0] if paired else next(iter(devices.values()))

    # ---------------- Explicit IP Registration (Cross-Subnet / VPN) ----------------

    async def async_add_by_ip(self, host: str, kind: str = "auto", name: str = "") -> dict[str, Any]:
        """Register a Google TV or Apple TV by explicit IP (works across subnets/VLANs/VPNs where mDNS fails)."""
        ip = host.strip()
        detected = (kind or "auto").strip().lower()

        def _tcp_open(h: str, p: int, to: float = 0.55) -> bool:
            try:
                with socket.create_connection((h, p), timeout=to):
                    return True
            except Exception:
                return False

        if detected in ("auto", ""):
            if await asyncio.to_thread(_tcp_open, ip, 6466) or await asyncio.to_thread(_tcp_open, ip, 6467):
                detected = "google_tv"
            else:
                try:
                    import pyatv
                    atvs = await pyatv.scan(self._loop, hosts=[ip], timeout=3)
                    if atvs:
                        detected = "apple_tv"
                        if not name:
                            name = atvs[0].name
                except Exception:
                    pass
            if detected in ("auto", ""):
                return {
                    "ok": False,
                    "host": ip,
                    "error": f"{ip}에서 Google TV(6466/6467) 또는 Apple TV 서비스를 감지하지 못했습니다. TV 전원과 IP를 확인하거나 kind='google_tv'/'apple_tv'를 지정해 주세요.",
                }

        if detected in ("google", "android", "android_tv", "google_tv"):
            did = f"gtv:{ip}"
            dev = {
                "id": did,
                "kind": "google_tv",
                "name": name or f"Google TV ({ip})",
                "host": ip,
                "port": 6466,
                "paired": False,
            }
        elif detected in ("apple", "atv", "apple_tv"):
            did = f"atv:{ip}"
            dev = {
                "id": did,
                "kind": "apple_tv",
                "name": name or f"Apple TV ({ip})",
                "host": ip,
                "paired": False,
            }
        else:
            return {"ok": False, "error": f"지원하지 않는 TV 종류: {detected}"}

        store = load_tv_store()
        prev = (store.get("devices") or {}).get(did) or {}
        if prev.get("paired"):
            dev["paired"] = True
            if prev.get("credentials"):
                dev["credentials"] = prev["credentials"]
        store.setdefault("devices", {})[did] = dev
        store["default_id"] = did
        save_tv_store(store)
        if not dev["paired"]:
            pair_res = await self.async_pair_start(target=did)
            pair_res["added"] = True
            return pair_res
        return {"ok": True, "added": True, "device": dev, "message": f"{dev['name']} ({ip})가 등록되었습니다."}

    # ---------------- Pairing ----------------

    async def async_pair_start(self, target: str = "") -> dict[str, Any]:
        dev = self._pick_device(target)
        if not dev:
            discovered = await self.async_discover(timeout=2.6)
            if not discovered:
                return {"ok": False, "error": "같은 네트워크에서 Google TV 또는 Apple TV를 찾지 못했습니다. TV 전원과 같은 와이파이 연결을 확인해 주세요."}
            dev = self._pick_device(target) or discovered[0]

        host = str(dev["host"])
        kind = dev["kind"]

        if kind == "google_tv":
            from androidtvremote2 import AndroidTVRemote

            cert, key = _android_cert_paths()
            remote = AndroidTVRemote(
                client_name="VeloDesk",
                certfile=cert,
                keyfile=key,
                host=host,
                enable_ime=True,
            )
            await remote.async_generate_cert_if_missing()
            try:
                name, mac = await remote.async_get_name_and_mac()
                if name:
                    dev["name"] = name
                if mac:
                    dev["mac"] = mac
            except Exception:
                pass
            await remote.async_start_pairing()
            self._pending_android_pair[host] = (remote, dev)
            return {
                "ok": True,
                "status": "pin_required",
                "kind": "google_tv",
                "device": dev["name"],
                "host": host,
                "message": f"Google TV({dev['name']}, {host}) 화면에 표시된 6자리 코드를 알려주시면 연결을 완료할게요.",
            }

        if kind == "apple_tv":
            import pyatv
            from pyatv.const import Protocol

            atvs = await pyatv.scan(self._loop, hosts=[host], timeout=4)
            if not atvs:
                return {"ok": False, "error": f"Apple TV({host})에 접근할 수 없습니다."}
            conf = atvs[0]
            proto = Protocol.Companion if conf.get_service(Protocol.Companion) else Protocol.AirPlay
            pairing = await pyatv.pair(conf, proto, self._loop)
            await pairing.begin()
            self._pending_apple_pair[host] = (pairing, conf, proto, dev)
            return {
                "ok": True,
                "status": "pin_required",
                "kind": "apple_tv",
                "device": dev["name"],
                "host": host,
                "protocol": proto.name,
                "message": f"Apple TV({dev['name']}, {host}) 화면에 표시된 4자리 PIN 숫자를 알려주시면 연결을 완료할게요.",
            }

        return {"ok": False, "error": f"지원하지 않는 TV 유형: {kind}"}

    async def async_pair_finish(self, pin: str, target: str = "") -> dict[str, Any]:
        code = re.sub(r"\s+", "", (pin or "").strip()).upper()
        if not code:
            return {"ok": False, "error": "TV 화면에 표시된 페어링 코드가 비어 있습니다."}

        # 1. Check pending Google TV pairing
        if self._pending_android_pair:
            host = next(iter(self._pending_android_pair.keys()))
            if target:
                for h, (_r, d) in self._pending_android_pair.items():
                    if target.lower() in h.lower() or target.lower() in str(d.get("name", "")).lower():
                        host = h
                        break
            remote, dev = self._pending_android_pair.pop(host)
            try:
                await remote.async_finish_pairing(code)
                await remote.async_connect()
                remote.keep_reconnecting()
                self._android_clients[host] = remote
                store = load_tv_store()
                did = dev["id"]
                dev["paired"] = True
                store["devices"][did] = dev
                store["default_id"] = did
                save_tv_store(store)
                return {
                    "ok": True,
                    "paired": True,
                    "kind": "google_tv",
                    "device": dev["name"],
                    "host": host,
                    "is_on": remote.is_on,
                    "current_app": remote.current_app,
                    "message": f"Google TV({dev['name']}) 페어링과 연결이 완료됐어요! 이제 음성으로 유튜브·넷플릭스·검색·방향 이동까지 바로 조작할 수 있습니다.",
                }
            except Exception as e:
                return {"ok": False, "error": f"Google TV 페어링 실패: {e}. 다시 '티비 페어링'을 요청해 새 코드를 받아주세요."}

        # 2. Check pending Apple TV pairing
        if self._pending_apple_pair:
            host = next(iter(self._pending_apple_pair.keys()))
            pairing, conf, proto, dev = self._pending_apple_pair.pop(host)
            try:
                pairing.pin(code)
                await pairing.finish()
                if not pairing.has_paired:
                    await pairing.close()
                    return {"ok": False, "error": "Apple TV PIN이 일치하지 않았습니다."}
                creds = pairing.service.credentials
                await pairing.close()
                store = load_tv_store()
                did = dev["id"]
                dev["paired"] = True
                dev.setdefault("credentials", {})[proto.name] = creds
                store["devices"][did] = dev
                store["default_id"] = did
                save_tv_store(store)
                return {
                    "ok": True,
                    "paired": True,
                    "kind": "apple_tv",
                    "device": dev["name"],
                    "host": host,
                    "message": f"Apple TV({dev['name']}) 페어링이 완료됐어요!",
                }
            except Exception as e:
                try:
                    await pairing.close()
                except Exception:
                    pass
                return {"ok": False, "error": f"Apple TV 페어링 실패: {e}"}

        return {"ok": False, "error": "진행 중인 TV 페어링 세션이 없습니다. 먼저 '티비 연결해줘' 또는 '티비 페어링'을 실행해 주세요."}

    # ---------------- Live Connection Helpers ----------------

    async def _ensure_android(self, dev: dict[str, Any]):
        host = str(dev["host"])
        client = self._android_clients.get(host)
        if client is not None:
            return client
        from androidtvremote2 import AndroidTVRemote, InvalidAuth

        cert, key = _android_cert_paths()
        if not Path(cert).exists() or not Path(key).exists():
            raise InvalidAuth("Not paired yet")
        remote = AndroidTVRemote(
            client_name="VeloDesk",
            certfile=cert,
            keyfile=key,
            host=host,
            enable_ime=True,
        )
        await remote.async_connect()
        remote.keep_reconnecting()
        self._android_clients[host] = remote
        return remote

    async def _ensure_apple(self, dev: dict[str, Any]):
        did = str(dev["id"])
        client = self._apple_clients.get(did)
        if client is not None:
            return client
        import pyatv
        from pyatv.const import Protocol

        host = str(dev["host"])
        atvs = await pyatv.scan(self._loop, hosts=[host], timeout=4)
        if not atvs:
            raise RuntimeError(f"Apple TV({host}) not reachable")
        conf = atvs[0]
        creds = dev.get("credentials") or {}
        for pname, cred in creds.items():
            proto = getattr(Protocol, pname, None)
            if proto and cred:
                conf.set_credentials(proto, cred)
        atv = await pyatv.connect(conf, self._loop)
        self._apple_clients[did] = atv
        return atv

    # ---------------- Control Execution ----------------

    async def async_control(
        self,
        action: str,
        target: str = "",
        app: str = "",
        query: str = "",
        keys: Any = None,
        text: str = "",
        submit: bool = True,
        count: int = 1,
        url: str = "",
    ) -> dict[str, Any]:
        act = (action or "").strip().lower()

        if act == "scan":
            devs = await self.async_discover(timeout=2.6)
            return {
                "ok": True,
                "count": len(devs),
                "devices": devs,
                "note": "페어링되지 않은 TV는 action='pair_start'로 1회 연결할 수 있습니다.",
            }

        if act == "status":
            store = load_tv_store()
            devs = list((store.get("devices") or {}).values())
            if not devs:
                devs = await self.async_discover(timeout=2.2)
            return {"ok": True, "default_id": store.get("default_id", ""), "devices": devs}

        if act == "pair_start":
            return await self.async_pair_start(target=target)

        if act == "pair_finish":
            return await self.async_pair_finish(pin=query or text, target=target)

        if act == "add_ip":
            host = (target or query or text).strip()
            if not host:
                return {"ok": False, "error": "추가할 TV의 IP 주소를 입력해 주세요. (예: 192.168.1.50)"}
            return await self.async_add_by_ip(host=host, kind=app or "auto", name=text if target else "")

        # All remaining actions require a target TV (auto-discover if store is empty)
        dev = self._pick_device(target)
        if not dev:
            discovered = await self.async_discover(timeout=2.4)
            if not discovered:
                return {"ok": False, "error": "같은 네트워크에서 TV를 찾지 못했습니다."}
            dev = self._pick_device(target) or discovered[0]

        kind = dev["kind"]
        if not dev.get("paired"):
            # Automatically trigger PIN pairing on TV screen so the user can just read out the code!
            pair_res = await self.async_pair_start(target=dev["id"])
            pair_res["needs_pairing"] = True
            return pair_res

        try:
            if kind == "google_tv":
                return await self._control_android(dev, act, app=app, query=query, keys=keys, text=text, submit=submit, count=count, url=url)
            if kind == "apple_tv":
                return await self._control_apple(dev, act, app=app, query=query, keys=keys, text=text, submit=submit, count=count, url=url)
            return {"ok": False, "error": f"Unknown TV kind: {kind}"}
        except Exception as e:
            ename = type(e).__name__
            if "InvalidAuth" in ename or "Authentication" in ename:
                # Stale cert/credentials -> auto-trigger fresh pairing
                dev["paired"] = False
                store = load_tv_store()
                store["devices"][dev["id"]] = dev
                save_tv_store(store)
                self._android_clients.pop(str(dev["host"]), None)
                pair_res = await self.async_pair_start(target=dev["id"])
                pair_res["needs_pairing"] = True
                return pair_res
            # Drop cached broken socket so next call reconnects cleanly
            self._android_clients.pop(str(dev["host"]), None)
            self._apple_clients.pop(str(dev["id"]), None)
            return {"ok": False, "device": dev["name"], "error": f"{ename}: {e}"}

    async def _control_android(
        self,
        dev: dict[str, Any],
        act: str,
        app: str = "",
        query: str = "",
        keys: Any = None,
        text: str = "",
        submit: bool = True,
        count: int = 1,
        url: str = "",
    ) -> dict[str, Any]:
        remote = await self._ensure_android(dev)
        name = dev["name"]

        if act in ("power_on", "on"):
            if not remote.is_on:
                remote.send_key_command("POWER")
                await asyncio.sleep(0.5)
            return {"ok": True, "device": name, "action": "power_on", "is_on": True}

        if act in ("power_off", "off"):
            if remote.is_on is not False:
                remote.send_key_command("POWER")
                await asyncio.sleep(0.3)
            return {"ok": True, "device": name, "action": "power_off", "is_on": False}

        if act in ("power", "power_toggle"):
            remote.send_key_command("POWER")
            await asyncio.sleep(0.3)
            return {"ok": True, "device": name, "action": "power_toggle", "is_on": remote.is_on}

        if act == "open_app":
            if not remote.is_on:
                remote.send_key_command("POWER")
                await asyncio.sleep(0.9)
            cid, spec = _resolve_app(app)
            if cid == "home":
                remote.send_key_command("HOME")
                return {"ok": True, "device": name, "app": "Home"}
            link = url or spec["android_link"]
            remote.send_launch_app_command(link)
            await asyncio.sleep(0.4)
            return {"ok": True, "device": name, "app": spec["name"], "link": link}

        if act == "play_youtube":
            if not remote.is_on:
                remote.send_key_command("POWER")
                await asyncio.sleep(0.9)
            q = (query or "").strip()
            watch_url = url.strip()
            chosen_title = q
            if not watch_url and q:
                # Search real YouTube videos using VeloDesk's fast YouTube searcher
                vids = _search_youtube_compat(q)
                if vids:
                    watch_url = vids[0]["url"]
                    chosen_title = vids[0].get("title") or q
            if not watch_url:
                watch_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}"
            remote.send_launch_app_command(watch_url)
            await asyncio.sleep(0.45)
            return {
                "ok": True,
                "device": name,
                "action": "play_youtube",
                "title": chosen_title,
                "url": watch_url,
            }

        if act == "search":
            if not remote.is_on:
                remote.send_key_command("POWER")
                await asyncio.sleep(0.9)
            q = (query or text or "").strip()
            if not q:
                remote.send_key_command("SEARCH")
                return {"ok": True, "device": name, "action": "open_search"}
            cid, spec = _resolve_app(app) if app else ("", {})
            if cid == "youtube":
                s_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}"
                remote.send_launch_app_command(s_url)
                await asyncio.sleep(0.45)
                return {"ok": True, "device": name, "app": "YouTube", "query": q, "url": s_url}
            if cid == "netflix":
                s_url = f"https://www.netflix.com/search?q={urllib.parse.quote_plus(q)}"
                remote.send_launch_app_command(s_url)
                await asyncio.sleep(0.45)
                return {"ok": True, "device": name, "app": "Netflix", "query": q, "url": s_url}
            # Current app or Global Google TV search via SEARCH key + native IME text input
            if app and cid not in ("current", "global", "tv"):
                remote.send_launch_app_command(spec["android_link"])
                await asyncio.sleep(1.2)
            if cid in ("", "global", "tv"):
                remote.send_key_command("SEARCH")
                await asyncio.sleep(0.6)
            remote.send_text(q)
            await asyncio.sleep(0.25)
            if submit:
                remote.send_key_command("ENTER")
            return {"ok": True, "device": name, "action": "search", "app": spec.get("name") or "current", "query": q}

        if act == "type_text":
            t = (text or query or "").strip()
            if not t:
                return {"ok": False, "error": "입력할 텍스트가 비어 있습니다."}
            remote.send_text(t)
            await asyncio.sleep(0.2)
            if submit:
                remote.send_key_command("ENTER")
            return {"ok": True, "device": name, "action": "type_text", "text": t, "submitted": submit}

        if act in ("navigate", "keys", "key"):
            seq = _parse_key_sequence(keys if keys is not None else query)
            if not seq and act == "key" and text:
                seq = _parse_key_sequence(text)
            if not seq:
                return {"ok": False, "error": "전송할 리모컨 키가 없습니다. (예: right 3, down 1, ok)"}
            if count > 1 and len(seq) == 1:
                seq = seq * max(1, min(20, int(count)))
            sent: list[str] = []
            for k in seq:
                kc = ANDROID_KEYCODES.get(k)
                if not kc:
                    continue
                remote.send_key_command(kc)
                sent.append(k)
                await asyncio.sleep(0.32 if k in ("ok", "home", "back", "search") else 0.165)
            return {"ok": True, "device": name, "action": "navigate", "keys_sent": sent, "current_app": remote.current_app}

        # Direct single-key shorthand (e.g. action="vol_up", "mute", "pause", "back", "home", "right")
        norm = KEY_ALIASES.get(act)
        if norm and norm in ANDROID_KEYCODES:
            n = max(1, min(20, int(count or 1)))
            kc = ANDROID_KEYCODES[norm]
            for _ in range(n):
                remote.send_key_command(kc)
                await asyncio.sleep(0.14)
            return {"ok": True, "device": name, "action": norm, "count": n}

        return {"ok": False, "error": f"지원하지 않는 TV 명령: {act}"}

    async def _control_apple(
        self,
        dev: dict[str, Any],
        act: str,
        app: str = "",
        query: str = "",
        keys: Any = None,
        text: str = "",
        submit: bool = True,
        count: int = 1,
        url: str = "",
    ) -> dict[str, Any]:
        atv = await self._ensure_apple(dev)
        name = dev["name"]

        if act in ("power_on", "on"):
            await atv.power.turn_on()
            return {"ok": True, "device": name, "action": "power_on"}

        if act in ("power_off", "off"):
            await atv.power.turn_off()
            return {"ok": True, "device": name, "action": "power_off"}

        if act == "open_app":
            cid, spec = _resolve_app(app)
            if cid == "home":
                await atv.remote_control.home()
                return {"ok": True, "device": name, "app": "Home"}
            await atv.apps.launch_app(spec["apple_id"])
            return {"ok": True, "device": name, "app": spec["name"]}

        if act == "play_youtube":
            q = (query or "").strip()
            await atv.apps.launch_app(APP_CATALOG["youtube"]["apple_id"])
            if q:
                await asyncio.sleep(1.4)
                try:
                    await atv.keyboard.text_set(q)
                    await asyncio.sleep(0.25)
                    await atv.remote_control.select()
                except Exception:
                    pass
            return {"ok": True, "device": name, "action": "play_youtube", "query": q}

        if act == "search":
            q = (query or text or "").strip()
            if app:
                cid, spec = _resolve_app(app)
                if cid and cid not in ("current", "global", "tv"):
                    await atv.apps.launch_app(spec["apple_id"])
                    await asyncio.sleep(1.2)
            if q:
                await atv.keyboard.text_set(q)
                if submit:
                    await asyncio.sleep(0.25)
                    await atv.remote_control.select()
            return {"ok": True, "device": name, "action": "search", "query": q}

        if act == "type_text":
            t = (text or query or "").strip()
            await atv.keyboard.text_set(t)
            if submit:
                await asyncio.sleep(0.2)
                await atv.remote_control.select()
            return {"ok": True, "device": name, "action": "type_text", "text": t}

        async def _send_atv_key(k: str) -> bool:
            rc = atv.remote_control
            mapping = {
                "up": rc.up,
                "down": rc.down,
                "left": rc.left,
                "right": rc.right,
                "ok": rc.select,
                "enter": rc.select,
                "back": rc.menu,
                "menu": rc.menu,
                "home": rc.home,
                "play": rc.play,
                "pause": rc.pause,
                "play_pause": rc.play_pause,
                "stop": rc.stop,
                "next": rc.next,
                "prev": rc.previous,
                "rewind": rc.skip_backward,
                "fast_forward": rc.skip_forward,
                "vol_up": atv.audio.volume_up,
                "vol_down": atv.audio.volume_down,
            }
            fn = mapping.get(k)
            if not fn:
                return False
            await fn()
            return True

        if act in ("navigate", "keys", "key"):
            seq = _parse_key_sequence(keys if keys is not None else query)
            if count > 1 and len(seq) == 1:
                seq = seq * max(1, min(20, int(count)))
            sent: list[str] = []
            for k in seq:
                if await _send_atv_key(k):
                    sent.append(k)
                    await asyncio.sleep(0.28 if k in ("ok", "home", "back") else 0.16)
            return {"ok": True, "device": name, "action": "navigate", "keys_sent": sent}

        norm = KEY_ALIASES.get(act)
        if norm:
            n = max(1, min(20, int(count or 1)))
            for _ in range(n):
                await _send_atv_key(norm)
                await asyncio.sleep(0.15)
            return {"ok": True, "device": name, "action": norm, "count": n}

        return {"ok": False, "error": f"지원하지 않는 Apple TV 명령: {act}"}


def _search_youtube_compat(query: str) -> list[dict[str, Any]]:
    for mod_name in ("skydive_engine", "velodesk_engine"):
        try:
            mod = __import__(mod_name)
            fn = getattr(mod, "search_youtube", None)
            if callable(fn):
                vids = fn(query=query, recent="any", lang="ko" if re.search(r"[가-힣]", query) else "en", limit=5)
                if vids:
                    return vids
        except Exception:
            continue
    return []


_RUNTIME: Optional[_TVRuntime] = None
_RT_LOCK = threading.Lock()


def _rt() -> _TVRuntime:
    global _RUNTIME
    with _RT_LOCK:
        if _RUNTIME is None:
            _RUNTIME = _TVRuntime()
        return _RUNTIME


# ---------------- Public Synchronous API ----------------

def get_live_tv_snapshot() -> list[dict[str, Any]]:
    """Non-blocking 0 ms snapshot of currently connected Smart TVs (power + foreground app in RAM)."""
    if _RUNTIME is None:
        return []
    out: list[dict[str, Any]] = []
    store = load_tv_store()
    devs_by_host = {str(d.get("host") or ""): d for d in (store.get("devices") or {}).values()}
    for host, client in list(_RUNTIME._android_clients.items()):
        meta = devs_by_host.get(host) or {}
        try:
            out.append({
                "host": host,
                "name": str(meta.get("name") or f"Google TV ({host})"),
                "kind": "google_tv",
                "is_on": getattr(client, "is_on", None),
                "current_app": str(getattr(client, "current_app", "") or ""),
            })
        except Exception:
            pass
    return out


def discover_tvs(timeout: float = 2.6) -> list[dict[str, Any]]:
    return _rt().run(_rt().async_discover(timeout=timeout), timeout=timeout + 8.0)


def execute_tv_action(
    action: str,
    target: str = "",
    app: str = "",
    query: str = "",
    keys: Any = None,
    text: str = "",
    submit: bool = True,
    count: int = 1,
    url: str = "",
) -> dict[str, Any]:
    return _rt().run(
        _rt().async_control(
            action=action,
            target=target,
            app=app,
            query=query,
            keys=keys,
            text=text,
            submit=submit,
            count=count,
            url=url,
        ),
        timeout=25.0,
    )


def handle_tv_slash_command(arg_str: str) -> tuple[bool, str]:
    """Handle instant `/tv ...` slash commands with 0ms LLM overhead."""
    raw = (arg_str or "").strip()
    if not raw or raw.lower() in ("scan", "검색", "찾기", "list"):
        devs = discover_tvs(timeout=2.4)
        if not devs:
            return False, "같은 네트워크에서 Google TV / Apple TV를 찾지 못했습니다."
        lines = ["📺 발견된 스마트 TV:"]
        for d in devs:
            st = "연결됨" if d.get("paired") else "페어링 필요 (/tv pair)"
            lines.append(f"• {d['name']} ({d['kind']}, {d['host']}) — {st}")
        return True, "\n".join(lines)

    parts = raw.split(None, 1)
    sub = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""

    if sub in ("pair", "페어링", "연결"):
        res = execute_tv_action("pair_start", target=rest)
        return bool(res.get("ok")), str(res.get("message") or res.get("error") or res)

    if sub in ("pin", "핀", "코드", "code"):
        res = execute_tv_action("pair_finish", query=rest)
        return bool(res.get("ok")), str(res.get("message") or res.get("error") or res)

    if sub in ("on", "켜", "켜줘"):
        res = execute_tv_action("power_on", target=rest)
        return bool(res.get("ok")), f"TV 전원을 켰습니다. ({res.get('device', '')})" if res.get("ok") else str(res.get("message") or res.get("error"))

    if sub in ("off", "꺼", "꺼줘"):
        res = execute_tv_action("power_off", target=rest)
        return bool(res.get("ok")), f"TV 전원을 껐습니다. ({res.get('device', '')})" if res.get("ok") else str(res.get("message") or res.get("error"))

    if sub in ("youtube", "yt", "유튜브", "유투브"):
        if rest:
            res = execute_tv_action("play_youtube", query=rest)
            return bool(res.get("ok")), f"TV 유튜브에서 '{res.get('title', rest)}' 재생을 시작했습니다." if res.get("ok") else str(res.get("message") or res.get("error"))
        res = execute_tv_action("open_app", app="youtube")
        return bool(res.get("ok")), "TV에서 유튜브를 열었습니다." if res.get("ok") else str(res.get("message") or res.get("error"))

    if sub in ("netflix", "넷플릭스", "넷플", "disney", "디즈니", "tving", "티빙", "coupang", "쿠팡", "wavve", "웨이브", "watcha", "왓챠", "prime", "appletv", "spotify", "twitch"):
        if rest:
            res = execute_tv_action("search", app=sub, query=rest)
            return bool(res.get("ok")), f"TV {res.get('app', sub)}에서 '{rest}' 검색을 실행했습니다." if res.get("ok") else str(res.get("message") or res.get("error"))
        res = execute_tv_action("open_app", app=sub)
        return bool(res.get("ok")), f"TV에서 {res.get('app', sub)}을(를) 열었습니다." if res.get("ok") else str(res.get("message") or res.get("error"))

    if sub in ("search", "검색"):
        res = execute_tv_action("search", query=rest)
        return bool(res.get("ok")), f"TV에서 '{rest}' 검색을 실행했습니다." if res.get("ok") else str(res.get("message") or res.get("error"))

    if sub in ("type", "입력"):
        res = execute_tv_action("type_text", text=rest, submit=True)
        return bool(res.get("ok")), f"TV에 '{rest}' 입력을 전송했습니다." if res.get("ok") else str(res.get("message") or res.get("error"))

    # Default: treat as multi-step navigation sequence e.g. `/tv right 3, down 1, ok`
    res = execute_tv_action("navigate", keys=raw)
    if res.get("ok"):
        return True, f"TV 리모컨 입력 완료 ({' → '.join(res.get('keys_sent') or [])})"
    return False, str(res.get("message") or res.get("error") or res)
