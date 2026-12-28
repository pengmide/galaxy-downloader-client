# 独立小红书视频 CLI

这不是已有 `galaxy` 命令的别名。它不连接原版 App 的控制通道，也不加载桌面主窗口、任务列表、托盘、更新器或命令行自动安装逻辑。保留 Electron/Chromium 内核，复用项目现有的 `EmbeddedBrowser → Parser → Engine/yt-dlp` 下载链路；原版 App 不需要运行。

当前范围：一条或多条小红书视频链接，支持完整分享文案、`xhslink.com` 短链和含有效访问参数的笔记地址。可以批量处理给定链接，但不会自动抓取主页或搜索页，也不下载图片、提取音频或绕过付费/DRM/平台验证。

## 准备一次

在仓库根目录执行，使用 Node.js 22.12+（本轮使用 Node 24）和 pnpm；本地引擎通过项目既有脚本准备 Python 虚拟环境。

```bash
pnpm install --frozen-lockfile --store-dir .cache/pnpm
pnpm setup:xhs
pnpm build:xhs
```

- `setup:xhs` 显式准备浏览器内核和本地引擎；缺少依赖时，下载命令会报错，不会偷偷安装内核或污染 JSON 输出。
- 开发依赖位于 `node_modules`、`.venv` 和 `.cache`，编译产物位于 `dist-electron/xhs`。不安装全局命令，不改 shell 配置或 PATH 文件。
- 不需要构建或启动完整桌面 App。`pnpm build` 也会包含独立 CLI 构建。

## 下载到指定目录

以下 `SHARE_CODE` 为占位符，请替换为自己有权保存的真实分享链接。

```bash
pnpm xhs \
  '这里是分享文案 https://xhslink.com/o/SHARE_CODE 戳进【小红书】阅读这篇分享笔记~' \
  -o ~/Downloads/xhs-videos
```

也可以只传 URL，`download` 可省略：

```bash
node bin/xhs-download.mjs download 'https://xhslink.com/o/SHARE_CODE' -o ./videos
```

正常解析/下载不显示窗口。**默认选本次解析中最低可用视频画质**，直接下载平台提供的档位，不在本机转码压缩；视频本身的音轨仍保留。命令一直等待到完成，stdout 返回实际文件路径，进度/诊断在 stderr。不指定 `-o` 时，保存到 `~/Downloads/xhs-videos`。相对目录以**调用命令时的工作目录**为准。最低画质不等于文件字节数绝对最小；需要识别画面小字时可切换最高画质。

文件名为 `标题_笔记ID.mp4`（扩展名以真实成品为准）。已有同名文件不会被覆盖，新文件会加 ` (2)`、` (3)` 等后缀。下载先进入输出目录内独占的 `.xhs-download-*` 临时目录，再以硬链接原子发布成品；普通失败/取消会清理临时目录。输出文件系统须支持硬链接，常规 APFS/ext4/NTFS 目录可用，不支持时明确报错而不是暴露半成品。

## 查看或选择画质

```bash
pnpm xhs parse 'https://xhslink.com/o/SHARE_CODE'
pnpm xhs 'https://xhslink.com/o/SHARE_CODE' --quality best -o ./videos
pnpm xhs 'https://xhslink.com/o/SHARE_CODE' --format h264-1 -o ./videos
```

`--quality lowest` 是默认值，`--quality best` 选最高可用画质。显式 `--format ID` 优先于画质偏好；保留的 `--format best` 值表示自动选择，实际按 `--quality` 处理。可用档位和 ID 由平台本次返回决定，示例 ID 不是所有笔记通用的。不存在的 ID 会被拒绝，不会悄悄改成其他画质；批量通常应使用画质偏好，而不是假定不同笔记的 ID 通用。

## 多个链接与并发

`links.txt` 使用 UTF-8，每行一条链接或分享文案；支持 BOM/Windows 换行，忽略空行和以 `#` 开头的注释：

```text
# 我有权保存的视频
https://xhslink.com/o/SHARE_CODE
这里放下一条分享文案及其链接
```

```bash
# 默认最低画质，同时最多处理 2 项
pnpm xhs --input links.txt -o ~/Downloads/xhs-videos

# 最高画质，同时最多处理 3 项
pnpm xhs --input links.txt --quality best --concurrency 3 -o ./videos

# 也可以直接传入多个链接/分享文案；可和 --input 合用
pnpm xhs '第一条分享链接或文案' '第二条分享链接或文案' -o ./videos

# 批量只解析
pnpm xhs parse --input links.txt --json
```

- 默认 `--concurrency 2`，允许 1～8。每个任务占一个槽位，**解析始终逐条进行**，已解析的任务可以并行下载；不会为每条任务复制 Cookie 或创建一套独立会话。
- 链接文件最多 1 MiB，一次最多 200 条不同输入；单个链接/无链接输入最多 16000 字符，整份内部请求最多 2 MiB。超出时请拆分文件。无链接的非空行会作为单项失败报告，不会静默忽略其他有效项。
- 在分享文案中提取 URL 后再处理和去重。相同规范化 URL 只执行一次，保留第一次出现的顺序；不同短链、查询参数或片段即使指向同一笔记，仍可能作为不同任务，不按内容做去重。
- 普通失败只影响该项，其他任务继续。解析遇到登录/验证要求时，不再启动后续解析；已经开始的下载允许收尾，未开始项会明确标为未处理。不会无限重试平台验证。
- 每条下载独占临时目录并原子发布，同名文件不覆盖。按 Ctrl+C/超时只取消未完成任务，**已经完成的批量文件保留**。人类可读输出也会打印保留下来的文件路径。
- 结束时按去重后的输入顺序汇总完成、失败、取消、未处理及重复数量。只要有未成功项就返回非零退出码，不能因部分成功误判整批成功。
- 不持久化批量任务队列，也不按文件名自动跳过下载。重跑整份列表会重新下载并增加同名后缀；请根据汇总筛选需重试的链接。文件中每行是链接/文案，不解析行内 CLI 参数。

## 给脚本调用

```bash
node bin/xhs-download.mjs 'https://xhslink.com/o/SHARE_CODE' \
  -o ./videos --json --timeout 600
```

为避免包管理器自身提示，自动化建议直接调用 `node bin/xhs-download.mjs`。`--json` 的 stdout 是一个 JSON 对象，不包含 Cookie、请求头或带签名的媒体 URL：

```json
{"ok":true,"title":"视频标题","id":"笔记ID","format":"画质ID","files":["/绝对路径/视频标题_笔记ID.mp4"],"bytes":12345}
```

批量或使用 `--input` 时，JSON 包含 `batch: true`、`summary`、按输入顺序排列的 `jobs` 及全部已完成文件的 `files`。任务序号 `index` 从 1 开始，对应去重后的输入顺序，不是文件的物理行号。`jobs[].status` 为 `completed`、`failed`、`cancelled` 或 `skipped`；每项有自己的结果/错误。下载结果还包含 `selectedFormat`，可核对实际选择的画质。单条直接调用保持原有结果字段，不强制套上批量结构。

默认总超时为 1800 秒，可设 1～86400 秒。**批量共享整次操作总超时，不是每条各有 1800 秒。**到期/按 Ctrl+C 会停止本次浏览器和下载引擎；收尾允许短暂的退出宽限时间。父进程记录独立下载进程组，浏览器主线程失去响应时仍有外层终止兜底。操作系统强杀/断电不能保证执行文件清理，可能留下隐藏临时目录，但不会用半个正式文件冒充成功。

退出码：`0` 全部成功；`1` 普通失败、批量部分失败或超时；`2` 登录/验证导致停止；`3` 单条已识别的付费/会员/加密限制；`130` 用户取消。批量中每条的具体错误码见 `jobs[].code`。取消/超时后仍应查看 `files` 和汇总，不要把保留的成功文件误认为本次未下载。

## 登录与数据隔离

需要时显式打开登录窗口，不自动弹窗：

```bash
pnpm xhs login
# 需要在原笔记页面完成验证时，可以给 login 传入同一条分享链接：
pnpm xhs login 'https://xhslink.com/o/SHARE_CODE'
```

在专用窗口亲自扫码/完成平台要求，之后关闭窗口。仅当页面明确返回 `signedIn` 且会话落盘成功时才报告登录成功；窗口关闭本身不等于登录成功。

默认会话目录为 `~/.galaxy-xhs-cli`，与原版 App、Chrome 等系统浏览器完全分开，不读取、复制或解密它们的 Cookie。原版 App 已登录，不代表 CLI 已登录。CLI 自己的 `persist:media` 会话在后续调用间保留；不要将此目录提交到 Git 或分享给他人。

可以给不同账号/任务设置不同的专用目录，创建时必须为空，之后只接受带本 CLI 标记的目录：

```bash
pnpm xhs login --data-dir ./my-cli-session
pnpm xhs '分享链接' --data-dir ./my-cli-session -o ./videos
```

同一会话目录同一时间只允许一条命令；多个链接请放在同一条批量命令里，由它内部安排并发，不要在 shell 中并行启动多个相同 profile 的命令。工具不会删除/覆盖用户已有视频，也不删除原版 App 或其数据。

## 清理与限制

- 退出本 CLI 后，删除自己选择的专用会话目录即可清除 CLI 的本地登录/浏览器缓存；与下载的视频分开管理。不要删除原版 App 或系统浏览器目录。
- 不再开发时，可删除本项目生成的 `node_modules`、`.venv`、`.cache`、`dist-electron/xhs`；无需恢复 PATH，因为本 CLI 不修改它。包管理器/操作系统可能还有原有共享缓存或系统记录，不应笼统宣称整台机器“零痕迹”。
- 当前真实验证环境为 macOS arm64。隐藏浏览器不等于支持无图形环境 Linux；POC03/04 无显示服务的部署还未验证，不承诺直接可跑。
- 小红书网页自身拒绝访问、过期分享或平台验证不会因为换成 CLI 自动消失。请只保存自己有权下载的内容。
- 保留上游 AGPL-3.0-only 许可证；分发修改版/提供网络服务时需遵守相关源码提供义务。

真实验证记录见 [test-links.md](./test-links.md)。
