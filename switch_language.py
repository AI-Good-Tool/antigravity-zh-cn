"""Switch the installed macOS Antigravity desktop app between Chinese and English."""

import ctypes
import fcntl
import hashlib
import json
import os
import plistlib
import re
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path


HERE = Path(__file__).resolve().parent
APP_NAME = "Antigravity.app"
PLIST = Path("Contents/Info.plist")
ARCHIVE = Path("Contents/Resources/app.asar")
EXECUTABLE = Path("Contents/MacOS/Antigravity")
CODE_RESOURCES = Path("Contents/_CodeSignature/CodeResources")
MARKER = Path("Contents/Resources/antigravity-local-zh.json")
ORIGINAL_FILES = (PLIST, ARCHIVE, EXECUTABLE, CODE_RESOURCES)
ARCHIVE_KEY = "Resources/app.asar"
RESTORE_COMMAND = HERE / "一键恢复英文.command"
GOOGLE_SIGNATURE = (
    'identifier "com.google.antigravity" and anchor apple generic '
    'and certificate leaf[subject.OU] = "EQHXZ8M8AV"'
)
MENU_LABELS = {
    "Actual Size": "实际大小",
    "Zoom In": "放大",
    "Zoom Out": "缩小",
    "New Window": "新建窗口",
    "Docs": "官方文档",
    "No agents running": "没有运行中的智能体",
    "Quit": "退出",
}


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=120).stdout


def verify_signature(app, official=False):
    args = ["/usr/bin/codesign", "--verify", "--deep", "--strict"]
    if official:
        args.append("-R=" + GOOGLE_SIGNATURE)
    run(*args, str(app))


def sign_local_copy(app):
    entitlements_xml = run("/usr/bin/codesign", "-d", "--entitlements", ":-", str(app))
    entitlements = plistlib.loads(entitlements_xml.encode()) if entitlements_xml else {}
    # The ad-hoc executable has no Team ID. It loads the verified,
    # Google-signed frameworks from the original bundle.
    entitlements["com.apple.security.cs.disable-library-validation"] = True
    entitlements_path = app.parent / "local-signing-entitlements.plist"
    entitlements_path.write_bytes(plistlib.dumps(entitlements))
    run("/usr/bin/codesign", "--force", "--sign", "-", "--options", "runtime",
        "--entitlements", str(entitlements_path),
        "--preserve-metadata=identifier,runtime", str(app))


def find_original():
    for path in (Path("/Applications") / APP_NAME, Path.home() / "Applications" / APP_NAME):
        if (path / ARCHIVE).is_file() and (path / PLIST).is_file():
            return path.resolve(strict=True)
    raise ValueError("在「应用程序」中找不到 Antigravity 桌面版。")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def leaves(files, prefix=""):
    for name, entry in files.items():
        path = prefix + name
        if "files" in entry:
            yield from leaves(entry["files"], path + "/")
        elif "offset" in entry and not entry.get("unpacked"):
            yield path, entry


class Asar:
    """Read app resources and rebuild only the archive's packed entries."""

    def __init__(self, data):
        outer_size, header_size, payload_size, json_size = struct.unpack_from("<4I", data)
        if (outer_size != 4 or header_size != payload_size + 4
                or not 0 < json_size <= payload_size - 4
                or 8 + header_size > len(data)):
            raise ValueError("应用资源包格式已变化。")
        self.header = data[16:16 + json_size]
        self.directory = json.loads(self.header)
        self.entries = dict(leaves(self.directory["files"]))
        self.data = data[8 + header_size:]

    def read(self, name):
        entry = self.entries[name]
        offset = int(entry["offset"])
        end = offset + entry["size"]
        if not 0 <= offset <= end <= len(self.data):
            raise ValueError(f"应用资源文件范围异常：{name}")
        return self.data[offset:end]

    def rebuild(self, replacements):
        # Keep links, unpacked files and executable bits in the original directory.
        payload = bytearray()
        for name, entry in self.entries.items():
            if name in replacements:
                content = replacements[name]
                integrity = entry["integrity"]
                block_size = integrity["blockSize"]
                if integrity["algorithm"] != "SHA256" or block_size <= 0:
                    raise ValueError(f"应用资源校验格式已变化：{name}")
                integrity["hash"] = sha256(content)
                integrity["blocks"] = [
                    sha256(content[start:start + block_size])
                    for start in range(0, len(content), block_size)
                ]
            else:
                content = self.read(name)
            entry["offset"] = str(len(payload))
            entry["size"] = len(content)
            payload.extend(content)

        header = json.dumps(self.directory, ensure_ascii=False, separators=(",", ":")).encode()
        padding = bytes(-len(header) % 4)
        payload_size = 4 + len(header) + len(padding)
        preface = struct.pack("<4I", 4, payload_size + 4, payload_size, len(header))
        return preface + header + padding + payload, sha256(header)


def patch_updater(updater, original, update_script):
    # Check for updates in either language. Restore Google's signature before
    # handing installation to the official updater.
    edits = (
        ('MenuUpdateStep["CheckForUpdates"] = "Check for Updates";',
         'MenuUpdateStep["CheckForUpdates"] = "检查更新…";'),
        ('MenuUpdateStep["CheckingForUpdates"] = "Checking for Updates...";',
         'MenuUpdateStep["CheckingForUpdates"] = "正在检查更新…";'),
        ('MenuUpdateStep["RestartToUpdate"] = "Restart to Update";',
         'MenuUpdateStep["RestartToUpdate"] = "用官方版更新…";'),
        ("autoUpdater.autoDownload = true;", "autoUpdater.autoDownload = false;"),
        ("autoUpdater.autoInstallOnAppQuit =\n        electron_1.app.isPackaged && process.platform !== 'win32';",
         "autoUpdater.autoInstallOnAppQuit = false;"),
        ("type: types_1.UpdateState.AvailableForDownload,\n"
         "            update: { version: info.version },\n"
         "        });\n        updateMenuState(MenuUpdateStep.DownloadingUpdate);",
         "type: types_1.UpdateState.Ready,\n"
         "            update: { version: info.version },\n"
         "        });\n        updateMenuState(MenuUpdateStep.RestartToUpdate);"),
        ("title: 'Check for Updates',\n                message: 'No updates available',\n                buttons: ['OK'],",
         "title: '检查更新',\n                message: '当前已是最新版。',\n                buttons: ['好'],"),
    )
    for before, after in edits:
        if updater.count(before) != 1:
            raise ValueError("这一版的 Antigravity 更新方式已变化，请使用英文原版。")
        updater = updater.replace(before, after, 1)

    script = Path(__file__).resolve()
    source = json.dumps({
        "bundle": str(original),
        "command": str(RESTORE_COMMAND),
        "commandHash": sha256(RESTORE_COMMAND.read_bytes()),
        "script": str(script),
        "scriptHash": sha256(script.read_bytes()),
    })
    handoff = f"const officialUpdateSource = {source};\n" + update_script.decode().rstrip()
    updater, count = re.subn(
        r"^async function quitAndInstall\(isSilent = false\) \{\n.*?^\}",
        lambda _: handoff, updater, flags=re.MULTILINE | re.DOTALL,
    )
    if count != 1:
        raise ValueError("找不到 Antigravity 的安装更新入口，请使用英文原版。")
    return updater.encode()


def make_replacements(archive, original, dictionary, runtime, update_script):
    preload_name = "dist/preload.js"
    preload = archive.read(preload_name).decode()
    constants = archive.read("dist/constants.js").decode()
    if ("contextBridge.exposeInMainWorld('electronNative'" not in preload
            or "WINDOW_ORIGIN = 'https://127.0.0.1'" not in constants
            or "__AGY_I18N_DATA__" in preload):
        raise ValueError("这一版的 Antigravity 界面加载方式已变化，请使用英文原版。")

    # The existing isolated preload may update display text on the local app page.
    translations = json.loads(dictionary)
    translations["isDesktopApp"] = True
    translations["exact"]["Restart to Update"] = "用官方版更新"
    data = json.dumps(translations, ensure_ascii=True, separators=(",", ":"))
    preload += (
        "\n;(() => {\n"
        "  if (window.top !== window || window.location.protocol !== 'https:' ||\n"
        "      window.location.hostname !== '127.0.0.1') return;\n"
        f"  window.__AGY_I18N_DATA__ = {data};\n"
        + runtime.decode() + "\n})();\n"
    )
    updater_name = "dist/updater.js"
    replacements = {
        preload_name: preload.encode(),
        updater_name: patch_updater(archive.read(updater_name).decode(), original, update_script),
    }

    # Translate label literals only. Menu roles, IDs and update actions stay valid.
    labels = "|".join(re.escape(label) for label in MENU_LABELS)
    pattern = re.compile(r"\blabel:\s*(?:item\.label\s*\|\|\s*)?(['\"])(" + labels + r")\1")
    for name in ("dist/menu.js", "dist/main.js"):
        original = archive.read(name).decode()
        translated = pattern.sub(lambda match: match[0].replace(match[2], MENU_LABELS[match[2]]), original)
        if translated != original:
            replacements[name] = translated.encode()
    return replacements


def snapshot(app):
    info = plistlib.loads((app / PLIST).read_bytes())
    archive = Asar((app / ARCHIVE).read_bytes())
    package = json.loads(archive.read("package.json"))
    version = info["CFBundleShortVersionString"]
    integrity = info["ElectronAsarIntegrity"][ARCHIVE_KEY]
    if (not re.fullmatch(r"2\.\d+\.\d+", version) or package.get("version") != version
            or package.get("main") != "dist/main.js"):
        raise ValueError("版本识别失败。请使用 Antigravity 2.x 桌面版。")
    if integrity["algorithm"] != "SHA256" or integrity["hash"] != sha256(archive.header):
        raise ValueError("原版资源校验失败，请通过 Google 官方安装包修复。")
    return info, archive, version


def read_marker(app):
    marker_path = app / MARKER
    if not marker_path.exists():
        return {}
    marker = json.loads(marker_path.read_bytes())
    if (not isinstance(marker, dict)
            or not re.fullmatch(r"[a-f0-9]{64}", str(marker.get("original_sha256", "")))
            or not re.fullmatch(r"[a-f0-9]{64}", str(marker.get("patch_sha256", "")))):
        raise ValueError("无法读取原位汉化记录。请使用 Google 官方安装包修复。")
    return marker


def resource_digest(app):
    return sha256(b"".join((app / name).read_bytes() for name in ORIGINAL_FILES))


def copy_original_files(source, target):
    for name in ORIGINAL_FILES:
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        run("/bin/cp", "-p", str(source / name), str(destination))


def save_original_files(app, backups):
    digest = resource_digest(app)
    backup = backups / digest
    if not backup.exists():
        backups.mkdir(mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".backup-", dir=backups) as scratch:
            staged = Path(scratch) / "files"
            copy_original_files(app, staged)
            if resource_digest(staged) != digest:
                raise ValueError("备份校验失败，请再运行一次。")
            staged.rename(backup)
    if resource_digest(backup) != digest:
        raise ValueError("原版文件备份校验失败。请通过 Google 官方安装包修复。")
    return digest


def restore_original_files(app, backups, marker):
    digest = marker["original_sha256"]
    backup = backups / digest
    if not all((backup / name).is_file() for name in ORIGINAL_FILES):
        raise ValueError("找不到完整的英文原版备份。请通过 Google 官方安装包修复。")
    if resource_digest(backup) != digest:
        raise ValueError("原版文件备份校验失败。请通过 Google 官方安装包修复。")
    copy_original_files(backup, app)
    (app / MARKER).unlink()


def installed_revision(app):
    return app.stat().st_ino, (app / "Contents").stat().st_ino, resource_digest(app)


def exchange_contents(app, staged):
    # Keep Antigravity.app at the same path and retain its Finder and Dock identity.
    # macOS renamex_np(RENAME_SWAP) exchanges the verified trees in a single operation.
    swap = ctypes.CDLL(None, use_errno=True).renamex_np
    swap.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    swap.restype = ctypes.c_int
    if swap(os.fsencode(app / "Contents"), os.fsencode(staged / "Contents"), 2) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(app))


def apply_language(app, state_dir, chinese):
    payload = tuple((HERE / name).read_bytes()
                    for name in ("zh-CN.json", "i18n-runtime.js", "desktop-update.js")) if chinese else ()
    patch_hash = (
        sha256(os.fsencode(HERE) + os.fsencode(app) + Path(__file__).read_bytes()
               + RESTORE_COMMAND.read_bytes() + b"".join(payload)) if chinese else None
    )
    if read_marker(app).get("patch_sha256") == patch_hash:
        verify_signature(app, official=not chinese)
        return

    wait_for_exit()
    expected = installed_revision(app)
    backups = state_dir / "桌面版原文件"
    with tempfile.TemporaryDirectory(prefix=".antigravity-language-", dir=app.parent) as scratch:
        staged = Path(scratch) / "bundle"
        run("/bin/cp", "-cRp", str(app), str(staged))
        marker = read_marker(staged)
        if marker:
            restore_original_files(staged, backups, marker)
        verify_signature(staged, official=True)
        if chinese:
            info, archive, version = snapshot(staged)
            print(f"正在为 Antigravity {version} 替换中文资源……", flush=True)
            original_hash = save_original_files(staged, backups)
            data, header_hash = archive.rebuild(make_replacements(archive, app, *payload))
            (staged / ARCHIVE).write_bytes(data)
            info["ElectronAsarIntegrity"][ARCHIVE_KEY]["hash"] = header_hash
            (staged / PLIST).write_bytes(plistlib.dumps(info))
            marker = {"original_sha256": original_hash, "patch_sha256": patch_hash}
            (staged / MARKER).write_text(json.dumps(marker) + "\n", encoding="utf-8")
            sign_local_copy(staged)
            verify_signature(staged)
            snapshot(staged)
        else:
            print("正在恢复英文资源和 Google 官方签名……", flush=True)

        if installed_revision(app) != expected or running_apps():
            raise ValueError("准备期间 Antigravity 有更新或重新打开了。请退出后再运行一次。")
        exchange_contents(app, staged)
        try:
            verify_signature(app, official=not chinese)
        except (Exception, KeyboardInterrupt):
            exchange_contents(app, staged)
            raise


def running_apps():
    # Also detect a desktop copy launched by a previous version of the script.
    paths = set()
    prefix = re.compile(r"^\s*(\d+)\s+(.+\.app)/Contents/MacOS/Antigravity\s*$")
    for line in run("/bin/ps", "-Aww", "-o", "uid=,comm=").splitlines():
        match = prefix.fullmatch(line)
        if match and int(match[1]) == os.getuid():
            paths.add(Path(match[2]).resolve())
    return paths


def wait_for_exit(target=None):
    keep = {target} if target else set()
    running = running_apps()
    if not running - keep:
        return target in running
    if not sys.stdin.isatty():
        raise ValueError("请先保存工作，按 ⌘Q 退出正在运行的 Antigravity，再运行脚本。")
    print("请保存工作，按 ⌘Q 退出正在运行的 Antigravity。退出后会自动继续。", flush=True)
    for _ in range(120):
        time.sleep(0.5)
        running = running_apps()
        if not running - keep:
            return target in running
    raise ValueError("Antigravity 还开着。退出后请再双击一次。")


def open_app(app, already_running):
    if already_running:
        run("/usr/bin/open", "-a", str(app))
        return
    run("/usr/bin/open", "-n", "-a", str(app))
    for _ in range(20):
        if app in running_apps():
            return
        time.sleep(0.5)
    raise ValueError("没有检测到 Antigravity 启动。请查看 macOS 的提示。")


def switch(mode):
    state_dir = (Path.home() / "Library" / "Application Support"
                 / "Antigravity 语言切换")
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state_dir / "switch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        app = find_original()
        chinese = mode == "chinese"
        apply_language(app, state_dir, chinese)
        open_app(app, wait_for_exit(app))
        print("已打开 Antigravity " + ("中文版。" if chinese else "官方英文版。"), flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {"chinese", "english"}:
        sys.exit("用法：switch_language.py chinese | english")
    try:
        switch(sys.argv[1])
    except KeyboardInterrupt:
        sys.exit("已取消。")
    except BlockingIOError:
        sys.exit("另一个语言切换窗口正在运行，请先等它结束。")
    except subprocess.CalledProcessError as error:
        sys.exit(f"切换失败。{(error.stderr or '').strip() or Path(error.cmd[0]).name}")
    except (KeyError, OSError, ValueError, struct.error, subprocess.TimeoutExpired) as error:
        sys.exit(f"切换失败。{error}")
