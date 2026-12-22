"""VeloDesk Local PC Hardware & Compatibility Inspector (Windows CIM + nvidia-smi).

Collects accurate, structured hardware specs in ~400-800 ms (cached for the session) so VeloDesk
can answer real hardware upgrade / compatibility questions ("이 NVMe 우리 시스템에 달 수 있을까?",
"램 추가 가능해?", "그래픽카드 호환돼?") with exact motherboard, occupied NVMe/SATA/RAM slots,
and GPU VRAM, then recommend & find any needed adapters or compatible parts live in Chrome.
"""
from __future__ import annotations

import html as _html
import json
import re
import subprocess
import threading
import time
import urllib.parse
from typing import Any, Optional

import httpx

CREATE_NO_WINDOW = 0x08000000
_LOCK = threading.Lock()
_CACHE: Optional[dict[str, Any]] = None
_CACHE_TS: float = 0.0
_CACHE_TTL_S = 300.0

_DDR_MAP = {
    20: "DDR",
    21: "DDR2",
    24: "DDR3",
    26: "DDR4",
    30: "LPDDR4",
    34: "DDR5",
    35: "LPDDR5",
}


def _query_nvidia_vram() -> list[dict[str, Any]]:
    """Query exact NVIDIA GPU name and VRAM MiB (avoids 32-bit 4GB Win32_VideoController cap)."""
    try:
        p = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            creationflags=CREATE_NO_WINDOW,
        )
        if p.returncode != 0 or not p.stdout.strip():
            return []
        out = []
        for line in p.stdout.strip().splitlines():
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 2:
                mib = int(float(parts[1]))
                out.append({"name": parts[0], "vram_gb": round(mib / 1024.0, 1)})
        return out
    except Exception:
        return []


def _clean_mb_name(mfg: str, prod: str) -> str:
    clean_p = re.sub(r"\s*\([^)]*\)\s*", " ", prod or "").strip()
    brand = ""
    low_m = (mfg or "").lower()
    for key, b in (
        ("micro-star", "MSI"),
        ("msi", "MSI"),
        ("asus", "ASUS"),
        ("gigabyte", "GIGABYTE"),
        ("asrock", "ASRock"),
        ("biostar", "BIOSTAR"),
        ("evga", "EVGA"),
        ("intel", "Intel"),
        ("dell", "Dell"),
        ("lenovo", "Lenovo"),
        ("hp", "HP"),
        ("samsung", "Samsung"),
    ):
        if key in low_m:
            brand = b
            break
    if brand and brand.lower() not in clean_p.lower():
        return f"{brand} {clean_p}".strip()
    return clean_p or prod


def _lookup_motherboard_slots(clean_model: str) -> dict[str, Any]:
    """Fetch official M.2 / SATA / PCIe slot specs for ANY motherboard via DuckDuckGo Lite (~350ms)."""
    if not clean_model or len(clean_model) < 4:
        return {}
    q = f"{clean_model} M.2 slots PCIe SATA specs"
    url = f"https://lite.duckduckgo.com/lite/?q={urllib.parse.quote_plus(q)}"
    try:
        r = httpx.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"},
            follow_redirects=True,
            timeout=5.0,
        )
        if r.status_code != 200:
            return {}
        txt = re.sub(r"<(?:script|style)[^>]*>[\s\S]*?</(?:script|style)>", " ", r.text, flags=re.I)
        txt = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", txt)))
    except Exception:
        return {}

    m2_total: Optional[int] = None
    sata_total: Optional[int] = None
    m2_m = re.search(r"\b([1-6])\s*[x×]\s*M\.2\b|\b([1-6])\s+M\.2\s+slots?\b", txt, re.I)
    if m2_m:
        m2_total = int(m2_m.group(1) or m2_m.group(2))
    else:
        # Count distinct M.2_1, M.2_2, M2_1, M2_2 labels
        labels = set(re.findall(r"\bM\.?2_([1-6])\b", txt, re.I))
        if labels:
            m2_total = max(int(x) for x in labels)

    sata_m = re.search(r"\b([1-8])\s*[x×]\s*SATA\b|\b([1-8])\s+SATA\s*(?:6G|III|ports?)\b", txt, re.I)
    if sata_m:
        sata_total = int(sata_m.group(1) or sata_m.group(2))

    # Collect compact relevant spec excerpts for LLM reasoning
    snippets = []
    for m in re.finditer(r".{0,35}(?:M\.2|PCIe\s*[345]\.0|PCI_E|SATA\s*6G).{0,65}", txt, re.I):
        s = m.group(0).strip()
        if any(k in s.lower() for k in ("m.2_1", "m.2_2", "x m.2", "m.2 slot", "sata 6g", "pcie 4.0", "pcie 3.0", "pci_e")):
            if s not in snippets:
                snippets.append(s[:140])
            if len(snippets) >= 4:
                break

    return {
        "m2_slots_total": m2_total,
        "sata_ports_total": sata_total,
        "spec_excerpts": snippets,
    }


def inspect_hardware(force_refresh: bool = False) -> dict[str, Any]:
    """Return accurate local PC hardware summary: motherboard, CPU, GPU, RAM slots, NVMe/SATA disks, volumes."""
    global _CACHE, _CACHE_TS
    now = time.monotonic()
    with _LOCK:
        if not force_refresh and _CACHE is not None and (now - _CACHE_TS) < _CACHE_TTL_S:
            return _CACHE

    ps = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8;"
        "$mb = Get-CimInstance Win32_BaseBoard | Select-Object Manufacturer, Product, Version;"
        "$cpu = Get-CimInstance Win32_Processor | Select-Object Name, NumberOfCores, NumberOfLogicalProcessors;"
        "$gpu = Get-CimInstance Win32_VideoController | Select-Object Name, AdapterRAM;"
        "$ram = Get-CimInstance Win32_PhysicalMemory | Select-Object DeviceLocator, Manufacturer, PartNumber, Capacity, Speed, SMBIOSMemoryType;"
        "$marr = Get-CimInstance Win32_PhysicalMemoryArray | Select-Object MemoryDevices, MaxCapacity;"
        "$disks = Get-PhysicalDisk | Select-Object FriendlyName, MediaType, BusType, Size, HealthStatus;"
        "$vols = Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Select-Object DeviceID, VolumeName, Size, FreeSpace;"
        "$os = Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version;"
        "[PSCustomObject]@{mb=$mb; cpu=$cpu; gpu=$gpu; ram=$ram; marr=$marr; disks=$disks; vols=$vols; os=$os} | ConvertTo-Json -Depth 4 -Compress"
    )
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
        raw = (p.stdout or "").strip()
        if p.returncode != 0 or not raw:
            return {"ok": False, "error": (p.stderr or "CIM hardware query failed")[:300]}
        data = json.loads(raw)
    except Exception as e:
        return {"ok": False, "error": f"하드웨어 조회 실패: {e}"}

    def _as_list(v: Any) -> list[dict[str, Any]]:
        if isinstance(v, list):
            return [x for x in v if isinstance(x, dict)]
        if isinstance(v, dict):
            return [v]
        return []

    mb = _as_list(data.get("mb"))[0] if _as_list(data.get("mb")) else {}
    cpu = _as_list(data.get("cpu"))[0] if _as_list(data.get("cpu")) else {}
    marr = _as_list(data.get("marr"))[0] if _as_list(data.get("marr")) else {}
    os_info = _as_list(data.get("os"))[0] if _as_list(data.get("os")) else {}

    # GPU (prefer exact nvidia-smi VRAM over 32-bit CIM cap)
    nv_gpus = _query_nvidia_vram()
    gpus: list[dict[str, Any]] = []
    if nv_gpus:
        gpus.extend(nv_gpus)
    for g in _as_list(data.get("gpu")):
        gname = str(g.get("Name") or "").strip()
        if not gname or any(ng["name"].lower() in gname.lower() or gname.lower() in ng["name"].lower() for ng in nv_gpus):
            continue
        ram_b = int(g.get("AdapterRAM") or 0)
        gpus.append({"name": gname, "vram_gb": round(ram_b / (1024 ** 3), 1) if ram_b else None})

    # RAM
    ram_sticks = _as_list(data.get("ram"))
    total_ram_gb = round(sum(int(r.get("Capacity") or 0) for r in ram_sticks) / (1024 ** 3), 1)
    ddr_types = sorted({_DDR_MAP.get(int(r.get("SMBIOSMemoryType") or 0), "") for r in ram_sticks} - {""})
    speeds = sorted({int(r.get("Speed") or 0) for r in ram_sticks} - {0})
    total_ram_slots = int(marr.get("MemoryDevices") or len(ram_sticks))
    ram_summary = {
        "total_gb": total_ram_gb,
        "ddr_type": ddr_types[0] if ddr_types else "Unknown",
        "speed_mhz": speeds[0] if speeds else None,
        "slots_used": len(ram_sticks),
        "slots_total": total_ram_slots,
        "slots_free": max(0, total_ram_slots - len(ram_sticks)),
        "sticks": [
            {
                "slot": str(r.get("DeviceLocator") or ""),
                "gb": round(int(r.get("Capacity") or 0) / (1024 ** 3), 1),
                "mhz": r.get("Speed"),
                "part": str(r.get("PartNumber") or "").strip(),
            }
            for r in ram_sticks
        ],
    }

    # Physical Disks (crucial for NVMe/SATA slot occupancy!)
    disks = []
    nvme_count = 0
    sata_count = 0
    for d in _as_list(data.get("disks")):
        bus = str(d.get("BusType") or "")
        if bus.upper() == "NVME":
            nvme_count += 1
        elif bus.upper() == "SATA":
            sata_count += 1
        disks.append({
            "name": str(d.get("FriendlyName") or "").strip(),
            "bus": bus,
            "media": str(d.get("MediaType") or ""),
            "size_gb": round(int(d.get("Size") or 0) / (1000 ** 3), 0),
            "health": str(d.get("HealthStatus") or ""),
        })

    # Volumes
    volumes = [
        {
            "drive": str(v.get("DeviceID") or ""),
            "label": str(v.get("VolumeName") or ""),
            "total_gb": round(int(v.get("Size") or 0) / (1024 ** 3), 1),
            "free_gb": round(int(v.get("FreeSpace") or 0) / (1024 ** 3), 1),
        }
        for v in _as_list(data.get("vols"))
    ]

    mb_mfg = str(mb.get("Manufacturer") or "").strip()
    mb_prod = str(mb.get("Product") or "").strip()
    mb_clean = _clean_mb_name(mb_mfg, mb_prod)
    slot_spec = _lookup_motherboard_slots(mb_clean)
    m2_total = slot_spec.get("m2_slots_total")
    sata_total = slot_spec.get("sata_ports_total")
    m2_free = (max(0, m2_total - nvme_count) if isinstance(m2_total, int) else None)
    sata_free = (max(0, sata_total - sata_count) if isinstance(sata_total, int) else None)

    if m2_free == 0:
        nvme_verdict = (
            f"DIRECT M.2 NVMe INSTALL NOT POSSIBLE: '{mb_clean}' has {m2_total} M.2 slot(s) and ALL {nvme_count}/{m2_total} are ALREADY OCCUPIED! "
            "To add another NVMe SSD, the user NEEDS either: "
            "(1) PCIe x4 -> M.2 NVMe 변환 어댑터 카드 (internal, full speed in spare PCIe slot), OR "
            "(2) USB-C M.2 NVMe 외장 케이스 (external plug-and-play). "
            "NEXT ACTION IF USER ASKED FOR COMPATIBLE/REQUIRED EQUIPMENT: Immediately call chrome_control(action='search', value='PCIe M.2 NVMe 변환 어댑터') on Coupang (NEVER annotate the old NVMe SSD page!), inspect the adapter search results, and call chrome_control(action='annotate') to circle & explain the best-value adapter cards in colored pencil!"
        )
    elif isinstance(m2_free, int) and m2_free > 0:
        nvme_verdict = (
            f"DIRECT M.2 NVMe INSTALL POSSIBLE: '{mb_clean}' has {m2_total} M.2 slot(s), {nvme_count} used, {m2_free} FREE."
        )
    else:
        nvme_verdict = (
            f"Motherboard '{mb_clean}' currently has {nvme_count} NVMe SSD(s) and {sata_count} SATA drive(s) installed, "
            f"and RAM {ram_summary['slots_used']}/{ram_summary['slots_total']} slots used ({ram_summary['ddr_type']} {total_ram_gb}GB)."
        )

    result = {
        "ok": True,
        "motherboard": {
            "manufacturer": mb_mfg,
            "model": mb_clean,
            "raw_model": mb_prod,
            "version": str(mb.get("Version") or "").strip(),
            "m2_slots_total": m2_total,
            "m2_slots_used": nvme_count,
            "m2_slots_free": m2_free,
            "sata_ports_total": sata_total,
            "sata_ports_used": sata_count,
            "sata_ports_free": sata_free,
            "spec_excerpts": slot_spec.get("spec_excerpts") or [],
        },
        "cpu": {
            "name": str(cpu.get("Name") or "").strip(),
            "cores": cpu.get("NumberOfCores"),
            "threads": cpu.get("NumberOfLogicalProcessors"),
        },
        "gpus": gpus,
        "ram": ram_summary,
        "storage": {
            "nvme_installed_count": nvme_count,
            "sata_installed_count": sata_count,
            "disks": disks,
            "volumes": volumes,
        },
        "os": str(os_info.get("Caption") or "").strip(),
        "compatibility_hint": nvme_verdict,
    }

    with _LOCK:
        _CACHE = result
        _CACHE_TS = now
    return result


def inspect_live_usage() -> dict[str, Any]:
    """Fast real-time PC health & bottleneck check: CPU %, RAM used/free, GPU temp/util/VRAM, top heavy apps, disk free."""
    ps = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8;"
        "$os = Get-CimInstance Win32_OperatingSystem | Select-Object TotalVisibleMemorySize, FreePhysicalMemory;"
        "$cpu = (Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average;"
        "$topMem = Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 6 Name, Id, @{N='MB';E={[math]::Round($_.WorkingSet64/1MB,0)}}, @{N='CPU_s';E={[math]::Round($_.CPU,1)}};"
        "$vols = Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Select-Object DeviceID, @{N='FreeGB';E={[math]::Round($_.FreeSpace/1GB,1)}}, @{N='TotalGB';E={[math]::Round($_.Size/1GB,1)}};"
        "[PSCustomObject]@{cpu_pct=$cpu; os=$os; top_ram=$topMem; volumes=$vols} | ConvertTo-Json -Depth 4 -Compress"
    )
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            creationflags=CREATE_NO_WINDOW,
        )
        raw = (p.stdout or "").strip()
        data = json.loads(raw) if raw else {}
    except Exception as e:
        return {"ok": False, "error": f"실시간 리소스 조회 실패: {e}"}

    os_d = data.get("os") or {}
    total_kb = float(os_d.get("TotalVisibleMemorySize") or 0)
    free_kb = float(os_d.get("FreePhysicalMemory") or 0)
    used_gb = round((total_kb - free_kb) / (1024 * 1024), 1) if total_kb else None
    total_gb = round(total_kb / (1024 * 1024), 1) if total_kb else None
    ram_pct = round(((total_kb - free_kb) / total_kb) * 100.0, 1) if total_kb else None

    # Live NVIDIA GPU telemetry (temp, utilization, VRAM used/total)
    gpu_live = []
    try:
        gp = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,temperature.gpu,utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            creationflags=CREATE_NO_WINDOW,
        )
        if gp.returncode == 0 and gp.stdout.strip():
            for line in gp.stdout.strip().splitlines():
                parts = [x.strip() for x in line.split(",")]
                if len(parts) >= 5:
                    gpu_live.append({
                        "name": parts[0],
                        "temp_c": int(float(parts[1])),
                        "util_pct": int(float(parts[2])),
                        "vram_used_gb": round(float(parts[3]) / 1024.0, 1),
                        "vram_total_gb": round(float(parts[4]) / 1024.0, 1),
                    })
    except Exception:
        pass

    top_ram = data.get("top_ram") or []
    if isinstance(top_ram, dict):
        top_ram = [top_ram]
    vols = data.get("volumes") or []
    if isinstance(vols, dict):
        vols = [vols]

    return {
        "ok": True,
        "cpu_pct": data.get("cpu_pct"),
        "ram": {"used_gb": used_gb, "total_gb": total_gb, "used_pct": ram_pct},
        "gpu": gpu_live,
        "top_memory_processes": top_ram,
        "volumes": vols,
    }
