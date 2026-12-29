#!/usr/bin/env node
// Launch a dedicated browser process, never the installed desktop app or its control socket.
import { spawn, spawnSync } from 'node:child_process'
import { setTimeout as delay } from 'node:timers/promises'
import { rm } from 'node:fs/promises'
import { setTimeout, clearTimeout } from 'node:timers'
import { existsSync, mkdirSync, readFileSync, readdirSync, realpathSync, statSync, writeFileSync } from 'node:fs'
import { Buffer } from 'node:buffer'
import { URL } from 'node:url'
import { homedir } from 'node:os'
import path from 'node:path'
import { createRequire } from 'node:module'
import { Command, InvalidArgumentError, Option } from 'commander'

const root = path.resolve(import.meta.dirname, '..')
const require = createRequire(import.meta.url)
const program = new Command()
let json = process.argv.includes('--json')
const seconds = value => {
  if (!/^\d+$/.test(value) || Number(value) < 1 || Number(value) > 86400) throw new InvalidArgumentError('请输入 1～86400 之间的整秒数。')
  return Number(value)
}
const absolute = value => path.resolve(value === '~' ? homedir() : value.startsWith('~/') ? path.join(homedir(), value.slice(2)) : value)
function failure(message, code = 1) {
  if (json) process.stdout.write(JSON.stringify({ ok: false, error: message, code }) + '\n')
  else process.stderr.write(message + '\n')
  process.exitCode = code
}

// A nonempty foreign profile is not a cookie import path. Only this command's own profiles are used.
function profile(directory) {
  mkdirSync(directory, { recursive: true, mode: 0o700 })
  const marker = path.join(directory, '.galaxy-xhs-cli')
  const identity = 'galaxy-xhs-cli-v1\n'
  if (!existsSync(marker)) {
    if (readdirSync(directory).length) throw new Error('数据目录不是本 CLI 创建的专用目录，请通过 --data-dir 指定新的空目录。')
    try { writeFileSync(marker, identity, { flag: 'wx', mode: 0o600 }) }
    catch (error) { if (error.code !== 'EEXIST') throw error }
  }
  if (readFileSync(marker, 'utf8') !== identity) throw new Error('CLI 数据目录标记无效。')
  return realpathSync(directory)
}

function collectInputs(words, file, sharesJson) {
  // Keep each positional share intact: joining can silently discard an invalid
  // argument whenever another argument contains a valid URL.
  const rows = words.map(word => word.trim()).filter(Boolean)
  if (sharesJson !== undefined) {
    const filename = absolute(sharesJson)
    const info = statSync(filename)
    if (!info.isFile() || info.size > 2 * 1024 * 1024) throw new Error('结构化输入必须是最多 2 MiB 的 JSON 文件。')
    const value = JSON.parse(readFileSync(filename, 'utf8'))
    if (!value || !Array.isArray(value.shares) || !value.shares.every(share => typeof share === 'string')) throw new Error('结构化输入缺少有效分享文案列表。')
    rows.push(...value.shares.map(share => share.trim()).filter(Boolean))
  }
  if (file !== undefined) {
    const filename = absolute(file)
    const info = statSync(filename)
    if (!info.isFile() || info.size > 1024 * 1024) throw new Error('链接文件必须是最多 1 MiB 的 UTF-8 文本文件。')
    rows.push(...readFileSync(filename, 'utf8').replaceAll(String.fromCharCode(0xfeff), '').split(/\r?\n/).map(line => line.trim()).filter(line => line && !line.startsWith('#')))
  }
  const inputs = [], seen = new Set()
  let duplicates = 0
  for (const row of rows) {
    const links = row.match(/https?:\/\/[^\s<>"'，。！？、；（）【】「」)\]]+/gi) || []
    // Execute exactly the URL used as the deduplication key. Do not retain punctuation-bearing
    // share text for a second, different URL extractor to reinterpret later in the browser.
    for (const candidate of links.length ? links : [row]) {
      let input = candidate.replace(/[.,;!?]+$/, '')
      if (!input) continue
      if (input.length > 16000) throw new Error('单个链接或无链接输入过长（最多 16000 个字符）。')
      try { if (links.length) input = new URL(input).href } catch { /* Invalid rows are reported per task. */ }
      if (seen.has(input)) { duplicates++; continue }
      seen.add(input); inputs.push(input)
      if (inputs.length > 200) throw new Error('一次最多处理 200 条不同链接，请拆分链接文件。')
    }
  }
  return { inputs, duplicates, batch: file !== undefined || inputs.length > 1 || duplicates > 0 }
}

async function launch(command, words, cmd) {
  const options = cmd.optsWithGlobals()
  json = options.json || false
  const { inputs, duplicates, batch } = collectInputs(words, options.input, options.sharesJson)
  if (command === 'login' && (batch || inputs.length > 1)) throw new Error('login 只接受一个可选的分享链接，不支持链接文件或批量输入。')
  if (command !== 'login' && !inputs.length) throw new Error('请传入小红书链接、分享文案，或通过 --input 指定非空链接文件。')
  const entry = path.join(root, 'dist-electron/xhs/main.cjs')
  if (!existsSync(entry)) throw new Error('请先在项目目录运行 pnpm build:xhs。')
  const payload = { command, input: inputs[0] || '', inputs, batch, duplicates, root, output: absolute(options.output), format: options.format, quality: options.quality, concurrency: options.concurrency, timeout: options.timeout }
  const serialized = JSON.stringify(payload)
  if (Buffer.byteLength(serialized) > 2 * 1024 * 1024) throw new Error('批量请求过大，请拆分链接文件。')
  const dataDir = profile(absolute(options.dataDir))
  // Do not require('electron'): recent versions lazily download and print to stdout on first use.
  const electronDir = path.dirname(require.resolve('electron'))
  const executableFile = path.join(electronDir, 'path.txt')
  if (!existsSync(executableFile)) throw new Error('浏览器内核尚未准备好，请先运行 pnpm setup:xhs。')
  const electron = path.join(electronDir, 'dist', readFileSync(executableFile, 'utf8').trim())
  if (!existsSync(electron)) throw new Error('浏览器内核缺失，请重新运行 pnpm setup:xhs。')
  const env = { ...process.env, GALAXY_XHS_DATA_DIR: dataDir }
  delete env.ELECTRON_RUN_AS_NODE
  delete env.NODE_OPTIONS
  const child = spawn(electron, [entry], {
    cwd: root, env, shell: false, detached: process.platform !== 'win32',
    stdio: ['pipe', 'pipe', 'pipe', 'pipe'], windowsHide: true,
  })
  child.stdin.on('error', () => {})
  child.stdin.end(serialized)
  // Chromium diagnostics are not the JSON protocol. The result travels over a private pipe (fd 3).
  child.stdout.pipe(process.stderr, { end: false })
  child.stderr.pipe(process.stderr, { end: false })
  let reply = '', result, spawnError, cancelled = false, watchdog, timedOut = false
  const groups = new Set()
  const staging = new Set()
  let forced = false
  const killPid = (pid, signal) => {
    if (!Number.isSafeInteger(pid) || pid <= 0) return
    try {
      if (process.platform === 'win32') spawnSync('taskkill', ['/pid', String(pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore', timeout: 5000 })
      else process.kill(-pid, signal)
    } catch { /* Already exited. */ }
  }
  const kill = signal => {
    for (const pid of groups) killPid(pid, signal)
    killPid(child.pid, signal)
  }
  const forceStop = () => { forced = true; kill('SIGKILL') }
  const signalMain = () => { try { child.kill('SIGTERM') } catch { /* Already exited. */ } }
  const cancel = () => {
    if (cancelled) { forceStop(); return }
    cancelled = true
    // Ask main to abort and join its engines before tearing down Chromium. A group SIGTERM
    // kills GPU/network/zygote processes first and can make main crash before its finally runs.
    const channel = child.stdio[3]
    try {
      if (!channel.destroyed && channel.writable) channel.write('cancel\n', error => { if (error) signalMain() })
      else signalMain()
    } catch { signalMain() }
    watchdog = setTimeout(forceStop, 10000)
    watchdog.unref()
  }
  // Outer deadline covers startup and shutdown too, not just the work inside Electron. Allow the
  // worker a short cleanup grace; its engine cancels its own separately-created process group.
  const deadline = setTimeout(() => { timedOut = true; cancel() }, (options.timeout + 10) * 1000)
  process.on('SIGINT', cancel); process.on('SIGTERM', cancel); process.on('SIGHUP', cancel)
  child.stdio[3].on('error', () => { /* A failed cancellation write falls back to main's signal handler. */ })
  child.stdio[3].setEncoding('utf8')
  child.stdio[3].on('data', chunk => {
    reply += chunk
    if (reply.length > 4 * 1024 * 1024) { spawnError = new Error('CLI 返回结果过大。'); cancel(); return }
    let newline
    while ((newline = reply.indexOf('\n')) !== -1) {
      const line = reply.slice(0, newline); reply = reply.slice(newline + 1)
      try {
        const message = JSON.parse(line)
        if (message.event === 'engine' && Number.isSafeInteger(message.pid) && message.pid > 0) {
          if (message.active) { groups.add(message.pid); if (forced) killPid(message.pid, 'SIGKILL') }
          else groups.delete(message.pid)
        } else if (message.event === 'staging') {
          const directory = message.directory
          if (typeof directory !== 'string' || !path.isAbsolute(directory) || !/^\.xhs-download-[A-Za-z0-9]{6,}$/.test(path.basename(directory))) throw new Error('无效的临时目录。')
          if (message.active) {
            if (path.dirname(directory) !== realpathSync(payload.output)) throw new Error('临时目录不在输出目录内。')
            staging.add(directory)
          } else staging.delete(directory)
        } else if (message.event === 'result') result = message.result
      } catch { spawnError = new Error('浏览器进程返回了无效协议。'); cancel() }
    }
  })
  child.on('error', error => { spawnError = error })
  const exit = await new Promise(resolve => child.on('close', code => resolve(code)))
  clearTimeout(watchdog); clearTimeout(deadline)
  process.removeListener('SIGINT', cancel); process.removeListener('SIGTERM', cancel); process.removeListener('SIGHUP', cancel)
  // If Electron died before joining its engines, reap the registered groups ourselves. They are
  // not part of Electron's process group and cannot be stopped by killing that group alone.
  for (const pid of groups) killPid(pid, 'SIGKILL')
  for (let attempt = 0; groups.size && attempt < 60; attempt++) {
    for (const pid of groups) {
      try { process.kill(process.platform === 'win32' ? pid : -pid, 0) }
      catch (error) { if (error.code === 'ESRCH') groups.delete(pid) }
    }
    if (groups.size) await delay(50)
  }
  if (groups.size) throw new Error('已发送终止信号，但无法确认所有下载进程组已退出，请检查本次 CLI 进程。')
  // Main can still crash or require a forced stop. Remove only directories registered by this
  // invocation, after all its engines have stopped; never scan other tasks or remove final files.
  let cleanupFailed = false
  for (const directory of staging) {
    try { await rm(directory, { recursive: true, force: true }) }
    catch { cleanupFailed = true }
  }
  if (cancelled) result = { ...(batch ? result : undefined), ok: false, code: timedOut ? 1 : 130, error: timedOut ? '操作超时，已停止浏览器和下载进程。' : '操作已取消。' }
  if (spawnError) throw spawnError
  if (!result || typeof result.ok !== 'boolean') throw new Error(`浏览器进程未返回有效结果（退出码 ${exit}）。`)
  if (cleanupFailed) result = { ...result, ok: false, code: result.code || 1, error: `${result.error || ''} 本次临时目录未能清理，请检查输出目录中的 .xhs-download-*。`.trim() }
  if (json) process.stdout.write(JSON.stringify(result) + '\n')
  else if (result.batch) {
    for (const job of result.jobs) {
      if (job.ok && command === 'download') for (const file of job.files) process.stdout.write(file + '\n')
      else if (job.ok && command === 'parse') {
        process.stdout.write(`[${job.index}] ${job.title}\n`)
        for (const format of job.formats) process.stdout.write(`${format.id}\t${format.label}\n`)
      } else if (!job.ok) process.stderr.write(`[${job.index}] ${job.error}\n`)
    }
    const counts = result.summary
    process.stderr.write(`共 ${counts.total} 项：成功 ${counts.completed}，失败 ${counts.failed}，取消 ${counts.cancelled}，未处理 ${counts.skipped}；重复链接去重 ${counts.duplicates} 条。\n`)
    if (result.error) process.stderr.write(result.error + '\n')
  } else if (!result.ok) process.stderr.write(result.error + '\n')
  else if (command === 'download') for (const file of result.files) process.stdout.write(file + '\n')
  else if (command === 'parse') {
    process.stdout.write(result.title + '\n')
    for (const format of result.formats) process.stdout.write(`${format.id}\t${format.label}${format.size ? `\t${(format.size / 1024 / 1024).toFixed(1)} MiB` : ''}\n`)
  } else process.stdout.write(result.message + '\n')
  process.exitCode = result.ok && exit === 0 ? 0 : result.code || exit || 1
}

program.name('xhs-download').description('独立小红书视频下载器；支持批量，不启动原版桌面 App。')
  .option('-o, --output <directory>', '视频保存目录', path.join(homedir(), 'Downloads', 'xhs-videos'))
  .option('--data-dir <directory>', '本 CLI 专用会话目录（新目录必须为空）', path.join(homedir(), '.galaxy-xhs-cli'))
  .option('-i, --input <file>', 'UTF-8 链接文件，每行一条链接或分享文案')
  .addOption(new Option('--shares-json <file>', '内部：从私有任务文件读取完整分享文案').hideHelp())
  .addOption(new Option('--quality <mode>', '默认画质偏好；指定 --format ID 时以 ID 为准').choices(['lowest', 'best']).default('lowest'))
  .option('--format <id>', '指定画质 ID；best 表示按 --quality 自动选择', 'best')
  .option('--concurrency <count>', '最多同时处理的任务数（1～8）；解析始终串行', value => {
    if (!/^[1-8]$/.test(value)) throw new InvalidArgumentError('并发数必须是 1～8 的整数。')
    return Number(value)
  }, 2)
  .option('--timeout <seconds>', '整次操作总超时（批量也共享此上限）', seconds, 1800)
  .option('--json', 'stdout 只输出一个 JSON 结果；进度在 stderr')
  .addHelpText('after', '\n例子：\n  xhs-download "分享文案 https://xhslink.com/o/xxx" -o ~/Downloads/xhs-videos\n  xhs-download --input links.txt --concurrency 2 -o ~/Downloads/xhs-videos\n  xhs-download --input links.txt --quality best -o ~/Downloads/xhs-videos\n  xhs-download parse "https://xhslink.com/o/xxx" --json\n  xhs-download login\n\n需要登录/验证时返回 2，不自动弹窗；请显式运行 login。仅下载你有权保存的内容。')
program.command('download [share...]', { isDefault: true }).description('下载一条或多条视频并等待汇总结果')
  .action((words, _options, cmd) => launch('download', words, cmd))
program.command('parse [share...]').description('查看一条或多条视频的标题和可用画质，不下载')
  .action((words, _options, cmd) => launch('parse', words, cmd))
program.command('login [share...]').description('打开本 CLI 的专用登录窗口；完成后请关闭窗口')
  .action((words, _options, cmd) => launch('login', words, cmd))
program.exitOverride().configureOutput({ writeErr: text => process.stderr.write(text) })
try { await program.parseAsync() }
catch (error) {
  if (error.code !== 'commander.helpDisplayed' && error.code !== 'commander.version') failure(error.message, error.exitCode || 1)
}
