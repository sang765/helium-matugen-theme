#!/usr/bin/env python3
"""Apply a matugen-generated color scheme to Helium (Chromium).

Preferred path: talk to Helium's internal WebUI Mojo handlers over the local
Chrome DevTools Protocol, so the theme updates live without restarting Helium.
Requires `--remote-debugging-port=<port>` in ~/.config/helium-browser-flags.conf.

Fallback path: when Helium is not running, update its Preferences file directly
so the theme is applied on the next launch.
"""

import argparse
import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_OUTPUT = Path.home() / ".local/state/helium-matugen-theme.json"
DEFAULT_PREFS = Path.home() / ".config/net.imput.helium/Default/Preferences"

VARIANTS = {
    "tonal-spot": 1,
    "neutral": 2,
    "vibrant": 3,
    "expressive": 4,
}
SEED_ROLES = ("source", "primary", "secondary", "tertiary")


class CdpError(Exception):
    pass


class WebSocket:
    """Minimal RFC 6455 client for localhost CDP (no external dependencies)."""

    def __init__(self, url: str, timeout: float = 5.0):
        if not url.startswith("ws://"):
            raise CdpError(f"unsupported websocket URL: {url}")
        rest = url[5:]
        host_port, _, path = rest.partition("/")
        host, _, port = host_port.partition(":")
        self.sock = socket.create_connection((host, int(port or 80)), timeout=timeout)
        self.buf = b""
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            f"GET /{path} HTTP/1.1\r\n"
            f"Host: {host_port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode())
        while b"\r\n\r\n" not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CdpError("websocket handshake closed")
            self.buf += chunk
        header, self.buf = self.buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in header.split(b"\r\n")[0]:
            raise CdpError(f"websocket handshake failed: {header.splitlines()[0]!r}")
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        )
        if expected not in header:
            raise CdpError("websocket accept mismatch")
        self.next_id = 0

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def _read_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self.buf)))
            if not chunk:
                raise CdpError("websocket connection closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, text: str):
        payload = text.encode()
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x81])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def recv(self) -> str:
        while True:
            first, second = self._read_exact(2)
            opcode = first & 0x0F
            length = second & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask_key = self._read_exact(4) if second & 0x80 else None
            payload = self._read_exact(length)
            if mask_key:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
            if opcode == 0x9:  # ping -> pong
                self.sock.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
                continue
            if opcode == 0x8:
                raise CdpError("websocket closed by peer")
            if opcode in (0x1, 0x2, 0x0):
                return payload.decode()
            raise CdpError(f"unexpected websocket opcode {opcode}")

    def call(self, method: str, params: dict | None = None, timeout: float = 8.0):
        self.next_id += 1
        msg_id = self.next_id
        self.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        self.sock.settimeout(max(0.5, deadline - time.monotonic()))
        while time.monotonic() < deadline:
            response = json.loads(self.recv())
            if response.get("id") == msg_id:
                if "error" in response:
                    raise CdpError(f"{method}: {response['error']}")
                return response.get("result", {})
        raise CdpError(f"{method}: timed out")


def http_json(url: str, method: str = "GET"):
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=3) as resp:
        return json.loads(resp.read().decode())


def argb_int(hex_color: str) -> int:
    value = hex_color.lstrip("#")
    if len(value) == 8:
        value = value[2:]  # ignore incoming alpha
    if len(value) != 6:
        raise ValueError(f"invalid hex color: {hex_color}")
    return 0xFF000000 | int(value, 16)


def signed_i32(value: int) -> int:
    return value - 0x100000000 if value >= 0x80000000 else value


def script_for(argb: int, dark: bool, variant: int) -> str:
    mode = 2 if dark else 1
    return (
        "(async () => {"
        " const [t, c] = await Promise.all(["
        "  import('chrome://resources/cr_components/theme_color_picker/theme_color_picker.mojom-webui.js'),"
        "  import('chrome://resources/cr_components/customize_color_scheme_mode/customize_color_scheme_mode.mojom-webui.js')"
        " ]);"
        f" await c.browserProxyFactory.getInstance().handler.setColorSchemeMode({mode});"
        f" await t.browserProxyFactory.getInstance().handler.setSeedColor({{value: {argb}}}, {variant});"
        " return 'ok';"
        "})()"
    )


def reset_script() -> str:
    return (
        "(async () => {"
        " const m = await import('chrome://resources/cr_components/theme_color_picker/theme_color_picker.mojom-webui.js');"
        " await m.browserProxyFactory.getInstance().handler.setGreyDefaultColor();"
        " return 'ok';"
        "})()"
    )


def apply_live(port: int, expression: str) -> bool:
    base = f"http://127.0.0.1:{port}"
    try:
        version = http_json(f"{base}/json/version")
        browser_ws = version["webSocketDebuggerUrl"]
    except (urllib.error.URLError, KeyError, ValueError, OSError):
        return False

    browser = WebSocket(browser_ws)
    created_target = None
    try:
        targets = http_json(f"{base}/json/list")
        settings = next(
            (t for t in targets if t.get("type") == "page" and t.get("url", "").startswith("chrome://settings")),
            None,
        )
        if settings is None:
            created = browser.call("Target.createTarget", {
                "url": "chrome://settings/appearance",
                "background": True,
            })
            target_id = created["targetId"]
            created_target = target_id
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                time.sleep(0.2)
                targets = http_json(f"{base}/json/list")
                settings = next((t for t in targets if t.get("id") == target_id), None)
                if settings and settings.get("webSocketDebuggerUrl"):
                    break
            if not settings:
                raise CdpError("could not create settings target")

        page = WebSocket(settings["webSocketDebuggerUrl"])
        try:
            last_err = None
            for _ in range(15):
                try:
                    result = page.call("Runtime.evaluate", {
                        "expression": expression,
                        "awaitPromise": True,
                        "returnByValue": True,
                    })
                    if "exceptionDetails" not in result:
                        return True
                    last_err = result["exceptionDetails"].get("text", "unknown exception")
                except CdpError as exc:
                    last_err = str(exc)
                time.sleep(0.3)
            raise CdpError(f"settings WebUI not ready: {last_err}")
        finally:
            page.close()
    except (CdpError, urllib.error.URLError, OSError, KeyError, ValueError) as exc:
        print(f"[helium-matugen] live apply failed: {exc}", file=sys.stderr)
        return False
    finally:
        if created_target:
            try:
                browser.call("Target.closeTarget", {"targetId": created_target})
            except Exception:
                pass
        browser.close()


def helium_running() -> bool:
    try:
        out = subprocess.check_output(["pgrep", "-x", "helium"], stderr=subprocess.DEVNULL)
        return bool(out.strip())
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


def apply_preferences(prefs_path: Path, argb: int, dark: bool, variant: int) -> bool:
    if not prefs_path.is_file():
        print(f"[helium-matugen] Preferences not found: {prefs_path}", file=sys.stderr)
        return False
    data = json.loads(prefs_path.read_text())
    theme = data.setdefault("browser", {}).setdefault("theme", {})
    theme.update({
        "user_color2": signed_i32(argb),
        "color_scheme2": 2 if dark else 1,
        "color_variant2": variant,
        "is_grayscale2": False,
        "follows_system_colors": False,
    })
    data.setdefault("extensions", {}).setdefault("theme", {})["id"] = "user_color_theme_id"
    tmp = prefs_path.with_name(prefs_path.name + ".matugen.tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")))
    os.replace(tmp, prefs_path)
    return True


def reset_preferences(prefs_path: Path) -> bool:
    if not prefs_path.is_file():
        return False
    data = json.loads(prefs_path.read_text())
    theme = data.get("browser", {}).get("theme", {})
    if "user_color2" not in theme and not theme.get("is_grayscale2"):
        return True  # already default
    theme.update({
        "user_color2": 0,
        "color_scheme2": 0,
        "color_variant2": 0,
        "is_grayscale2": True,
        "follows_system_colors": False,
    })
    data.setdefault("extensions", {}).setdefault("theme", {})["id"] = ""
    tmp = prefs_path.with_name(prefs_path.name + ".matugen.tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")))
    os.replace(tmp, prefs_path)
    return True


def main():
    parser = argparse.ArgumentParser(description="Apply matugen colors to Helium")
    parser.add_argument("theme_json", nargs="?", default=str(DEFAULT_OUTPUT),
                        help="JSON file generated by the matugen template")
    parser.add_argument("--from", dest="role", choices=SEED_ROLES, default="source",
                        help="which matugen color to use as the browser seed")
    parser.add_argument("--variant", choices=VARIANTS, default="tonal-spot",
                        help="Helium/Material color variant")
    parser.add_argument("--port", type=int, default=9222,
                        help="CDP port configured in ~/.config/helium-browser-flags.conf")
    parser.add_argument("--prefs", default=str(DEFAULT_PREFS),
                        help="path to Helium's Preferences file (fallback only)")
    parser.add_argument("--no-live", action="store_true",
                        help="write Preferences directly instead of using CDP")
    parser.add_argument("--reset", action="store_true",
                        help="restore Helium's default (grayscale) theme")
    args = parser.parse_args()

    if args.reset:
        if not args.no_live and apply_live(args.port, reset_script()):
            print("[helium-matugen] restored Helium's default theme live")
            return 0
        if helium_running():
            print("[helium-matugen] Helium is running but CDP is unavailable; default theme not reset.",
                  file=sys.stderr)
            return 1
        if reset_preferences(Path(args.prefs).expanduser()):
            print("[helium-matugen] restored default theme in Preferences")
            return 0
        return 1

    data = json.loads(Path(args.theme_json).read_text())
    if args.role not in data:
        print(f"[helium-matugen] missing '{args.role}' in {args.theme_json}", file=sys.stderr)
        return 1
    argb = argb_int(data[args.role])
    dark = bool(data.get("is_dark_mode", True))
    variant = VARIANTS[args.variant]

    if not args.no_live and apply_live(args.port, script_for(argb, dark, variant)):
        print(f"[helium-matugen] applied #{argb & 0xFFFFFF:06x} live (mode={'dark' if dark else 'light'}, variant={args.variant})")
        return 0

    if helium_running():
        print(
            "[helium-matugen] Helium is running but CDP is unavailable. "
            f"Ensure --remote-debugging-port={args.port} is in "
            "~/.config/helium-browser-flags.conf, then restart Helium for live updates.",
            file=sys.stderr,
        )
        return 1

    if apply_preferences(Path(args.prefs).expanduser(), argb, dark, variant):
        print(f"[helium-matugen] wrote #{argb & 0xFFFFFF:06x} to Preferences (applies on next launch)")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
