<script setup>
import { nextTick, onBeforeUnmount, ref } from 'vue'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import { Expand, TerminalSquare, X } from '@lucide/vue'
import '@xterm/xterm/css/xterm.css'
import { api } from '../../api'
import StatePanel from '../ui/StatePanel.vue'

const props = defineProps({ projectId: Number, sandboxId: Number, enabled: Boolean })
const host = ref(null)
const workspace = ref(null)
const state = ref('closed')
const error = ref('')
let terminal
let socket
let observer
let sessionId
let requestId = 0
const utf8 = new TextEncoder()

function releaseUi() {
  observer?.disconnect()
  observer = null
  if (socket) {
    socket.onclose = null
    socket.close()
    socket = null
  }
  terminal?.dispose()
  terminal = null
}

function close() {
  requestId++
  releaseUi()
  const id = sessionId
  sessionId = undefined
  if (id) api.closeTerminal(props.projectId, id).catch(() => {})
  state.value = 'closed'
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
      theme: { background: '#142035', foreground: '#e4edf9', cursor: '#e4edf9', selectionBackground: '#335486' },
    })
    const fit = new FitAddon()
    terminal.loadAddon(fit)
    terminal.open(host.value)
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
    function resize() {
      if (!terminal || !host.value?.clientWidth) return
      fit.fit()
      if (connection.readyState === WebSocket.OPEN) {
        const cols = Math.min(500, Math.max(2, terminal.cols))
        const rows = Math.min(250, Math.max(2, terminal.rows))
        connection.send(JSON.stringify({ type: 'resize', cols, rows }))
      }
    }
    terminal.onData(send)
    connection.onopen = () => {
      if (current !== requestId) return
      state.value = 'open'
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
      terminal?.write('\r\n[连接已关闭，可重新连接]\r\n')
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
    if (document.fullscreenElement) await document.exitFullscreen()
    else await workspace.value.requestFullscreen()
  } catch {
    error.value = '浏览器未授予全屏权限。'
  }
}

onBeforeUnmount(close)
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
      <button v-if="state === 'open'" type="button" @click="toggleFullscreen"><Expand :size="15" />全屏</button>
    </div>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <div v-if="state !== 'closed'" ref="host" class="xterm-host" aria-label="交互式 Guest 终端"></div>
    <StatePanel v-else title="等待连接" :detail="enabled ? '连接后可交互执行 Guest 命令。' : '需具备研发权限且沙箱处于运行状态。'" />
  </section>
</template>
