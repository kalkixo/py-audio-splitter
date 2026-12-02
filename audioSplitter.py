"""
Multi-Output Audio Mirror (GUI)
Captures whatever plays on the Windows default output and mirrors it to any
other output devices you tick, each with its own delay.

Requirements:  pip install pyaudiowpatch numpy     (tkinter ships with Python on Windows)
"""
import json
import os
import re
import subprocess
import threading
import tkinter as tk
from tkinter import ttk, messagebox

import numpy as np
import pyaudiowpatch as pyaudio

CHUNK = 1024
FRAME = 4              # bytes per stereo 16-bit frame
MAX_EXTRA_MS = 150     # max backlog above the delay before old audio is dropped
JITTER_CHUNKS = 2      # safety buffer before playback starts
CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".dual_audio_gui.json")
VIRTUAL_HINTS = ("voicemeeter", "vb-audio", "vb-cable", "virtual")


# ------------------------------------------------------------------ helpers
def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass


def get_bluetooth_names():
    """Friendly names of Bluetooth devices Windows currently reports as present."""
    cmd = ["powershell", "-NoProfile", "-Command",
           "Get-PnpDevice -Class Bluetooth -PresentOnly | "
           "Where-Object { $_.Status -eq 'OK' } | "
           "Select-Object -ExpandProperty FriendlyName"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, errors="ignore", timeout=25,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except Exception:
        return []
    return [l.strip().lower() for l in out.splitlines() if l.strip()]


def inner_name(dev_name):
    """'Headphones (ZEB-THUNDER)' -> 'zeb-thunder'"""
    m = re.search(r"\((.*)\)\s*$", dev_name)
    return (m.group(1) if m else dev_name).strip().lower()


def is_virtual(name):
    low = name.lower()
    return any(h in low for h in VIRTUAL_HINTS)


# ------------------------------------------------------------------ audio engine
class Resampler:
    """Streaming linear resampler for interleaved stereo float32 (keeps phase between chunks)."""

    def __init__(self, src_rate, dst_rate):
        self.step = src_rate / float(dst_rate)
        self.pos = 0.0
        self.prev = None

    def process(self, a):
        n = len(a)
        if n == 0:
            return a
        if self.prev is None:
            self.prev = a[:1]
        ext = np.vstack([self.prev, a])                 # index 0 = last sample of previous chunk
        m = int((n - self.pos) / self.step) + 1
        if m <= 0:
            self.prev = ext[-1:]
            self.pos -= n
            return np.zeros((0, a.shape[1]), dtype=np.float32)
        t = self.pos + self.step * np.arange(m)
        i0 = np.minimum(t.astype(np.int64), n)
        i1 = np.minimum(i0 + 1, n)
        frac = (t - i0).astype(np.float32)[:, None]
        out = ext[i0] * (1.0 - frac) + ext[i1] * frac
        self.pos = self.pos + m * self.step - n
        self.prev = ext[-1:]
        return out


class Sink:
    """One output device with its own delay buffer, volume and sample rate."""

    def __init__(self, p, dev, src_rate, delay_ms, volume=1.0):
        self.name = dev["name"]
        self.src_rate = int(src_rate)
        self.rate = int(dev["defaultSampleRate"])       # open the device at ITS native rate
        self.resampler = (Resampler(self.src_rate, self.rate)
                          if self.rate != self.src_rate else None)
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.primed = False
        self.volume = volume
        self._apply_delay(delay_ms)
        self.stream = p.open(format=pyaudio.paInt16, channels=2, rate=self.rate, output=True,
                             output_device_index=dev["index"], frames_per_buffer=CHUNK,
                             stream_callback=self._callback)

    def _apply_delay(self, ms):
        self.delay_ms = ms
        self.delay_bytes = int(ms / 1000 * self.rate) * FRAME
        self.max_bytes = (self.delay_bytes + int(MAX_EXTRA_MS / 1000 * self.rate) * FRAME
                          + CHUNK * FRAME * (JITTER_CHUNKS + 1))

    def set_delay(self, ms):
        with self.lock:
            self._apply_delay(ms)
            self.primed = False     # re-prime with the new delay (brief gap)
            self.buf.clear()

    def push(self, data):
        vol = self.volume
        if vol != 1.0 or self.resampler is not None:
            a = np.frombuffer(data, dtype=np.int16).reshape(-1, 2).astype(np.float32)
            if self.resampler is not None:
                a = self.resampler.process(a)
            if vol != 1.0:
                a = a * vol
            data = np.clip(a, -32768, 32767).astype(np.int16).tobytes()
        with self.lock:
            self.buf += data
            extra = len(self.buf) - self.max_bytes
            if extra > 0:
                del self.buf[:extra - (extra % FRAME)]

    def _callback(self, in_data, frame_count, time_info, status):
        need = frame_count * FRAME
        with self.lock:
            if not self.primed and len(self.buf) >= self.delay_bytes + need * JITTER_CHUNKS:
                self.primed = True
            if self.primed and len(self.buf) >= need:
                out = bytes(self.buf[:need])
                del self.buf[:need]
            else:
                out = bytes(need)
                if self.primed:     # underrun -> re-prime
                    self.primed = False
                    self.buf.clear()
        return (out, pyaudio.paContinue)

    def close(self):
        try:
            self.stream.stop_stream()
            self.stream.close()
        except Exception:
            pass


class Mirror:
    def __init__(self):
        self.p = None
        self.wasapi = None
        self.loopback = None
        self.in_stream = None
        self.in_ch = 2
        self.rate = 48000
        self.sinks = {}
        self._snapshot = []
        self.reinit()

    def reinit(self):
        """Re-create PortAudio so newly connected devices show up."""
        if self.p is not None:
            self.p.terminate()
        self.p = pyaudio.PyAudio()
        self.wasapi = self.p.get_host_api_info_by_type(pyaudio.paWASAPI)

    def default_output(self):
        return self.p.get_device_info_by_index(self.wasapi["defaultOutputDevice"])

    def list_outputs(self):
        """All usable WASAPI outputs except the default one, one entry per physical device."""
        default = self.default_output()
        default_inner = inner_name(default["name"])
        found = {}
        for i in range(self.p.get_device_count()):
            d = self.p.get_device_info_by_index(i)
            if d["hostApi"] != self.wasapi["index"] or d["maxOutputChannels"] < 1:
                continue
            low = d["name"].lower()
            if "hands-free" in low or "loopback" in low:
                continue
            if d["index"] == default["index"] or inner_name(d["name"]) == default_inner:
                continue
            key = low if is_virtual(d["name"]) else inner_name(d["name"])
            best = found.get(key)
            if best is None or (d["maxOutputChannels"], d["defaultSampleRate"]) > \
                               (best["maxOutputChannels"], best["defaultSampleRate"]):
                found[key] = d
        return found

    # ---- capture
    def start_capture(self):
        default = self.default_output()
        if is_virtual(default["name"]):
            raise RuntimeError("The Windows default output is a virtual device "
                               f"({default['name']}).\nSet a real device (e.g. your slowest "
                               "headphones) as the default output.")
        self.loopback = next((lb for lb in self.p.get_loopback_device_info_generator()
                              if default["name"] in lb["name"]), None)
        if self.loopback is None:
            raise RuntimeError("Loopback device for the default output was not found.")
        self.rate = int(self.loopback["defaultSampleRate"])
        self.in_ch = self.loopback["maxInputChannels"]
        self.in_stream = self.p.open(format=pyaudio.paInt16, channels=self.in_ch, rate=self.rate,
                                     input=True, input_device_index=self.loopback["index"],
                                     frames_per_buffer=CHUNK, stream_callback=self._on_capture)

    def _to_stereo(self, raw):
        a = np.frombuffer(raw, dtype=np.int16).reshape(-1, self.in_ch)
        if self.in_ch == 1:
            a = np.repeat(a, 2, axis=1)
        elif self.in_ch > 2:
            a = a[:, :2]
        return a.tobytes()

    def _on_capture(self, in_data, frame_count, time_info, status):
        data = self._to_stereo(in_data)
        for s in self._snapshot:
            s.push(data)
        return (None, pyaudio.paContinue)

    # ---- sinks
    def add_sink(self, key, dev, delay_ms, volume=1.0):
        if key in self.sinks:
            return
        self.sinks[key] = Sink(self.p, dev, self.rate, delay_ms, volume)
        self._snapshot = list(self.sinks.values())

    def remove_sink(self, key):
        s = self.sinks.pop(key, None)
        self._snapshot = list(self.sinks.values())
        if s:
            s.close()

    def set_delay(self, key, ms):
        s = self.sinks.get(key)
        if s:
            s.set_delay(ms)

    def set_volume(self, key, vol):
        s = self.sinks.get(key)
        if s:
            s.volume = vol

    def stop(self):
        for key in list(self.sinks):
            self.remove_sink(key)
        if self.in_stream is not None:
            try:
                self.in_stream.stop_stream()
                self.in_stream.close()
            except Exception:
                pass
            self.in_stream = None

    def shutdown(self):
        self.stop()
        if self.p is not None:
            self.p.terminate()
            self.p = None


# ------------------------------------------------------------------ GUI
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Multi-Output Audio Mirror")
        self.minsize(600, 440)
        self.engine = Mirror()
        self.cfg = load_config()
        self.rows = {}              # key -> dict(dev, var, delay, bt)
        self.running = False
        self.source_key = None

        self.show_virtual = tk.BooleanVar(value=False)
        self.source_text = tk.StringVar(value="Scanning...")
        self.status_text = tk.StringVar(value="Stopped")
        self.master_var = tk.DoubleVar(value=float(self.cfg.get("master", 100)))
        self.master_text = tk.StringVar(value=f"{int(self.master_var.get())}%")

        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.refresh()

    # ---- layout
    def _build(self):
        pad = {"padx": 10, "pady": 6}

        src = ttk.LabelFrame(self, text="Source (Windows default output, plays natively)")
        src.pack(fill="x", **pad)
        ttk.Label(src, textvariable=self.source_text, font=("Segoe UI", 10, "bold")).pack(
            anchor="w", padx=8, pady=6)

        mid = ttk.LabelFrame(self, text="Mirror to (tick the devices you want)")
        mid.pack(fill="both", expand=True, **pad)

        header = ttk.Frame(mid)
        header.pack(fill="x", padx=8, pady=(6, 0))
        ttk.Label(header, text="Device", width=46).grid(row=0, column=0, sticky="w")
        ttk.Label(header, text="Delay (ms)").grid(row=0, column=1, sticky="w", padx=(20, 0))
        ttk.Label(header, text="Volume").grid(row=0, column=2, sticky="w", padx=(60, 0))

        self.list_frame = ttk.Frame(mid)
        self.list_frame.pack(fill="both", expand=True, padx=8, pady=6)

        opts = ttk.Frame(self)
        opts.pack(fill="x", padx=10)
        self.btn_refresh = ttk.Button(opts, text="Refresh devices", command=self.refresh)
        self.btn_refresh.pack(side="left")
        ttk.Button(opts, text="Select all Bluetooth", command=self.select_bluetooth).pack(
            side="left", padx=6)
        ttk.Checkbutton(opts, text="Show virtual devices", variable=self.show_virtual,
                        command=self._rebuild_rows).pack(side="left", padx=6)

        master = ttk.Frame(self)
        master.pack(fill="x", padx=10, pady=(8, 0))
        ttk.Label(master, text="Master volume (mirrored devices)").pack(side="left")
        ttk.Scale(master, from_=0, to=150, variable=self.master_var, length=220,
                  command=lambda v: self._on_master()).pack(side="left", padx=10)
        ttk.Label(master, textvariable=self.master_text, width=6).pack(side="left")

        bottom = ttk.Frame(self)
        bottom.pack(fill="x", padx=10, pady=10)
        self.btn_start = ttk.Button(bottom, text="Start", command=self.toggle)
        self.btn_start.pack(side="left")
        ttk.Label(bottom, textvariable=self.status_text).pack(side="left", padx=12)

        ttk.Label(self, foreground="#666",
                  text="Tip: set your SLOWEST headphones as the Windows default, then add delay "
                       "to the faster ones.").pack(anchor="w", padx=10, pady=(0, 8))

    # ---- refresh / populate
    def refresh(self):
        if self.running:
            return
        self._collect_cfg()
        self.btn_refresh.state(["disabled"])
        self.btn_start.state(["disabled"])
        self.status_text.set("Scanning devices...")
        self.engine.reinit()
        threading.Thread(target=self._scan_thread, daemon=True).start()

    def _scan_thread(self):
        names = get_bluetooth_names()
        self.after(0, lambda: self._populate(names))

    def _populate(self, bt_names):
        default = self.engine.default_output()
        self.source_text.set(default["name"])
        self.source_key = inner_name(default["name"])

        self.devices = self.engine.list_outputs()
        self.bt_names = bt_names
        self._rebuild_rows()

        self.btn_refresh.state(["!disabled"])
        self.btn_start.state(["!disabled"])
        self.status_text.set(f"Stopped ({len(self.rows)} device(s) found)")

    def _rebuild_rows(self):
        if self.running:
            self.show_virtual.set(not self.show_virtual.get())  # revert, can't rebuild while live
            return
        self._collect_cfg()
        for w in self.list_frame.winfo_children():
            w.destroy()
        self.rows.clear()

        saved_sel = self.cfg.get("selected")
        delays = self.cfg.get("delays", {})
        vols = self.cfg.get("volumes", {})
        r = 0
        for key, dev in sorted(self.devices.items(), key=lambda kv: kv[1]["name"].lower()):
            virtual = is_virtual(dev["name"])
            if virtual and not self.show_virtual.get():
                continue
            inner = inner_name(dev["name"])
            bt = (not virtual) and len(inner) >= 3 and any(inner in b for b in self.bt_names)

            default_on = bt if saved_sel is None else (key in saved_sel)
            var = tk.BooleanVar(value=default_on)
            dvar = tk.IntVar(value=int(delays.get(key, 0)))
            label = dev["name"] + ("   [Bluetooth]" if bt else "")

            cb = ttk.Checkbutton(self.list_frame, text=label, variable=var,
                                 command=lambda k=key: self._on_toggle(k))
            cb.grid(row=r, column=0, sticky="w", pady=2)
            sp = ttk.Spinbox(self.list_frame, from_=0, to=2000, increment=10, width=7,
                             textvariable=dvar, command=lambda k=key: self._on_delay(k))
            sp.grid(row=r, column=1, padx=(20, 0), pady=2)
            sp.bind("<Return>", lambda e, k=key: self._on_delay(k))
            sp.bind("<FocusOut>", lambda e, k=key: self._on_delay(k))

            vvar = tk.DoubleVar(value=float(vols.get(key, 100)))
            vtext = tk.StringVar(value=f"{int(vvar.get())}%")
            ttk.Scale(self.list_frame, from_=0, to=150, variable=vvar, length=140,
                      command=lambda v, k=key: self._on_volume(k)).grid(
                row=r, column=2, padx=(20, 0), pady=2)
            ttk.Label(self.list_frame, textvariable=vtext, width=6).grid(row=r, column=3)

            self.rows[key] = {"dev": dev, "var": var, "delay": dvar, "bt": bt,
                              "vol": vvar, "vtext": vtext}
            r += 1

        if not self.rows:
            ttk.Label(self.list_frame,
                      text="No other output devices found. Connect a device and press Refresh."
                      ).grid(row=0, column=0, sticky="w")

    def select_bluetooth(self):
        for key, row in self.rows.items():
            want = row["bt"]
            if row["var"].get() != want:
                row["var"].set(want)
                self._on_toggle(key)

    # ---- live changes
    def _delay_value(self, key):
        try:
            v = int(self.rows[key]["delay"].get())
        except (tk.TclError, ValueError):
            v = 0
        return max(0, min(2000, v))

    def _on_toggle(self, key):
        row = self.rows[key]
        if self.running:
            if row["var"].get():
                self._open_sink(key)
            else:
                self.engine.remove_sink(key)
                self._update_status()
        self._collect_cfg()

    def _on_delay(self, key):
        ms = self._delay_value(key)
        if self.running and key in self.engine.sinks and self.engine.sinks[key].delay_ms != ms:
            self.engine.set_delay(key, ms)
        self._collect_cfg()

    def _eff_volume(self, key):
        return (self.rows[key]["vol"].get() / 100.0) * (self.master_var.get() / 100.0)

    def _on_volume(self, key):
        row = self.rows[key]
        row["vtext"].set(f"{int(row['vol'].get())}%")
        if self.running:
            self.engine.set_volume(key, self._eff_volume(key))

    def _on_master(self):
        self.master_text.set(f"{int(self.master_var.get())}%")
        if self.running:
            for key in list(self.engine.sinks):
                if key in self.rows:
                    self.engine.set_volume(key, self._eff_volume(key))

    def _open_sink(self, key):
        row = self.rows[key]
        try:
            self.engine.add_sink(key, row["dev"], self._delay_value(key),
                                 self._eff_volume(key))
        except Exception as e:
            row["var"].set(False)
            messagebox.showwarning(
                "Could not open device",
                f"{row['dev']['name']}\n\n{e}\n\nThe device may have disconnected or be in use "
                "by another app (exclusive mode). Check that it's connected, press Refresh "
                "devices, and try again.")
        self._update_status()

    # ---- start / stop
    def toggle(self):
        if self.running:
            self.stop()
        else:
            self.start()

    def start(self):
        current_default = inner_name(self.engine.default_output()["name"])
        if current_default != self.source_key:
            messagebox.showinfo("Default output changed",
                                "The Windows default output changed. Press Refresh devices first.")
            return
        selected = [k for k, r in self.rows.items() if r["var"].get()]
        if not selected:
            messagebox.showinfo("Nothing selected", "Tick at least one device to mirror to.")
            return
        try:
            self.engine.start_capture()
        except Exception as e:
            messagebox.showerror("Cannot start", str(e))
            return

        self.running = True
        for k in selected:
            self._open_sink(k)
        if not self.engine.sinks:
            self.stop()
            return
        self.btn_start.config(text="Stop")
        self.btn_refresh.state(["disabled"])
        self._update_status()

    def stop(self):
        self.engine.stop()
        self.running = False
        self.btn_start.config(text="Start")
        self.btn_refresh.state(["!disabled"])
        self.status_text.set("Stopped")

    def _update_status(self):
        if self.running:
            self.status_text.set(f"Running: mirroring to {len(self.engine.sinks)} device(s) "
                                 f"at {self.engine.rate} Hz")

    # ---- config
    def _collect_cfg(self):
        if not self.rows:
            return
        selected = set(self.cfg.get("selected") or [])
        delays = dict(self.cfg.get("delays", {}))
        volumes = dict(self.cfg.get("volumes", {}))
        for key, row in self.rows.items():
            delays[key] = self._delay_value(key)
            volumes[key] = int(row["vol"].get())
            if row["var"].get():
                selected.add(key)
            else:
                selected.discard(key)
        self.cfg["selected"] = sorted(selected)
        self.cfg["delays"] = delays
        self.cfg["volumes"] = volumes
        self.cfg["master"] = int(self.master_var.get())
        save_config(self.cfg)

    def _on_close(self):
        self._collect_cfg()
        self.engine.shutdown()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
