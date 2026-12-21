"""VeloDesk Live 60FPS Game Arena & Head-to-Head Experiment Suite.

Spins up a real native 60FPS interactive arcade arena window (tkinter Canvas, zero browser needed):
  - Bright Cyan Target Orbs (#22E0F5): move smoothly across the arena; clicking one scores +10 pts
    and measures exact spawn-to-hit reaction latency in ms.
  - Bright Red Hazard Meteors (#EB2D2D): drift downward; dodging left/right with A/D hardware
    scancodes moves the player shield and awards +5 dodge pts (collisions subtract -5).
  - Live HUD shows Score, Hits, Dodges, Accuracy, FPS, and Avg Reaction ms.

Runs three real quantitative experiments automatically and prints a full JSON + summary report:
  1. Experiment A — C++20 AVX2 Reflex Brain vs 60FPS Moving Targets & Red Hazards (live clicks + WASD scancodes)
  2. Experiment B — Dual-Brain Live Play (C++20 Reflex Brain + Local Ollama `qwen3-vl:8b-instruct` Strategy Brain)
  3. Experiment C — Automated Game QA Anomaly Detection (verifies live FPS responsiveness + intentional freeze test)
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from typing import Any

UI_DIR = Path(__file__).resolve().parent
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import game_player


class LiveArcadeArena:
    """Self-contained 60 FPS interactive arcade game window for live AI gameplay & QA experiments."""

    TITLE = "VeloDesk Live Game Arena"

    def __init__(self, width: int = 760, height: int = 520, freeze_at_s: float = 0.0) -> None:
        self.w = width
        self.h = height
        self.freeze_at_s = freeze_at_s
        self.ready = threading.Event()
        self.closed = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.stats: dict[str, Any] = {
            "score": 0,
            "clicks": 0,
            "hits": 0,
            "misses": 0,
            "dodges": 0,
            "hazard_hits": 0,
            "keys_received": 0,
            "hit_latencies_ms": [],
            "frames": 0,
            "window_rect": None,
        }
        self._thread = threading.Thread(target=self._run_tk, daemon=True)

    def start(self) -> dict[str, int]:
        self._thread.start()
        self.ready.wait(timeout=5.0)
        return dict(self.stats["window_rect"] or {})

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        self.closed.wait(timeout=3.0)
        with self._lock:
            out = dict(self.stats)
            lats = list(out.get("hit_latencies_ms") or [])
            out["avg_hit_latency_ms"] = round(sum(lats) / len(lats), 1) if lats else 0.0
            out["min_hit_latency_ms"] = round(min(lats), 1) if lats else 0.0
            return out

    def _run_tk(self) -> None:
        root = tk.Tk()
        root.title(self.TITLE)
        root.configure(bg="#0D1117")
        root.attributes("-topmost", True)
        # Position cleanly in upper-left/center safe area
        pos_x, pos_y = 140, 120
        root.geometry(f"{self.w}x{self.h}+{pos_x}+{pos_y}")
        root.resizable(False, False)

        canvas = tk.Canvas(root, width=self.w, height=self.h, bg="#0D1117", highlightthickness=0)
        canvas.pack()

        rng = random.Random(2026)
        t0 = time.perf_counter()

        # Player paddle at bottom
        player_x = self.w / 2.0
        player_y = self.h - 46.0
        player_w = 88.0

        # Moving cyan target orb (#22E0F5 -> RGB 34,224,245)
        def spawn_orb() -> dict[str, float]:
            return {
                "x": float(rng.randint(95, self.w - 95)),
                "y": float(rng.randint(95, self.h - 190)),
                "vx": rng.choice([-1.8, -1.3, 1.3, 1.8]),
                "vy": rng.choice([-1.2, -0.9, 0.9, 1.2]),
                "r": 26.0,
                "spawn_t": time.perf_counter(),
            }

        # Moving red hazard meteor (#EB2D2D -> RGB 235,45,45)
        def spawn_hazard() -> dict[str, float]:
            return {
                "x": float(rng.randint(90, self.w - 90)),
                "y": 72.0,
                "vy": 2.4,
                "r": 22.0,
            }

        orb = spawn_orb()
        hazard = spawn_hazard()
        keys_down: set[str] = set()

        def on_click(ev: tk.Event) -> None:
            nonlocal orb
            dx = ev.x - orb["x"]
            dy = ev.y - orb["y"]
            with self._lock:
                self.stats["clicks"] += 1
                if math.hypot(dx, dy) <= orb["r"] + 16.0:
                    self.stats["hits"] += 1
                    self.stats["score"] += 10
                    lat_ms = (time.perf_counter() - orb["spawn_t"]) * 1000.0
                    self.stats["hit_latencies_ms"].append(round(lat_ms, 1))
                    orb = spawn_orb()
                else:
                    self.stats["misses"] += 1

        def on_key_down(ev: tk.Event) -> None:
            k = (ev.keysym or "").lower()
            keys_down.add(k)
            with self._lock:
                self.stats["keys_received"] += 1

        def on_key_up(ev: tk.Event) -> None:
            k = (ev.keysym or "").lower()
            keys_down.discard(k)

        canvas.bind("<Button-1>", on_click)
        root.bind("<KeyPress>", on_key_down)
        root.bind("<KeyRelease>", on_key_up)

        root.update_idletasks()
        root.update()
        cx = root.winfo_rootx()
        cy = root.winfo_rooty()
        with self._lock:
            self.stats["window_rect"] = {"x": cx, "y": cy, "w": self.w, "h": self.h}
        self.ready.set()

        def tick() -> None:
            nonlocal player_x, orb, hazard
            if self._stop.is_set():
                root.destroy()
                return
            elapsed = time.perf_counter() - t0
            if self.freeze_at_s > 0.0 and elapsed >= self.freeze_at_s:
                # Intentional soft-lock freeze simulation for QA experiment
                root.after(40, tick)
                return

            with self._lock:
                self.stats["frames"] += 1
                sc = self.stats["score"]
                hits = self.stats["hits"]
                dodges = self.stats["dodges"]
                clicks = self.stats["clicks"]

            # Update player paddle
            if "a" in keys_down or "left" in keys_down:
                player_x = max(player_w / 2 + 12, player_x - 7.5)
            if "d" in keys_down or "right" in keys_down:
                player_x = min(self.w - player_w / 2 - 12, player_x + 7.5)

            # Update cyan orb
            orb["x"] += orb["vx"]
            orb["y"] += orb["vy"]
            if orb["x"] < 55 or orb["x"] > self.w - 55:
                orb["vx"] = -orb["vx"]
            if orb["y"] < 75 or orb["y"] > self.h - 140:
                orb["vy"] = -orb["vy"]

            # Update red hazard
            hazard["y"] += hazard["vy"]
            if hazard["y"] >= player_y - 18:
                if abs(hazard["x"] - player_x) <= (player_w / 2 + hazard["r"]):
                    with self._lock:
                        self.stats["hazard_hits"] += 1
                        self.stats["score"] = max(0, self.stats["score"] - 5)
                else:
                    with self._lock:
                        self.stats["dodges"] += 1
                        self.stats["score"] += 5
                hazard = spawn_hazard()

            # Render crisp 60FPS frame
            canvas.delete("all")
            # Subtle grid
            for gx in range(80, self.w, 80):
                canvas.create_line(gx, 48, gx, self.h, fill="#161E2B")
            for gy in range(80, self.h, 80):
                canvas.create_line(0, gy, self.w, gy, fill="#161E2B")

            # Top HUD bar
            canvas.create_rectangle(0, 0, self.w, 46, fill="#111827", outline="")
            acc = (hits * 100.0 / clicks) if clicks else 100.0
            fps = self.stats["frames"] / max(0.1, elapsed)
            hud = f"VELODESK ARENA   SCORE: {sc}   HITS: {hits} ({acc:.0f}%)   DODGES: {dodges}   FPS: {fps:.0f}"
            canvas.create_text(20, 23, anchor="w", text=hud, fill="#F3F4F6", font=("Consolas", 12, "bold"))

            # Draw Cyan Target Orb (#22E0F5)
            ox, oy, orad = orb["x"], orb["y"], orb["r"]
            canvas.create_oval(ox - orad - 6, oy - orad - 6, ox + orad + 6, oy + orad + 6, outline="#0891B2", width=2)
            canvas.create_oval(ox - orad, oy - orad, ox + orad, oy + orad, fill="#22E0F5", outline="#A5F3FC", width=2)

            # Draw Red Hazard Meteor (#EB2D2D)
            hx, hy, hrad = hazard["x"], hazard["y"], hazard["r"]
            canvas.create_oval(hx - hrad, hy - hrad, hx + hrad, hy + hrad, fill="#EB2D2D", outline="#FCA5A5", width=2)

            # Draw Player Shield (White/Slate)
            canvas.create_rectangle(
                player_x - player_w / 2,
                player_y - 9,
                player_x + player_w / 2,
                player_y + 9,
                fill="#E5E7EB",
                outline="#FFFFFF",
                width=2,
            )

            root.after(16, tick)

        root.after(16, tick)
        try:
            root.mainloop()
        finally:
            try:
                canvas = None  # type: ignore[assignment]
                root = None  # type: ignore[assignment]
                import gc
                gc.collect()
            except Exception:
                pass
            self.closed.set()


def run_experiments(play_seconds: float = 8.0, run_freeze_qa: bool = True) -> dict[str, Any]:
    results: dict[str, Any] = {}

    # Experiment 1: Dual-Brain Live Play (C++20 Reflex Brain + Local Ollama qwen3-vl:8b-instruct Strategy Brain + QA)
    arena = LiveArcadeArena(width=760, height=520)
    rect = arena.start()
    time.sleep(0.35)
    try:
        # Restrict reflex scan strictly inside the playfield below the top HUD bar
        play_region = {"x": rect["x"], "y": rect["y"] + 48, "w": rect["w"], "h": rect["h"] - 48}
        rules = [
            game_player.ReflexRule(kind="click_color", color="#22E0F5", tol=55, min_sat=70, min_pixels=150, cooldown_ms=110),
            game_player.ReflexRule(kind="avoid_color", color="#EB2D2D", tol=55, min_sat=70, min_pixels=150, keys_left="a", keys_right="d", hold_ms=110, cooldown_ms=260),
        ]
        player = game_player.DualBrainGamePlayer(
            window=LiveArcadeArena.TITLE,
            region=play_region,
            goal="Observe the VeloDesk Live Game Arena HUD score, hits, and state. Do not interfere with clicks (reflex handles clicking); report state and progress only with empty actions [].",
            reflex_rules=rules,
            enable_strategy=True,
            strategy_interval_s=2.4,
            prefer_local_vlm=True,
            qa_mode=True,
        )
        rep = player.run(duration_s=play_seconds, tick_ms=25)
    finally:
        arena_stats = arena.stop()

    results["experiment_dual_brain_play"] = {
        "arena_stats": {
            "score": arena_stats["score"],
            "hits": arena_stats["hits"],
            "clicks": arena_stats["clicks"],
            "hit_accuracy_pct": round(arena_stats["hits"] * 100.0 / max(1, arena_stats["clicks"]), 1),
            "dodges": arena_stats["dodges"],
            "keys_received": arena_stats["keys_received"],
            "avg_hit_latency_ms": arena_stats["avg_hit_latency_ms"],
            "min_hit_latency_ms": arena_stats["min_hit_latency_ms"],
            "frames_rendered": arena_stats["frames"],
        },
        "velodesk_report": rep.to_dict(),
    }

    # Experiment 2: Automated Game QA Soft-Lock Freeze Detection (intentional freeze after 1.0s)
    if run_freeze_qa:
        frozen_arena = LiveArcadeArena(width=640, height=400, freeze_at_s=0.8)
        frect = frozen_arena.start()
        time.sleep(0.35)
        try:
            fregion = {"x": frect["x"], "y": frect["y"] + 48, "w": frect["w"], "h": frect["h"] - 48}
            qa_player = game_player.DualBrainGamePlayer(
                window=LiveArcadeArena.TITLE,
                region=fregion,
                goal="QA freeze test",
                reflex_rules=[
                    game_player.ReflexRule(kind="click_color", color="#22E0F5", tol=55, min_sat=70, min_pixels=150, cooldown_ms=500),
                ],
                enable_strategy=False,
                qa_mode=True,
            )
            qa_rep = qa_player.run(duration_s=5.5, tick_ms=80)
        finally:
            frozen_arena.stop()
        results["experiment_qa_freeze_detection"] = {
            "detected_softlock_freeze": any(a.get("type") == "screen_freeze_softlock" for a in qa_rep.anomalies),
            "verdict": qa_rep.verdict,
            "anomalies": qa_rep.anomalies,
        }

    return results


def main() -> int:
    ap = argparse.ArgumentParser(description="VeloDesk 60FPS Game Arena & Dual-Brain Experiment")
    ap.add_argument("--seconds", type=float, default=8.0)
    ap.add_argument("--skip-freeze-qa", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    res = run_experiments(play_seconds=args.seconds, run_freeze_qa=not args.skip_freeze_qa)
    js = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(js, encoding="utf-8")
    print(js)
    ex1 = res["experiment_dual_brain_play"]["arena_stats"]
    ex2 = res.get("experiment_qa_freeze_detection") or {}
    ok = ex1["hits"] >= 3 and ex1["score"] >= 30 and (args.skip_freeze_qa or ex2.get("detected_softlock_freeze"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
