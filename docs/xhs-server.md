# 统一小红书服务器管理入口

对使用者只有两个入口：仓库根的 **`Dockerfile`** 和 **`./xhs`**。构建、初始化、下载、任务管理、临时扫码都从 `./xhs` 进入；内部浏览器、worker、解析和下载实现仍在同一仓库复用，不是把业务代码放进用户 config 目录。

Mac 只需已有 Python 3 和 SSH，不运行 Docker、Electron、下载引擎，不要求安装本项目 Node/Python 开发依赖。服务器需要 Linux x64、Docker 操作权限、Python 3.6+；重型运行环境都在镜像里。只保存自己有权保存的视频，不绕过平台登录或验证。

## 1. 服务器部署

**先把完整的当前版本仓库同步到服务器。** Dockerfile 使用本仓库源码作为构建上下文，不是单独上传一个 Dockerfile 就能构建全部程序。`deploy` 构建的是服务器上的源码，不会偷偷上传 Mac 文件、克隆其他版本或下载安装本机工具。

推荐目录：部署根的 `app/` 放仓库源码，`state/` 放会话与任务，视频可另选目录。以下为占位示例：

```bash
cd /absolute/server/xhs-cli/app
XHS_SERVER_HOME=/absolute/server/xhs-cli \
XHS_SERVER_VIDEOS_DIR=/absolute/server/videos ./xhs deploy
```

`deploy` 会初始化专用目录、在服务器构建镜像、检查依赖，然后登记不可变镜像 ID。默认按源码内容摘要生成镜像名；构建先使用独立临时标签，检查和目录验证通过后才切换目标标签/部署记录。登记失败会尝试恢复标签，但不保证断电等情况下跨 Docker 与文件系统的绝对事务性，不做全局 prune。

- 初始化只接管空的、归当前普通用户所有且权限 0700 的专用目录，不接管原有下载目录或系统浏览器数据。外置视频目录不得与程序/状态目录相互包含。
- `state/profile/` 只保存 CLI 自有会话；`state/jobs/` 保存原始输入、状态和结果。镜像不包含登录状态或视频。
- 视频目录配置保存为服务器部署状态，后续无需重复传；每次使用都会校验路径，拒绝符号链接跳转。视频盘暂时不可用时仍可管理已有任务，但不能提交新任务。
- 省略 `--output` 时直接保存到视频根目录；显式 `--output travel` 才使用其 `travel/` 子目录。旧 marker 无外置字段仍使用原 `videos/`，不迁移/删除历史文件。
- `doctor` 只证明依赖/辅助程序权限/字体可用，不代表真实浏览器启动成功。部署后还须对授权链接执行 `parse` 或下载。

已有验证过的镜像可跳过构建：

```bash
XHS_SERVER_HOME=/absolute/server/xhs-cli ./xhs deploy --skip-build
```

返回的 `image_revision`/`source_revision` 来自镜像实际 label，缺失则为 `unknown`；`controller_revision` 单独表示当前管理器源码摘要，不把旧镜像冒充新源码构建。

## 2. Mac 一行命令，无需配置文件

使用已有且已信任的 SSH 别名。从本仓库运行：

```bash
XHS_SSH_HOST=your-ssh-alias XHS_SERVER_HOME=/absolute/server/xhs-cli \
  ./xhs download '完整小红书分享文案或链接'
```

同样的前缀可用于 `deploy`、`parse`、`jobs`、`status`、`wait`、`logs`、`cancel`、`remove`、`login`、`view`、`finish-login`。也可以在当前终端 `export` 这两个变量再连续执行 `./xhs`，不需要持久 env 文件、config 脚本或 shell 启动文件修改。

`XHS_SERVER_HOME` 推导服务器的 `state/` 和 `app/deploy/xhs/server.py`；不同布局可显式指定 `--root`/`XHS_SERVER_ROOT` 与 `--remote-script`/`XHS_REMOTE_SCRIPT`。镜像默认读取服务器已登记版本，可用 `--image`/`XHS_SERVER_IMAGE` 覆盖。

连接参数不是凭证。SSH 密码、私钥不要塞进命令行/环境变量值以免进入历史或进程信息；继续使用现有 SSH 密钥机制。SSH 使用严格主机校验、BatchMode，不转发 agent/X11，不导入系统浏览器或原版 App Cookie。旧 `bin/xhs-server` 仅作兼容转发，新的文档/调用统一使用 `./xhs`。

## 3. 下载与任务管理

以下假设已在当前终端设置连接环境变量；命令前逐次设置也可以：

```bash
./xhs parse '完整分享文案或链接'
./xhs download '完整分享文案或链接'
./xhs download --input ./links.txt --quality best --output travel
./xhs jobs
./xhs status JOB_ID
./xhs wait JOB_ID
./xhs logs JOB_ID
./xhs cancel JOB_ID
./xhs remove JOB_ID
```

- 默认最低可用画质、并发 2，可用 `--quality best`、`--concurrency 1` 调整；解析始终串行。每批一容器，不是每条链接一容器。同一 profile 只允许一个活跃操作，第二条独立命令不会排队；多链接应一次提交。
- 直接传入时，每个带引号的参数保留整份文案，允许换行、标题、说明和 `#话题`。无链接的独立参数仍报告失败，不被相邻有效链接掩盖。
- `--input` 读取 Mac 文件，经 SSH 传文本；文件每行一条，忽略空行/以 `#` 开头的注释。可与位置文案合用，再统一去重。原文通过私有任务 JSON 交给 Node，不放进服务器 Node argv；原始任务输入仍保留，不等于自动擦除。
- 任务提交后立即返回 ID，随后在服务器独立执行。关闭 Mac/SSH 等待端不主动取消；Ctrl+C 仅结束 `wait`。取消须显式 `cancel`，再 `wait` 确认。已完成文件保留。
- 默认总超时 1800 秒，`--timeout` 可调。下载默认至少保留 1024 MiB 余量，启动前及运行中检查，可用 `--min-free-mib` 调整；这是阈值监控而非预留空间，仍可能 ENOSPC。
- `status` 顶层 `ok` 只表示查询成功，业务看 `result.ok`/退出码。直接单条 parse 的认证字段为 `result.session`，显式文件/批量在 `result.jobs[].session`；下载成功不是认证证据，`unknown` 仅表示未证实。
- 成品路径是容器内 `/out/...`，对应返回的服务器 `output`；同名不覆盖，失败/正常取消清临时文件。宿主断电、OOM或强杀可能留下临时文件，不能当作完成，也不扫描删除其他任务目录。
- `remove` 只删已经停止的容器，不删视频、会话或原始输入/结果；保留结果仍可查询。日志最近 200 行、Docker 日志轮转为 10 MiB×2；任务数据和旧容器需按精确 ID 人工管理，不提供全局 prune。

## 4. 登录、查看和正常结束

```bash
./xhs login --timeout 1200
./xhs view JOB_ID
# 真实页面中文正常、能操作后，在手机上扫码；完成后另一终端执行：
./xhs finish-login JOB_ID
./xhs wait JOB_ID
```

`view` 在服务器端最多等待 30 秒就绪，任务退出/超时明确失败，可查状态/日志后重试。该截止时间贯穿 Docker 查询，但不包含 SSH 建连，也不表示网页已加载。

就绪后只在 Mac localhost 开临时转发并打开系统屏幕共享；`view --no-open` 不打开 GUI。查看密码只在本次容器临时目录与当前终端/进程中，不写持久 jobs 记录；不要发布密码或二维码画面。转发需当前终端保持运行，最多 20 分钟，任务结束会提前关闭，Ctrl+C 仅关闭查看。

登录任务默认 1200 秒，可显式延长；关闭查看桥不等于停止服务器登录任务，也不等于登录成功。请求来自服务器出口，不保证平台接受。

只有正常关窗后 `wait` 退出 0、结果 `ok=true/session=signedIn` 且会话刷盘成功才确认登录；`finish-login` 只发送正常窗口关闭请求，不 destroy/kill，不把动作本身当成功。新部署可能仍需扫码，不能将 guest 下载当认证验证。

## 5. 权限、构建和维护边界

通用入口对新部署默认普通权限。已经明确接受风险的部署可在命令前设置 `XHS_SERVER_PRIVILEGED=1`，或显式 `--privileged`；`deploy` 成功后会把该选择记在服务器状态中。`--no-privileged` 或环境变量设 `0` 可明确覆盖，未指定时才沿用该部署选择。新初始化的 state 不因旧部署文件残留就自动继承高权限。

高权限 Docker 扩大宿主能力，不是安全隔离承诺；浏览器非 root/自身沙箱仍保留，不提供 `--no-sandbox`，不自动改 sysctl/seccomp/守护进程。默认 2 CPU、2 GiB、512 PID、256 MiB shm、init、无自动重启是实测起点，不是最小需求或任意并发的性能保证。每次操作退出后容器停止，无常驻浏览器/Web面板/下载 API，无公开 VNC/CDP/Docker socket。

构建默认固定 Node/Python 版本标签、pnpm、lockfile 和 Electron/FFmpeg 校验值，但 APT/PyPI 间接依赖与底图标签会更新，非完全离线/逐字节复现。可显式选获准底图：

```bash
./xhs deploy --node-image 'approved-node-image@sha256:DIGEST' \
  --python-image 'approved-python-image@sha256:DIGEST'
```

网络慢时，可将 `deploy/xhs/vendor/README.md` 约定的两个官方包放入 vendor，构建会重复校验 SHA-256；仍需其他依赖网络/缓存。若临时经 Mac 中转，服务器校验成功后就删 Mac 中转物，不在 Mac 运行 Linux 包。

升级前先等待活跃操作结束，部署状态、视频和程序源码保持分离；不把 state/profile 或视频放进仓库/构建上下文，根 `.dockerignore` 是源码白名单。认证数据不进Git/镜像，不分享给他人；清除本工具 profile 后应再次 init 并重新扫码，不操作系统浏览器/原版App数据。任何清理先核对精确归属，不以镜像删除宣称共享构建缓存或系统记录零痕迹。

## 6. 版本记录与镜像恢复

交付时应同时保存 Git commit、对应源码归档、实际构建输入的校验记录、不可变镜像 ID、镜像 revision 和镜像归档校验值。`snapshot:...` 是构建源码的内容摘要，不是 Git commit；不能只换标签就声称已按另一版本重建。源码目录布局不同也可能改变管理器摘要，应保留镜像与控制器两个实际版本值。

在服务器归档已验证的镜像（下例在专用备份目录中执行，`IMAGE_ID` 换成已登记的完整 ID）：

```bash
set -euo pipefail
IMAGE_ID='sha256:REPLACE_WITH_VERIFIED_IMAGE_ID'
docker save "$IMAGE_ID" | gzip > image.tar.gz.partial
mv image.tar.gz.partial image.tar.gz
sha256sum image.tar.gz > image.tar.gz.sha256
```

恢复前先等活跃任务结束，并检查已有文件，避免覆盖别的部署。验证归档后导入、核对 ID，再用匹配版本的完整仓库管理入口登记：

```bash
sha256sum --check image.tar.gz.sha256
gzip -dc image.tar.gz | docker load
docker image inspect "$IMAGE_ID" --format '{{.Id}}'
XHS_SERVER_HOME=/absolute/server/xhs-cli XHS_SERVER_IMAGE="$IMAGE_ID" \
  /absolute/server/xhs-cli/app/xhs deploy --skip-build
```

恢复依赖检查通过不等于浏览器、下载或认证全部通过，应再做适当业务验证。归档只包含程序镜像，不含服务器 `state/profile`、任务记录和视频；这些数据需另行制定私有备份策略。新 state 不继承旧部署权限，只有明确接受风险后才指定高权限。归档完整性校验也不等于已做过丢盘/重装恢复演练。

实测与尚未覆盖的认证/不同样本等边界见 [test-links.md](./test-links.md)。
