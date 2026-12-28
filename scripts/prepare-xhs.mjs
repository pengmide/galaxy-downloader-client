// Explicit project-local preparation, never a hidden download on the user's first CLI invocation.
import { spawnSync } from 'node:child_process'
import { createRequire } from 'node:module'
import path from 'node:path'

const root = path.resolve(import.meta.dirname, '..')
const require = createRequire(import.meta.url)
const env = {
  ...process.env,
  ELECTRON_CACHE: path.join(root, '.cache/electron'),
  UV_CACHE_DIR: path.join(root, '.cache/uv'),
  UV_PYTHON_INSTALL_DIR: path.join(root, '.cache/python'),
  PIP_CACHE_DIR: path.join(root, '.cache/pip'),
}
for (const script of [path.join(path.dirname(require.resolve('electron')), 'install.js'), path.join(root, 'scripts/prepare-engine.mjs')]) {
  const result = spawnSync(process.execPath, [script], { cwd: root, env, stdio: 'inherit', shell: false })
  if (result.error) throw result.error
  if (result.status !== 0) process.exit(result.status || 1)
}
