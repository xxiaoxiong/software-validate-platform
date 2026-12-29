<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import { Clipboard, Copy, Expand, Minimize, TerminalSquare, X } from '@lucide/vue'
import '@xterm/xterm/css/xterm.css'
import { api } from '../../api'
import StatePanel from '../ui/StatePanel.vue'

const props = defineProps({ projectId: Number, sandboxId: Number, enabled: Boolean })
const host = ref(null)
const workspace = ref(null)
const state = ref('closed')
const error = ref('')
const notice = ref('')
const selected = ref(false)
const fullscreen = ref(false)
const clipboardAvailable = Boolean(navigator.clipboard)
let terminal
let socket
let observer
let resizeRaf = null
let lastSentCols = null
let lastSentRows = null
let lastFitWidth = 0
let lastFitHeight = 0
let sessionId

function terminalTheme() {
  const styles = typeof window !== 'undefined' && window.getComputedStyle ? window.getComputedStyle(document.documentElement) : null
  const readVar = (name, fallback) => (styles?.getPropertyValue(name) || '').trim() || fallback
  return {
    background: readVar('--code-bg', '#142035'),
    foreground: readVar('--code-text', '#e4edf9'),
    cursor: readVar('--code-text', '#e4edf9'),
    selectionBackground: readVar('--terminal-selection', '#335486'),
  }
}
let requestId = 0
const utf8 = new TextEncoder()

function releaseUi() {
  observer?.disconnect()
  observer = null
  if (resizeRaf !== null) {
    cancelAnimationFrame(resizeRaf)
    resizeRaf = null
  }
  lastSentCols = null
  lastSentRows = null
  lastFitWidth = 0
  lastFitHeight = 0
  if (socket) {
    socket.onclose = null
    socket.close()
    socket = null
  }
  terminal?.dispose()
  terminal = null
  selected.value = false
}

function close() {
  requestId++
  releaseUi()
  if (workspace.value && document.fullscreenElement === workspace.value) document.exitFullscreen().catch(() => {})
  const id = sessionId
  sessionId = undefined
  if (id) api.closeTerminal(props.projectId, id).catch(() => {})
  state.value = 'closed'
  notice.value = ''
}

async function open() {
  if (!props.enabled || state.value === 'connecting' || state.value === 'open') return
  close()
  const current = ++requestId
  state.value = 'connecting'
  error.value = ''
  try {
    const session = await api.terminal(props.projectId, props.sandboxId)
    if (current !== requestId) {
      await api.closeTerminal(props.projectId, session.id)
      return
    }
    sessionId = session.id
    await nextTick()
    if (current !== requestId || !host.value) return
    terminal = new Terminal({
      cursorBlink: true, scrollback: 3000, fontSize: 14, fontFamily: 'Consolas, monospace',
      theme: terminalTheme(),
    })
    const fit = new FitAddon()
    terminal.loadAddon(fit)
    terminal.open(host.value)
    terminal.onSelectionChange(() => { selected.value = Boolean(terminal?.hasSelection()) })
    const wsScheme = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const url = wsScheme + '//' + location.host + '/api/v1/ws/terminal/' + encodeURIComponent(session.id)
    const connection = new WebSocket(url, [session.protocol, 'ticket.' + session.ticket])
    socket = connection
    connection.binaryType = 'arraybuffer'
    const send = input => {
      if (connection.readyState !== WebSocket.OPEN) return
      const bytes = utf8.encode(input)
      for (let offset = 0; offset < bytes.length; offset += 16000) {
        if (connection.bufferedAmount > 524288) {
          terminal.write('\r\n[输入队列已满，请稍后重试]\r\n')
          return
        }
        connection.send(bytes.subarray(offset, offset + 16000))
      }
    }
    function doResize() {
      resizeRaf = null
      if (!terminal || !host.value?.clientWidth || current !== requestId) return
      const w = host.value.clientWidth
      const h = host.value.clientHeight
      // 宿主像素尺寸未变化时不重复 fit.fit()（避免高成本布局重测）
      if (w !== lastFitWidth || h !== lastFitHeight) {
        lastFitWidth = w
        lastFitHeight = h
        fit.fit()
      }
      if (connection.readyState === WebSocket.OPEN) {
        const cols = Math.min(500, Math.max(2, terminal.cols))
        const rows = Math.min(250, Math.max(2, terminal.rows))
        // 仅当行列数真正变化时才向 Guest 发送 resize，杜绝 resize 风暴
        if (cols !== lastSentCols || rows !== lastSentRows) {
          lastSentCols = cols
          lastSentRows = rows
          connection.send(JSON.stringify({ type: 'resize', cols, rows }))
        }
      }
    }
    function resize() {
      if (resizeRaf !== null) return
      if (typeof requestAnimationFrame === 'function') resizeRaf = requestAnimationFrame(doResize)
      else doResize()
    }
    terminal.onData(send)
    connection.onopen = () => {
      if (current !== requestId) return
      state.value = 'open'
      lastSentCols = null
      lastSentRows = null
      resize()
      terminal.focus()
    }
    connection.onmessage = ({ data }) => {
      if (current !== requestId || !terminal) return
      terminal.write(typeof data === 'string' ? data : new Uint8Array(data))
    }
    connection.onclose = () => {
      if (current !== requestId) return
      if (state.value === 'connecting') error.value = '无法连接 Guest 终端，请检查沙箱状态和权限。'
      state.value = 'disconnected'
      terminal?.write('\r\n[连接已关闭，重新连接会建立新的会话]\r\n')
      observer?.disconnect()
    }
    observer = new ResizeObserver(resize)
    observer.observe(host.value)
  } catch (failure) {
    if (current !== requestId) return
    close()
    error.value = failure.message
  }
}

async function toggleFullscreen() {
  try {
    error.value = ''
    if (document.fullscreenElement === workspace.value) await document.exitFullscreen()
    else await workspace.value.requestFullscreen()
    terminal?.focus()
  } catch {
    error.value = '浏览器未授予全屏权限。'
  }
}

function updateFullscreen() {
  fullscreen.value = Boolean(workspace.value && document.fullscreenElement === workspace.value)
}

async function copySelection() {
  const value = terminal?.getSelection()
  if (!value) return
  error.value = ''
  try {
    await navigator.clipboard.writeText(value)
    notice.value = '已复制选区。'
  } catch {
    error.value = '浏览器未授予剪贴板写入权限。'
  }
}

async function pasteFromClipboard() {
  const active = terminal
  if (!active || state.value !== 'open') return
  error.value = ''
  notice.value = ''
  try {
    const text = await navigator.clipboard.readText()
    if (terminal !== active || state.value !== 'open') return
    active.focus()
    active.paste(text)
  } catch {
    error.value = '浏览器未授予剪贴板读取权限。'
  }
}

watch(() => props.enabled, enabled => { if (!enabled) close() })
onMounted(() => document.addEventListener('fullscreenchange', updateFullscreen))
onBeforeUnmount(() => {
  document.removeEventListener('fullscreenchange', updateFullscreen)
  close()
})
</script>

<template>
  <section ref="workspace" class="guest-terminal">
    <div class="toolbar">
      <TerminalSquare :size="18" aria-hidden="true" />
      <strong>Guest 终端</strong>
      <span class="muted" role="status">{{ { closed: '未连接', connecting: '连接中', open: '已连接', disconnected: '已断开' }[state] }}</span>
      <button v-if="state !== 'open' && state !== 'connecting'" type="button" :disabled="!enabled" @click="open">
        {{ state === 'disconnected' ? '重新连接' : '连接终端' }}
      </button>
      <button v-else type="button" @click="close"><X :size="15" />关闭会话</button>
      <button v-if="state === 'open' || state === 'disconnected'" type="button"
        :disabled="!selected || !clipboardAvailable" @click="copySelection"><Copy :size="15" />复制选区</button>
      <button v-if="state === 'open'" type="button" :disabled="!clipboardAvailable" @click="pasteFromClipboard"><Clipboard :size="15" />粘贴</button>
      <button v-if="state === 'open' || fullscreen" type="button" @click="toggleFullscreen">
        <component :is="fullscreen ? Minimize : Expand" :size="15" />{{ fullscreen ? '退出全屏' : '全屏' }}
      </button>
    </div>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="terminal-notice muted" role="status">{{ notice }}</p>
    <div v-if="state !== 'closed'" ref="host" class="xterm-host" aria-label="交互式 Guest 终端"></div>
    <StatePanel v-else title="等待连接" :detail="enabled ? '连接后可交互执行 Guest 命令。' : '需具备研发权限且沙箱处于运行状态。'" />
  </section>
</template>
