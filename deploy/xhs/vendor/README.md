# 可选离线运行包

目录默认只有此说明。不需要提交任何二进制、Cookie、会话、日志或下载视频。

网络不便时，可在此放官方 Electron `electron-v45.3.2-linux-x64.zip` 和项目固定的
`ffmpeg-n8.1.3-9-g29e619e767-linux64-gpl-8.1.tar.xz`。构建前先校验，构建脚本也会按固定 SHA-256 再校验；不匹配直接失败，不静默替换。
未提供时从官方 release 获取。这只覆盖两个大运行包，APT、npm、PyPI 和底图仍需要网络或已有缓存。

中转上传并在服务器确认校验后，删除 Mac 中转物。详细命令见 `docs/xhs-server.md`。
