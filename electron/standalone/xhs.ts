import { link, mkdir, mkdtemp, realpath, rm, stat } from 'node:fs/promises'

import path from 'node:path'
import log from 'electron-log/main'
import { EmbeddedBrowser } from '../services/browser'
import { Engine, redact, type EngineEvent } from '../services/engine'
import { Parser, type ParsePlan } from '../services/parser'
import { LoginRequired, VerificationRequired } from '../services/login'
import { asAccessDenied } from '../services/access'
import { normalizeUrl } from '../services/media'
import { xiaohongshuNoteId } from '../services/listings/xiaohongshu'
import { filenameSegment } from '../../shared/filenames'
import { chooseVideoFormat } from '../../shared/video-quality'
import type { MediaItem } from '../../shared/contracts'
import type { XhsRequest } from './main'

log.transports.console.level = false
log.transports.file.level = false
const browser = new EmbeddedBrowser(() => 'zh')
const progress = (message: string) => process.stderr.write(message.replace(/[\r\n]/g, ' ').replaceAll('\u001b', '') + '\n')
export function closeBrowser(): void { browser.close() }
const pending = new Set<string>()
export async function rollbackDownloads(): Promise<void> {
  for (const file of pending) { await rm(file, { force: true }); pending.delete(file) }
}

type Parsed = { plan: ParsePlan; item: MediaItem }
type Report = (message: string) => void
type StagingLifecycle = (directory: string, active: boolean) => void
type JobResult = { index: number; ok: boolean; status: 'completed' | 'failed' | 'cancelled' | 'skipped'; code?: number; error?: string; files?: string[] } & Record<string, unknown>

function allowed(url: URL): void {
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.port
    || !/(^|\.)(xiaohongshu\.com|xhslink\.com)$/i.test(url.hostname)) throw new Error('仅支持小红书分享链接或单条笔记链接。')
}

async function resolveShare(input: string, signal: AbortSignal): Promise<string> {
  const initial = new URL(normalizeUrl(input))
  allowed(initial)
  if (xiaohongshuNoteId(initial)) return initial.href
  if (!/(^|\.)xhslink\.com$/i.test(initial.hostname)) throw new Error('请传入单条视频的分享链接，不支持主页、搜索页或 404 错误页。')
  for (const method of ['HEAD', 'GET'] as const) {
    let target = initial.href
    const seen = new Set<string>()
    for (let hop = 0; hop < 10 && !seen.has(target); hop++) {
      signal.throwIfAborted(); seen.add(target)
      let location: string | undefined
      try { location = await browser.redirect(target, method, signal) }
      catch { signal.throwIfAborted(); break }
      if (!location) break
      const next = new URL(location, target)
      allowed(next)
      if (xiaohongshuNoteId(next)) return next.href
      target = next.href
    }
  }
  throw new Error('分享短链没有返回可用的小红书笔记地址，请重新分享链接后重试。')
}

async function login(url: string, signal: AbortSignal): Promise<Record<string, unknown>> {
  progress('请在专用窗口中完成登录或平台验证，然后关闭窗口。此会话与原版 App 相互独立。')
  const state = await new Promise<string>((resolve, reject) => {
    const abort = () => { browser.close(); reject(signal.reason) }
    signal.throwIfAborted()
    signal.addEventListener('abort', abort, { once: true })
    browser.openLogin(url, state => { signal.removeEventListener('abort', abort); resolve(state || 'unknown') }, true)
  })
  signal.throwIfAborted()
  if (state !== 'signedIn') throw new LoginRequired(`登录窗口已关闭，但${state === 'guest' ? '页面仍显示未登录' : '未能确认登录状态'}。请重新运行 login 检查。`)
  return { session: state, message: '已确认登录，CLI 专用会话已保存。' }
}

async function publish(file: string, directory: string, name: string, signal: AbortSignal): Promise<string> {
  const extension = path.extname(file).toLowerCase()
  if (!['.mp4', '.mkv', '.webm', '.mov'].includes(extension)) throw new Error('下载器没有返回可识别的视频文件。')
  for (let index = 0; index < 10000; index++) {
    const target = path.join(directory, `${name}${index ? ` (${index + 1})` : ''}${extension}`)
    signal.throwIfAborted()
    try {
      await link(file, target)
      if (signal.aborted) { await rm(target, { force: true }); signal.throwIfAborted() }
      return target
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'EEXIST') continue
      if (['EPERM', 'ENOTSUP', 'EOPNOTSUPP'].includes((error as NodeJS.ErrnoException).code || '')) throw new Error('输出目录不支持原子发布视频，请改用支持硬链接的本地磁盘目录。', { cause: error })
      throw error
    }
  }
  throw new Error('目录中存在过多同名文件，请选择其他输出目录。')
}

const metadata = ({ plan, item }: Parsed) => ({ title: item.title, id: item.mediaId || item.id, duration: item.duration, session: plan.result.session, formats: item.formats })

async function parseOne(parser: Parser, input: string, signal: AbortSignal, report: Report): Promise<Parsed> {
  signal.throwIfAborted()
  report('正在解析小红书分享链接…')
  const address = await resolveShare(input, signal)
  const plan = await parser.parse(address, undefined, signal, { single: true })
  const [item] = plan.result.items
  if (plan.result.listing || plan.result.items.length !== 1 || item?.kind !== 'video') throw new Error('此命令仅支持单条小红书视频。')
  if (item.wall) throw new Error('当前账号没有下载此内容所需的访问权限。')
  return { plan, item }
}

async function downloadOne(engine: Engine, parsed: Parsed, request: XhsRequest, signal: AbortSignal, report: Report, stagingLifecycle: StagingLifecycle): Promise<Record<string, unknown> & { files: string[] }> {
  const { plan, item } = parsed
  const source = plan.sources.get(item.id)
  if (source?.kind !== 'engine') throw new Error('没有找到可用的视频下载来源。')
  const selected = chooseVideoFormat(item.formats, { formatId: request.format, preference: request.quality })
  if (!selected) throw new Error('请求的画质不存在，请先运行 parse 查看可用画质 ID。')
  signal.throwIfAborted()
  await mkdir(request.output, { recursive: true })
  const output = await realpath(request.output)
  const staging = await mkdtemp(path.join(output, '.xhs-download-'))
  let target: string | undefined
  let bytes: number
  let last = -1
  const onEvent = (event: EngineEvent) => {
    if (event.kind === 'progress' && event.total && event.downloaded !== undefined) {
      const percentage = Math.min(100, Math.floor(event.downloaded / event.total * 100))
      if (percentage >= last + 5 || percentage === 100 && last !== 100) { report(`下载 ${percentage}%`); last = percentage }
    } else if (event.kind === 'warning' && event.message) report(redact(event.message))
  }
  try {
    try {
      stagingLifecycle(staging, true)
      report(`正在下载：${item.title}（${selected.label}）`)
      const downloaded = await engine.request<{ files: string[] }>({
        ...source.request, operation: 'download', videoFormatId: selected.id,
        output: `${path.join(staging, 'video').replace(/%/g, '%%')}.%(ext)s`, retries: 3, timeout: 30,
        subtitles: 'off', saveThumbnail: false, embedThumbnail: false,
      }, signal, onEvent)
      signal.throwIfAborted()
      if (downloaded.files.length !== 1) throw new Error('下载器未返回单个完整的视频文件。')
      const file = await realpath(downloaded.files[0])
      if (path.dirname(file) !== await realpath(staging)) throw new Error('下载文件不在本次临时目录内。')
      const info = await stat(file)
      if (!info.isFile() || !info.size) throw new Error('下载文件为空或不存在。')
      bytes = info.size
      const name = `${filenameSegment(item.title, 120)}_${filenameSegment(item.mediaId || item.id, 35)}`
      target = await publish(file, output, name, signal)
      pending.add(target)
    } finally {
      try {
        await rm(staging, { recursive: true, force: true })
        stagingLifecycle(staging, false)
      } catch { report('本次临时目录清理失败，请检查输出目录中的 .xhs-download-*。') }
    }
    signal.throwIfAborted()
    report('下载完成。')
    return { title: item.title, id: item.mediaId || item.id, format: selected.id, selectedFormat: selected, files: [target!], bytes }
  } catch (error) {
    if (target) { await rm(target, { force: true }); pending.delete(target) }
    throw error
  }
}

export async function executeXhs(request: XhsRequest, signal: AbortSignal, lifecycle: (pid: number, active: boolean) => void, stagingLifecycle: StagingLifecycle): Promise<Record<string, unknown>> {
  if (request.command === 'login') return login(request.input ? await resolveShare(request.input, signal) : 'https://www.xiaohongshu.com/explore', signal)
  const engine = new Engine(request.root, path.join(request.root, 'resources'), false, () => 'zh', lifecycle)
  const parser = new Parser(engine, browser, (url, init) => browser.fetch(url, init), (url, method, signal) => browser.redirect(url, method, signal))
  if (!request.batch) {
    const parsed = await parseOne(parser, request.inputs[0], signal, progress)
    return request.command === 'parse' ? metadata(parsed) : downloadOne(engine, parsed, request, signal, progress, stagingLifecycle)
  }

  // Each worker owns at most one whole job. Only parsing is serialized; completed plans can
  // download in parallel without concurrently inspecting pages in the shared browser session.
  const jobs: (JobResult | undefined)[] = Array.from({ length: request.inputs.length }, () => undefined)
  let cursor = 0
  let blocked: { error: string; code: number } | undefined
  let parseTail = Promise.resolve()
  const serializedParse = async (input: string, report: Report): Promise<Parsed | undefined> => {
    const previous = parseTail
    let release!: () => void
    parseTail = new Promise<void>(resolve => { release = resolve })
    try {
      await previous
      signal.throwIfAborted()
      if (blocked) return undefined
      try { return await parseOne(parser, input, signal, report) }
      catch (error) {
        const failure = commandError(error)
        // Set the stop reason before releasing the next queued parser.
        if (failure.code === 2 && !signal.aborted) blocked = failure
        throw error
      }
    } finally { release() }
  }
  const worker = async () => {
    while (cursor < request.inputs.length && !signal.aborted && !blocked) {
      const offset = cursor++
      const index = offset + 1
      const report = (message: string) => progress(`[${index}/${request.inputs.length}] ${message}`)
      try {
        const parsed = await serializedParse(request.inputs[offset], report)
        if (!parsed) { jobs[offset] = { index, ok: false, status: 'skipped', code: 2, error: '因其他任务需要登录/验证，本项未解析。' }; continue }
        if (request.command === 'parse') jobs[offset] = { index, ok: true, status: 'completed', ...metadata(parsed) }
        else {
          const reply = await downloadOne(engine, parsed, request, signal, report, stagingLifecycle)
          // Commit this batch item synchronously with its result. A later failure or cancellation
          // can roll back only a still-pending item, never any previously completed neighbour.
          for (const file of reply.files) pending.delete(file)
          jobs[offset] = { index, ok: true, status: 'completed', ...reply }
        }
      } catch (error) {
        const failure = commandError(signal.aborted ? signal.reason : error)
        jobs[offset] = { index, ok: false, status: signal.aborted ? 'cancelled' : 'failed', ...failure }
        report(failure.error)
      }
    }
  }
  await Promise.all(Array.from({ length: Math.min(request.concurrency, request.inputs.length) }, worker))
  const stop = signal.aborted ? commandError(signal.reason) : blocked
  const complete = jobs.map((job, offset): JobResult => job || {
    index: offset + 1, ok: false, status: signal.aborted ? 'cancelled' : 'skipped',
    code: stop?.code || 1, error: signal.aborted ? '操作已停止，本项未开始。' : '需要登录/验证，本项未开始。',
  })
  const count = (status: JobResult['status']) => complete.filter(job => job.status === status).length
  const summary = { total: complete.length, completed: count('completed'), failed: count('failed'), cancelled: count('cancelled'), skipped: count('skipped'), duplicates: request.duplicates }
  const ok = summary.completed === summary.total
  return {
    ok, batch: true, code: ok && !signal.aborted ? 0 : stop?.code || 1, summary, jobs: complete,
    files: complete.flatMap(job => job.ok ? job.files || [] : []), ...(stop ? { error: stop.error } : {}),
  }
}

export function commandError(error: unknown): { error: string; code: number } {
  if (error instanceof LoginRequired || error instanceof VerificationRequired) return { error: `${error.message} 请运行 xhs-download login（或 pnpm xhs login），完成后重试。`, code: 2 }
  const access = asAccessDenied(error)
  if (access) return { error: access.message, code: 3 }
  const cancelled = error instanceof Error && (error as Error & { code?: number }).code === 130
  return { error: redact(error instanceof Error ? error.message : String(error)), code: cancelled ? 130 : 1 }
}
