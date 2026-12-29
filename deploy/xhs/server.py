#!/usr/bin/env python3
"""Small Docker job controller. Also usable on Mac as an SSH client (stdlib only)."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import io
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import uuid

os.umask(0o077)
# Older SSH login shells may expose Python 3.6 and an ASCII locale, unlike the
# interactive/Fastctx PATH. Keep control JSON and diagnostics explicitly UTF-8.
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace', line_buffering=True)
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace', line_buffering=True)
LABEL = 'org.galaxy.xhs.deployment'
JOB_ID = re.compile(r'j-[0-9a-f]{16}')
LIMIT = 2 * 1024 * 1024
VIEW_READY_SECONDS = 30


def parser(use_env=True):
    env = os.environ if use_env else {}
    p = argparse.ArgumentParser(prog='xhs', description='统一部署、下载、任务管理和临时扫码入口；Mac不运行Docker。')
    p.add_argument('--home', default=env.get('XHS_SERVER_HOME'), help='服务器部署根；默认使用其state/和app/，须为绝对路径')
    p.add_argument('--root', default=env.get('XHS_SERVER_ROOT'), help='可覆盖专用状态目录；只接受本工具创建的目录')
    p.add_argument('--image', default=env.get('XHS_SERVER_IMAGE'), help='镜像名/ID；省略时读取服务器部署记录')
    p.add_argument('--videos-dir', default=env.get('XHS_SERVER_VIDEOS_DIR'), help='init时可指定独立空视频目录；之后保持不变')
    privilege = p.add_mutually_exclusive_group()
    privilege.add_argument('--privileged', action='store_true', dest='privileged', default=None, help='显式选择高权限容器；不是隔离保证')
    privilege.add_argument('--no-privileged', action='store_false', dest='privileged', help='显式覆盖部署记录，使用普通权限')
    setting = env.get('XHS_SERVER_PRIVILEGED')
    if setting not in (None, '', '0', '1'):
        p.error('XHS_SERVER_PRIVILEGED只接受0或1。')
    if setting in ('0', '1'):
        p.set_defaults(privileged=setting == '1')
    p.add_argument('--ssh', default=env.get('XHS_SSH_HOST'), help='已有SSH别名；可用XHS_SSH_HOST，不保存密码/私钥')
    p.add_argument('--remote-script', default=env.get('XHS_REMOTE_SCRIPT'), help='服务器内部控制器路径；默认由--home推导')
    commands = p.add_subparsers(dest='command')
    commands.required = True
    for name in ['init', 'doctor', 'jobs']:
        commands.add_parser(name)
    deploy = commands.add_parser('deploy', help='在服务器当前源码目录构建、初始化并检查；不上传源码')
    deploy.add_argument('--skip-build', action='store_true', help='使用已存在镜像，只初始化/检查并登记部署')
    deploy.add_argument('--node-image', default=env.get('XHS_NODE_IMAGE'), help='可选：已验证的Node底图名或digest')
    deploy.add_argument('--python-image', default=env.get('XHS_PYTHON_IMAGE'), help='可选：已验证的Python底图名或digest')
    deploy.add_argument('--timeout', type=int, default=1800, help='构建的最大秒数（1～86400）')
    for name in ['download', 'parse', 'login']:
        sub = commands.add_parser(name)
        sub.add_argument('share', nargs='*')
        sub.add_argument('--input', help='每行一条链接；使用--ssh时读取Mac上的文件')
        sub.add_argument('--output', default='', help='视频根目录内的相对子目录；省略则直接保存到视频根目录')
        sub.add_argument('--quality', choices=['lowest', 'best'], default='lowest')
        sub.add_argument('--concurrency', type=int, choices=range(1, 9), default=2)
        sub.add_argument('--timeout', type=int, default=1200 if name == 'login' else 1800)
        sub.add_argument('--min-free-mib', type=int, default=1024, help='磁盘余量下限，0禁用；并非空间预留')
    for name in ['status', 'wait', 'logs', 'cancel', 'finish-login', 'remove', 'view', 'view-info', 'stream']:
        sub = commands.add_parser(name)
        sub.add_argument('job')
        if name == 'view':
            sub.add_argument('--no-open', action='store_true', help='只显示本地查看地址，不自动打开屏幕共享')
    return p


def configure(args):
    if args.home:
        if not Path(args.home).is_absolute():
            raise ValueError('--home/XHS_SERVER_HOME必须是服务器绝对路径。')
        args.root = args.root or str(Path(args.home) / 'state')
        if args.ssh:
            args.remote_script = args.remote_script or str(Path(args.home) / 'app/deploy/xhs/server.py')
    if not args.root:
        raise ValueError('请指定--home或--root，也可用XHS_SERVER_HOME/XHS_SERVER_ROOT环境变量。')
    return args


def legacy_settings(args, root):
    # Read only a private, explicitly selected deployment directory. No client
    # config file, shell sourcing, or credential discovery is involved.
    if not args.home or root != (Path(args.home) / 'state').resolve():
        return {}
    path = Path(args.home) / 'deployment.json'
    if not path.is_file() or path.is_symlink() or path.stat().st_uid != os.getuid():
        return {}
    return read(path)


def selected_image(args, root):
    if args.image:
        return args.image
    settings = read(root / '.xhs-server.json')
    value = settings.get('image')
    if not value:
        old = legacy_settings(args, root)
        value = old.get('image_id') or old.get('image')
    if value is not None:
        if not isinstance(value, str) or not value.strip() or value.startswith('-'):
            raise ValueError('部署镜像记录无效，请显式指定--image。')
        return value.split()[0]
    return 'xhs-cli:local'


def selected_privilege(args, root):
    if args.privileged is not None:
        return args.privileged
    settings = read(root / '.xhs-server.json')
    value = settings['privileged'] if 'privileged' in settings else legacy_settings(args, root).get('privileged', False)
    if not isinstance(value, bool):
        raise ValueError('部署权限记录必须是布尔值；请显式指定--privileged或--no-privileged。')
    return value


def source_revision(source):
    names = ['Dockerfile', '.dockerignore', '.npmrc', 'package.json', 'pnpm-lock.yaml',
             'pnpm-workspace.yaml', 'vite.xhs.config.ts', 'xhs', 'bin/xhs-download.mjs']
    for folder in ['electron', 'shared', 'engine', 'scripts', 'deploy/xhs']:
        for path in (source / folder).rglob('*'):
            if path.is_file() and not path.is_symlink() and 'vendor' not in path.parts and '__pycache__' not in path.parts:
                names.append(str(path.relative_to(source)))
    digest = hashlib.sha256()
    for name in sorted(set(names)):
        path = source / name
        if path.is_file():
            digest.update(name.encode('utf-8') + b'\0')
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def discard_build_tag(tag):
    if tag:
        with contextlib.suppress(ValueError, OSError, subprocess.TimeoutExpired):
            docker('image', 'rm', tag, check=False, deadline=time.monotonic() + 10)


def restore_target_tag(name, new_image, old_image):
    try:
        deadline = time.monotonic() + 10
        current = docker('image', 'inspect', name, check=False, deadline=deadline)
        if current.returncode == 0 and json.loads(current.stdout)[0]['Id'] == new_image:
            if old_image:
                docker('tag', old_image, name, deadline=deadline)
            else:
                docker('image', 'rm', name, deadline=deadline)
    except (ValueError, OSError, KeyError, subprocess.TimeoutExpired):
        print('注意：镜像标签恢复未能确认，请检查目标标签；未进行全局清理。', file=sys.stderr)


def deploy_local(args):
    if not 1 <= args.timeout <= 86400:
        raise ValueError('deploy timeout须为1～86400秒。')
    source = Path(__file__).resolve().parents[2]
    required = ['Dockerfile', '.dockerignore', 'package.json', 'bin/xhs-download.mjs', 'deploy/xhs/runtime.py']
    if not all((source / name).is_file() and not (source / name).is_symlink() for name in required):
        raise ValueError('服务器源码不完整；请先同步包含Dockerfile和实现文件的完整仓库。deploy不会上传Mac源码。')
    initial = argparse.Namespace(**vars(args))
    initial.command = 'init'
    root, identity = deployment(initial)
    privilege = selected_privilege(args, root)
    revision = source_revision(source)
    image_name = selected_image(args, root) if args.skip_build else args.image or 'xhs-cli:' + revision[:12]
    deadline = time.monotonic() + args.timeout
    build_tag = None if args.skip_build else 'xhs-cli:build-' + uuid.uuid4().hex
    if not args.skip_build:
        if image_name.startswith('sha256:'):
            raise ValueError('构建目标应是镜像名称/tag，不能是现有镜像ID；--skip-build可直接使用ID。')
        command = ['docker', 'build', '--pull=false', '--platform', 'linux/amd64',
                   '--memory=4g', '--memory-swap=4g', '--cpu-period=100000', '--cpu-quota=200000',
                   '--build-arg', 'SOURCE_REVISION=snapshot:' + revision, '-f', str(source / 'Dockerfile'), '-t', build_tag]
        for key in ['node_image', 'python_image']:
            value = getattr(args, key)
            if value:
                command.extend(['--build-arg', key.upper() + '=' + value])
        command.append(str(source))
        try:
            built = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   encoding='utf-8', errors='replace', timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            discard_build_tag(build_tag)
            raise ValueError('镜像构建超时；未将新镜像登记为当前部署。')
        if built.returncode:
            discard_build_tag(build_tag)
            raise ValueError('镜像构建失败；未切换部署：' + (built.stderr + '\n' + built.stdout)[-4000:])
    try:
        image = json.loads(docker('image', 'inspect', build_tag or image_name, deadline=deadline).stdout)[0]
        if (image['Config'].get('Labels') or {}).get('org.galaxy.xhs.image') != '1':
            raise ValueError('目标镜像不是本项目部署镜像，未登记。')
        checked = docker('run', '--rm', '--network=none', '--init', '--cpus=2', '--memory=2g',
                         '--memory-swap=2g', '--pids-limit=512', '--shm-size=256m', '--ulimit', 'core=0',
                         '--label', LABEL + '=' + identity, '--user', str(os.getuid()) + ':' + str(os.getgid()),
                         image['Id'], 'doctor', deadline=deadline)
    except subprocess.TimeoutExpired:
        discard_build_tag(build_tag)
        raise ValueError('部署检查超时；未切换部署镜像。')
    except (ValueError, OSError, KeyError):
        discard_build_tag(build_tag)
        raise
    try:
        with locked(root):
            videos = videos_directory(root)  # Must pass before tag or marker changes.
            old_target = None
            if build_tag:
                previous = docker('image', 'inspect', image_name, check=False, deadline=deadline)
                if previous.returncode == 0:
                    old_target = json.loads(previous.stdout)[0]['Id']
                elif 'No such image' not in previous.stderr and 'No such object' not in previous.stderr:
                    raise ValueError('无法确认原镜像标签状态，未切换部署。')
            settings = read(root / '.xhs-server.json')
            settings.update(image=image['Id'], privileged=privilege)
            try:
                if build_tag:
                    docker('tag', image['Id'], image_name, deadline=deadline)
                save(root / '.xhs-server.json', settings)
            except (ValueError, OSError, subprocess.TimeoutExpired):
                if build_tag:
                    restore_target_tag(image_name, image['Id'], old_target)
                raise
    except subprocess.TimeoutExpired:
        raise ValueError('部署登记超时，请检查镜像标签与部署记录。')
    finally:
        discard_build_tag(build_tag)
    image_revision = (image['Config'].get('Labels') or {}).get('org.opencontainers.image.revision') or 'unknown'
    emit({'ok': True, 'root': str(root), 'videos': str(videos), 'image': image['Id'],
          'image_name': image_name, 'source_revision': image_revision,
          'controller_revision': 'snapshot:' + revision, 'image_revision': image_revision, 'privileged': privilege,
          'controller': str(Path(__file__).resolve()), 'dependencies': checked.stdout,
          'note': '部署/依赖检查完成；仍需parse或下载确认真实浏览器可用。镜像不含登录状态。'})
    return 0


def emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False) + '\n', encoding='utf-8')
    os.replace(temporary, path)


def read(path):
    if path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError('结果文件过大')
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('记录文件不是JSON对象：' + str(path))
    return value


def docker(*args, check=True, deadline=None):
    timeout = None if deadline is None else deadline - time.monotonic()
    if timeout is not None and timeout <= 0:
        raise subprocess.TimeoutExpired(['docker', *args], 0)
    result = subprocess.run(['docker', *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8', errors='replace', timeout=timeout)
    if check and result.returncode:
        raise ValueError(result.stderr.strip() or 'Docker命令失败')
    return result


def private_directory(path):
    if path.is_symlink() or not path.is_dir():
        raise ValueError('专用数据路径不是普通目录：' + str(path))
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('数据目录必须归当前用户所有，权限为0700：' + str(path))


def deployment(args):
    raw = Path(args.root).expanduser()
    if not raw.is_absolute() or raw.is_symlink():
        raise ValueError('--root必须是专用绝对路径，不能是符号链接。')
    root = raw.resolve()
    source_root = Path(__file__).resolve().parents[2]
    if (source_root / 'package.json').is_file() and (root == source_root or source_root in root.parents):
        raise ValueError('部署数据根必须在仓库外，避免会话或视频进入构建上下文。')
    marker = root / '.xhs-server.json'
    if args.command == 'init' and not marker.exists():
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        private_directory(root)
        if any(root.iterdir()):
            raise ValueError('初始化目录必须为空，不接管原有目录或浏览器数据。')
        settings = {'schema': 1, 'id': uuid.uuid4().hex, 'privileged': False}
        if args.videos_dir:
            video = configured_videos(root, {'videos_dir': str(Path(args.videos_dir).expanduser())})
            video.mkdir(parents=True, exist_ok=True, mode=0o700)
            private_directory(video)
            if any(video.iterdir()):
                raise ValueError('首次配置的外置视频目录必须为空，不接管原有文件。')
            settings['videos_dir'] = str(video)
        save(marker, settings)
    private_directory(root)
    identity = read(marker)
    if identity.get('schema') != 1 or not isinstance(identity.get('id'), str) or not re.fullmatch(r'[0-9a-f]{32}', identity['id']):
        raise ValueError('不是本工具创建的部署目录。')
    video = configured_videos(root, identity)
    if args.videos_dir and configured_videos(root, {'videos_dir': str(Path(args.videos_dir).expanduser())}) != video:
        raise ValueError('视频目录与已初始化配置不一致，拒绝修改部署。')
    for name in ['profile', 'jobs']:
        path = root / name
        if args.command == 'init':
            path.mkdir(exist_ok=True, mode=0o700)
        private_directory(path)
    if args.command == 'init':
        video.mkdir(exist_ok=True, mode=0o700)
    if args.command in ['init', 'doctor', 'download', 'parse', 'login']:
        private_directory(video)
    return root, identity['id']


@contextlib.contextmanager
def locked(root):
    with (root / '.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def configured_videos(root, settings):
    # Validate saved configuration too, before mkdir/mount. An ancestor becoming
    # a symlink must not redirect the video mount into profile/jobs or source.
    if 'videos_dir' not in settings:
        directory = root / 'videos'
        if directory.is_symlink() or directory.resolve() != directory:
            raise ValueError('默认视频目录不能通过符号链接跳转。')
        return directory
    value = settings['videos_dir']
    if not isinstance(value, str) or not value:
        raise ValueError('视频目录配置必须是非空绝对路径。')
    directory = Path(value)
    if not directory.is_absolute() or directory.is_symlink() or directory.resolve() != directory:
        raise ValueError('外置视频目录必须是解析后的绝对路径，不能通过符号链接跳转。')
    source = Path(__file__).resolve().parents[2]
    if directory == root or root in directory.parents or directory in root.parents or directory == source or source in directory.parents or directory in source.parents:
        raise ValueError('外置视频目录不得与程序或会话/任务目录相互包含。')
    return directory


def videos_directory(root):
    directory = configured_videos(root, read(root / '.xhs-server.json'))
    private_directory(directory)
    return directory


def output_directory(root, value):
    current = videos_directory(root)
    if value == '':
        return current
    relative = Path(value)
    if relative.is_absolute() or not relative.parts or any(part in ('..', '.') for part in relative.parts):
        raise ValueError('--output必须是videos内的非空相对子目录。')
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError('视频目录不能通过符号链接跳到其他位置。')
        current.mkdir(exist_ok=True, mode=0o700)
        private_directory(current)
    return current


def job_info(root, identity, job, deadline=None):
    if not JOB_ID.fullmatch(job):
        raise ValueError('无效任务ID。')
    directory = root / 'jobs' / job
    private_directory(directory)
    metadata = read(directory / 'metadata.json')
    if not all(isinstance(metadata.get(key), str) for key in ['container', 'output', 'command']):
        raise ValueError('任务记录缺少有效身份或输出目录。')
    if metadata.get('phase') in ['removed', 'cancelled-before-start', 'start-failed', 'create-failed']:
        return directory, metadata, None
    container = docker('inspect', metadata['container'], check=False, deadline=deadline)
    if container.returncode:
        # Distinguish an absent container from a daemon/transport query failure.
        candidates = docker('ps', '-aq', '--filter', 'label=' + LABEL + '=' + identity, '--filter', 'label=org.galaxy.xhs.job=' + job, deadline=deadline)
        if candidates.stdout.strip():
            raise ValueError('容器查询失败，未修改任务：' + container.stderr.strip())
        return directory, metadata, None
    info = json.loads(container.stdout)[0]
    labels = info.get('Config', {}).get('Labels') or {}
    if labels.get(LABEL) != identity or labels.get('org.galaxy.xhs.job') != job:
        raise ValueError('任务容器身份不符，拒绝操作。')
    if re.fullmatch(r'[0-9a-f]{64}', metadata['container']) and info['Id'] != metadata['container']:
        raise ValueError('容器ID不一致，未修改任务。')
    return directory, metadata, info


def never_started(info):
    state = info['State']
    return state['Status'] == 'created' and not state['Running'] and not state.get('Pid') and state.get('StartedAt', '').startswith('0001-')


def status(root, identity, job):
    directory, metadata, info = job_info(root, identity, job)
    if info is None:
        response = {'ok': True, 'job': job, 'state': metadata.get('phase') if metadata.get('phase') in ['removed', 'cancelled-before-start', 'start-failed', 'create-failed'] else 'missing', 'running': False, 'exit_code': metadata.get('exit_code', 1), 'output': metadata['output']}
        if (directory / 'result.json').is_file():
            response['result'] = read(directory / 'result.json')
        if response['state'] == 'missing':
            response['warning'] = '容器不存在，未将此任务当作成功；原始记录保留。'
        return response
    state = info['State']
    response = {'ok': True, 'job': job, 'state': state['Status'], 'running': state['Running'], 'exit_code': None if state['Running'] or state['Status'] == 'created' else state['ExitCode'], 'output': metadata['output'], 'privileged': info['HostConfig']['Privileged']}
    if state['Status'] == 'created':
        response['warning'] = '容器尚未启动；超过120秒请cancel回收，不能当作运行或成功。'
        response['start_expired'] = time.time() - metadata.get('created_at', 0) > 120
    if (directory / 'result.json').is_file():
        response['result'] = read(directory / 'result.json')
    if state.get('OOMKilled'):
        response['warning'] = '容器被内存限制终止；请检查临时文件，不能视为成功。'
    if not state['Running'] and state['Status'] != 'created' and 'result' not in response:
        response['warning'] = '没有正常CLI结果；可能在清理前被强杀，请检查本任务输出目录。'
    return response


def view_info(root, identity, job):
    # Wait on the server, not by reconnecting SSH. The same deadline also bounds
    # each Docker query, so a stalled exec cannot turn readiness into an infinite wait.
    deadline = time.monotonic() + VIEW_READY_SECONDS
    try:
        while True:
            _, metadata, info = job_info(root, identity, job, deadline=deadline)
            if metadata['command'] != 'login':
                raise ValueError('只有登录任务可以打开临时查看。')
            if info is None or not info['State']['Running']:
                raise ValueError('登录任务已结束或尚未启动；请用status查看结果，需要时重新login。')
            result = docker('exec', info['Id'], 'cat', '/tmp/xhs-view.json', check=False, deadline=deadline)
            if result.returncode == 0:
                value = json.loads(result.stdout)
                if not isinstance(value, dict) or not isinstance(value.get('password'), str) or not re.fullmatch(r'[A-Za-z0-9]{8}', value['password']):
                    raise ValueError('临时查看信息无效，请检查任务日志。')
                return value
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.5, remaining))
    except subprocess.TimeoutExpired:
        pass
    raise ValueError('登录查看服务尚未就绪（等待最多30秒）；请用status/logs检查后重试view。')


def submit(args, root, identity, input_text):
    if not 1 <= args.timeout <= 86400 or not 0 <= args.min_free_mib <= 1048576:
        raise ValueError('timeout须为1～86400秒，min-free-mib须为0～1048576。')
    if args.command == 'login' and (args.input or len(args.share) > 1):
        raise ValueError('login只接受一个可选分享文案，不接受--input。')
    text = '\n'.join(args.share)
    if args.input:
        if input_text is None:
            path = Path(args.input).expanduser()
            if not path.is_file() or path.stat().st_size > 1024 * 1024:
                raise ValueError('链接文件必须是最多1MiB的UTF-8文本。')
            input_text = path.read_text(encoding='utf-8-sig')
        text += '\n' + input_text
    if len(text.encode('utf-8')) > 1024 * 1024 or (args.command != 'login' and not text.strip()):
        raise ValueError('链接不能为空，且总文本不能超过1MiB。')
    image = json.loads(docker('image', 'inspect', args.image).stdout)[0]
    if (image['Config'].get('Labels') or {}).get('org.galaxy.xhs.image') != '1':
        raise ValueError('镜像不是本部署包构建的镜像。')
    with locked(root):
        # Under the same lock used for create/start, recover only proven never-started
        # containers. Docker rm without --force cannot remove a racing running job.
        for candidate in docker('ps', '-aq', '--filter', 'label=' + LABEL + '=' + identity).stdout.split():
            info = json.loads(docker('inspect', candidate).stdout)[0]
            state = info['State']
            job = (info['Config'].get('Labels') or {}).get('org.galaxy.xhs.job', '')
            if state['Status'] == 'created' and JOB_ID.fullmatch(job):
                directory, metadata, checked = job_info(root, identity, job)
                if checked and checked['Id'] == info['Id'] and never_started(checked) and time.time() - metadata.get('created_at', time.time()) > 120:
                    removed = docker('rm', checked['Id'], check=False)
                    if removed.returncode == 0:
                        metadata.update(phase='start-failed', exit_code=1)
                        save(directory / 'metadata.json', metadata)
                        save(directory / 'result.json', {'ok': False, 'code': 1, 'error': '已回收超过120秒仍未启动的任务容器。'})
                        continue
            if state['Status'] in ['running', 'created', 'restarting', 'paused', 'removing']:
                raise ValueError('此登录目录已有任务 ' + job + '（' + state['Status'] + '）；请等待或先cancel。')
        output = output_directory(root, args.output)
        if args.command == 'download' and shutil.disk_usage(output).free < args.min_free_mib * 1024 * 1024:
            raise ValueError('磁盘余量不足，未创建任务。')
        job = 'j-' + uuid.uuid4().hex[:16]
        directory = root / 'jobs' / job
        directory.mkdir(mode=0o700)
        # A pasted share is one positional input, even with newlines or #topics.
        # Only an explicitly supplied file follows the CLI's line/comment rules.
        if args.input:
            (directory / 'links.txt').write_text(input_text, encoding='utf-8')
        request = {key: getattr(args, key) for key in ['command', 'quality', 'concurrency', 'timeout', 'min_free_mib']}
        request.update(shares=args.share, input_file=bool(args.input))
        request['login_share'] = text.strip() if args.command == 'login' else ''
        save(directory / 'request.json', request)
        name = 'xhs-' + identity[:12] + '-' + job
        command = ['create', '--pull=never', '--name', name, '--label', LABEL + '=' + identity, '--label', 'org.galaxy.xhs.job=' + job, '--init', '--restart=no', '--cpus=2', '--memory=2g', '--memory-swap=2g', '--pids-limit=512', '--shm-size=256m', '--ulimit', 'core=0', '--user', str(os.getuid()) + ':' + str(os.getgid()), '--log-opt', 'max-size=10m', '--log-opt', 'max-file=2']
        if args.privileged:
            print('注意：本任务显式使用高权限容器，不代表最小权限或生产隔离已验收。', file=sys.stderr)
            command.append('--privileged')
        for source, target in [(root / 'profile', '/profile'), (output, '/out'), (directory, '/job')]:
            if ',' in str(source):
                raise ValueError('Docker挂载目录不能包含逗号。')
            command.extend(['--mount', 'type=bind,src=' + str(source) + ',dst=' + target])
        command.append(image['Id'])
        metadata = {'container': name, 'output': str(output), 'command': args.command, 'image': image['Id'], 'created_at': int(time.time()), 'phase': 'creating'}
        save(directory / 'metadata.json', metadata)
        try:
            container = docker(*command).stdout.strip()
            metadata.update(container=container, phase='created')
            save(directory / 'metadata.json', metadata)
            docker('start', container)
            metadata['phase'] = 'started'
            save(directory / 'metadata.json', metadata)
        except Exception as error:
            # A lost start reply may conceal a RUNNING job: inspect exact labels,
            # never force-remove it, and never overwrite its own result.
            _, _, checked = job_info(root, identity, job)
            if checked and not never_started(checked):
                metadata['phase'] = 'start-uncertain'
                save(directory / 'metadata.json', metadata)
                return status(root, identity, job)
            if checked:
                removed = docker('rm', checked['Id'], check=False)
                if removed.returncode:
                    return status(root, identity, job)
            metadata.update(phase='start-failed' if checked else 'create-failed', exit_code=1)
            save(directory / 'metadata.json', metadata)
            save(directory / 'result.json', {'ok': False, 'code': 1, 'error': str(error)})
            raise
    return status(root, identity, job)


def serve(args, input_text=None):
    if sys.platform != 'linux' or os.getuid() == 0:
        raise ValueError('服务器控制器仅支持非root Linux；Mac请用--ssh。')
    if args.command == 'deploy':
        return deploy_local(args)
    root, identity = deployment(args)
    settings = read(root / '.xhs-server.json')
    if args.command in ['doctor', 'download', 'parse', 'login']:
        args.image = selected_image(args, root)
        args.privileged = selected_privilege(args, root)
    if args.command == 'init':
        emit({'ok': True, 'root': str(root), 'videos': str(videos_directory(root)), 'message': '已创建专用目录，尚未启动任何容器。'})
    elif args.command in ['download', 'parse', 'login']:
        emit(submit(args, root, identity, input_text))
    elif args.command == 'jobs':
        jobs = []
        for path in sorted((root / 'jobs').iterdir()):
            if JOB_ID.fullmatch(path.name) and not path.is_symlink():
                try:
                    jobs.append(status(root, identity, path.name))
                except (ValueError, OSError, KeyError) as error:
                    jobs.append({'ok': False, 'job': path.name, 'state': 'record-error', 'error': str(error)})
        emit({'ok': True, 'jobs': jobs})
    elif args.command == 'doctor':
        image = json.loads(docker('image', 'inspect', args.image).stdout)[0]
        if (image['Config'].get('Labels') or {}).get('org.galaxy.xhs.image') != '1':
            raise ValueError('不是本部署包构建的镜像。')
        result = docker('run', '--rm', '--network=none', '--init', '--cpus=2', '--memory=2g', '--memory-swap=2g', '--pids-limit=512', '--shm-size=256m', '--ulimit', 'core=0', '--label', LABEL + '=' + identity, '--user', str(os.getuid()) + ':' + str(os.getgid()), image['Id'], 'doctor')
        emit({'ok': True, 'dependencies': result.stdout, 'free_mib': shutil.disk_usage(videos_directory(root)).free // (1024 * 1024), 'note': '依赖检查不启动浏览器；真实解析成功才代表本机配置可用。'})
    elif args.command == 'view-info':
        emit(view_info(root, identity, args.job))
    else:
        directory, metadata, info = job_info(root, identity, args.job)
        container = metadata['container']
        if info is None and args.command not in ['status', 'wait']:
            raise ValueError('容器已不存在；请用status查看保留记录。')
        if args.command == 'status':
            emit(status(root, identity, args.job))
        elif args.command == 'wait':
            while True:
                current = status(root, identity, args.job)
                if current.get('start_expired'):
                    emit(current)
                    return 1
                if not current['running'] and current['state'] != 'created':
                    emit(current)
                    return current['exit_code'] or (0 if current.get('result', {}).get('ok') else 1)
                time.sleep(1)
        elif args.command == 'logs':
            result = docker('logs', '--tail', '200', container)
            sys.stdout.write(result.stdout)
            sys.stderr.write(result.stderr)
        elif args.command == 'cancel':
            with locked(root):
                _, metadata, current = job_info(root, identity, args.job)
                if current and never_started(current):
                    docker('rm', current['Id'])
                    metadata.update(phase='cancelled-before-start', exit_code=130)
                    save(directory / 'metadata.json', metadata)
                    save(directory / 'result.json', {'ok': False, 'code': 130, 'error': '已取消尚未启动的任务。'})
                elif current and current['State']['Running']:
                    if current['State'].get('Paused'):
                        docker('unpause', container)
                    docker('kill', '--signal=SIGINT', container)
            emit(status(root, identity, args.job))
        elif args.command == 'remove':
            if info['State']['Running'] or info['State']['Status'] == 'created':
                raise ValueError('先cancel并wait结束，再移除容器。')
            docker('rm', container)
            metadata.update(phase='removed', exit_code=info['State']['ExitCode'])
            save(directory / 'metadata.json', metadata)
            emit({'ok': True, 'message': '仅移除已停止任务容器；profile、视频和jobs记录未删除。'})
        elif args.command in ['finish-login', 'stream']:
            if metadata['command'] != 'login' or not info['State']['Running']:
                raise ValueError('仅支持正在运行的登录任务。')
            if args.command == 'finish-login':
                docker('exec', container, 'python3', '-I', '/opt/runtime.py', 'finish-login')
                emit({'ok': True, 'message': '已请求正常关窗；请用wait确认signedIn/会话保存，不能仅凭此返回判登录成功。'})
            else:
                return subprocess.call(['docker', 'exec', '-i', container, 'socat', 'STDIO', 'TCP4:127.0.0.1:5900'])
        elif args.command == 'view':
            raise ValueError('view仅用于Mac的--ssh模式，服务器不发布任何查看端口。')
    return 0


def ssh_command(args):
    if not args.remote_script or not args.remote_script.startswith('/') or not args.ssh or args.ssh.startswith('-') or any(char in args.ssh for char in '\n\r\0'):
        raise ValueError('--ssh需要已信任主机和--remote-script服务器绝对路径。')
    return ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ForwardAgent=no', '-o', 'ForwardX11=no', '--', args.ssh, 'python3 -I ' + shlex.quote(args.remote_script) + ' --rpc']


def remote_argv(args, command=None):
    values = ['--root', args.root]
    if args.home:
        values.extend(['--home', args.home])
    if args.image:
        values.extend(['--image', args.image])
    if args.videos_dir:
        values.extend(['--videos-dir', args.videos_dir])
    if args.privileged is not None:
        values.append('--privileged' if args.privileged else '--no-privileged')
    values.append(command or args.command)
    if hasattr(args, 'job'):
        values.append(args.job)
    if args.command == 'deploy':
        if args.skip_build:
            values.append('--skip-build')
        for key in ['node_image', 'python_image', 'timeout']:
            value = getattr(args, key)
            if value is not None:
                values.extend(['--' + key.replace('_', '-'), str(value)])
    if args.command in ['download', 'parse', 'login']:
        for key in ['output', 'quality', 'concurrency', 'timeout', 'min_free_mib']:
            values.extend(['--' + key.replace('_', '-'), str(getattr(args, key))])
        if args.input:
            values.extend(['--input', '__rpc__'])
        if args.share:
            values.extend(['--', *args.share])
    return values


def remote(args):
    input_text = None
    if getattr(args, 'input', None):
        file = Path(args.input).expanduser()
        if not file.is_file() or file.stat().st_size > 1024 * 1024:
            raise ValueError('Mac链接文件必须是最多1MiB的UTF-8文本。')
        input_text = file.read_text(encoding='utf-8-sig')

    def request(command=None):
        return (json.dumps({'argv': remote_argv(args, command), 'input_text': input_text}, ensure_ascii=False) + '\n').encode('utf-8')

    if args.command != 'view':
        return subprocess.run(ssh_command(args), input=request()).returncode
    info = subprocess.run(ssh_command(args), input=request('view-info'), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if info.returncode:
        sys.stderr.buffer.write(info.stderr)
        sys.stdout.buffer.write(info.stdout)
        return info.returncode
    password = json.loads(info.stdout)['password']
    processes = set()
    process_lock = threading.Lock()
    closing = threading.Event()

    class Relay(socketserver.BaseRequestHandler):
        def handle(self):
            with process_lock:
                if closing.is_set():
                    return
                process = subprocess.Popen(ssh_command(args), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                processes.add(process)
            try:
                process.stdin.write(request('stream'))
                process.stdin.flush()

                def inbound():
                    try:
                        while True:
                            chunk = self.request.recv(65536)
                            if not chunk:
                                break
                            process.stdin.write(chunk)
                            process.stdin.flush()
                    except (OSError, ValueError):
                        pass
                    finally:
                        with contextlib.suppress(OSError, ValueError):
                            process.stdin.close()
                threading.Thread(target=inbound, daemon=True).start()
                while True:
                    chunk = os.read(process.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    self.request.sendall(chunk)
            except OSError:
                pass
            finally:
                process.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=2)
                if process.poll() is None:
                    process.kill()
                    process.wait()
                with process_lock:
                    processes.discard(process)

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = False

    with Server(('127.0.0.1', 0), Relay) as server:
        url = 'vnc://127.0.0.1:' + str(server.server_address[1])
        print('临时查看：' + url + '\n一次性查看密码：' + password + '\n最多开放20分钟；Ctrl+C仅关闭查看，不会确认/取消服务器登录。', flush=True)
        if sys.platform == 'darwin' and not args.no_open:
            subprocess.run(['open', url], check=True)
        # A single held SSH wait closes the viewer as soon as login ends, without
        # repeated polling, a published port, or a second server-side daemon.
        with process_lock:
            monitor = subprocess.Popen(ssh_command(args), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            processes.add(monitor)
        monitor.stdin.write(request('wait'))
        monitor.stdin.close()

        def finished():
            code = monitor.wait()
            if code == 255 and not closing.is_set():
                print('SSH等待连接异常断开，已关闭临时查看；这不代表登录完成，请重新查询任务状态。', file=sys.stderr, flush=True)
            server.shutdown()
        threading.Thread(target=finished, daemon=True).start()
        timer = threading.Timer(1200, server.shutdown)
        timer.daemon = True
        timer.start()
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            pass
        finally:
            timer.cancel()
            with process_lock:
                closing.set()
                remaining = list(processes)
            for process in remaining:
                with contextlib.suppress(ProcessLookupError):
                    process.terminate()
            for process in remaining:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=2)
                if process.poll() is None:
                    process.kill()
                    process.wait()
            # Context manager closes the local listening socket; no helper/state files.
    print('临时查看已关闭；请用status/wait确认登录结果，关闭查看本身不代表登录成功。', flush=True)
    return 0


def main():
    if sys.argv[1:] == ['--rpc']:
        line = sys.stdin.buffer.readline(LIMIT + 1)
        if len(line) > LIMIT:
            raise ValueError('请求过大。')
        payload = json.loads(line)
        argv = payload.get('argv')
        if not isinstance(argv, list) or not all(isinstance(value, str) for value in argv):
            raise ValueError('请求参数无效。')
        args = configure(parser(use_env=False).parse_args(argv))
        if args.ssh or args.remote_script:
            raise ValueError('服务器RPC不能再次发起SSH。')
        text = payload.get('input_text')
        if text is not None and not isinstance(text, str):
            raise ValueError('输入文本无效。')
        return serve(args, text)
    args = configure(parser().parse_args())
    return remote(args) if args.ssh else serve(args)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError) as error:
        emit({'ok': False, 'error': str(error)})
        sys.exit(1)
