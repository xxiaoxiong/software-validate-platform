export type UiRoleGroup = 'image' | 'compose' | 'script' | 'config' | 'data' | 'package' | 'docs' | 'credential' | 'other'

/** 后端 bundle ROLES 合法值：image, compose, env, script, package, config, data, docs, binary, other */
export type BackendBundleRole = 'image' | 'compose' | 'env' | 'script' | 'package' | 'config' | 'data' | 'docs' | 'binary' | 'other'

export interface RoleRecognition {
  group: UiRoleGroup
  role: BackendBundleRole
  label: string
  reason: string
  confidence: number
  sensitive: boolean
}

export interface PlannedUploadFile {
  id: string
  name: string
  relativePath: string
  logicalPath: string
  sizeBytes: number
  file: File
  role: BackendBundleRole
  group: UiRoleGroup
  reason: string
  sensitive: boolean
  kind: string
  selected: boolean
  modifiedRole: boolean
}

export const GROUP_LABELS: Record<UiRoleGroup, string> = {
  compose: 'Compose 编排',
  image: '镜像/容器包',
  script: '安装/启动脚本',
  config: '配置文件',
  data: '数据文件',
  package: '依赖与软件包',
  docs: '文档与说明',
  credential: '密码/密钥类（单独提示）',
  other: '其他/待确认',
}

export function inferArtifactKind(name: string): string {
  const lower = (name || '').toLowerCase()
  if (/(^|\/)(docker-)?compose(\.[^/]+)?\.ya?ml$/.test(lower) || /(^|\/)compose\.ya?ml$/.test(lower)) return 'compose'
  if (lower.endsWith('.tar') || lower.endsWith('.tar.gz') || lower.endsWith('.tgz')) {
    if (/(image|docker|oci|layer)/.test(lower)) return 'docker-archive'
    return 'tar'
  }
  if (lower.endsWith('.deb')) return 'deb'
  if (lower.endsWith('.rpm')) return 'rpm'
  if (lower.endsWith('.sh') || lower.endsWith('.bash') || lower.endsWith('.py')) return 'script'
  if (lower.endsWith('.zip') || lower.endsWith('.tar.xz') || lower.endsWith('.tar.bz2')) return 'offline-bundle'
  if (lower.endsWith('.yml') || lower.endsWith('.yaml') || lower.endsWith('.conf') || lower.endsWith('.ini')) return 'config'
  return 'other'
}

export function recognizeFileRole(relativePath: string, filename?: string): RoleRecognition {
  const rel = (relativePath || filename || '').replace(/\\/g, '/').toLowerCase()
  const base = rel.split('/').pop() || rel

  // 密码/密钥类单独提示（优先于普通 config/env 分类，绝不读取或显示文件内容）
  const secretName = /(secret|password|passwd|credential|private[_-]?key|id_rsa|id_ed25519|\.key$|\.pem$|token\.txt$|auth\.json$)/.test(base)
    || /\.(key|pem|p12|pfx)$/.test(base)
    || (base === '.env' && !base.endsWith('.example') && !base.endsWith('.sample'))
  if (secretName) {
    const isEnv = base.includes('env')
    return {
      group: 'credential', role: isEnv ? 'env' : 'config', label: GROUP_LABELS.credential,
      reason: '文件名/扩展名属于密钥、口令或凭据敏感类别：单独标记核对权限与挂载方式，平台不在主流程明文展示其内容',
      confidence: 0.9, sensitive: true,
    }
  }

  if (/(^|\/)(docker-)?compose\.ya?ml$|(^|\/)compose\.ya?ml$/.test(rel)) {
    return { group: 'compose', role: 'compose', label: GROUP_LABELS.compose, reason: '文件名为标准 Compose 清单', confidence: 0.99, sensitive: false }
  }
  if (base.endsWith('.env.example') || base.endsWith('.env.sample')) {
    return { group: 'config', role: 'env', label: '环境变量模板', reason: '示例环境变量文件（非敏感值）', confidence: 0.95, sensitive: false }
  }
  if (base.endsWith('.deb') || base.endsWith('.rpm') || base.endsWith('.whl') || base.endsWith('.jar') || base.endsWith('.apk')) {
    return { group: 'package', role: 'package', label: GROUP_LABELS.package, reason: '软件包/依赖分发格式', confidence: 0.95, sensitive: false }
  }
  if (/\.(tar|tar\.gz|tgz|tar\.xz)$/.test(base)) {
    if (/(image|docker|oci|amd64|arm64)/.test(base) || /images?\//.test(rel)) {
      return { group: 'image', role: 'image', label: GROUP_LABELS.image, reason: '归档名称或目录表明为容器镜像归档', confidence: 0.88, sensitive: false }
    }
    return { group: 'package', role: 'package', label: GROUP_LABELS.package, reason: '离线软件/依赖压缩归档', confidence: 0.7, sensitive: false }
  }
  if (/\.(sh|bash|py)$/.test(base) || base.endsWith('.service') || /install|setup|start|entrypoint|migrate/.test(base) && !/\.(md|txt)$/.test(base)) {
    return { group: 'script', role: 'script', label: GROUP_LABELS.script, reason: '可执行脚本或服务单元文件', confidence: 0.9, sensitive: false }
  }
  if (/\.(md|markdown|txt|pdf|html)$/.test(base) || /readme|changelog|license|说明/.test(base)) {
    return { group: 'docs', role: 'docs', label: GROUP_LABELS.docs, reason: '文档/说明文件，通常不直接参与执行', confidence: 0.92, sensitive: false }
  }
  if (/\.(sql|csv|db|sqlite|dump)$/.test(base) || /(^|\/)data\//.test(rel)) {
    return { group: 'data', role: 'data', label: GROUP_LABELS.data, reason: '业务数据/初始化数据文件，默认备份或确认后再导入', confidence: 0.86, sensitive: false }
  }
  if (/\.(ya?ml|json|toml|ini|conf|cfg|xml|properties)$/.test(base)) {
    return { group: 'config', role: 'config', label: GROUP_LABELS.config, reason: '结构化配置文件', confidence: 0.85, sensitive: false }
  }
  if (!base.includes('.') || /\.(bin|elf)$/.test(base)) {
    return { group: 'other', role: 'binary', label: '二进制/可执行文件', reason: '无可识别扩展名或二进制后缀', confidence: 0.6, sensitive: false }
  }
  return { group: 'other', role: 'other', label: GROUP_LABELS.other, reason: '未命中强特征规则，请人工确认角色', confidence: 0.4, sensitive: false }
}

export function toPlannedFile(file: File, relativePath?: string): PlannedUploadFile {
  const rel = (relativePath || (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name).replace(/^\/+/, '')
  const recognition = recognizeFileRole(rel, file.name)
  return {
    id: `${rel}:${file.size}:${file.lastModified}`,
    name: file.name,
    relativePath: rel,
    logicalPath: rel,
    sizeBytes: file.size,
    file,
    role: recognition.role,
    group: recognition.group,
    reason: recognition.reason,
    sensitive: recognition.sensitive,
    kind: inferArtifactKind(file.name),
    selected: false,
    modifiedRole: false,
  }
}

export function groupPlannedFiles(files: PlannedUploadFile[]): Array<{ group: UiRoleGroup; label: string; items: PlannedUploadFile[] }> {
  const order: UiRoleGroup[] = ['compose', 'image', 'script', 'package', 'config', 'credential', 'data', 'docs', 'other']
  const map = new Map<UiRoleGroup, PlannedUploadFile[]>()
  for (const item of files) {
    const key = item.group
    if (!map.has(key)) map.set(key, [])
    map.get(key)!.push(item)
  }
  return order.filter(k => map.has(k)).map(k => ({ group: k, label: GROUP_LABELS[k], items: map.get(k)! }))
}

export function applyBatchRole(files: PlannedUploadFile[], ids: string[], role: BackendBundleRole): PlannedUploadFile[] {
  const set = new Set(ids)
  const group = groupForBackendRole(role)
  return files.map(item => {
    if (!set.has(item.id)) return item
    return {
      ...item, role, group, modifiedRole: true, sensitive: false,
    }
  })
}

export function groupForBackendRole(role: BackendBundleRole): UiRoleGroup {
  const map: Record<BackendBundleRole, UiRoleGroup> = {
    image: 'image', compose: 'compose', env: 'config', script: 'script', package: 'package',
    config: 'config', data: 'data', docs: 'docs', binary: 'other', other: 'other',
  }
  return map[role] || 'other'
}

/**
 * 拖放 DataTransferItemList 递归展开（目录结构保留 webkit 相对路径），失败时回退 dataTransfer.files。
 */
export async function collectDroppedFiles(dt: DataTransfer): Promise<Array<{ file: File; relativePath: string }>> {
  const entries: FileSystemEntry[] = []
  if (dt.items && dt.items.length) {
    for (let i = 0; i < dt.items.length; i += 1) {
      const item = dt.items[i]
      const entry = typeof item.webkitGetAsEntry === 'function' ? item.webkitGetAsEntry() : null
      if (entry) entries.push(entry)
    }
  }
  if (!entries.length) {
    return Array.from(dt.files || []).map(f => ({
      file: f, relativePath: (f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name,
    }))
  }

  async function walk(entry: FileSystemEntry, prefix: string): Promise<Array<{ file: File; relativePath: string }>> {
    if (entry.isFile) {
      const fileEntry = entry as FileSystemFileEntry
      const file = await new Promise<File>((resolve, reject) => fileEntry.file(resolve, reject))
      const cleanPrefix = prefix.replace(/^\/+|\/+$/g, '')
      const rel = cleanPrefix ? `${cleanPrefix}/${file.name}` : (file.name)
      return [{ file, relativePath: rel }]
    }
    if (entry.isDirectory) {
      const dirEntry = entry as FileSystemDirectoryEntry
      const dirName = (entry.name || '').replace(/^\/+|\/+$/g, '')
      const nextPrefix = prefix ? `${prefix}/${dirName}` : dirName
      const reader = dirEntry.createReader()
      const out: Array<{ file: File; relativePath: string }> = []
      // readEntries 每次最多返回一批（Chromium 通常 100 条），循环读到空数组
      for (;;) {
        const batch = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject))
        if (!batch.length) break
        for (const child of batch) out.push(...await walk(child, nextPrefix))
      }
      return out
    }
    return []
  }

  const results: Array<{ file: File; relativePath: string }> = []
  for (const entry of entries) results.push(...await walk(entry, ''))
  return results
}
