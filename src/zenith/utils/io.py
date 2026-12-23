import atexit
import sys
import time

BLUE = "\033[1;34m"
GREEN = "\033[1;32m"
YELLOW = "\033[1;33m"
RED = "\033[1;31m"
BOLD = "\033[1m"
GRAY = "\033[38;5;242m"
CYAN = "\033[1;36m"
OFF = "\033[0m"

_START = time.monotonic()
_STEPS = 0
_OKS = 0
_WARNS = 0
_FAILED = False
_FOOTER_ENABLED = True


def disable_footer() -> None:
    global _FOOTER_ENABLED
    _FOOTER_ENABLED = False


def _print_footer() -> None:
    if not _FOOTER_ENABLED or _STEPS == 0 or _FAILED:
        return
    elapsed = time.monotonic() - _START
    dur = f"{elapsed:.1f}s" if elapsed < 10 else f"{int(round(elapsed))}s"
    now = time.strftime("%H:%M:%S")
    warn_part = f" │ {YELLOW}! {_WARNS}{OFF}" if _WARNS else ""
    print(f"{GRAY}┗━ ∑{OFF} {GREEN}✔ {_OKS}{OFF}{warn_part} {GRAY}│ Finished at {now} after {dur}{OFF}")


atexit.register(_print_footer)


def step(msg: str) -> None:
    global _STEPS
    _STEPS += 1
    print(f"{BLUE}>{OFF} {BOLD}{msg}{OFF}")


def ok(msg: str) -> None:
    global _OKS
    _OKS += 1
    print(f"  {GRAY}┃{OFF} {GREEN}✔{OFF} {msg}")


def warn(msg: str, prefix: bool = True) -> None:
    global _WARNS
    _WARNS += 1
    p = f"  {GRAY}┃{OFF} {YELLOW}!{OFF} " if prefix else ""
    print(f"{p}{msg}", file=sys.stderr)


def fatal(msg: str) -> None:
    global _FAILED
    _FAILED = True
    print(f"  {GRAY}┗━{OFF} {RED}✘ error:{OFF} {msg}", file=sys.stderr)
    sys.exit(1)


def kv(key: str, value: str) -> None:
    print(f"{BOLD}{key}:{OFF} {value}")


def log(msg: str) -> None:
    print(msg)
