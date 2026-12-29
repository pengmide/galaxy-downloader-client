"""Container-only worker; one job per container, no daemon or public listener."""
import contextlib
import json
import os
from pathlib import Path
import resource
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

os.umask(0o077)
APP = Path('/opt/xhs')
JOB = Path('/job')
VIEW = Path('/tmp/xhs-view.json')


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False) + '\n', encoding='utf-8')
    os.replace(temporary, path)


def finish_login():
    # WM_DELETE_WINDOW through Openbox, never destroy/kill as a fake confirmation.
    windows = subprocess.run(['xdotool', 'search', '--onlyvisible', '--name', '.'], capture_output=True, text=True, timeout=5)
    candidates = []
    for window in windows.stdout.split():
        owner = subprocess.run(['xdotool', 'getwindowpid', window], capture_output=True, text=True, timeout=3)
        if owner.returncode == 0:
            try:
                if Path('/proc/' + str(int(owner.stdout)) + '/exe').resolve().name == 'electron':
                    candidates.append(window)
            except (OSError, ValueError):
                pass
    if len(candidates) != 1:
        raise ValueError('没有找到唯一登录窗口，请等待页面加载后重试。')
    subprocess.run(['xdotool', 'windowactivate', '--sync', candidates[0]], check=True, timeout=5)
    subprocess.run(['xdotool', 'key', '--clearmodifiers', 'alt+F4'], check=True, timeout=5)


def doctor():
    helper = APP / 'node_modules/electron/dist/chrome-sandbox'
    info = helper.stat()
    if os.getuid() == 0 or info.st_uid != 0 or info.st_mode & 0o7777 != 0o4755:
        raise ValueError('必须以非root运行，且chrome-sandbox为root所有、4755。')
    for command in [['node', '--version'], [str(APP / '.venv/bin/python'), '-c', 'import yt_dlp; print(yt_dlp.version.__version__)'], [str(APP / 'resources/engine/ffmpeg'), '-version'], ['fc-match', 'sans:lang=zh']]:
        result = subprocess.run(command, check=True, capture_output=True, text=True)
        print(result.stdout.splitlines()[0], flush=True)
    print('这里只检查依赖，不代表真实浏览器沙箱已启动。', flush=True)


def run():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if os.getuid() == 0:
        raise ValueError('不能以root运行浏览器。')
    request = json.loads((JOB / 'request.json').read_text(encoding='utf-8'))
    helpers = []
    child = None
    cancelled = False
    stop_at = None
    guard_error = None
    signal_sent = False

    def signal_child():
        nonlocal signal_sent
        if child and not signal_sent and child.poll() is None:
            signal_sent = True
            with contextlib.suppress(ProcessLookupError):
                child.send_signal(signal.SIGINT)

    def cancel(_number=None, _frame=None):
        nonlocal cancelled, stop_at
        if not cancelled:
            cancelled = True
            stop_at = time.monotonic() + 18
            signal_child()

    signal.signal(signal.SIGINT, cancel)
    signal.signal(signal.SIGTERM, cancel)
    for directory in [os.environ['HOME'], os.environ['XDG_RUNTIME_DIR']]:
        Path(directory).mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        # Also verify the actual mounted filesystem, not just the host directory.
        with tempfile.TemporaryDirectory(prefix='.xhs-preflight-', dir='/out') as directory:
            source = Path(directory) / 'a'
            source.write_bytes(b'xhs')
            os.link(source, Path(directory) / 'b')
        minimum = request['min_free_mib'] * 1024 * 1024
        if request['command'] == 'download' and shutil.disk_usage('/out').free < minimum:
            raise ValueError('视频目录可用空间低于设置下限，拒绝启动下载。')
        helpers.append(subprocess.Popen(['Xvfb', ':99', '-screen', '0', '1280x900x24', '-nolisten', 'tcp', '-ac'], start_new_session=True))
        for _ in range(80):
            if cancelled:
                raise InterruptedError('操作已取消。')
            if subprocess.run(['xdpyinfo', '-display', ':99'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3).returncode == 0:
                break
            if helpers[0].poll() is not None:
                raise ValueError('虚拟显示启动失败。')
            time.sleep(0.1)
        else:
            raise ValueError('虚拟显示启动超时。')
        helpers.append(subprocess.Popen(['openbox', '--sm-disable'], start_new_session=True))
        for _ in range(80):
            if cancelled:
                raise InterruptedError('操作已取消。')
            check = subprocess.run(['xprop', '-root', '_NET_SUPPORTING_WM_CHECK'], capture_output=True, text=True, timeout=3)
            if re.search(r'window id # 0x[1-9a-fA-F][0-9a-fA-F]*', check.stdout):
                break
            if helpers[-1].poll() is not None:
                raise ValueError('窗口管理器启动失败。')
            time.sleep(0.1)
        else:
            raise ValueError('窗口管理器启动超时。')
        if request['command'] == 'login':
            password = ''.join(secrets.choice('abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(8))
            password_file = Path('/tmp/xhs-vnc-password')
            password_file.write_text(password + '\n', encoding='ascii')
            helpers.append(subprocess.Popen(['x11vnc', '-display', ':99', '-listen', '127.0.0.1', '-localhost', '-no6', '-nolookup', '-noshm', '-rfbport', '5900', '-forever', '-shared', '-passwdfile', 'rm:' + str(password_file)], start_new_session=True))
            # LibVNCServer first sniffs for WebSocket clients before sending its
            # RFB greeting (~1.5s on the verified build). A 250ms probe repeatedly
            # disconnects too early and can prevent readiness forever.
            ready_deadline = time.monotonic() + 12
            while time.monotonic() < ready_deadline:
                if cancelled:
                    raise InterruptedError('操作已取消。')
                if helpers[-1].poll() is not None:
                    raise ValueError('临时查看服务启动失败。')
                try:
                    remaining = max(0.1, ready_deadline - time.monotonic())
                    with socket.create_connection(('127.0.0.1', 5900), timeout=min(1, remaining)) as connection:
                        connection.settimeout(min(3, remaining))
                        if connection.recv(12).startswith(b'RFB '):
                            break
                except OSError:
                    pass
                time.sleep(0.1)
            else:
                raise ValueError('临时查看服务启动超时。')
            save(VIEW, {'password': password})
        command = ['node', str(APP / 'bin/xhs-download.mjs'), request['command'], '--data-dir', '/profile', '--output', '/out', '--json', '--timeout', str(request['timeout'])]
        # Use the private task file, not argv: share text/links must not become
        # visible in the Node process command line on a shared server.
        if 'shares' in request:
            command.extend(['--shares-json', str(JOB / 'request.json')])
        if request['command'] == 'login':
            if 'shares' not in request and request['login_share']:
                command.extend(['--', request['login_share']])
        else:
            command.extend(['--quality', request['quality'], '--concurrency', str(request['concurrency'])])
            # Old job records had no shares field and always supplied links.txt.
            if request.get('input_file', 'shares' not in request):
                command.extend(['--input', '/job/links.txt'])
        if cancelled:
            raise InterruptedError('操作已取消。')
        save(JOB / 'state.json', {'state': 'running', 'started': int(time.time())})
        with (JOB / 'cli-result.tmp').open('wb') as output:
            child = subprocess.Popen(command, stdout=output, start_new_session=True)
            # A signal between the last preflight check and Popen must not be lost.
            if cancelled:
                signal_child()
            while child.poll() is None:
                if request['command'] == 'download' and not cancelled and shutil.disk_usage('/out').free < minimum:
                    guard_error = '视频目录可用空间低于设置下限，已请求取消；这不是空间预留，仍可能遇到磁盘耗尽。'
                    cancel()
                if stop_at and time.monotonic() > stop_at:
                    child.kill()
                    break
                time.sleep(0.25)
            code = child.wait()
        try:
            if (JOB / 'cli-result.tmp').stat().st_size > 8 * 1024 * 1024:
                raise ValueError('CLI结果过大')
            result = json.loads((JOB / 'cli-result.tmp').read_text(encoding='utf-8'))
            if not isinstance(result, dict) or not isinstance(result.get('ok'), bool):
                raise ValueError('无有效CLI结果')
        except (OSError, ValueError):
            result = {'ok': False, 'error': 'CLI未正常返回结果；请查看日志和容器退出状态。', 'code': 130 if cancelled else 1}
        if guard_error:
            result.update(ok=False, error=guard_error, code=1)
            code = 1
        code = code if 0 <= code <= 255 else 128 + abs(code)
        if not code and not result['ok']:
            code = result.get('code') or 1
        save(JOB / 'result.json', result)
        save(JOB / 'state.json', {'state': 'finished', 'exit_code': code, 'finished': int(time.time())})
        return code
    except Exception as error:
        code = 130 if cancelled else 1
        save(JOB / 'result.json', {'ok': False, 'error': str(error), 'code': code})
        save(JOB / 'state.json', {'state': 'finished', 'exit_code': code, 'finished': int(time.time())})
        return code
    finally:
        VIEW.unlink(missing_ok=True)
        Path('/tmp/xhs-vnc-password').unlink(missing_ok=True)
        for helper in reversed(helpers):
            if helper.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(helper.pid, signal.SIGTERM)
                try:
                    helper.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(helper.pid, signal.SIGKILL)
                    helper.wait()


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'doctor':
        doctor()
    elif len(sys.argv) > 1 and sys.argv[1] == 'finish-login':
        finish_login()
    else:
        sys.exit(run())
