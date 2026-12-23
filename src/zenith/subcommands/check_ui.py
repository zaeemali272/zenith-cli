import os
import re
import shutil
import subprocess
import textwrap
import time
from pathlib import Path

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
RESET = "\033[0m"
BOLD = "\033[1m"
BORDER = "\033[38;5;67m"
TITLE = "\033[1;38;5;117m"
GREEN = "\033[38;5;114m"
YELLOW = "\033[38;5;221m"
RED = "\033[38;5;203m"
CYAN = "\033[38;5;81m"
GRAY = "\033[38;5;244m"


def _vis_len(s: str) -> int:
    return len(ANSI_RE.sub("", s))


def _trunc_vis(s: str, max_len: int) -> str:
    if _vis_len(s) <= max_len:
        return s
    out = []
    count = 0
    i = 0
    while i < len(s) and count < max_len - 1:
        if s[i] == "\x1b":
            m = ANSI_RE.match(s, i)
            if m:
                out.append(m.group(0))
                i = m.end()
                continue
        out.append(s[i])
        count += 1
        i += 1
    out.append("…" + RESET)
    return "".join(out)


def _fmt_sz(sz: int | float) -> str:
    if sz >= 1024 ** 3:
        return f"{sz / (1024 ** 3):.2f} GiB"
    if sz >= 1024 ** 2:
        return f"{sz / (1024 ** 2):.1f} MiB"
    if sz >= 1024:
        return f"{sz / 1024:.1f} KiB"
    return f"{int(sz)} B"


def _bar(pct: float, width: int = 16) -> str:
    pct = max(0.0, min(100.0, pct))
    filled = int(round(pct / 100.0 * width))
    color = GREEN if pct < 65 else (YELLOW if pct < 85 else RED)
    return f"{color}{'█' * filled}{GRAY}{'░' * (width - filled)}{RESET}"


def _run(cmd: list[str]) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, check=False).stdout.strip()


def render_dashboard(no_clean: bool = False) -> None:
    """Render a btop-style boxed system, store, boot/log, and bloat audit dashboard."""
    width = max(86, min(116, shutil.get_terminal_size((100, 30)).columns))
    inner = width - 4

    def box(title: str, lines: list[str]) -> None:
        t = f" {TITLE}{title}{RESET} "
        top_fill = max(1, width - 3 - _vis_len(t))
        print(f"{BORDER}╭─{RESET}{t}{BORDER}{'─' * top_fill}╮{RESET}")
        for line in lines:
            clipped = _trunc_vis(line, inner)
            pad = max(0, inner - _vis_len(clipped))
            print(f"{BORDER}│{RESET} {clipped}{' ' * pad} {BORDER}│{RESET}")
        print(f"{BORDER}╰{'─' * (width - 2)}╯{RESET}")

    home = Path.home()
    host = os.uname().nodename
    kernel = os.uname().release

    uptime_s = 0.0
    try:
        uptime_s = float(Path("/proc/uptime").read_text().split()[0])
    except Exception:
        pass
    uh, rem = divmod(int(uptime_s), 3600)
    um = rem // 60
    load1 = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0

    mem_total = mem_avail = 1
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                mem_total = int(line.split()[1]) * 1024
            elif line.startswith("MemAvailable:"):
                mem_avail = int(line.split()[1]) * 1024
    except Exception:
        pass
    mem_used = max(0, mem_total - mem_avail)
    mem_pct = (mem_used / mem_total) * 100.0 if mem_total else 0.0

    disk_target = "/nix/store" if Path("/nix/store").exists() else str(home)
    du_disk = shutil.disk_usage(disk_target)
    disk_pct = (du_disk.used / du_disk.total) * 100.0 if du_disk.total else 0.0
    cur_sys = os.path.realpath("/run/current-system") if Path("/run/current-system").exists() else "unknown"
    sys_name = Path(cur_sys).name.split("-", 1)[-1] if cur_sys != "unknown" else "unknown"

    print()
    box(
        f"zenith check · {host} · {time.strftime('%Y-%m-%d %H:%M')}",
        [
            f"{CYAN}System:{RESET} {sys_name}   {CYAN}Kernel:{RESET} {kernel}   {CYAN}Uptime:{RESET} {uh}h {um}m   {CYAN}Load:{RESET} {load1:.2f}",
            f"{CYAN}Memory:{RESET} {_bar(mem_pct, 18)} {mem_pct:4.1f}% ({_fmt_sz(mem_used)} / {_fmt_sz(mem_total)})",
            f"{CYAN}Disk  :{RESET} {_bar(disk_pct, 18)} {disk_pct:4.1f}% ({_fmt_sz(du_disk.used)} / {_fmt_sz(du_disk.total)}, {_fmt_sz(du_disk.free)} free)",
        ],
    )

    all_out = _run(["nix", "path-info", "--all", "-s"]) if shutil.which("nix") else ""
    cur_out = _run(["nix", "path-info", "-rs", "/run/current-system"]) if Path("/run/current-system").exists() else ""
    all_entries: list[tuple[int, str]] = []
    for line in all_out.splitlines():
        p = line.split()
        if len(p) >= 2 and p[1].isdigit():
            all_entries.append((int(p[1]), p[0]))
    cur_paths: set[str] = set()
    cur_bytes = 0
    for line in cur_out.splitlines():
        p = line.split()
        if len(p) >= 2 and p[1].isdigit():
            cur_paths.add(p[0])
            cur_bytes += int(p[1])

    all_bytes = sum(sz for sz, _ in all_entries)
    extra_bytes = max(0, all_bytes - cur_bytes)
    extra_count = max(0, len(all_entries) - len(cur_paths))
    act_pct = (cur_bytes / all_bytes * 100.0) if all_bytes else 0.0
    sys_gens = len(list(Path("/nix/var/nix/profiles").glob("system-*-link"))) if Path("/nix/var/nix/profiles").is_dir() else 0
    auto_roots = len(list(Path("/nix/var/nix/gcroots/auto").iterdir())) if Path("/nix/var/nix/gcroots/auto").is_dir() else 0

    home_dirs = [str(home / d) for d in [".local/share", ".config", ".gemini", ".zen", ".cache", ".cargo", ".npm"] if (home / d).exists()]
    home_rows: list[tuple[int, str]] = []
    if home_dirs:
        for line in _run(["du", "-sb", *home_dirs]).splitlines():
            parts = line.split(None, 1)
            if len(parts) == 2 and parts[0].isdigit():
                home_rows.append((int(parts[0]), parts[1]))
        home_rows.sort(reverse=True)

    clean_badge = f"{YELLOW}skipped (--no-clean){RESET}" if no_clean else f"{GREEN}completed{RESET}"
    store_lines = [
        f"{CYAN}Cleanup:{RESET} {clean_badge}   {CYAN}GC Roots:{RESET} {sys_gens} system gens, {auto_roots} auto roots (result/.direnv)",
        f"{CYAN}Store  :{RESET} {_fmt_sz(all_bytes)} total NAR ({len(all_entries)} paths)  │  {GREEN}{_fmt_sz(cur_bytes)}{RESET} active ({len(cur_paths)})  │  {YELLOW}{_fmt_sz(extra_bytes)}{RESET} non-active ({extra_count})",
        f"{CYAN}Active :{RESET} {_bar(act_pct, 22)} {act_pct:4.1f}% of store NAR is in /run/current-system",
        f"{GRAY}{'─' * inner}{RESET}",
        f"{BOLD}Home directories:{RESET}",
    ]
    max_h = home_rows[0][0] if home_rows else 1
    for sz, dpath in home_rows[:6]:
        pct = (sz / max_h * 100.0) if max_h else 0.0
        store_lines.append(f"  {dpath.replace(str(home), '~'):<16} {_bar(pct, 16)} {_fmt_sz(sz):>10}")
    box("Storage & Nix Store Summary", store_lines)

    sa_time = _run(["systemd-analyze"])
    sa_blame = _run(["systemd-analyze", "blame"]).splitlines()[:5]
    sys_failed = [l for l in _run(["systemctl", "--failed", "--no-legend"]).splitlines() if l.strip()]
    usr_failed = [l for l in _run(["systemctl", "--user", "--failed", "--no-legend"]).splitlines() if l.strip()]
    j_usage = _run(["journalctl", "--disk-usage"])
    j_errs_raw = _run(["journalctl", "-p", "err", "-b", "--no-pager", "-o", "cat"]).splitlines()
    seen_errs: dict[str, int] = {}
    for e in j_errs_raw:
        k = e.strip()
        if k:
            seen_errs[k] = seen_errs.get(k, 0) + 1
    top_errs = sorted(seen_errs.items(), key=lambda kv: kv[1], reverse=True)[:3]

    sa_line = sa_time.splitlines()[0].replace("Startup finished in ", "") if sa_time else "unavailable"
    failed_tot = len(sys_failed) + len(usr_failed)
    fail_str = f"{GREEN}0 failed{RESET}" if failed_tot == 0 else f"{RED}{failed_tot} failed{RESET}"
    err_str = f"{GREEN}0 errors{RESET}" if not j_errs_raw else f"{YELLOW}{len(j_errs_raw)} errors ({len(seen_errs)} unique){RESET}"
    boot_lines = [
        f"{CYAN}Boot   :{RESET} {sa_line}",
        f"{CYAN}Units  :{RESET} {fail_str}   {CYAN}Journal:{RESET} {j_usage.replace('Archived and active journals take up ', '').rstrip('.')}   {CYAN}Boot Logs:{RESET} {err_str}",
        f"{GRAY}{'─' * inner}{RESET}",
        f"{BOLD}Slowest boot units:{RESET}",
    ]
    for b in sa_blame:
        boot_lines.append(f"  {GRAY}•{RESET} {b.strip()}")
    if top_errs:
        boot_lines.append(f"{BOLD}Top boot journal errors:{RESET}")
        for msg, cnt in top_errs:
            boot_lines.append(f"  {RED}[x{cnt}]{RESET} {msg}")
    box("Startup Time, Services & Logs", boot_lines)

    all_entries.sort(reverse=True)
    top12 = all_entries[:12]
    max_pkg = top12[0][0] if top12 else 1
    pkg_lines: list[str] = []
    active_names: dict[str, tuple[int, str]] = {}
    for sz, path in all_entries:
        if path in cur_paths:
            nm = path.split("-", 1)[1] if "-" in path else path
            if nm not in active_names or sz > active_names[nm][0]:
                active_names[nm] = (sz, path)

    for sz, path in top12:
        nm = path.split("-", 1)[1] if "-" in path else path
        pct = (sz / max_pkg * 100.0) if max_pkg else 0.0
        if path in cur_paths:
            pkg_lines.append(f"{_fmt_sz(sz):>10} {_bar(pct, 10)} {GREEN}[ACTIVE]{RESET} {nm}")
            why = _run(["nix", "why-depends", "/run/current-system", path]).splitlines()
            hops = []
            for wl in why[1:5]:
                idx = wl.find("/nix/store/")
                if idx != -1:
                    seg = wl[idx + len("/nix/store/"):]
                    hops.append(seg.split("-", 1)[1] if "-" in seg else seg)
            if hops:
                pkg_lines.append(f"             {GRAY}└─ via: {' -> '.join(hops)}{RESET}")
        else:
            pkg_lines.append(f"{_fmt_sz(sz):>10} {_bar(pct, 10)} {YELLOW}[UNUSED]{RESET} {nm} {GRAY}(old gen / dead){RESET}")
    if pkg_lines:
        box("Top 12 Largest Store Paths & Dependency Chains", pkg_lines)

    recs: list[str] = []
    bloat_rules = [
        ("libguestfs-appliance", "Pulled by guestfs-tools/libguestfs; remove guestfs-tools if you don't inspect VM disk images."),
        ("all", "Tesseract OCR all-languages bundle (~1 GiB); use tesseract.override { enableLanguages = [ \"eng\" ]; }."),
        ("source", "Pulled by steam-run -> proton-ge-bin (~1.4 GiB); drop proton-ge-bin/steam-run if unused."),
        ("mbrola-voices", "Pulled by speech-dispatcher (~645 MiB); disable speechd if you don't use TTS/screen readers."),
        ("wine-wow64", "Wine (~671 MiB); remove if you no longer run Windows apps directly."),
        ("rustc", "Pulled by rustfmt/cargo in home-manager (~1.02 GiB); move to per-project devShells to slim base system."),
    ]
    for key, hint in bloat_rules:
        matches = [(nm, sz) for nm, (sz, _) in active_names.items() if nm == key or nm.startswith(key + "-")]
        if matches:
            nm, sz = max(matches, key=lambda x: x[1])
            recs.append(f"{RED}[BLOAT]{RESET}  {nm} ({_fmt_sz(sz)}): {hint}")

    electrons = [(nm, sz) for nm, (sz, _) in active_names.items() if nm.startswith("electron-unwrapped-")]
    if len(electrons) > 1:
        recs.append(f"{YELLOW}[DUPE]{RESET}   {len(electrons)} Electron runtimes active ({_fmt_sz(sum(sz for _, sz in electrons))} total): {', '.join(n for n, _ in electrons)}")

    browsers = [b for b in ["brave-origin", "google-chrome", "zen-browser-unwrapped", "firefox", "chromium", "thorium"] if any(n.startswith(b) for n in active_names)]
    if len(browsers) > 1:
        recs.append(f"{YELLOW}[DUPE]{RESET}   {len(browsers)} browsers in active closure: {', '.join(browsers)}")

    now = time.time()
    hist_text = ""
    for hp in [home / ".local/share/fish/fish_history", home / ".zsh_history", home / ".bash_history"]:
        if hp.exists():
            try:
                hist_text += hp.read_text(errors="ignore")[-200000:]
            except Exception:
                pass
    idle_apps: list[str] = []
    for app, dirs in [
        ("brave", [home / ".config/BraveSoftware"]),
        ("google-chrome", [home / ".config/google-chrome"]),
        ("zen", [home / ".zen"]),
        ("zed-editor", [home / ".config/zed", home / ".local/share/zed"]),
        ("vesktop", [home / ".config/vesktop"]),
        ("wine", [home / ".wine"]),
        ("qemu", [home / ".config/libvirt", home / ".local/share/libvirt", home / ".local/share/gnome-boxes"]),
        ("obsidian", [home / ".config/obsidian"]),
    ]:
        if not any(app in n for n in active_names):
            continue
        mtimes = []
        for d in dirs:
            if d.exists():
                try:
                    mtimes.append(d.stat().st_mtime)
                    for sub in d.iterdir():
                        mtimes.append(sub.stat().st_mtime)
                        if sub.is_dir():
                            for sub2 in sub.iterdir():
                                if sub2.name in ("Default", "Local State", "History", "Cookies", "qemu"):
                                    mtimes.append(sub2.stat().st_mtime)
                except Exception:
                    pass
        if not mtimes and app not in hist_text:
            idle_apps.append(f"{app} (no local state/history)")
        elif mtimes and int((now - max(mtimes)) / 86400) >= 14:
            idle_apps.append(f"{app} (idle {int((now - max(mtimes)) / 86400)}d)")
    if idle_apps:
        recs.append(f"{YELLOW}[USAGE]{RESET}  Low/no recent usage detected: {', '.join(idle_apps)}")

    if sys_gens > 5 or extra_bytes > 512 * 1024 ** 2:
        recs.append(f"{CYAN}[CLEAN]{RESET}  {sys_gens} system gens & {_fmt_sz(extra_bytes)} non-active paths -> run 'zenith gc 3' or 'zenith clean 3'")
    if not recs:
        recs.append(f"{GREEN}[OK]{RESET}     No obvious bloat, duplicates, or stale packages detected.")

    wrapped_recs: list[str] = []
    for r in recs:
        plain = ANSI_RE.sub("", r)
        if len(plain) <= inner:
            wrapped_recs.append(r)
        else:
            prefix_end = r.find("  ", r.find(RESET))
            if prefix_end != -1:
                head = r[:prefix_end + 2]
                body = plain[len(ANSI_RE.sub("", head)):]
                chunks = textwrap.wrap(body, width=max(30, inner - 9))
                wrapped_recs.append(head + chunks[0])
                for c in chunks[1:]:
                    wrapped_recs.append("         " + c)
            else:
                wrapped_recs.append(r)

    box("Package Audit & Recommendations", wrapped_recs)
    print()
