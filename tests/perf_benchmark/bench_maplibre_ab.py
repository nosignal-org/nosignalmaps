"""Controlled Head-to-Head A/B Performance & Power Benchmark:
OLD MapLibre GL JS 5.x (CPU relief worker, v0.1.3) vs
NEW MapLibre GL JS 6.23.1 (GPU relief shader rgba-cm-v2 + MLT, v0.1.4).

Experimental Controls:
- Identical read-only regional ZIM dataset mounted via symlinks (never mutates source ZIMs)
- Identical `nosignalmesh-node` loopback server binary (`--airgapped`, `127.0.0.1:<ephemeral>`)
- Identical viewport (`1440x900`) and identical Playwright Chromium WebGL2 Metal flags
- Alternating A/B/A/B/A/B rounds (default 3 rounds = 6 isolated runs) to eliminate thermal/order bias
- True idle measurement: JS `rAF` sampling loop is STOPPED during stationary idle phases so the
  harness introduces ZERO artificial wakeups; true GPU idle paints are tracked via passive
  WebGL draw-call bucket counting while `ps` samples the full Chromium process tree every 250ms.

Usage:
    python -m tests.perf_benchmark.bench_maplibre_ab \\
        --old-zim /path/to/v013/openmapzim_viewer.zim \\
        --new-zim /path/to/v014/openmapzim_viewer.zim \\
        --real-zims-dir /path/to/zims \\
        --out-dir /path/to/output
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import urllib.request

import numpy as np
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parents[2]

VIEWPORT_W = 1440
VIEWPORT_H = 900

# Tampa Bay / St. Petersburg (land + 3D terrain + satellite + streets) & Egmont Channel (S-102 UHD)
ST_PETE_CENTER = (-82.62, 27.79)
EGMONT_CENTER = (-82.758, 27.607)


def parse_ps_cputime_seconds(raw: str) -> float:
    """Parse macOS/POSIX `ps` TIME strings (`MM:SS.cc`, `HH:MM:SS`, `D-HH:MM:SS`) into seconds."""
    s = raw.strip()
    if not s:
        return 0.0
    days = 0
    if "-" in s:
        d_part, s = s.split("-", 1)
        days = int(d_part)
    parts = s.split(":")
    if len(parts) == 2:
        mins = int(parts[0])
        secs = float(parts[1])
        return days * 86400.0 + mins * 60.0 + secs
    if len(parts) == 3:
        hrs = int(parts[0])
        mins = int(parts[1])
        secs = float(parts[2])
        return days * 86400.0 + hrs * 3600.0 + mins * 60.0 + secs
    return float(s)


def compute_percentile(values: list[float], q: float) -> float:
    """Compute percentile q in [0, 1] using nearest-rank interpolation."""
    if not values:
        return 0.0
    s = sorted(values)
    idx = max(0, min(len(s) - 1, math.ceil(q * len(s)) - 1))
    return float(s[idx])


def pct_delta(old_val: float, new_val: float, lower_is_better: bool = True) -> float | None:
    """Compute % improvement (positive = NEW is better than OLD)."""
    if old_val <= 0:
        return None
    if lower_is_better:
        return round(((old_val - new_val) / old_val) * 100.0, 1)
    return round(((new_val - old_val) / old_val) * 100.0, 1)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _default_node_binary() -> Path:
    candidates = [
        REPO_ROOT / "rust" / "openmapzim-iroh" / "target" / "release" / "nosignalmesh-node",
        REPO_ROOT / "apps" / "desktop-tauri" / "src-tauri" / "binaries" / "nosignalmesh-node",
    ]
    for c in candidates:
        if c.exists() and os.access(c, os.X_OK):
            return c
    raise FileNotFoundError(
        "Could not locate nosignalmesh-node binary; pass --node-bin or set PERF_NODE_BIN."
    )


def inspect_viewer_zim_metadata(zim_path: Path) -> dict[str, Any]:
    """Extract SHA-256, byte size, MapLibre version, and relief engine mode from openmapzim_viewer.zim."""
    from libzim.reader import Archive  # type: ignore[import-untyped]

    sha = hashlib.sha256(zim_path.read_bytes()).hexdigest()
    ar = Archive(str(zim_path))
    js_chunks: list[str] = []
    for i in range(ar.all_entry_count):
        e = ar.get_entry_by_id(i)
        if e.path.endswith(".js") or e.path.endswith("index.html"):
            js_chunks.append(bytes(e.get_item().content).decode("utf-8", "ignore"))
    joined = "\n".join(js_chunks)
    versions = sorted(set(re.findall(r"\b(?:6\.23\.\d+|5\.\d+\.\d+)\b", joined)))
    has_gpu_relief = "rgba-cm-v2" in joined
    has_cpu_worker = "terrazim-relief://" in joined
    has_perf_hud = "__NOSIGNAL_PERF__" in joined
    return {
        "path": str(zim_path),
        "size_bytes": zim_path.stat().st_size,
        "sha256": sha,
        "maplibre_version": versions[0] if versions else "unknown",
        "relief_engine": "gpu-rgba-cm-v2" if has_gpu_relief else ("cpu-worker" if has_cpu_worker else "unknown"),
        "has_perf_hud": has_perf_hud,
    }


def stage_readonly_zims(source_zims_dir: Path, viewer_zim: Path, staging_dir: Path) -> list[str]:
    """Symlink all data .zim / .zim.idx files read-only and swap ONLY openmapzim_viewer.zim."""
    staging_dir.mkdir(parents=True, exist_ok=True)
    mounted: list[str] = []
    for entry in sorted(source_zims_dir.iterdir()):
        name = entry.name
        if not (name.endswith(".zim") or name.endswith(".zim.idx")):
            continue
        # Never link source viewer/UI ZIMs so A and B mount ONLY the benchmark viewer ZIM
        if name == "openmapzim_viewer.zim" or name == "openmapzim_viewer.zim.idx":
            continue
        if name.startswith("nosignal_ui_"):
            continue
        dst = staging_dir / name
        if not dst.exists():
            dst.symlink_to(entry.resolve())
        if name.endswith(".zim"):
            mounted.append(name)
    viewer_dst = staging_dir / "openmapzim_viewer.zim"
    viewer_dst.symlink_to(viewer_zim.resolve())
    mounted.append("openmapzim_viewer.zim")
    return sorted(mounted)


class LocalMeshServer:
    """Context manager running an isolated loopback `nosignalmesh-node` for one benchmark run."""

    def __init__(self, node_bin: Path, zims_dir: Path, state_dir: Path):
        self.node_bin = node_bin
        self.zims_dir = zims_dir
        self.state_dir = state_dir
        self.port = _find_free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.proc: subprocess.Popen[str] | None = None

    def __enter__(self) -> LocalMeshServer:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["NOSIGNAL_BIND"] = f"127.0.0.1:{self.port}"
        cmd = [
            str(self.node_bin),
            "--listen",
            f"127.0.0.1:{self.port}",
            "--zim-dir",
            str(self.zims_dir),
            "--state-dir",
            str(self.state_dir),
            "--network-mode",
            "airgapped",
            "--no-open",
            "--no-mdns",
            "--auth-disabled",
        ]
        self.proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
        )
        deadline = time.monotonic() + 25.0
        last_err = ""
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                out = self.proc.stdout.read() if self.proc.stdout else ""
                raise RuntimeError(f"nosignalmesh-node exited early ({self.proc.returncode}):\n{out[-1200:]}")
            try:
                with urllib.request.urlopen(f"{self.base_url}/api/catalog.json", timeout=2.0) as resp:
                    if resp.status == 200:
                        data = json.loads(resp.read().decode("utf-8"))
                        packs = data.get("packs") or data.get("archives") or []
                        if any(p.get("filename") == "openmapzim_viewer.zim" for p in packs):
                            return self
            except Exception as exc:
                last_err = str(exc)
            time.sleep(0.2)
        raise TimeoutError(f"nosignalmesh-node failed to become healthy on {self.base_url}: {last_err}")

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=3.0)


@dataclass
class ProcessSample:
    ts: float
    total_cpu_pct: float
    renderer_cpu_pct: float
    gpu_cpu_pct: float
    other_cpu_pct: float
    total_cpu_sec: float
    renderer_cpu_sec: float
    gpu_cpu_sec: float
    total_rss_mb: float
    renderer_rss_mb: float
    gpu_rss_mb: float
    proc_count: int


def _snapshot_process_tree(root_pids: set[int]) -> ProcessSample:
    """Sample all processes rooted at `root_pids` via `ps -ww -axo pid,ppid,%cpu,time,rss,args`."""
    out = subprocess.check_output(
        ["ps", "-ww", "-axo", "pid=,ppid=,%cpu=,time=,rss=,args="],
        text=True,
        stderr=subprocess.DEVNULL,
    )
    children_by_ppid: dict[int, list[int]] = {}
    rows: dict[int, tuple[int, float, float, float, str]] = {}
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^(\d+)\s+(\d+)\s+([0-9.]+)\s+([0-9:.-]+)\s+(\d+)\s+(.*)$", line)
        if not m:
            continue
        pid = int(m.group(1))
        ppid = int(m.group(2))
        cpu_pct = float(m.group(3))
        cpu_sec = parse_ps_cputime_seconds(m.group(4))
        rss_mb = int(m.group(5)) / 1024.0
        args = m.group(6)
        rows[pid] = (ppid, cpu_pct, cpu_sec, rss_mb, args)
        children_by_ppid.setdefault(ppid, []).append(pid)

    # BFS from root_pids to capture entire Chromium process tree
    tree: set[int] = set()
    queue = list(root_pids)
    while queue:
        cur = queue.pop()
        if cur in tree:
            continue
        if cur in rows:
            tree.add(cur)
            queue.extend(children_by_ppid.get(cur, []))

    total_cpu_pct = 0.0
    renderer_cpu_pct = 0.0
    gpu_cpu_pct = 0.0
    other_cpu_pct = 0.0
    total_cpu_sec = 0.0
    renderer_cpu_sec = 0.0
    gpu_cpu_sec = 0.0
    total_rss_mb = 0.0
    renderer_rss_mb = 0.0
    gpu_rss_mb = 0.0

    for pid in tree:
        _, cpu_pct, cpu_sec, rss_mb, args = rows[pid]
        total_cpu_pct += cpu_pct
        total_cpu_sec += cpu_sec
        total_rss_mb += rss_mb
        if "--type=gpu-process" in args:
            gpu_cpu_pct += cpu_pct
            gpu_cpu_sec += cpu_sec
            gpu_rss_mb += rss_mb
        elif "--type=renderer" in args:
            renderer_cpu_pct += cpu_pct
            renderer_cpu_sec += cpu_sec
            renderer_rss_mb += rss_mb
        else:
            other_cpu_pct += cpu_pct

    return ProcessSample(
        ts=time.monotonic(),
        total_cpu_pct=total_cpu_pct,
        renderer_cpu_pct=renderer_cpu_pct,
        gpu_cpu_pct=gpu_cpu_pct,
        other_cpu_pct=other_cpu_pct,
        total_cpu_sec=total_cpu_sec,
        renderer_cpu_sec=renderer_cpu_sec,
        gpu_cpu_sec=gpu_cpu_sec,
        total_rss_mb=total_rss_mb,
        renderer_rss_mb=renderer_rss_mb,
        gpu_rss_mb=gpu_rss_mb,
        proc_count=len(tree),
    )


class ProcessTreeSampler:
    """Background thread sampling Chromium process tree every 250ms."""

    def __init__(self, root_pids: set[int], interval_s: float = 0.25):
        self.root_pids = set(root_pids)
        self.interval_s = interval_s
        self.samples: list[ProcessSample] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self.samples.clear()
        self._stop.clear()
        self.samples.append(_snapshot_process_tree(self.root_pids))

        def _loop() -> None:
            while not self._stop.wait(self.interval_s):
                try:
                    self.samples.append(_snapshot_process_tree(self.root_pids))
                except Exception:
                    pass

        self._thread = threading.Thread(target=_loop, daemon=True)
        self._thread.start()

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        try:
            self.samples.append(_snapshot_process_tree(self.root_pids))
        except Exception:
            pass
        return self.summarize()

    def summarize(self) -> dict[str, Any]:
        if not self.samples:
            return {
                "sample_count": 0,
                "duration_s": 0.0,
                "cpu_total_mean_pct": 0.0,
                "cpu_total_peak_pct": 0.0,
                "cpu_renderer_mean_pct": 0.0,
                "cpu_gpu_mean_pct": 0.0,
                "cpu_seconds_total": 0.0,
                "cpu_seconds_renderer": 0.0,
                "cpu_seconds_gpu": 0.0,
                "effective_cpu_pct_from_cputime": 0.0,
                "rss_mean_mb": 0.0,
                "rss_peak_mb": 0.0,
                "rss_renderer_peak_mb": 0.0,
                "rss_gpu_peak_mb": 0.0,
            }
        first = self.samples[0]
        last = self.samples[-1]
        dur = max(0.05, last.ts - first.ts)
        # Note: child workers that exit mid-phase can cause monotonic dips; accumulate positive deltas
        # between consecutive snapshots or use max(last - first, 0). Use last - first when proc_count stable,
        # guarding against short-lived worker churn via max(0, last - first).
        cpu_s_total = max(0.0, last.total_cpu_sec - first.total_cpu_sec)
        cpu_s_rend = max(0.0, last.renderer_cpu_sec - first.renderer_cpu_sec)
        cpu_s_gpu = max(0.0, last.gpu_cpu_sec - first.gpu_cpu_sec)
        # Exclude the t=0 boundary sample when averaging instantaneous %CPU if >2 samples exist
        body = self.samples[1:] if len(self.samples) > 2 else self.samples
        return {
            "sample_count": len(self.samples),
            "duration_s": round(dur, 2),
            "cpu_total_mean_pct": round(statistics.mean(s.total_cpu_pct for s in body), 2),
            "cpu_total_peak_pct": round(max(s.total_cpu_pct for s in body), 2),
            "cpu_renderer_mean_pct": round(statistics.mean(s.renderer_cpu_pct for s in body), 2),
            "cpu_gpu_mean_pct": round(statistics.mean(s.gpu_cpu_pct for s in body), 2),
            "cpu_seconds_total": round(cpu_s_total, 3),
            "cpu_seconds_renderer": round(cpu_s_rend, 3),
            "cpu_seconds_gpu": round(cpu_s_gpu, 3),
            "effective_cpu_pct_from_cputime": round((cpu_s_total / dur) * 100.0, 2),
            "rss_mean_mb": round(statistics.mean(s.total_rss_mb for s in body), 1),
            "rss_peak_mb": round(max(s.total_rss_mb for s in body), 1),
            "rss_renderer_peak_mb": round(max(s.renderer_rss_mb for s in body), 1),
            "rss_gpu_peak_mb": round(max(s.gpu_rss_mb for s in body), 1),
        }


# Lightweight, 100% identical telemetry script injected into BOTH v0.1.3 and v0.1.4.
# Zero wakeups during idle: rAF recorder ONLY runs when explicitly started for stress phase.
TELEMETRY_INIT_JS = r"""
(() => {
  const bench = {
    bootTs: performance.now(),
    firstDrawTs: null,
    drawCalls: 0,
    frameBuckets: new Set(),
    rafRunning: false,
    rafId: 0,
    rafLastTs: 0,
    frameDeltas: [],
    longTasks: [],
    workerSpawns: 0,
    tileFetches: [],
    webglInfo: null,
  };

  // 1. Passive WebGL draw-call & distinct-frame-bucket counter (ZERO extra wakeups!)
  const hookGlProto = (proto) => {
    if (!proto || proto.__nsBenchHooked) return;
    proto.__nsBenchHooked = true;
    for (const fnName of ['drawElements', 'drawArrays', 'drawElementsInstanced', 'drawArraysInstanced']) {
      const orig = proto[fnName];
      if (typeof orig !== 'function') continue;
      proto[fnName] = function(...args) {
        const now = performance.now();
        if (bench.firstDrawTs === null) {
          bench.firstDrawTs = now;
          try {
            const dbg = this.getExtension('WEBGL_debug_renderer_info');
            bench.webglInfo = {
              version: this.getParameter(this.VERSION),
              renderer: dbg ? this.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : this.getParameter(this.RENDERER),
              vendor: dbg ? this.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : this.getParameter(this.VENDOR),
            };
          } catch {}
        }
        bench.drawCalls += 1;
        bench.frameBuckets.add(Math.floor(now / 14));
        return orig.apply(this, args);
      };
    }
  };
  if (typeof WebGL2RenderingContext !== 'undefined') hookGlProto(WebGL2RenderingContext.prototype);
  if (typeof WebGLRenderingContext !== 'undefined') hookGlProto(WebGLRenderingContext.prototype);

  // 2. Track Web Worker spawns (captures CPU relief worker vs GPU shader)
  if (typeof Worker === 'function') {
    const OrigWorker = Worker;
    window.Worker = new Proxy(OrigWorker, {
      construct(target, args, newTarget) {
        bench.workerSpawns += 1;
        return Reflect.construct(target, args, newTarget);
      },
    });
  }

  // 3. Long Tasks observer (>50ms main-thread blocking)
  if (typeof PerformanceObserver !== 'undefined') {
    try {
      const ltObs = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          bench.longTasks.push({ start: entry.startTime, duration: entry.duration });
        }
      });
      ltObs.observe({ entryTypes: ['longtask'] });
    } catch {}
    try {
      const resObs = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          if (entry.name.includes('/tiles/') || entry.name.includes('/content/')) {
            bench.tileFetches.push({
              name: entry.name.slice(-64),
              duration: entry.duration,
              transferSize: entry.transferSize || 0,
            });
          }
        }
      });
      resObs.observe({ entryTypes: ['resource'] });
    } catch {}
  }

  bench.startRaf = () => {
    bench.frameDeltas = [];
    bench.rafLastTs = 0;
    bench.rafRunning = true;
    const tick = (ts) => {
      if (!bench.rafRunning) return;
      if (bench.rafLastTs > 0) {
        const dt = ts - bench.rafLastTs;
        if (dt > 0 && dt < 5000) bench.frameDeltas.push(dt);
      }
      bench.rafLastTs = ts;
      bench.rafId = requestAnimationFrame(tick);
    };
    bench.rafId = requestAnimationFrame(tick);
  };

  bench.stopRaf = () => {
    bench.rafRunning = false;
    if (bench.rafId) {
      cancelAnimationFrame(bench.rafId);
      bench.rafId = 0;
    }
    return bench.frameDeltas.slice();
  };

  bench.resetPhaseCounters = () => {
    bench.drawCalls = 0;
    bench.frameBuckets.clear();
    bench.longTasks = [];
    bench.tileFetches = [];
  };

  bench.snapshotPhase = () => {
    const mem = performance.memory ? +(performance.memory.usedJSHeapSize / (1024 * 1024)).toFixed(1) : null;
    const v014Perf = window.__NOSIGNAL_PERF__ ? window.__NOSIGNAL_PERF__.getSnapshot() : null;
    return {
      drawCalls: bench.drawCalls,
      distinctFrames: bench.frameBuckets.size,
      longTasks: bench.longTasks.slice(),
      tileFetches: bench.tileFetches.slice(),
      workerSpawns: bench.workerSpawns,
      jsHeapMb: mem,
      firstDrawMs: bench.firstDrawTs !== null ? +(bench.firstDrawTs - bench.bootTs).toFixed(1) : null,
      webglInfo: bench.webglInfo,
      v014Perf,
    };
  };

  window.__NS_BENCH__ = bench;
})();
"""


def _chromium_pids() -> set[int]:
    r = subprocess.run(
        ["pgrep", "-f", "chrome-headless-shell|Chromium"],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        return set()
    return {int(x) for x in r.stdout.split() if x.isdigit()}


def _summarize_frames(frame_deltas: list[float]) -> dict[str, Any]:
    if not frame_deltas:
        return {
            "samples": 0,
            "fps_mean": 0.0,
            "fps_p50": 0.0,
            "fps_p5": 0.0,
            "frame_ms_p50": 0.0,
            "frame_ms_p95": 0.0,
            "frame_ms_p99": 0.0,
            "jank_gt_33ms": 0,
            "jank_gt_50ms": 0,
            "jank_pct_gt_33ms": 0.0,
        }
    avg_ms = statistics.mean(frame_deltas)
    p50_ms = compute_percentile(frame_deltas, 0.50)
    p95_ms = compute_percentile(frame_deltas, 0.95)
    p99_ms = compute_percentile(frame_deltas, 0.99)
    # P5 FPS corresponds to P95 frame time (slowest 5% of frames)
    fps_mean = 1000.0 / avg_ms if avg_ms > 0 else 0.0
    fps_p50 = 1000.0 / p50_ms if p50_ms > 0 else 0.0
    fps_p5 = 1000.0 / p95_ms if p95_ms > 0 else 0.0
    j33 = sum(1 for d in frame_deltas if d > 33.33)
    j50 = sum(1 for d in frame_deltas if d > 50.0)
    return {
        "samples": len(frame_deltas),
        "fps_mean": round(fps_mean, 2),
        "fps_p50": round(fps_p50, 2),
        "fps_p5": round(fps_p5, 2),
        "frame_ms_p50": round(p50_ms, 2),
        "frame_ms_p95": round(p95_ms, 2),
        "frame_ms_p99": round(p99_ms, 2),
        "jank_gt_33ms": j33,
        "jank_gt_50ms": j50,
        "jank_pct_gt_33ms": round((j33 / len(frame_deltas)) * 100.0, 2),
    }


def _summarize_tiles(tile_fetches: list[dict[str, Any]]) -> dict[str, Any]:
    durs = [float(t["duration"]) for t in tile_fetches if isinstance(t.get("duration"), (int, float))]
    if not durs:
        return {"count": 0, "p50_ms": 0.0, "p95_ms": 0.0, "mean_ms": 0.0}
    return {
        "count": len(durs),
        "p50_ms": round(compute_percentile(durs, 0.50), 2),
        "p95_ms": round(compute_percentile(durs, 0.95), 2),
        "mean_ms": round(statistics.mean(durs), 2),
    }


def _run_single_trial(
    label: str,
    run_idx: int,
    viewer_zim: Path,
    real_zims_dir: Path,
    node_bin: Path,
    stress_secs: float,
    idle_secs: float,
) -> dict[str, Any]:
    """Execute one completely isolated A or B run (all 4 phases)."""
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory(prefix=f"ns_perf_{label}_{run_idx}_") as tmp:
        tmp_path = Path(tmp)
        zims_stage = tmp_path / "zims"
        state_dir = tmp_path / "state"
        mounted_zims = stage_readonly_zims(real_zims_dir, viewer_zim, zims_stage)

        with LocalMeshServer(node_bin, zims_stage, state_dir) as srv:
            viewer_url = f"{srv.base_url}/content/openmapzim_viewer/index.html?embed=desktop"

            with sync_playwright() as pw:
                before_pids = _chromium_pids()
                browser = pw.chromium.launch(
                    headless=True,
                    args=[
                        "--enable-webgl",
                        "--ignore-gpu-blocklist",
                        "--use-gl=angle",
                        "--use-angle=metal" if sys.platform == "darwin" else "--use-angle=swiftshader",
                        "--disable-background-timer-throttling",
                        "--disable-renderer-backgrounding",
                    ],
                )
                try:
                    context = browser.new_context(viewport={"width": VIEWPORT_W, "height": VIEWPORT_H})
                    page = context.new_page()
                    page.add_init_script(TELEMETRY_INIT_JS)

                    page_errors: list[str] = []
                    page.on("pageerror", lambda err: page_errors.append(str(err)))

                    # Discover exact Chromium root PIDs for this instance
                    time.sleep(0.3)
                    root_pids = _chromium_pids() - before_pids
                    if not root_pids:
                        root_pids = _chromium_pids()

                    # --- PHASE 1: Cold Load & First Frame (ms) ---
                    t_nav = time.perf_counter()
                    page.goto(viewer_url, wait_until="domcontentloaded", timeout=30_000)
                    page.wait_for_selector("canvas.maplibregl-canvas", timeout=20_000)

                    # Fly immediately to St. Petersburg / Tampa Bay (z12.6)
                    page.evaluate(
                        """([lon, lat]) => {
                          window.postMessage({ type: 'nosignal:set-view-mode', mode: '3d-hybrid' }, window.location.origin);
                          window.postMessage({ type: 'nosignal:fly-to', center: [lon, lat], zoom: 12.6, pitch: 55 }, window.location.origin);
                        }""",
                        list(ST_PETE_CENTER),
                    )
                    # Wait until first WebGL draw AND network/render idle (~2 quiet draw-call checks)
                    page.wait_for_function("() => (window.__NS_BENCH__?.drawCalls || 0) >= 3", timeout=20_000)
                    first_frame_ms = round((time.perf_counter() - t_nav) * 1000.0, 1)

                    # Wait until tiles settle (no new draw calls for 700ms, max 12s)
                    idle_deadline = time.perf_counter() + 12.0
                    prev_draws = -1
                    quiet_since = time.perf_counter()
                    while time.perf_counter() < idle_deadline:
                        cur_draws = int(page.evaluate("() => window.__NS_BENCH__.drawCalls"))
                        if cur_draws != prev_draws:
                            prev_draws = cur_draws
                            quiet_since = time.perf_counter()
                        elif time.perf_counter() - quiet_since >= 0.75:
                            break
                        time.sleep(0.15)
                    cold_load_idle_ms = round((time.perf_counter() - t_nav) * 1000.0, 1)
                    phase1_snap = page.evaluate("() => window.__NS_BENCH__.snapshotPhase()")

                    # --- PHASE 2: Heavy Interactive 3D Stress Flight (15s) ---
                    # Scripted waypoints cycling: 3D Hybrid -> 3D LiDAR -> Topo -> Marine (Egmont Channel z16)
                    waypoints = [
                        (0.00, "3d-hybrid", (-82.620, 27.790), 12.8, 55),
                        (0.08, "3d-hybrid", (-82.642, 27.782), 13.1, 58),
                        (0.16, "3d-hybrid", (-82.662, 27.772), 13.4, 55),
                        (0.24, "3d-hybrid", (-82.635, 27.798), 13.0, 52),
                        (0.30, "3d-lidar",  (-82.620, 27.790), 13.0, 60),
                        (0.38, "3d-lidar",  (-82.655, 27.775), 13.5, 62),
                        (0.46, "3d-lidar",  (-82.610, 27.808), 13.8, 58),
                        (0.54, "topo",      (-82.620, 27.790), 12.6, 0),
                        (0.62, "topo",      (-82.585, 27.765), 13.2, 0),
                        (0.70, "topo",      (-82.645, 27.810), 13.0, 0),
                        (0.75, "marine",    (-82.758, 27.607), 15.6, 0),
                        (0.83, "marine",    (-82.750, 27.612), 16.0, 0),
                        (0.91, "marine",    (-82.742, 27.618), 16.2, 0),
                    ]
                    page.evaluate("() => { window.__NS_BENCH__.resetPhaseCounters(); window.__NS_BENCH__.startRaf(); }")
                    stress_sampler = ProcessTreeSampler(root_pids, interval_s=0.25)
                    stress_sampler.start()
                    t_stress_start = time.perf_counter()
                    next_wp = 0
                    last_mode = ""
                    while True:
                        elapsed = time.perf_counter() - t_stress_start
                        if elapsed >= stress_secs:
                            break
                        frac = elapsed / max(0.1, stress_secs)
                        while next_wp < len(waypoints) and frac >= waypoints[next_wp][0]:
                            _, mode, (lon, lat), zm, pitch = waypoints[next_wp]
                            if mode != last_mode:
                                page.evaluate(
                                    "(m) => window.postMessage({ type: 'nosignal:set-view-mode', mode: m }, window.location.origin)",
                                    mode,
                                )
                                last_mode = mode
                            page.evaluate(
                                "([lon, lat, z, p]) => window.postMessage({ type: 'nosignal:fly-to', center: [lon, lat], zoom: z, pitch: p }, window.location.origin)",
                                [lon, lat, zm, pitch],
                            )
                            next_wp += 1
                        # Also perform real mouse-wheel / smooth pan ticks between waypoints to keep GPU busy
                        page.mouse.move(720, 450)
                        page.mouse.down()
                        page.mouse.move(720 + int(24 * math.sin(elapsed * 2.2)), 450 + int(16 * math.cos(elapsed * 1.9)), steps=4)
                        page.mouse.up()
                        time.sleep(0.18)

                    frame_deltas = page.evaluate("() => window.__NS_BENCH__.stopRaf()")
                    stress_proc = stress_sampler.stop()
                    stress_snap = page.evaluate("() => window.__NS_BENCH__.snapshotPhase()")
                    stress_frames = _summarize_frames(frame_deltas)
                    stress_lt = stress_snap["longTasks"]
                    stress_lt_total = round(sum(x["duration"] for x in stress_lt), 1)
                    stress_lt_max = round(max((x["duration"] for x in stress_lt), default=0.0), 1)
                    stress_tiles = _summarize_tiles(stress_snap["tileFetches"])

                    # --- PHASE 3a: Steady-State Idle Power — 3D Hybrid (15s stationary, ZERO rAF loop!) ---
                    page.evaluate(
                        """([lon, lat]) => {
                          window.postMessage({ type: 'nosignal:set-view-mode', mode: '3d-hybrid' }, window.location.origin);
                          window.postMessage({ type: 'nosignal:fly-to', center: [lon, lat], zoom: 12.8, pitch: 55 }, window.location.origin);
                        }""",
                        list(ST_PETE_CENTER),
                    )
                    time.sleep(2.6)
                    page.evaluate("() => window.__NS_BENCH__.resetPhaseCounters()")
                    idle_3d_sampler = ProcessTreeSampler(root_pids, interval_s=0.25)
                    idle_3d_sampler.start()
                    time.sleep(idle_secs)
                    idle_3d_proc = idle_3d_sampler.stop()
                    idle_3d_snap = page.evaluate("() => window.__NS_BENCH__.snapshotPhase()")

                    # --- PHASE 3b: Steady-State Idle Power — Marine S-102 (15s stationary, ZERO rAF loop!) ---
                    page.evaluate(
                        """([lon, lat]) => {
                          window.postMessage({ type: 'nosignal:set-view-mode', mode: 'marine' }, window.location.origin);
                          window.postMessage({ type: 'nosignal:fly-to', center: [lon, lat], zoom: 16.0, pitch: 0 }, window.location.origin);
                        }""",
                        list(EGMONT_CENTER),
                    )
                    time.sleep(3.0)
                    page.evaluate("() => window.__NS_BENCH__.resetPhaseCounters()")
                    idle_mar_sampler = ProcessTreeSampler(root_pids, interval_s=0.25)
                    idle_mar_sampler.start()
                    time.sleep(idle_secs)
                    idle_mar_proc = idle_mar_sampler.stop()
                    idle_mar_snap = page.evaluate("() => window.__NS_BENCH__.snapshotPhase()")

                    total_cpu_s = round(
                        stress_proc["cpu_seconds_total"]
                        + idle_3d_proc["cpu_seconds_total"]
                        + idle_mar_proc["cpu_seconds_total"],
                        3,
                    )

                    return {
                        "label": label,
                        "run_idx": run_idx,
                        "mounted_zim_count": len(mounted_zims),
                        "webgl": phase1_snap.get("webglInfo") or stress_snap.get("webglInfo"),
                        "page_errors": page_errors,
                        "cold_load": {
                            "first_frame_ms": first_frame_ms,
                            "cold_load_idle_ms": cold_load_idle_ms,
                            "tiles": _summarize_tiles(phase1_snap["tileFetches"]),
                            "worker_spawns": phase1_snap["workerSpawns"],
                        },
                        "stress_flight": {
                            **stress_frames,
                            "long_tasks_count": len(stress_lt),
                            "long_tasks_total_ms": stress_lt_total,
                            "long_tasks_max_ms": stress_lt_max,
                            "draw_calls": stress_snap["drawCalls"],
                            "worker_spawns": stress_snap["workerSpawns"],
                            "js_heap_mb": stress_snap["jsHeapMb"],
                            "tiles": stress_tiles,
                            "proc": stress_proc,
                            "v014_perf": stress_snap.get("v014Perf"),
                        },
                        "idle_3d_hybrid": {
                            "idle_gpu_paint_fps": round(idle_3d_snap["distinctFrames"] / max(0.1, idle_secs), 2),
                            "idle_draw_calls": idle_3d_snap["drawCalls"],
                            "js_heap_mb": idle_3d_snap["jsHeapMb"],
                            "proc": idle_3d_proc,
                        },
                        "idle_marine_s102": {
                            "idle_gpu_paint_fps": round(idle_mar_snap["distinctFrames"] / max(0.1, idle_secs), 2),
                            "idle_draw_calls": idle_mar_snap["drawCalls"],
                            "js_heap_mb": idle_mar_snap["jsHeapMb"],
                            "proc": idle_mar_proc,
                        },
                        "energy_proxy": {
                            "active_cpu_seconds": stress_proc["cpu_seconds_total"],
                            "idle_3d_cpu_seconds": idle_3d_proc["cpu_seconds_total"],
                            "idle_marine_cpu_seconds": idle_mar_proc["cpu_seconds_total"],
                            "combined_cpu_seconds": total_cpu_s,
                        },
                    }
                finally:
                    browser.close()


def aggregate_trials(trials: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute mean & median across repeated A or B trials."""
    def _mean(path_fn) -> float:
        vals = [float(path_fn(t)) for t in trials if path_fn(t) is not None]
        return round(statistics.mean(vals), 2) if vals else 0.0

    def _med(path_fn) -> float:
        vals = [float(path_fn(t)) for t in trials if path_fn(t) is not None]
        return round(statistics.median(vals), 2) if vals else 0.0

    return {
        "trial_count": len(trials),
        "cold_first_frame_ms": _mean(lambda t: t["cold_load"]["first_frame_ms"]),
        "cold_idle_ms": _mean(lambda t: t["cold_load"]["cold_load_idle_ms"]),
        "stress_fps_mean": _mean(lambda t: t["stress_flight"]["fps_mean"]),
        "stress_fps_p5": _mean(lambda t: t["stress_flight"]["fps_p5"]),
        "stress_fps_p50": _mean(lambda t: t["stress_flight"]["fps_p50"]),
        "stress_frame_p50_ms": _mean(lambda t: t["stress_flight"]["frame_ms_p50"]),
        "stress_frame_p95_ms": _mean(lambda t: t["stress_flight"]["frame_ms_p95"]),
        "stress_frame_p99_ms": _mean(lambda t: t["stress_flight"]["frame_ms_p99"]),
        "stress_jank_gt_33ms": _mean(lambda t: t["stress_flight"]["jank_gt_33ms"]),
        "stress_jank_gt_50ms": _mean(lambda t: t["stress_flight"]["jank_gt_50ms"]),
        "stress_jank_pct": _mean(lambda t: t["stress_flight"]["jank_pct_gt_33ms"]),
        "stress_long_tasks_count": _mean(lambda t: t["stress_flight"]["long_tasks_count"]),
        "stress_long_tasks_ms": _mean(lambda t: t["stress_flight"]["long_tasks_total_ms"]),
        "stress_cpu_total_mean_pct": _mean(lambda t: t["stress_flight"]["proc"]["cpu_total_mean_pct"]),
        "stress_cpu_total_peak_pct": _mean(lambda t: t["stress_flight"]["proc"]["cpu_total_peak_pct"]),
        "stress_cpu_renderer_pct": _mean(lambda t: t["stress_flight"]["proc"]["cpu_renderer_mean_pct"]),
        "stress_cpu_gpu_pct": _mean(lambda t: t["stress_flight"]["proc"]["cpu_gpu_mean_pct"]),
        "stress_cpu_seconds": _mean(lambda t: t["stress_flight"]["proc"]["cpu_seconds_total"]),
        "stress_rss_peak_mb": _mean(lambda t: t["stress_flight"]["proc"]["rss_peak_mb"]),
        "stress_rss_mean_mb": _mean(lambda t: t["stress_flight"]["proc"]["rss_mean_mb"]),
        "stress_js_heap_mb": _mean(lambda t: t["stress_flight"]["js_heap_mb"]),
        "stress_tile_p50_ms": _mean(lambda t: t["stress_flight"]["tiles"]["p50_ms"]),
        "stress_tile_p95_ms": _mean(lambda t: t["stress_flight"]["tiles"]["p95_ms"]),
        "stress_worker_spawns": _mean(lambda t: t["stress_flight"]["worker_spawns"]),
        "idle_3d_cpu_pct": _mean(lambda t: t["idle_3d_hybrid"]["proc"]["cpu_total_mean_pct"]),
        "idle_3d_gpu_pct": _mean(lambda t: t["idle_3d_hybrid"]["proc"]["cpu_gpu_mean_pct"]),
        "idle_3d_cpu_seconds": _mean(lambda t: t["idle_3d_hybrid"]["proc"]["cpu_seconds_total"]),
        "idle_3d_paint_fps": _mean(lambda t: t["idle_3d_hybrid"]["idle_gpu_paint_fps"]),
        "idle_marine_cpu_pct": _mean(lambda t: t["idle_marine_s102"]["proc"]["cpu_total_mean_pct"]),
        "idle_marine_gpu_pct": _mean(lambda t: t["idle_marine_s102"]["proc"]["cpu_gpu_mean_pct"]),
        "idle_marine_cpu_seconds": _mean(lambda t: t["idle_marine_s102"]["proc"]["cpu_seconds_total"]),
        "idle_marine_paint_fps": _mean(lambda t: t["idle_marine_s102"]["idle_gpu_paint_fps"]),
        "combined_cpu_seconds": _mean(lambda t: t["energy_proxy"]["combined_cpu_seconds"]),
        "combined_cpu_seconds_median": _med(lambda t: t["energy_proxy"]["combined_cpu_seconds"]),
    }


def compute_deltas(old_agg: dict[str, Any], new_agg: dict[str, Any]) -> dict[str, float | None]:
    """Compute positive-% improvement deltas for every headline metric."""
    return {
        "cold_load_idle_pct": pct_delta(old_agg["cold_idle_ms"], new_agg["cold_idle_ms"], lower_is_better=True),
        "stress_fps_mean_pct": pct_delta(old_agg["stress_fps_mean"], new_agg["stress_fps_mean"], lower_is_better=False),
        "stress_fps_p5_pct": pct_delta(old_agg["stress_fps_p5"], new_agg["stress_fps_p5"], lower_is_better=False),
        "stress_frame_p95_pct": pct_delta(old_agg["stress_frame_p95_ms"], new_agg["stress_frame_p95_ms"], lower_is_better=True),
        "stress_jank_pct": pct_delta(old_agg["stress_jank_gt_33ms"], new_agg["stress_jank_gt_33ms"], lower_is_better=True),
        "stress_long_tasks_ms_pct": pct_delta(old_agg["stress_long_tasks_ms"], new_agg["stress_long_tasks_ms"], lower_is_better=True),
        "stress_cpu_total_pct": pct_delta(old_agg["stress_cpu_total_mean_pct"], new_agg["stress_cpu_total_mean_pct"], lower_is_better=True),
        "stress_cpu_seconds_pct": pct_delta(old_agg["stress_cpu_seconds"], new_agg["stress_cpu_seconds"], lower_is_better=True),
        "idle_3d_cpu_seconds_pct": pct_delta(old_agg["idle_3d_cpu_seconds"], new_agg["idle_3d_cpu_seconds"], lower_is_better=True),
        "idle_marine_cpu_seconds_pct": pct_delta(old_agg["idle_marine_cpu_seconds"], new_agg["idle_marine_cpu_seconds"], lower_is_better=True),
        "combined_energy_savings_pct": pct_delta(old_agg["combined_cpu_seconds"], new_agg["combined_cpu_seconds"], lower_is_better=True),
        "rss_peak_reduction_pct": pct_delta(old_agg["stress_rss_peak_mb"], new_agg["stress_rss_peak_mb"], lower_is_better=True),
    }


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/System/Library/Fonts/SFNS.ttf",
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def render_comparison_chart(report: dict[str, Any], out_png: Path) -> Path:
    """Render a crisp 2400x1440 publication-grade 6-panel A/B benchmark dashboard via Pillow."""
    W, H = 2400, 1440
    BG = (15, 20, 26)
    CARD = (23, 30, 39)
    BORDER = (44, 56, 72)
    GRID = (36, 46, 60)
    TEXT = (238, 243, 248)
    MUTED = (148, 163, 184)
    OLD_COL = (224, 108, 92)    # Coral-red for v0.1.3 CPU relief
    NEW_COL = (52, 211, 153)    # Emerald-green for v0.1.4 GPU relief
    BADGE_POS = (16, 85, 62)
    BADGE_POS_TXT = (110, 231, 183)
    BADGE_NEU = (55, 65, 81)
    BADGE_NEU_TXT = (226, 232, 240)

    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    f_title = _load_font(44, bold=True)
    f_sub = _load_font(22, bold=False)
    f_card_title = _load_font(26, bold=True)
    f_badge = _load_font(20, bold=True)
    f_val = _load_font(22, bold=True)
    f_label = _load_font(19, bold=False)
    f_foot = _load_font(17, bold=False)

    old_agg = report["summary"]["old_v013"]
    new_agg = report["summary"]["new_v014"]
    deltas = report["summary"]["deltas"]
    old_meta = report["builds"]["old_v013"]
    new_meta = report["builds"]["new_v014"]

    # Header
    draw.text((64, 38), "NoSignalMaps A/B Performance & Power Benchmark", fill=TEXT, font=f_title)
    draw.text(
        (64, 94),
        f"v0.1.3 (MapLibre {old_meta['maplibre_version']} · CPU Relief Worker)  vs  "
        f"v0.1.4 (MapLibre {new_meta['maplibre_version']} · GPU rgba-cm-v2 + MLT)  ·  "
        f"{report['config']['rounds']}× Alternating A/B Runs  ·  1440×900 Real Florida + Tampa Bay + S-102 ZIMs",
        fill=MUTED,
        font=f_sub,
    )

    # Legend pills top-right
    draw.rounded_rectangle((1710, 44, 2005, 88), radius=10, fill=CARD, outline=BORDER, width=2)
    draw.rounded_rectangle((1728, 56, 1756, 76), radius=4, fill=OLD_COL)
    draw.text((1768, 54), f"OLD v0.1.3 ({old_meta['maplibre_version']})", fill=TEXT, font=f_label)

    draw.rounded_rectangle((2025, 44, 2336, 88), radius=10, fill=CARD, outline=BORDER, width=2)
    draw.rounded_rectangle((2043, 56, 2071, 76), radius=4, fill=NEW_COL)
    draw.text((2083, 54), f"NEW v0.1.4 ({new_meta['maplibre_version']})", fill=TEXT, font=f_label)

    def _badge_text(delta: float | None, verb_pos: str, verb_neg: str) -> tuple[str, tuple[int, int, int], tuple[int, int, int]]:
        if delta is None:
            return ("n/a", BADGE_NEU, BADGE_NEU_TXT)
        if delta >= 0.5:
            return (f"{delta:+.1f}% {verb_pos}", BADGE_POS, BADGE_POS_TXT)
        if delta <= -0.5:
            return (f"{delta:+.1f}% {verb_neg}", (102, 38, 38), (252, 165, 165))
        return ("~Parity", BADGE_NEU, BADGE_NEU_TXT)

    panels = [
        {
            "title": "1. Stress Flight FPS",
            "sub": "Higher is better · 15s scripted 3D/Topo/Marine flight",
            "badge": _badge_text(deltas.get("stress_fps_mean_pct"), "faster", "slower"),
            "unit": "fps",
            "groups": [
                ("Mean FPS", old_agg["stress_fps_mean"], new_agg["stress_fps_mean"]),
                ("P50 FPS", old_agg["stress_fps_p50"], new_agg["stress_fps_p50"]),
                ("P5 Low FPS", old_agg["stress_fps_p5"], new_agg["stress_fps_p5"]),
            ],
        },
        {
            "title": "2. Frame Latency & Jank",
            "sub": f"Lower is better (ms) · {deltas.get('stress_jank_pct') or 0:.0f}% fewer >33ms jank frames",
            "badge": _badge_text(pct_delta(old_agg["stress_frame_p99_ms"], new_agg["stress_frame_p99_ms"], True), "lower P99", "higher"),
            "unit": "ms",
            "groups": [
                ("P50 Frame", old_agg["stress_frame_p50_ms"], new_agg["stress_frame_p50_ms"]),
                ("P95 Frame", old_agg["stress_frame_p95_ms"], new_agg["stress_frame_p95_ms"]),
                ("P99 Frame", old_agg["stress_frame_p99_ms"], new_agg["stress_frame_p99_ms"]),
            ],
        },
        {
            "title": "3. Active 3D Stress CPU %",
            "sub": "Lower is better · full Chromium tree (250ms ps sampling)",
            "badge": _badge_text(deltas.get("stress_cpu_total_pct"), "less CPU", "more CPU"),
            "unit": "%",
            "groups": [
                ("Total Mean", old_agg["stress_cpu_total_mean_pct"], new_agg["stress_cpu_total_mean_pct"]),
                ("Renderer", old_agg["stress_cpu_renderer_pct"], new_agg["stress_cpu_renderer_pct"]),
                ("GPU Proc", old_agg["stress_cpu_gpu_pct"], new_agg["stress_cpu_gpu_pct"]),
            ],
        },
        {
            "title": "4. Steady-State Idle CPU %",
            "sub": "Lower is better · 15s stationary (zero rAF spin)",
            "badge": _badge_text(deltas.get("idle_3d_cpu_seconds_pct"), "3D idle saved", "higher"),
            "unit": "%",
            "groups": [
                ("3D Hybrid", old_agg["idle_3d_cpu_pct"], new_agg["idle_3d_cpu_pct"]),
                ("3D GPU", old_agg["idle_3d_gpu_pct"], new_agg["idle_3d_gpu_pct"]),
                ("Marine S-102", old_agg["idle_marine_cpu_pct"], new_agg["idle_marine_cpu_pct"]),
            ],
        },
        {
            "title": "5. CPU-Seconds Energy Proxy",
            "sub": "Lower is better (CPU-s) · active + stationary battery load",
            "badge": _badge_text(deltas.get("combined_energy_savings_pct"), "energy saved", "higher"),
            "unit": "s",
            "groups": [
                ("Active 15s", old_agg["stress_cpu_seconds"], new_agg["stress_cpu_seconds"]),
                ("Idle 3D 15s", old_agg["idle_3d_cpu_seconds"], new_agg["idle_3d_cpu_seconds"]),
                ("Idle Mar 15s", old_agg["idle_marine_cpu_seconds"], new_agg["idle_marine_cpu_seconds"]),
                ("Total", old_agg["combined_cpu_seconds"], new_agg["combined_cpu_seconds"]),
            ],
        },
        {
            "title": "6. Memory Footprint (MB)",
            "sub": (
                f"Lower is better · {pct_delta(old_agg['stress_js_heap_mb'], new_agg['stress_js_heap_mb'], True) or 0:.1f}% less JS Heap"
            ),
            "badge": _badge_text(deltas.get("rss_peak_reduction_pct"), "less RSS", "more RSS"),
            "unit": "MB",
            "groups": [
                ("Peak RSS", old_agg["stress_rss_peak_mb"], new_agg["stress_rss_peak_mb"]),
                ("Mean RSS", old_agg["stress_rss_mean_mb"], new_agg["stress_rss_mean_mb"]),
                ("JS Heap", old_agg["stress_js_heap_mb"], new_agg["stress_js_heap_mb"]),
            ],
        },
    ]

    pad_x = 64
    gap = 32
    card_w = (W - 2 * pad_x - 2 * gap) // 3
    card_h = 560
    top_y = 148

    for idx, panel in enumerate(panels):
        col = idx % 3
        row = idx // 3
        x0 = pad_x + col * (card_w + gap)
        y0 = top_y + row * (card_h + gap)
        x1 = x0 + card_w
        y1 = y0 + card_h

        draw.rounded_rectangle((x0, y0, x1, y1), radius=16, fill=CARD, outline=BORDER, width=2)
        draw.text((x0 + 24, y0 + 20), panel["title"], fill=TEXT, font=f_card_title)
        draw.text((x0 + 24, y0 + 54), panel["sub"], fill=MUTED, font=f_foot)

        b_txt, b_bg, b_fg = panel["badge"]
        bb = draw.textbbox((0, 0), b_txt, font=f_badge)
        bw = (bb[2] - bb[0]) + 24
        bh = 34
        bx0 = x1 - 24 - bw
        by0 = y0 + 18
        draw.rounded_rectangle((bx0, by0, bx0 + bw, by0 + bh), radius=8, fill=b_bg)
        draw.text((bx0 + 12, by0 + 5), b_txt, fill=b_fg, font=f_badge)

        plot_x0 = x0 + 36
        plot_x1 = x1 - 28
        plot_y0 = y0 + 110
        plot_y1 = y1 - 74
        plot_h = plot_y1 - plot_y0

        groups = panel["groups"]
        max_v = max([v for _, a, b in groups for v in (a, b)] + [1.0]) * 1.18

        # Horizontal gridlines
        for g in range(5):
            gy = int(plot_y1 - (g / 4.0) * plot_h)
            draw.line((plot_x0, gy, plot_x1, gy), fill=GRID, width=1)

        n = len(groups)
        group_w = (plot_x1 - plot_x0) / max(1, n)
        bar_w = min(68, int(group_w * 0.34))
        bar_gap = max(8, int(bar_w * 0.18))

        for gi, (g_label, v_old, v_new) in enumerate(groups):
            cx = plot_x0 + (gi + 0.5) * group_w
            ox0 = int(cx - bar_gap / 2 - bar_w)
            ox1 = ox0 + bar_w
            nx0 = int(cx + bar_gap / 2)
            nx1 = nx0 + bar_w

            oh = max(3, int((v_old / max_v) * plot_h)) if v_old > 0 else 2
            nh = max(3, int((v_new / max_v) * plot_h)) if v_new > 0 else 2

            draw.rounded_rectangle((ox0, plot_y1 - oh, ox1, plot_y1), radius=6, fill=OLD_COL)
            draw.rounded_rectangle((nx0, plot_y1 - nh, nx1, plot_y1), radius=6, fill=NEW_COL)

            fmt = "{:.1f}" if max_v < 100 else "{:.0f}"
            ot = fmt.format(v_old)
            nt = fmt.format(v_new)
            ob = draw.textbbox((0, 0), ot, font=f_val)
            nb = draw.textbbox((0, 0), nt, font=f_val)
            draw.text((ox0 + (bar_w - (ob[2] - ob[0])) // 2, plot_y1 - oh - 28), ot, fill=OLD_COL, font=f_val)
            draw.text((nx0 + (bar_w - (nb[2] - nb[0])) // 2, plot_y1 - nh - 28), nt, fill=NEW_COL, font=f_val)

            lb = draw.textbbox((0, 0), g_label, font=f_label)
            draw.text((int(cx - (lb[2] - lb[0]) / 2), plot_y1 + 16), g_label, fill=MUTED, font=f_label)

    # Footer metadata
    webgl_str = report.get("webgl_renderer") or "WebGL2"
    footer = (
        f"Host: {report['host']['machine']} ({report['host']['platform']})  ·  WebGL2: {webgl_str}  ·  "
        f"ZIMs mounted: {report['config']['mounted_zim_count']}  ·  "
        f"v0.1.3 SHA: {old_meta['sha256'][:12]}  ·  v0.1.4 SHA: {new_meta['sha256'][:12]}"
    )
    draw.text((64, H - 56), footer, fill=MUTED, font=f_foot)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, format="PNG", optimize=True)
    return out_png


def run_ab_benchmark(
    old_zim: Path,
    new_zim: Path,
    real_zims_dir: Path,
    node_bin: Path,
    out_dir: Path,
    rounds: int = 3,
    stress_secs: float = 15.0,
    idle_secs: float = 15.0,
) -> dict[str, Any]:
    """Execute alternating A/B/A/B/A/B benchmark rounds and write JSON + PNG chart."""
    old_meta = inspect_viewer_zim_metadata(old_zim)
    new_meta = inspect_viewer_zim_metadata(new_zim)

    old_trials: list[dict[str, Any]] = []
    new_trials: list[dict[str, Any]] = []

    print(
        f"[bench] Starting {rounds}x alternating A/B rounds "
        f"(OLD={old_meta['maplibre_version']} {old_meta['relief_engine']} vs "
        f"NEW={new_meta['maplibre_version']} {new_meta['relief_engine']})"
    )

    for r in range(1, rounds + 1):
        print(f"[bench] Round {r}/{rounds} — Trial A (v0.1.3)...")
        ta = _run_single_trial("old_v013", r, old_zim, real_zims_dir, node_bin, stress_secs, idle_secs)
        old_trials.append(ta)
        print(
            f"        A{r}: FPS={ta['stress_flight']['fps_mean']} P95={ta['stress_flight']['frame_ms_p95']}ms "
            f"ActiveCPU={ta['stress_flight']['proc']['cpu_total_mean_pct']}% "
            f"Idle3D={ta['idle_3d_hybrid']['proc']['cpu_total_mean_pct']}% "
            f"IdleMar={ta['idle_marine_s102']['proc']['cpu_total_mean_pct']}% "
            f"CPU-s={ta['energy_proxy']['combined_cpu_seconds']}s"
        )

        print(f"[bench] Round {r}/{rounds} — Trial B (v0.1.4)...")
        tb = _run_single_trial("new_v014", r, new_zim, real_zims_dir, node_bin, stress_secs, idle_secs)
        new_trials.append(tb)
        print(
            f"        B{r}: FPS={tb['stress_flight']['fps_mean']} P95={tb['stress_flight']['frame_ms_p95']}ms "
            f"ActiveCPU={tb['stress_flight']['proc']['cpu_total_mean_pct']}% "
            f"Idle3D={tb['idle_3d_hybrid']['proc']['cpu_total_mean_pct']}% "
            f"IdleMar={tb['idle_marine_s102']['proc']['cpu_total_mean_pct']}% "
            f"CPU-s={tb['energy_proxy']['combined_cpu_seconds']}s"
        )

    old_agg = aggregate_trials(old_trials)
    new_agg = aggregate_trials(new_trials)
    deltas = compute_deltas(old_agg, new_agg)

    webgl_renderer = None
    for t in new_trials + old_trials:
        if t.get("webgl") and t["webgl"].get("renderer"):
            webgl_renderer = t["webgl"]["renderer"]
            break

    report = {
        "schema": "nosignalmaps.perf-ab-benchmark.v1",
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
        },
        "webgl_renderer": webgl_renderer,
        "config": {
            "rounds": rounds,
            "order": "alternating_ABABAB",
            "viewport": f"{VIEWPORT_W}x{VIEWPORT_H}",
            "stress_secs": stress_secs,
            "idle_secs": idle_secs,
            "mounted_zim_count": old_trials[0]["mounted_zim_count"] if old_trials else 0,
        },
        "builds": {
            "old_v013": old_meta,
            "new_v014": new_meta,
        },
        "summary": {
            "old_v013": old_agg,
            "new_v014": new_agg,
            "deltas": deltas,
        },
        "trials": {
            "old_v013": old_trials,
            "new_v014": new_trials,
        },
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "perf_ab_results.json"
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    chart_path = out_dir / "perf_ab_v013_vs_v014.png"
    render_comparison_chart(report, chart_path)
    print(f"[bench] Wrote JSON:  {json_path}")
    print(f"[bench] Wrote Chart: {chart_path}")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Controlled Head-to-Head MapLibre A/B Performance & Power Benchmark")
    parser.add_argument("--old-zim", default=os.environ.get("PERF_OLD_ZIM", ""), help="Path to old (v0.1.3) openmapzim_viewer.zim")
    parser.add_argument("--new-zim", default=os.environ.get("PERF_NEW_ZIM", ""), help="Path to new (v0.1.4) openmapzim_viewer.zim")
    parser.add_argument("--real-zims-dir", default=os.environ.get("PERF_ZIMS_DIR", ""), help="Read-only directory containing regional data ZIMs")
    parser.add_argument("--node-bin", default=os.environ.get("PERF_NODE_BIN", ""), help="Path to nosignalmesh-node binary")
    parser.add_argument("--out-dir", default=os.environ.get("PERF_OUT_DIR", ""), help="Output directory for JSON and PNG chart")
    parser.add_argument("--rounds", type=int, default=3, help="Number of alternating A/B rounds (default: 3)")
    parser.add_argument("--stress-secs", type=float, default=15.0, help="Stress flight duration per trial (default: 15s)")
    parser.add_argument("--idle-secs", type=float, default=15.0, help="Stationary idle measurement duration per mode (default: 15s)")
    args = parser.parse_args(argv)

    if not args.old_zim or not args.new_zim or not args.real_zims_dir:
        parser.error("--old-zim, --new-zim, and --real-zims-dir (or PERF_* env vars) are required.")

    old_zim = Path(args.old_zim).expanduser().resolve()
    new_zim = Path(args.new_zim).expanduser().resolve()
    real_zims_dir = Path(args.real_zims_dir).expanduser().resolve()
    node_bin = Path(args.node_bin).expanduser().resolve() if args.node_bin else _default_node_binary()
    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else Path(tempfile.mkdtemp(prefix="ns_perf_out_"))

    for label, p in [("old-zim", old_zim), ("new-zim", new_zim), ("real-zims-dir", real_zims_dir), ("node-bin", node_bin)]:
        if not p.exists():
            raise FileNotFoundError(f"Missing {label}: {p}")

    run_ab_benchmark(
        old_zim=old_zim,
        new_zim=new_zim,
        real_zims_dir=real_zims_dir,
        node_bin=node_bin,
        out_dir=out_dir,
        rounds=args.rounds,
        stress_secs=args.stress_secs,
        idle_secs=args.idle_secs,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
