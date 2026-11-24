"""Dove va la memoria dell'add-on: processi (da /proc) e pagina di WhatsApp Web.
Riconosce i processi di Chromium, Firefox e WebKit.

Usa PSS (memoria proporzionale: le pagine condivise tra processi Chromium sono
divise tra loro), così la somma corrisponde all'occupazione reale; riporta anche
la parte finita nello swap.
"""

from __future__ import annotations

import os
from pathlib import Path


def _kb(text: str, field: str) -> int:
    for line in text.splitlines():
        if line.startswith(field + ":"):
            return int(line.split()[1])
    return 0


def classify(cmdline: list[str]) -> str:
    """Nome leggibile del processo, raggruppando quelli di Chromium per tipo."""
    if not cmdline:
        return "altro"
    exe = os.path.basename(cmdline[0])
    args = " ".join(cmdline[1:])
    if "whisper" in exe:
        return "whisper (trascrizione)"
    if exe in ("opusdec", "ffmpeg"):
        return "conversione audio"
    if exe.startswith("python") or "whatsapp-mcp" in " ".join(cmdline):
        return "server Python"
    if exe in ("firefox", "firefox-bin"):
        if "-contentproc" not in cmdline:
            return "Firefox: processo principale"
        kind = cmdline[-1]  # tipo del processo figlio: tab, rdd, socket, utility, ...
        return "Firefox: pagine (tab)" if kind == "tab" else f"Firefox: {kind}"
    if exe in ("MiniBrowser", "pw_run.sh"):
        return "WebKit: processo principale"
    if exe.startswith(("WPE", "WebKit")):  # WPEWebProcess, WPENetworkProcess, ...
        name = exe.removeprefix("WPE").removeprefix("WebKit").removesuffix("Process") or exe
        return "WebKit: pagine" if name == "Web" else f"WebKit: {name}"
    if exe == "node" or "playwright" in args and "chrom" not in exe:
        return "driver Playwright (node)"
    if "chrom" in exe or "headless_shell" in exe:
        t = next((a.split("=", 1)[1] for a in cmdline if a.startswith("--type=")), "")
        if not t:
            return "Chromium: processo principale"
        if t == "renderer":
            return "Chromium: pagine (renderer)"
        if t == "gpu-process":
            return "Chromium: GPU"
        if t == "utility":
            sub = next((a.split("=", 1)[1] for a in cmdline if a.startswith("--utility-sub-type=")), "")
            name = sub.rsplit(".", 1)[-1] or "altro"
            return f"Chromium: servizio {name}"
        if t == "zygote":
            return "Chromium: zygote"
        return f"Chromium: {t}"
    return exe or "altro"


def process_memory(proc: Path = Path("/proc")) -> list[dict]:
    """[{nome, processi, pss_mb, swap_mb}] dal più pesante, dai processi visibili."""
    groups: dict[str, dict] = {}
    for d in proc.iterdir():
        if not d.name.isdigit():
            continue
        try:
            cmd = [a for a in (d / "cmdline").read_bytes().decode(errors="replace").split("\0") if a]
            if not cmd:  # thread del kernel
                continue
            if len(cmd) == 1 and " " in cmd[0]:  # Chromium riscrive argv in una sola stringa
                cmd = cmd[0].split()
            try:
                roll = (d / "smaps_rollup").read_text()
                pss, swap = _kb(roll, "Pss"), _kb(roll, "SwapPss") or _kb(roll, "Swap")
            except OSError:
                st = (d / "status").read_text()
                pss, swap = _kb(st, "VmRSS"), _kb(st, "VmSwap")
        except OSError:  # processo appena terminato
            continue
        g = groups.setdefault(classify(cmd), {"nome": classify(cmd), "processi": 0, "pss_kb": 0, "swap_kb": 0})
        g["processi"] += 1
        g["pss_kb"] += pss
        g["swap_kb"] += swap
    out = [{"nome": g["nome"], "processi": g["processi"], "pss_mb": round(g["pss_kb"] / 1024),
            "swap_mb": round(g["swap_kb"] / 1024)} for g in groups.values()]
    return sorted(out, key=lambda g: g["pss_mb"] + g["swap_mb"], reverse=True)


# Contenuto di WhatsApp Web in memoria (quanti oggetti tiene caricati).
PAGE_COUNTS_JS = r"""() => { try {
  const C = window.require('WAWebCollections');
  const n = (x) => { try { return x.getModelsArray().length; } catch (e) { return null; } };
  let loaded = 0;
  try { for (const c of C.Chat.getModelsArray()) loaded += (c.msgs && c.msgs.length) || 0; } catch (e) {}
  return { chat: n(C.Chat), messaggi: n(C.Msg), messaggi_nelle_chat: loaded, contatti: n(C.Contact),
           elementi_pagina: document.getElementsByTagName('*').length };
} catch (e) { return { errore: String(e).slice(0, 100) }; } }"""


def format_report(procs: list[dict], page: dict) -> str:
    total = sum(p["pss_mb"] for p in procs)
    swap = sum(p["swap_mb"] for p in procs)
    lines = [f"Memoria dell'add-on: {total} MB in RAM + {swap} MB nello swap"]
    for p in procs:
        if p["pss_mb"] + p["swap_mb"] < 5:
            continue
        n = f" ×{p['processi']}" if p["processi"] > 1 else ""
        sw = f" (+{p['swap_mb']} MB swap)" if p["swap_mb"] else ""
        lines.append(f"  {p['nome']}{n}: {p['pss_mb']} MB{sw}")
    if page:
        if page.get("chromium"):
            lines.append(f"  Chromium, aperti: {page['chromium']}")
        js = page.get("js_heap_mb")
        if js is not None:
            lines.append(f"  WhatsApp Web, JavaScript: {js} MB usati su {page.get('js_heap_total_mb')} MB")
        counts = {k: v for k, v in page.items() if k not in ("js_heap_mb", "js_heap_total_mb", "chromium") and v is not None}
        if counts:
            lines.append("  WhatsApp Web, in memoria: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    return "\n".join(lines)
