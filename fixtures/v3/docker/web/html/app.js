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

function showApp(me) {
  loginPanel.hidden = true
  appPanel.hidden = false
  logoutButton.hidden = false
  if (me.app) appTitle.textContent = me.app
  return loadRecords()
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

async function boot() {
  try {
    const me = await api('/api/me')
    await showApp(me)
  } catch {
    showLogin()
  }
}

boot()
