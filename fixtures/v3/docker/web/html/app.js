const loginPanel = document.querySelector('#login-panel')
const appPanel = document.querySelector('#app-panel')
const loginForm = document.querySelector('#login-form')
const loginError = document.querySelector('#login-error')
const recordsList = document.querySelector('#records')
const recordForm = document.querySelector('#record-form')
const recordTitle = document.querySelector('#record-title')
const recordCount = document.querySelector('#record-count')
const logoutButton = document.querySelector('#logout')
const appTitle = document.querySelector('#app-title')

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: 'same-origin',
    headers: options.body ? { 'Content-Type': 'application/json' } : undefined,
    ...options,
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) {
    const failure = new Error(data.error || `HTTP ${response.status}`)
    failure.status = response.status
    throw failure
  }
  return data
}

function showLogin() {
  loginPanel.hidden = false
  appPanel.hidden = true
  logoutButton.hidden = true
}

async function loadRecords() {
  const data = await api('/api/records')
  recordsList.replaceChildren(...(data.records || []).map(record => {
    const item = document.createElement('li')
    item.dataset.id = record.id
    item.textContent = `${record.title} · ${record.created_by} · ${record.created_at}`
    return item
  }))
  recordCount.textContent = String((data.records || []).length)
}

async function loadDataset() {
  const info = document.querySelector('#dataset-info')
  info.textContent = '正在读取并校验交付资料库…'
  try {
    const data = await api('/api/dataset')
    const gib = (data.total_bytes / 1024 ** 3).toFixed(3)
    info.textContent = `${data.files} 个文件 · ${gib} GiB · SHA-256 ${data.sha256.slice(0, 16)}…`
    info.dataset.sha256 = data.sha256
    info.dataset.files = String(data.files)
  } catch (failure) {
    info.textContent = `资料库读取失败：${failure.message}`
  }
}

function showApp(me) {
  loginPanel.hidden = true
  appPanel.hidden = false
  logoutButton.hidden = false
  if (me.app) appTitle.textContent = me.app
  const dataset = loadDataset()
  return Promise.all([loadRecords(), dataset])
}

loginForm.addEventListener('submit', async event => {
  event.preventDefault()
  loginError.textContent = ''
  try {
    await api('/api/login', { method: 'POST', body: JSON.stringify({
      username: document.querySelector('#username').value.trim(),
      password: document.querySelector('#password').value,
    }) })
    await showApp(await api('/api/me'))
  } catch (failure) {
    loginError.textContent = failure.status === 401 ? '用户名或密码错误' : `登录失败：${failure.message}`
  }
})

recordForm.addEventListener('submit', async event => {
  event.preventDefault()
  try {
    await api('/api/records', { method: 'POST', body: JSON.stringify({ title: recordTitle.value.trim() }) })
    recordTitle.value = ''
    await loadRecords()
  } catch (failure) {
    if (failure.status === 401) showLogin()
    else alert(`登记失败：${failure.message}`)
  }
})

logoutButton.addEventListener('click', async () => {
  await api('/api/logout', { method: 'POST' })
  showLogin()
})

const attachmentInput = document.querySelector('#attachment-file')
const attachmentButton = document.querySelector('#upload-attachment')
const attachmentResult = document.querySelector('#attachment-result')
attachmentButton.addEventListener('click', async () => {
  const file = attachmentInput.files && attachmentInput.files[0]
  if (!file) {
    attachmentResult.textContent = '请先选择附件文件'
    return
  }
  attachmentResult.textContent = `正在上传 ${file.name}（${(file.size / 1024 ** 2).toFixed(1)} MiB）…`
  try {
    const response = await fetch('/api/attachments', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'X-Filename': encodeURIComponent(file.name) },
      body: file,
    })
    const data = await response.json()
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`)
    attachmentResult.replaceChildren()
    attachmentResult.append(`附件已保存 #${data.id} · ${(data.size_bytes / 1024 ** 2).toFixed(1)} MiB · SHA-256 ${data.sha256.slice(0, 16)}… `)
    const link = document.createElement('a')
    link.id = 'attachment-download'
    link.dataset.testid = 'attachment-download'
    link.href = `/api/attachments/${data.id}/download`
    link.textContent = '下载附件'
    attachmentResult.append(link)
  } catch (failure) {
    attachmentResult.textContent = `附件上传失败：${failure.message}`
  }
})

async function boot() {
  try {
    const me = await api('/api/me')
    await showApp(me)
  } catch {
    showLogin()
  }
}

boot()
