import { describe, expect, it } from 'vitest'
import { buildFailureViewModel, extractRequestId, formatDiagnosticCopyText } from './diagnostics'

describe('失败诊断信息与一键复制文本（B10/B15/G15/F27）', () => {
  it('复制文本包含 request_id、error_code、任务/尝试/阶段 ID', () => {
    const text = formatDiagnosticCopyText({
      taskId: 501, taskTitle: '客户A验证', attemptId: 702, attemptRevision: 3,
      stage: 'deploy', errorCode: 'STEP_EXIT_1', requestId: 'req-real-9f8e7d', failureClass: 'install',
      message: 'compose up exited with code 1',
    })
    const parsed = JSON.parse(text) as Record<string, unknown>
    expect(parsed.request_id).toBe('req-real-9f8e7d')
    expect(parsed.error_code).toBe('STEP_EXIT_1')
    expect(parsed.task_id).toBe(501)
    expect(parsed.attempt_id).toBe(702)
    expect(parsed.stage).toBe('deploy')
    expect(text).toContain('req-real-9f8e7d')
    expect(text).toContain('STEP_EXIT_1')
    expect(text).not.toContain('undefined')
  })

  it('从 state.failure / stage.error 提取真实 request_id，不伪造', () => {
    expect(extractRequestId({ error: { request_id: 'req-from-err' } })).toBe('req-from-err')
    expect(extractRequestId(null, {}, { request_id: 'req-fallback' })).toBe('req-fallback')

    const vm = buildFailureViewModel({
      state: {
        aggregate_state: 'FAILED',
        failure: { failure_class: 'health', error_code: 'CHECK_FAILED', stage: 'checks', message: '2 项检查失败', recoverable: true },
      },
      stages: [{ stage: 'checks', state: 'FAILED', error: { message: '2 项检查失败', error_code: 'CHECK_FAILED', request_id: 'req-stage-123' } }],
      failureEvent: { request_id: 'req-event-999', trace_id: 'trace-1' },
    })
    expect(vm.visible).toBe(true)
    expect(vm.failureClassLabel).toBe('自动检查未通过')
    expect(vm.errorCode).toBe('CHECK_FAILED')
    expect(vm.stageLabel).toBe('自动检查')
    expect(vm.requestId).toBe('req-stage-123')
  })

  it('无任何 request_id 时保持空字符串，不生成假 ID', () => {
    const vm = buildFailureViewModel({
      state: { aggregate_state: 'FAILED', failure: { failure_class: 'install', message: '安装失败' } },
      stages: [],
    })
    expect(vm.visible).toBe(true)
    expect(vm.requestId).toBe('')
  })
})
