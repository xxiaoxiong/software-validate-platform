/**
 * 验证任务统一入口：未确认草稿进入创建/编辑方案页，已确认任务进入验证工作区。
 * 验证工作台与验证任务列表共用，避免同一任务出现两套入口交互。
 */
export function validationTaskRoute(projectId, taskId, { draft = false } = {}) {
  if (draft) return { name: 'validation-new', params: { projectId }, query: { task: taskId } }
  return { name: 'validation-workspace', params: { projectId, taskId } }
}
