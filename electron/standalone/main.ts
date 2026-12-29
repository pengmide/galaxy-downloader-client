// A separate Electron entry: no Controller, renderer, tray, updater, IPC server or shell installer.
import { app, BrowserWindow, session } from 'electron'
import { mkdirSync } from 'node:fs'
import { Socket } from 'node:net'
import path from 'node:path'
import { z } from 'zod'

const requestSchema = z.object({
  command: z.enum(['download', 'parse', 'login']), input: z.string().max(16000),
  inputs: z.array(z.string().min(1).max(16000)).max(200), batch: z.boolean(), duplicates: z.number().int().nonnegative(),
  root: z.string().min(1), output: z.string().min(1), format: z.string().min(1).max(200),
  quality: z.enum(['lowest', 'best']), concurrency: z.number().int().min(1).max(8),
  timeout: z.number().int().min(1).max(86400),
}).refine(request => request.command === 'login' ? !request.batch && request.inputs.length <= 1 : request.inputs.length > 0)
export type XhsRequest = z.infer<typeof requestSchema>
const controller = new AbortController()
const cancel = (reason: Error) => {
  controller.abort(reason)
  // Only this dedicated process owns these windows. Interrupt an in-flight page read as well as load.
  if (app.isReady()) for (const window of BrowserWindow.getAllWindows()) if (!window.isDestroyed()) window.destroy()
}
const userCancel = () => cancel(Object.assign(new Error('操作已取消。'), { code: 130 }))
// A writable socket handles backpressure and UTF-8 across arbitrarily split writes. A synchronous
// writeSync of a large batch JSON can return a partial write or EAGAIN on the launcher pipe.
const channel = new Socket({ fd: 3, readable: true, writable: true })
// This private pipe belongs only to the Node launcher. Any inbound byte requests cancellation;
// Chromium's renderer has neither this descriptor nor access to the protocol.
channel.once('data', userCancel)
channel.on('error', () => cancel(new Error('调用终端已断开。')))
const engineLifecycle = (pid: number, active: boolean) => { channel.write(JSON.stringify({ event: 'engine', pid, active }) + '\n') }
const stagingLifecycle = (directory: string, active: boolean) => { channel.write(JSON.stringify({ event: 'staging', directory, active }) + '\n') }
process.umask(0o077)
const dataDir = process.env.GALAXY_XHS_DATA_DIR
if (!dataDir || !path.isAbsolute(dataDir)) throw new Error('请通过 bin/xhs-download.mjs 启动此入口。')
app.setName('Galaxy XHS CLI')
mkdirSync(dataDir, { recursive: true, mode: 0o700 })
app.setPath('userData', dataDir)
app.setPath('sessionData', dataDir)
app.setPath('logs', path.join(dataDir, 'logs'))
app.on('window-all-closed', () => {})
let finished = false
app.on('before-quit', event => { if (!finished) { event.preventDefault(); userCancel() } })
process.on('SIGINT', userCancel)
process.on('SIGTERM', userCancel)

void (async () => {
  let code = 1
  let result: Record<string, unknown> = { ok: false, code: 1, error: 'CLI 未完成。' }
  let timer: ReturnType<typeof setTimeout> | undefined
  let close: (() => void) | undefined
  let rollback: (() => Promise<void>) | undefined
  let primary = false
  let command: XhsRequest['command'] | undefined
  let batch = false
  try {
    primary = app.requestSingleInstanceLock()
    if (!primary) throw new Error('这个 CLI 会话正在使用中，请等待当前命令结束，或指定另一个 --data-dir。')
    let input = ''
    process.stdin.setEncoding('utf8')
    for await (const chunk of process.stdin) {
      input += String(chunk)
      if (input.length > 2 * 1024 * 1024) throw new Error('CLI 请求过大。')
    }
    const request = requestSchema.parse(JSON.parse(input))
    command = request.command; batch = request.batch
    timer = setTimeout(() => cancel(new Error('操作超时。')), request.timeout * 1000)
    await app.whenReady()
    app.dock?.hide()
    controller.signal.throwIfAborted()
    const { executeXhs, closeBrowser, rollbackDownloads, commandError } = await import('./xhs')
    close = closeBrowser; rollback = rollbackDownloads
    try {
      const reply = await executeXhs(request, controller.signal, engineLifecycle, stagingLifecycle)
      if (!batch) controller.signal.throwIfAborted()
      result = { ok: true, ...reply }
      code = result.ok ? 0 : typeof reply.code === 'number' ? reply.code : 1
    } catch (error) {
      const failure = commandError(controller.signal.aborted ? controller.signal.reason : error)
      result = { ok: false, ...failure }; code = failure.code
    }
  } catch (error) {
    result = { ok: false, code, error: error instanceof Error ? error.message : 'CLI 启动失败。' }
  } finally {
    close?.()
    if (primary && app.isReady()) {
      let flushTimer: ReturnType<typeof setTimeout> | undefined
      try {
        const media = session.fromPartition('persist:media')
        media.flushStorageData()
        await Promise.race([
          media.cookies.flushStore(),
          new Promise<never>((_resolve, reject) => { flushTimer = setTimeout(() => reject(new Error('会话保存超时。')), 5000) }),
        ])
      } catch {
        if (command === 'login' && code === 0) { code = 1; result = { ok: false, code, error: '未能确认登录会话已保存，请检查数据目录空间及写入权限，然后重新登录。' } }
        else process.stderr.write('注意：本次会话未能确认保存到磁盘；命令结果不受影响。\n')
      } finally { clearTimeout(flushTimer) }
    }
    if (controller.signal.aborted) {
      code = controller.signal.reason?.code === 130 ? 130 : 1
      result = { ...(batch ? result : undefined), ok: false, code, error: String(controller.signal.reason?.message || '操作已取消。') }
    }
    if (code !== 0) {
      // Batch jobs commit independently. Only an unpublished/uncommitted file can be rolled back;
      // a failed neighbour or Ctrl+C must never delete an already completed batch video.
      try { await rollback?.() }
      catch { result.error = String(result.error || '') + ' 本次未完成文件未能移除，请检查输出目录。' }
    }
    clearTimeout(timer)
    finished = true
  }
  if (!channel.destroyed) await new Promise<void>(resolve => {
    channel.once('error', () => resolve())
    channel.end(JSON.stringify({ event: 'result', result }) + '\n', () => resolve())
  })
  app.exit(code)
})()
