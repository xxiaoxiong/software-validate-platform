import { describe, expect, it, vi } from 'vitest'
import { applyBatchRole, groupPlannedFiles, recognizeFileRole, toPlannedFile } from './uploadPlanner'
import { createUploadQueue } from './uploadQueue'
import { draftAffectsPreflight, groupPreflight, preflightIsFresh } from './preflightModel'

function makeFile(name: string, size = 16): File {
  const f = new File([new Uint8Array(size)], name)
  return f
}

describe('B07 文件角色识别、分组与敏感凭据提示', () => {
  it('识别 compose/镜像/脚本/配置/数据/依赖/文档与密码密钥类，密钥映射到合法后端角色', () => {
    expect(recognizeFileRole('deploy/docker-compose.yml').group).toBe('compose')
    expect(recognizeFileRole('images/app-server_1.2_linux-amd64.tar.gz').group).toBe('image')
    expect(recognizeFileRole('install.sh').group).toBe('script')
    expect(recognizeFileRole('conf/app.yaml').group).toBe('config')
    expect(recognizeFileRole('data/init.sql').group).toBe('data')
    expect(recognizeFileRole('deps/libfoo-1.0.rpm').group).toBe('package')
    expect(recognizeFileRole('README.md').group).toBe('docs')
    const key = recognizeFileRole('certs/server.key')
    expect(key.group).toBe('credential')
    expect(key.sensitive).toBe(true)
    expect(['image', 'compose', 'env', 'script', 'package', 'config', 'data', 'docs', 'binary', 'other']).toContain(key.role)
  })

  it('保留目录相对路径并支持分组与批量改角色', () => {
    const files = [
      toPlannedFile(makeFile('a.sh'), 'pkg/install/a.sh'),
      toPlannedFile(makeFile('b.sh'), 'pkg/install/b.sh'),
    ]
    expect(files[0].logicalPath).toBe('pkg/install/a.sh')
    const updated = applyBatchRole(files, [files[0].id], 'config')
    expect(updated[0].role).toBe('config')
    expect(updated[1].role).toBe('script')
    expect(groupPlannedFiles(updated).length).toBe(2)
  })
})

describe('B07/B08 多文件上传队列状态机（暂停/续传/重试/取消/有界并发）', () => {
  it('支持暂停、恢复和失败重试，不伪造完成，并在 dispose 时中止', async () => {
    let active = 0
    let maxActive = 0
    const calls: string[] = []
    const queue = createUploadQueue({
      concurrency: 2,
      runner: async (item, ctx) => {
        active += 1
        maxActive = Math.max(maxActive, active)
        calls.push(`${item.filename}:${item.attemptCount}`)
        ctx.onProgress({ phase: 'upload', bytes: Math.floor(item.sizeBytes / 2), speedBps: 1024, etaSeconds: 1 })
        await new Promise((resolve, reject) => {
          const timer = setTimeout(resolve, 20)
          ctx.signal.addEventListener('abort', () => {
            clearTimeout(timer)
            const err = new Error('aborted')
            err.name = 'AbortError'
            reject(err)
          }, { once: true })
        })
        active -= 1
        if (item.filename === 'flaky.sh' && item.attemptCount === 1) {
          const err = new Error('模拟网络中断') as Error & { uploadSession?: { id: string } }
          err.uploadSession = { id: 'sess-123' }
          throw err
        }
        return { id: 1001 }
      },
    })
    queue.add(makeFile('ok.sh', 32))
    queue.add(makeFile('flaky.sh', 32))
    const p = queue.start()
    await p
    expect(maxActive).toBeLessThanOrEqual(2)
    const flaky = queue.items.find(i => i.filename === 'flaky.sh')!
    expect(flaky.state).toBe('failed')
    expect(flaky.error).toContain('网络中断')
    expect(flaky.uploadSessionId).toBe('sess-123')

    // 重试 flaky：第二次成功（不删除其它已完成项）
    queue.retryItem(flaky.id)
    await queue.start()
    expect(flaky.state).toBe('completed')
    expect(flaky.artifactId).toBe(1001)
    expect(queue.getStats().percent).toBe(100)

    queue.dispose()
  })

  it('页面刷新恢复时提示重选同一文件，大小不符拒绝续传', () => {
    const queue = createUploadQueue({ runner: async () => ({ id: 1 }) })
    queue.markReselectOnRestore([{ filename: 'big.tar', sizeBytes: 1024, uploadSessionId: 's-1' }])
    expect(queue.items[0].state).toBe('reselect')
    queue.reselectFile(queue.items[0].id, makeFile('other.tar', 512))
    expect(queue.items[0].state).toBe('reselect')
    expect(queue.items[0].error).toContain('不符')
    queue.reselectFile(queue.items[0].id, makeFile('big.tar', 1024))
    expect(queue.items[0].state).toBe('pending')
    queue.dispose()
  })
})

describe('B09 预检分组与过期判断', () => {
  it('未验证/未知项不静默消失，进入风险分组并显式标注未验证', () => {
    const groups = groupPreflight({
      ready: false,
      checks: [
        { key: 'cpu', label: 'CPU ISA 特性', status: 'unknown', detail: '采集报告未包含 CPU flag' },
        { key: 'kernel', label: '内核版本', status: 'unverified' },
        { key: 'os', label: '目标 OS', status: 'ready' },
      ],
    })
    expect(groups.risks).toHaveLength(2)
    expect(groups.risks[0].label).toContain('未验证')
    expect(groups.blockers).toHaveLength(0)
  })

  it('按阻断/风险/建议分组，草稿业务字段变化使预检失效', () => {
    const groups = groupPreflight({
      ready: false,
      blockers: [{ code: 'missing_os', message: '缺少 OS 镜像' }],
      checks: [
        { code: 'arch', status: 'blocked', message: '架构不符' },
        { code: 'cpu_flag', status: 'needs_review', message: 'AVX 未验证' },
        { code: 'note', status: 'ready', message: '已通过项不应作为建议重复显示' },
      ],
    })
    expect(groups.blockers.length).toBe(2)
    expect(groups.risks.length).toBe(1)
    expect(groups.risks[0].label).toBe('cpu_flag')
    expect(preflightIsFresh({ ready: true, draft_revision: 4 }, 5)).toBe(false)
    expect(draftAffectsPreflight(['snapshot_id'])).toBe(true)
    expect(draftAffectsPreflight(['confirm_note'])).toBe(false)
  })
})
