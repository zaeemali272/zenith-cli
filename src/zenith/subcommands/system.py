from argparse import Namespace
import getpass
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

from zenith.utils.io import CYAN, GRAY, GREEN, OFF, RED, YELLOW, disable_footer, fatal, kv, ok, step, warn
from zenith.utils.paths import find_config, get_home
from zenith.utils.system import is_arch, is_nixos


class Command:
    args: Namespace

    def __init__(self, args: Namespace) -> None:
        self.args = args

    def run(self) -> None:
        action = getattr(self.args, "system_action", None) or getattr(self.args, "subcommand", None)
        if not action:
            action = "doctor"

        if action == "update":
            self.update()
        elif action == "switch":
            self.switch()
        elif action == "rebuild":
            self.rebuild()
        elif action == "rollback":
            self.rollback()
        elif action == "gc":
            self.gc()
        elif action == "clean":
            self.clean()
        elif action == "size":
            self.size()
        elif action == "check":
            self.check()
        elif action == "doctor":
            self.doctor()
        elif action == "where":
            self.where()
        else:
            fatal(f"unknown system command: {action}")

    def get_config_dir(self) -> Path:
        cfg = find_config()
        if not cfg:
            fatal("no configuration found. Set ZENITH_DIR to your config directory.")
        return cfg

    def where(self) -> None:
        cfg = self.get_config_dir()
        print(cfg)

    def rebuild(self) -> None:
        host = socket.gethostname()
        raw_target = getattr(self.args, "action_target", "switch") or "switch"
        passthrough = list(getattr(self.args, "passthrough", []) or [])
        if raw_target.startswith("-"):
            passthrough.insert(0, raw_target)
            target = "switch"
        else:
            target = raw_target

        if "--update" in passthrough:
            self.args.rebuild = True
            self.args.check = False
            self.update()
            return

        if is_nixos():
            cfg = self.get_config_dir()
            host_dir = cfg / "hosts" / host
            if not host_dir.is_dir():
                fatal(f"no hosts/{host} found in {cfg} -- see 'zenith doctor'")

            if shutil.which("nh"):
                if target != "build":
                    subprocess.run(["sudo", "-v"], check=False)
                step(f"rebuilding {host} ({target}) via nh")
                use_rom = "--rom" in passthrough
                user_wants_raw = any(
                    a in ("-v", "--verbose", "--log-format", "-L", "--print-build-logs")
                    or a.startswith("--log-format=")
                    for a in passthrough
                )
                extra = [a for a in passthrough if a != "--rom"]
                cmd = ["nh", "os", target, f"{cfg}#{host}"]
                if use_rom:
                    cmd.extend(extra)
                    try:
                        subprocess.run(cmd, check=True)
                    except subprocess.CalledProcessError as exc:
                        fatal(f"rebuild failed (exit code {exc.returncode})")
                elif sys.stdout.isatty() and not user_wants_raw:
                    if "--no-rom" not in extra:
                        cmd.append("--no-rom")
                    cmd.extend(["--log-format", "internal-json"])
                    cmd.extend(extra)
                    cmd.extend(["--", "-v"])
                    rc = self._run_nh_with_progress(cmd)
                    if rc != 0:
                        fatal(f"rebuild failed (exit code {rc})")
                else:
                    if "--no-rom" not in extra:
                        cmd.append("--no-rom")
                    cmd.extend(extra)
                    try:
                        subprocess.run(cmd, check=True)
                    except subprocess.CalledProcessError as exc:
                        fatal(f"rebuild failed (exit code {exc.returncode})")
            else:
                step(f"rebuilding {host} ({target}) via nixos-rebuild")
                cmd = ["sudo", "nixos-rebuild", target, "--flake", f"{cfg}#{host}"]
                if passthrough:
                    cmd.extend(passthrough)
                try:
                    subprocess.run(cmd, check=True)
                except subprocess.CalledProcessError as exc:
                    fatal(f"rebuild failed (exit code {exc.returncode})")
            ok("rebuild completed successfully")

        elif is_arch():
            step("updating system packages on Arch Linux...")
            if shutil.which("yay"):
                subprocess.run(["yay", "-Syu", "--noconfirm"], check=True)
            elif shutil.which("pacman"):
                subprocess.run(["sudo", "pacman", "-Syu", "--noconfirm"], check=True)
            ok("Arch Linux packages updated")
        elif shutil.which("dnf"):
            step("updating system packages via dnf...")
            subprocess.run(["sudo", "dnf", "upgrade", "-y"], check=True)
            ok("Fedora/RHEL packages updated")
        elif shutil.which("apt-get"):
            step("updating system packages via apt...")
            subprocess.run(["sudo", "apt-get", "update"], check=True)
            subprocess.run(["sudo", "apt-get", "upgrade", "-y"], check=True)
            ok("Debian/Ubuntu packages updated")
        else:
            warn(f"no supported package manager detected for {platform.system()}")

    def _run_nh_with_progress(self, cmd: list[str]) -> int:
        spinner = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
        bar_w = 22
        start = time.monotonic()
        lock = threading.Lock()
        stop_evt = threading.Event()
        state: dict[str, object] = {
            "phase": "evaluating",
            "detail": "reading flake...",
            "eval_files": 0,
            "done": 0,
            "expected": 0,
            "running": 0,
            "active": {},
            "spin": 0,
        }
        nodes: dict[int, dict[str, object]] = {}
        node_order: list[int] = []
        drawn_lines = 0
        ansi_re = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
        tail_logs: list[str] = []
        max_tree_rows = 10

        def fmt_dur(sec: float) -> str:
            s = max(0, int(sec))
            m, r = divmod(s, 60)
            return f"{m}m{r:02d}s" if m else f"{r}s"

        def short_drv(text: str) -> str:
            m = re.search(r"/nix/store/[a-z0-9]{32}-([^'\"]+)", text)
            name = m.group(1) if m else text
            return name[:-4] if name.endswith(".drv") else name

        def truncate_plain(text: str, max_len: int) -> str:
            if max_len <= 1:
                return ""
            return text if len(text) <= max_len else text[: max_len - 1] + "…"

        def render_tree_lines(cols: int, max_rows: int = max_tree_rows) -> list[str]:
            if not node_order:
                return []
            spin_ch = spinner[int(state["spin"]) % len(spinner)]
            now = time.monotonic()

            running_ids = [i for i in node_order if nodes[i]["status"] == "running"]
            failed_ids = [i for i in node_order if nodes[i]["status"] == "failed"]
            done_ids = [i for i in node_order if nodes[i]["status"] == "done"]

            # Keep failed + active nodes visible, filling the rest with most recent completed.
            shown = failed_ids + running_ids
            if len(shown) < max_rows:
                rem = max_rows - len(shown)
                shown = done_ids[-rem:] + shown
            else:
                shown = shown[:max_rows]

            hidden = max(0, len(node_order) - len(shown))
            lines: list[str] = []
            total = len(shown)
            for idx, nid in enumerate(shown):
                n = nodes[nid]
                status = str(n["status"])
                kind = str(n["kind"])
                name = str(n["name"])
                dur = fmt_dur((float(n["ended"]) if n["ended"] else now) - float(n["started"]))

                if idx == 0 and hidden > 0:
                    lines.append(f"  {GRAY}╭─ … {hidden} earlier task{'s' if hidden != 1 else ''}{OFF}")
                    branch = "├─" if total > 1 else "╰─"
                elif idx == 0:
                    branch = "╭─"
                elif idx == total - 1:
                    branch = "╰─"
                else:
                    branch = "├─"

                if status == "failed":
                    icon = f"{RED}✘{OFF}"
                    tail = f"{RED}failed{OFF} {GRAY}({dur}){OFF}"
                elif status == "done":
                    icon = f"{GREEN}✔{OFF}"
                    tail = f"{GRAY}({dur}){OFF}"
                elif kind == "fetch":
                    icon = f"{CYAN}↓{OFF}"
                    tail = f"{CYAN}fetching{OFF} {GRAY}({dur}){OFF}"
                else:
                    icon = f"{YELLOW}{spin_ch}{OFF}"
                    note = str(n.get("note") or "")
                    note_budget = max(18, cols - len(name) - 18)
                    short_note = truncate_plain(note, note_budget) if note else ""
                    tail = f"{GRAY}{dur}{OFF}" + (f" {GRAY}· {short_note}{OFF}" if short_note else "")

                budget = max(16, cols - 28)
                short_name = truncate_plain(name, budget)
                lines.append(f"  {GRAY}{branch}{OFF} {icon} {short_name} {tail}")
            return lines

        def render_status_line(cols: int) -> str:
            t_str = fmt_dur(time.monotonic() - start)
            spin_ch = spinner[int(state["spin"]) % len(spinner)]
            phase = str(state["phase"])
            done = int(state["done"])
            expected = int(state["expected"])
            running = int(state["running"])
            detail = str(state["detail"])

            active_n = running or sum(1 for i in node_order if nodes[i]["status"] == "running")

            if expected > 0 and phase in ("building", "fetching"):
                ratio = max(0.0, min(1.0, done / expected))
                pct_num = int(round(ratio * 100))
                if active_n > 0 and pct_num >= 100:
                    pct_num = 99
                filled = int(round((pct_num / 100.0) * bar_w))
                bar = f"{GREEN}{'█' * filled}{GRAY}{'░' * (bar_w - filled)}{OFF}"
                pct = f"{pct_num:3d}%"
                mid = f"{done}/{expected}" + (f" · {active_n} active" if active_n else "")
                detail_budget = max(16, cols - bar_w - len(phase) - len(mid) - len(t_str) - 22)
                short_detail = truncate_plain(detail, detail_budget)
                line = f"  {CYAN}{spin_ch}{OFF} [{bar}] {pct} {phase} ({mid}) · {short_detail} {GRAY}({t_str}){OFF}"
            else:
                ev = int(state["eval_files"])
                ev_str = f" · {ev} files" if ev > 0 and phase == "evaluating" else ""
                pulse = int(state["spin"]) % bar_w
                seg = "".join(
                    f"{CYAN}━{OFF}" if abs(i - pulse) <= 1 else f"{GRAY}─{OFF}"
                    for i in range(bar_w)
                )
                detail_budget = max(16, cols - bar_w - len(phase) - len(ev_str) - len(t_str) - 16)
                short_detail = truncate_plain(detail, detail_budget)
                line = f"  {CYAN}{spin_ch}{OFF} [{seg}] {phase}{ev_str} · {short_detail} {GRAY}({t_str}){OFF}"

            plain_len = len(ansi_re.sub("", line))
            if plain_len > cols:
                overflow = plain_len - cols + 1
                trimmed = detail[:-overflow] + "…" if overflow < len(detail) else ""
                if expected > 0 and phase in ("building", "fetching"):
                    ratio = max(0.0, min(1.0, done / expected))
                    pct_num = min(99, int(round(ratio * 100))) if active_n > 0 else int(round(ratio * 100))
                    filled = int(round((pct_num / 100.0) * bar_w))
                    bar = f"{GREEN}{'█' * filled}{GRAY}{'░' * (bar_w - filled)}{OFF}"
                    line = f"  {CYAN}{spin_ch}{OFF} [{bar}] {pct_num:3d}% {done}/{expected} {trimmed} {GRAY}({t_str}){OFF}"
                else:
                    line = f"  {CYAN}{spin_ch}{OFF} {phase} {trimmed} {GRAY}({t_str}){OFF}"
            return line

        def clear_block() -> None:
            nonlocal drawn_lines
            if drawn_lines > 1:
                sys.stdout.write(f"\033[{drawn_lines - 1}A")
            sys.stdout.write("\r\033[J")
            sys.stdout.flush()
            drawn_lines = 0

        def write_block() -> None:
            nonlocal drawn_lines
            cols = max(40, shutil.get_terminal_size((100, 24)).columns - 1)
            tree = render_tree_lines(cols)
            bar_line = render_status_line(cols)
            block = tree + [bar_line]
            if drawn_lines > 1:
                sys.stdout.write(f"\033[{drawn_lines - 1}A")
            sys.stdout.write("\r\033[J" + "\n".join(block))
            sys.stdout.flush()
            drawn_lines = len(block)

        def emit_line(msg: str) -> None:
            clear_block()
            sys.stdout.write(msg.rstrip("\n") + "\n")
            sys.stdout.flush()
            write_block()

        def ticker() -> None:
            while not stop_evt.wait(0.2):
                with lock:
                    state["spin"] = int(state["spin"]) + 1
                    write_block()

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        t = threading.Thread(target=ticker, daemon=True)
        t.start()
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.rstrip("\r\n")
                if not line:
                    continue
                if line.startswith("@nix "):
                    try:
                        ev = json.loads(line[5:])
                    except json.JSONDecodeError:
                        continue
                    action = ev.get("action")
                    with lock:
                        if action == "msg":
                            msg = str(ev.get("msg", ""))
                            level = int(ev.get("level", 3))
                            if msg.startswith("evaluating file "):
                                state["phase"] = "evaluating"
                                state["eval_files"] = int(state["eval_files"]) + 1
                                fname = msg.split("'")[-2] if "'" in msg else msg
                                state["detail"] = Path(fname).name
                            elif msg.startswith('linking "') or "/nix/store/.links/" in msg:
                                pass
                            elif level == 0 or (level == 1 and ("warning:" in msg.lower() or "error:" in msg.lower())):
                                clean_msg = ansi_re.sub("", msg)
                                emit_line(f"  {GRAY}┃{OFF} {YELLOW}!{OFF} {clean_msg}" if level == 1 else f"  {GRAY}┃{OFF} {RED}✘{OFF} {clean_msg}")
                        elif action == "start":
                            atype = ev.get("type", 0)
                            text = str(ev.get("text", ""))
                            aid = ev.get("id")
                            if atype == 105:  # actBuild
                                state["phase"] = "building"
                                name = short_drv(text)
                                active = state["active"]
                                if isinstance(active, dict) and aid is not None:
                                    active[aid] = name
                                if isinstance(aid, int) and aid not in nodes:
                                    nodes[aid] = {
                                        "name": name,
                                        "status": "running",
                                        "kind": "build",
                                        "started": time.monotonic(),
                                        "ended": 0.0,
                                        "note": "",
                                    }
                                    node_order.append(aid)
                                state["detail"] = name
                            elif atype == 106 or "copying path" in text:  # actCopyPath
                                if state["phase"] != "building":
                                    state["phase"] = "fetching"
                                name = short_drv(text)
                                if isinstance(aid, int) and aid not in nodes:
                                    nodes[aid] = {
                                        "name": name,
                                        "status": "running",
                                        "kind": "fetch",
                                        "started": time.monotonic(),
                                        "ended": 0.0,
                                        "note": "",
                                    }
                                    node_order.append(aid)
                                state["detail"] = name
                            elif "querying info" in text:
                                state["phase"] = "querying"
                                state["detail"] = "checking caches..."
                            elif "evaluating" in text:
                                state["phase"] = "evaluating"
                                state["detail"] = "evaluating flake..."
                            elif text:
                                state["detail"] = text[:48]
                        elif action == "stop":
                            aid = ev.get("id")
                            active = state["active"]
                            if isinstance(active, dict) and aid in active:
                                del active[aid]
                                if active:
                                    state["detail"] = next(reversed(active.values()))
                            if isinstance(aid, int) and aid in nodes and nodes[aid]["status"] == "running":
                                nodes[aid]["status"] = "done"
                                nodes[aid]["ended"] = time.monotonic()
                        elif action == "result":
                            rtype = ev.get("type")
                            fields = ev.get("fields") or []
                            rid = ev.get("id")
                            if rtype == 105 and len(fields) >= 3:  # resProgress
                                state["done"] = int(fields[0])
                                state["expected"] = int(fields[1])
                                state["running"] = int(fields[2])
                                if int(fields[1]) > 0 and state["phase"] in ("evaluating", "querying"):
                                    state["phase"] = "building"
                            elif rtype == 101 and fields:  # resBuildLogLine
                                log_txt = ansi_re.sub("", str(fields[0])).strip()
                                if log_txt:
                                    state["detail"] = log_txt
                                    if isinstance(rid, int) and rid in nodes:
                                        nodes[rid]["note"] = log_txt
                                    tail_logs.append(log_txt)
                                    if len(tail_logs) > 25:
                                        del tail_logs[0]
                            elif rtype == 107 and isinstance(rid, int) and rid in nodes:
                                nodes[rid]["status"] = "failed"
                                nodes[rid]["ended"] = time.monotonic()
                else:
                    with lock:
                        if "activating" in line.lower() or "switching" in line.lower():
                            state["phase"] = "activating"
                            state["detail"] = line.strip()[:48]
                        emit_line(line)
        except KeyboardInterrupt:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
            return 130
        finally:
            stop_evt.set()
            t.join(timeout=1)
            with lock:
                clear_block()
        rc = proc.wait()
        if node_order:
            cols = max(40, shutil.get_terminal_size((100, 24)).columns - 1)
            if rc != 0:
                for nid in node_order:
                    if nodes[nid]["status"] == "running":
                        nodes[nid]["status"] = "failed"
                        nodes[nid]["ended"] = time.monotonic()
            for tline in render_tree_lines(cols, max_rows=16):
                sys.stdout.write(tline + "\n")
            sys.stdout.flush()
        if rc != 0 and tail_logs:
            sys.stderr.write(f"  {GRAY}┃{OFF} last build output:\n")
            for ln in tail_logs[-15:]:
                sys.stderr.write(f"  {GRAY}┃{OFF}   {ln}\n")
        return rc

    def update(self) -> None:
        cfg = self.get_config_dir()
        update_sh = cfg / "update.sh"
        flags: list[str] = []
        if getattr(self.args, "rebuild", False):
            flags.append("--rebuild")
        if getattr(self.args, "check", False):
            flags.append("--check")
        if is_nixos() and update_sh.is_file() and os.access(update_sh, os.X_OK):
            os.execv(str(update_sh), [str(update_sh), *flags])

        # Updates always track main: the checkout may sit on a stale branch
        # with no counterpart on the remote, which used to fail the pull.
        step(f"pulling latest updates from origin/main in {cfg}...")
        subprocess.run(["git", "-C", str(cfg), "pull", "--ff-only", "origin", "main"], check=False)
        if not getattr(self.args, "check", False):
            self.rebuild()

    def _switch_repo(self, repo: Path, branch: str) -> bool:
        """Switch one checkout to branch, tracking origin/branch."""
        if not (repo / ".git").exists():
            return False
        step(f"switching {repo.name} to {branch}...")
        old_head = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--quiet", "--verify", "HEAD"],
            capture_output=True, text=True, check=False,
        ).stdout.strip()
        fetch = subprocess.run(
            ["git", "-C", str(repo), "fetch", "--quiet", "origin", branch],
            check=False,
        )
        if fetch.returncode != 0:
            warn(f"branch {branch} does not exist on origin for {repo.name}")
            return False
        local = subprocess.run(
            ["git", "-C", str(repo), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
            check=False,
        )
        if local.returncode == 0:
            cmd = ["git", "-C", str(repo), "checkout", "--quiet", branch]
        else:
            cmd = ["git", "-C", str(repo), "checkout", "--quiet", "-b", branch, "--track", f"origin/{branch}"]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            warn(f"could not switch {repo.name} to {branch}: {(res.stderr or res.stdout).strip()}")
            return False
        ok(f"{repo.name} is now on {branch}")
        if old_head:
            ancestor = subprocess.run(
                ["git", "-C", str(repo), "merge-base", "--is-ancestor", old_head, "HEAD"],
                check=False,
            )
            if ancestor.returncode != 0:
                warn(f"{repo.name}: commits from the previous branch are not on {branch} -- they stay on the old branch")
        return True

    def switch(self) -> None:
        cfg = self.get_config_dir()
        branch = getattr(self.args, "branch", None) or getattr(self.args, "action_target", None)
        if not branch or branch == "switch":
            fatal("usage: zenith switch <branch>")
        if not self._switch_repo(cfg, branch):
            fatal(f"could not switch {cfg} to {branch}")
        for sib in (cfg.parent / "zenith-shell", cfg.parent / "zenith-cli"):
            if (sib / ".git").exists():
                self._switch_repo(sib, branch)
        ok(f"all checkouts switched to {branch} (run 'zenith update --rebuild' to apply)")

    def rollback(self) -> None:
        if is_nixos():
            step("rolling back to the previous NixOS generation")
            subprocess.run(["sudo", "nixos-rebuild", "switch", "--rollback"], check=True)
            ok("rollback completed")
        else:
            warn("rollback is currently only supported on NixOS")

    def _resolve_days(self) -> int:
        if getattr(self.args, "all", False):
            return 0
        days_opt = getattr(self.args, "days_opt", None)
        if days_opt is not None:
            return days_opt
        days = getattr(self.args, "days", None)
        if days is not None:
            return days
        target = getattr(self.args, "action_target", None)
        if isinstance(target, str) and target != "switch":
            s = target.strip().lower()
            if s.endswith("d"):
                s = s[:-1]
            if s.isdigit():
                return int(s)
        return 7

    def _confirm(self, prompt: str) -> bool:
        if getattr(self.args, "all", False):
            return True
        if not sys.stdin.isatty():
            return False
        try:
            ans = input(f"  ? {prompt} [y/N]: ").strip().lower()
        except EOFError:
            return False
        return ans in ("y", "yes")

    def gc(self) -> None:
        days = self._resolve_days()
        if is_nixos():
            gc_args = ["-d"] if days == 0 else ["--delete-older-than", f"{days}d"]
            msg = "removing all old NixOS generations" if days == 0 else f"removing NixOS generations older than {days}d"
            step(msg)
            if os.geteuid() != 0 and shutil.which("sudo"):
                subprocess.run(["sudo", "-v"], check=False)
                subprocess.run(["sudo", "nix-collect-garbage", *gc_args], check=False)
            elif os.geteuid() == 0:
                subprocess.run(["nix-collect-garbage", *gc_args], check=False)
            subprocess.run(["nix-collect-garbage", *gc_args], check=False)
            ok("garbage collection completed")
        elif is_arch():
            step("cleaning package cache...")
            if shutil.which("paccache"):
                subprocess.run(["sudo", "paccache", "-r"], check=False)
            elif shutil.which("yay"):
                subprocess.run(["yay", "-Sc", "--noconfirm"], check=False)
            ok("cache cleaned")
        elif shutil.which("dnf"):
            step("cleaning dnf package cache...")
            subprocess.run(["sudo", "dnf", "clean", "all"], check=False)
            ok("cache cleaned")
        elif shutil.which("apt-get"):
            step("cleaning apt package cache...")
            subprocess.run(["sudo", "apt-get", "autoremove", "-y"], check=False)
            subprocess.run(["sudo", "apt-get", "clean"], check=False)
            ok("cache cleaned")

    def clean(self) -> None:
        days = self._resolve_days()
        cfg = self.find_config_dir() if hasattr(self, "find_config_dir") else None
        if cfg is None:
            try:
                cfg = find_config()
            except Exception:
                cfg = None
        home = get_home()
        disk_target = Path("/home") if Path("/home").exists() else Path("/")

        def avail() -> int:
            return shutil.disk_usage(disk_target).free

        def fmt_bytes(b: int) -> str:
            b = max(0, b)
            if b >= 1024 ** 3:
                return f"{b / (1024 ** 3):.2f} GiB"
            if b >= 1024 ** 2:
                return f"{b / (1024 ** 2):.1f} MiB"
            if b >= 1024:
                return f"{b // 1024} KiB"
            return "0 B"

        avail_start = avail()
        run_all = getattr(self.args, "all", False)
        if os.geteuid() != 0 and shutil.which("sudo"):
            subprocess.run(["sudo", "-v"], check=False)

        s = avail()
        if not run_all and days > 0 and self._confirm(f"delete ALL old NixOS generations instead of keeping last {days}d?"):
            days = 0
        gc_msg = "deleting all old generations" if days == 0 else f"deleting generations older than {days}d"
        step(f"1/8: running garbage collection ({gc_msg})")
        if is_nixos():
            gc_args = ["-d"] if days == 0 else ["--delete-older-than", f"{days}d"]
            if os.geteuid() == 0:
                subprocess.run(["nix-collect-garbage", *gc_args], check=False, stderr=subprocess.DEVNULL)
            elif shutil.which("sudo"):
                subprocess.run(["sudo", "nix-collect-garbage", *gc_args], check=False, stderr=subprocess.DEVNULL)
            subprocess.run(["nix-collect-garbage", *gc_args], check=False, stderr=subprocess.DEVNULL)
        elif shutil.which("paccache"):
            subprocess.run(["sudo", "paccache", "-r"], check=False)
        ok(f"generations cleaned (freed {fmt_bytes(avail() - s)})")

        s = avail()
        step("2/8: removing build symlinks, /tmp nix-build dirs, and stale temp files")
        for base in [b for b in [cfg, home] if b is not None]:
            for res in base.glob("result*"):
                try:
                    if res.is_symlink() or res.is_file():
                        res.unlink()
                    elif res.is_dir():
                        shutil.rmtree(res)
                except OSError:
                    pass
        for tmp_dir in [Path("/tmp"), Path("/var/tmp")]:
            for p in tmp_dir.glob("nix-*"):
                shutil.rmtree(p, ignore_errors=True)
        ok(f"temp files purged (freed {fmt_bytes(avail() - s)})")

        s = avail()
        step("3/8: clearing browser & app caches (preserving logins, cookies & profiles)")
        for b in ["zen", "thorium", "BraveSoftware", "chromium", "chromium-headless", "mozilla", "floorp", "librewolf", "google-chrome", "vivaldi", "epiphany", "limusic", "Root", "rootapp"]:
            shutil.rmtree(home / ".cache" / b, ignore_errors=True)
        for prof_root in [home / ".zen", home / ".mozilla/firefox"]:
            if prof_root.is_dir():
                for prof in prof_root.iterdir():
                    if prof.is_dir():
                        for sub in ["cache2", "startupCache", "shader-cache", "minidumps", "crashes", "saved-telemetry-pings"]:
                            shutil.rmtree(prof / sub, ignore_errors=True)
        for app in ["BraveSoftware/Brave-Origin", "BraveSoftware/Brave-Browser", "thorium", "chromium", "chromium-headless", "google-chrome", "YouTube Music", "figma-linux", "Element", "Cursor", "antigravity", "obsidian", "Code", "zed", "Root", "rootapp"]:
            base = home / ".config" / app
            if base.is_dir():
                profile_dirs = [base, base / "Default", *[p for p in base.glob("Profile *") if p.is_dir()]]
                for pdir in profile_dirs:
                    for sub in ["Cache", "Code Cache", "GPUCache", "CachedData", "GrShaderCache", "ShaderCache", "DawnGraphiteCache", "DawnWebGPUCache", "GraphiteDawnCache", "Crashpad/completed", "logs"]:
                        shutil.rmtree(pdir / sub, ignore_errors=True)
        for c in [
            home / ".config/vesktop/sessionData/Cache", home / ".config/vesktop/sessionData/Code Cache",
            home / ".config/vesktop/sessionData/GPUCache",
            home / ".local/share/Steam/logs", home / ".local/share/Steam/appcache/httpcache",
            home / ".local/share/zed/logs",
        ]:
            shutil.rmtree(c, ignore_errors=True)
        for p in (home / ".gemini").glob("antigravity-*/log"):
            shutil.rmtree(p, ignore_errors=True)
        ok(f"browser and app caches cleared (freed {fmt_bytes(avail() - s)})")

        s = avail()
        step("4/8: clearing developer & package manager caches (npm, uv, pip, pnpm, cargo)")
        for c in [
            home / ".npm/_cacache", home / ".npm/_logs", home / ".npm/_npx",
            home / ".cache/uv", home / ".cache/pip", home / ".cache/pnpm", home / ".cache/yarn",
            home / ".cache/prisma", home / ".cache/node", home / ".cache/typescript",
            home / ".cache/go-build", home / ".cache/ms-playwright",
            home / ".cache/nh", home / ".cache/nixpkgs-review",
            home / ".local/share/pnpm/store", home / ".cargo/registry/cache", home / ".cargo/git/db",
        ]:
            shutil.rmtree(c, ignore_errors=True)
        nix_cache = home / ".cache/nix"
        if nix_cache.exists() and self._confirm("clear Nix eval cache (~/.cache/nix)? Next rebuild will evaluate slower"):
            shutil.rmtree(nix_cache, ignore_errors=True)
        ok(f"developer caches cleared (freed {fmt_bytes(avail() - s)})")

        s = avail()
        step("5/8: clearing thumbnails & GPU shader caches")
        for c in [home / ".cache/thumbnails", home / ".cache/fontconfig", home / ".cache/nvidia"]:
            shutil.rmtree(c, ignore_errors=True)
        for p in (home / ".cache").glob("mesa_shader_cache*"):
            shutil.rmtree(p, ignore_errors=True)
        for p in (home / ".cache").glob("qtshadercache*"):
            shutil.rmtree(p, ignore_errors=True)
        recent = home / ".local/share/recently-used.xbel"
        if recent.exists():
            recent.unlink(missing_ok=True)
        trash = home / ".local/share/Trash"
        if trash.exists() and self._confirm("empty Trash (~/.local/share/Trash)?"):
            shutil.rmtree(trash, ignore_errors=True)
        ok(f"thumbnails and shaders cleared (freed {fmt_bytes(avail() - s)})")

        s = avail()
        step("6/8: vacuuming systemd journals (>2d / >50M) and clearing coredumps")
        if shutil.which("journalctl"):
            cmd = ["journalctl", "--vacuum-time=2d", "--vacuum-size=50M"]
            if os.geteuid() == 0:
                subprocess.run(cmd, check=False, stderr=subprocess.DEVNULL)
                subprocess.run(["sh", "-c", "rm -rf /var/lib/systemd/coredump/*"], check=False, stderr=subprocess.DEVNULL)
            elif shutil.which("sudo"):
                subprocess.run(["sudo", *cmd], check=False, stderr=subprocess.DEVNULL)
                subprocess.run(["sudo", "sh", "-c", "rm -rf /var/lib/systemd/coredump/*"], check=False, stderr=subprocess.DEVNULL)
            subprocess.run(["journalctl", "--user", "--vacuum-time=2d", "--vacuum-size=50M"], check=False, stderr=subprocess.DEVNULL)
        ok(f"journals and coredumps cleared (freed {fmt_bytes(avail() - s)})")

        s = avail()
        step("7/8: optional cleanup (Docker & local debug builds)")
        if shutil.which("docker") and subprocess.run(["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            if self._confirm("prune unused Docker images, containers, and build cache?"):
                subprocess.run(["docker", "system", "prune", "-af"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if cfg is not None:
            debug_targets = [p for p in cfg.parent.glob("*/target/debug") if p.is_dir()]
            if debug_targets and self._confirm(f"remove {len(debug_targets)} Rust target/debug build folder(s)?"):
                for dt in debug_targets:
                    shutil.rmtree(dt, ignore_errors=True)
        ok(f"optional cleanup finished (freed {fmt_bytes(avail() - s)})")

        s = avail()
        step("8/8: optimizing storage")
        if is_nixos():
            if os.geteuid() == 0:
                subprocess.run(["nix-store", "--optimise"], check=False)
            elif shutil.which("sudo"):
                subprocess.run(["sudo", "nix-store", "--optimise"], check=False)
        ok(f"storage optimized (freed {fmt_bytes(avail() - s)})")

        step("disk space summary")
        kv("FREED", fmt_bytes(avail() - avail_start))
        subprocess.run(["df", "-h", str(disk_target)], check=False)
        ok("cleanup complete")

    def size(self) -> None:
        if getattr(self.args, "ncdu", False):
            if not shutil.which("ncdu"):
                fatal("ncdu is not installed")
            os.execvp("ncdu", ["ncdu", getattr(self.args, "target", "/nix/store")])

        def fmt_sz(sz: int) -> str:
            if sz >= 1024 ** 3:
                return f"{sz / (1024 ** 3):6.2f} GiB"
            if sz >= 1024 ** 2:
                return f"{sz / (1024 ** 2):6.1f} MiB"
            return f"{sz / 1024:6.1f} KiB"

        home = get_home()
        if is_nixos():
            step("Nix store & system closure summary")
            subprocess.run(["df", "-h", "/nix/store"], check=False)
            all_res = subprocess.run(["nix", "path-info", "--all", "-s"], capture_output=True, text=True, check=False)
            cur_res = subprocess.run(["nix", "path-info", "-rs", "/run/current-system"], capture_output=True, text=True, check=False)

            all_entries: list[tuple[int, str]] = []
            for line in all_res.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    all_entries.append((int(parts[1]), parts[0]))
            cur_paths: set[str] = set()
            cur_bytes = 0
            for line in cur_res.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    cur_paths.add(parts[0])
                    cur_bytes += int(parts[1])

            all_bytes = sum(sz for sz, _ in all_entries)
            extra_count = max(0, len(all_entries) - len(cur_paths))
            extra_bytes = max(0, all_bytes - cur_bytes)
            ok(f"total /nix/store NAR size: {fmt_sz(all_bytes).strip()} ({len(all_entries)} store paths)")
            ok(f"active system (/run/current-system): {fmt_sz(cur_bytes).strip()} ({len(cur_paths)} store paths)")
            ok(f"non-active paths (old gens / other roots / uncollected): {fmt_sz(extra_bytes).strip()} ({extra_count} store paths)")

            sys_gens = len(list(Path("/nix/var/nix/profiles").glob("system-*-link"))) if Path("/nix/var/nix/profiles").is_dir() else 0
            auto_roots = len(list(Path("/nix/var/nix/gcroots/auto").iterdir())) if Path("/nix/var/nix/gcroots/auto").is_dir() else 0
            ok(f"GC roots keeping paths: {sys_gens} system generations, {auto_roots} auto roots (result/.direnv)")

            step("top 20 largest paths in /nix/store (and why they exist)")
            all_entries.sort(reverse=True)
            for sz, path in all_entries[:20]:
                name = path.split("-", 1)[1] if "-" in path else path
                if path in cur_paths:
                    print(f"     {fmt_sz(sz)}  [active]     {name}")
                    why_res = subprocess.run(["nix", "why-depends", "/run/current-system", path], capture_output=True, text=True, check=False)
                    hops = []
                    for wline in why_res.stdout.splitlines()[1:6]:
                        idx = wline.find("/nix/store/")
                        if idx != -1:
                            seg = wline[idx + len("/nix/store/"):]
                            hops.append(seg.split("-", 1)[1] if "-" in seg else seg)
                    if hops:
                        print(f"                   └─ via: {' -> '.join(hops)}")
                else:
                    print(f"     {fmt_sz(sz)}  [non-active] {name} (old gen / other root / dead)")

        step(f"top directories in {home}")
        candidates = [str(home / d) for d in [".cache", ".local/share", ".config", ".npm", ".cargo", ".zen", ".gemini"] if (home / d).exists()]
        if candidates:
            du = subprocess.run(["du", "-sb", *candidates], capture_output=True, text=True, check=False)
            rows = []
            for line in du.stdout.splitlines():
                parts = line.split(None, 1)
                if len(parts) == 2 and parts[0].isdigit():
                    rows.append((int(parts[0]), parts[1]))
            for sz, dpath in sorted(rows, reverse=True):
                print(f"     {fmt_sz(sz)}  {dpath}")
        ok("tip: run 'zenith size --ncdu' (or 'zenith size --ncdu ~') for interactive ncdu browser")

    def check(self) -> None:
        from zenith.subcommands.check_ui import render_dashboard

        no_clean = getattr(self.args, "no_clean", False)
        if no_clean:
            disable_footer()
        if not no_clean:
            self.clean()
        render_dashboard(no_clean=no_clean)

    def doctor(self) -> None:
        cfg = find_config()
        host = socket.gethostname()
        current_user = getpass.getuser()

        step("config")
        print(f"     directory: {cfg or 'Not found'}")
        print(f"     hostname:  {host}")
        if cfg and (cfg / "hosts" / host).is_dir():
            ok(f"hosts/{host} exists")
        elif is_nixos():
            warn(f"no hosts/{host} -- see zenith doctor for NixOS setup")

        step("identity")
        if cfg and (cfg / "vars.nix").is_file():
            content = (cfg / "vars.nix").read_text()
            m = re.search(r'user\s*=\s*"([^"]+)"', content)
            if m:
                configured_user = m.group(1)
                if configured_user == current_user:
                    ok(f"vars.nix user is {configured_user}")
                else:
                    warn(f"vars.nix says user = \"{configured_user}\" but you are {current_user}")
            else:
                warn("could not read user from vars.nix")
        else:
            ok(f"user: {current_user}")

        step("desktop session")
        res = subprocess.run(["pgrep", "-f", "polkitagent|polkit-gnome|polkit-kde"], capture_output=True, check=False)
        if res.returncode == 0:
            ok("a polkit agent is running")
        else:
            warn("no polkit agent -- privileged actions will fail silently")

        step("virtualisation")
        if shutil.which("virsh"):
            v_res = subprocess.run(["virsh", "-c", "qemu:///system", "net-info", "default"], capture_output=True, text=True, check=False)
            if re.search(r"^Active:\s+yes\b", v_res.stdout, re.MULTILINE):
                ok("libvirt default network is active")
            else:
                warn("libvirt default network is inactive -- VMs will refuse to start")

        step("battery care")
        charge_limit_writable = False
        candidates = list(Path("/sys/bus/platform/drivers/ideapad_acpi").glob("*/conservation_mode")) + \
                     list(Path("/sys/class/power_supply").glob("*/charge_control_end_threshold"))
        if candidates:
            node = candidates[0]
            if os.access(node, os.W_OK):
                ok("charge limit is writable without a password")
            else:
                warn("charge limit is read-only -- the desktop toggle needs a password prompt")

        step("audio subsystem")
        p_pw = subprocess.run(["pgrep", "-f", "pipewire"], capture_output=True, check=False)
        p_wp = subprocess.run(["pgrep", "-f", "wireplumber"], capture_output=True, check=False)
        if p_pw.returncode == 0 and p_wp.returncode == 0:
            ok("pipewire and wireplumber are active")
        else:
            warn("audio subsystem incomplete")

        step("graphics & display")
        if Path("/dev/dri").is_dir():
            ok("hardware rendering device nodes present (/dev/dri)")
        else:
            warn("no /dev/dri render devices detected")

        step("backlight permissions")
        bl_paths = list(Path("/sys/class/backlight").glob("*/brightness"))
        if bl_paths:
            all_w = all(os.access(p, os.W_OK) for p in bl_paths)
            if all_w:
                ok(f"backlight brightness nodes writable ({bl_paths[0].parent.name})")
            else:
                warn(f"backlight node {bl_paths[0]} is not writable by current user")

        step("desktop shell & daemons")
        p_qs = subprocess.run(["pgrep", "-f", "quickshell|caelestia-shell"], capture_output=True, check=False)
        if p_qs.returncode == 0:
            ok("desktop shell is running")
        else:
            warn("desktop shell is not currently running")

        if shutil.which("awww"):
            a_res = subprocess.run(["awww", "query"], capture_output=True, check=False)
            if a_res.returncode == 0:
                ok("awww wallpaper daemon is active")
            elif getattr(self.args, "fix", False):
                subprocess.Popen(["awww-daemon"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                ok("started awww-daemon")
            else:
                warn("awww-daemon is not running")

        if getattr(self.args, "fix", False):
            step("auto-repairs")
            home = get_home()
            cfg = find_config()
            if cfg and (cfg / ".git").exists():
                subprocess.run(["git", "-C", str(cfg), "config", "merge.ours.driver", "true"], check=False)
                ok("verified git merge.ours.driver=true")
            agy_file = home / ".gemini" / "antigravity"
            if agy_file.is_file() and agy_file.stat().st_size == 0:
                agy_file.unlink(missing_ok=True)
                ok("removed 0-byte ~/.gemini/antigravity file")
            kube_cfg = home / ".kube" / "config"
            if kube_cfg.is_file():
                os.chmod(kube_cfg, 0o600)
                ok("verified ~/.kube/config permissions (0600)")

        if is_nixos():
            step("store")
            gen = subprocess.run(
                ["nix-env", "--list-generations", "-p", "/nix/var/nix/profiles/system"],
                capture_output=True,
                text=True,
                check=False
            )
            count = len(gen.stdout.strip().splitlines()) if gen.stdout.strip() else 0
            if count > 0:
                print(f"     {count} system generations")
            ok("nix store accessible")
