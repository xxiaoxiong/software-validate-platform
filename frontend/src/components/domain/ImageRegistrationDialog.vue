<script setup>
import { computed, ref } from 'vue'
import { api } from '../../api'

const props = defineProps({ projectId: { type: Number, required: true } })
const emit = defineEmits(['created'])
const arches = ['x86_64', 'aarch64', 'loongarch64', 'sw64', 'mips64', 'ppc64le', 's390x']
const blankImage = () => ({ name: '', arch: 'x86_64', os_version: '', source: '', license: '', sha256: '', path: '', backend: 'kvm' })
const form = ref(blankImage())
const dialog = ref(null)
const busy = ref(false)
const error = ref('')
const supportedArches = computed(() => form.value.backend === 'tcg' ? ['aarch64'] : arches)

function open() {
  error.value = ''
  dialog.value.showModal()
}

function selectBackend() {
  if (form.value.backend === 'tcg') form.value.arch = 'aarch64'
}

function keepDialogFocus(event) {
  if (event.key !== 'Tab') return
  const controls = [...dialog.value.querySelectorAll('input:enabled, select:enabled, button:enabled')]
  const current = document.activeElement
  if (event.shiftKey && current === controls[0]) {
    event.preventDefault()
    controls.at(-1)?.focus()
  } else if (!event.shiftKey && current === controls.at(-1)) {
    event.preventDefault()
    controls[0]?.focus()
  }
}

async function register() {
  if (busy.value) return
  error.value = ''
  busy.value = true
  try {
    const created = await api.createImage(props.projectId, {
      ...form.value, sha256: form.value.sha256.toLowerCase(), boot_mode: form.value.arch === 'aarch64' ? 'uefi' : 'bios',
    })
    form.value = blankImage()
    dialog.value.close()
    emit('created', created)
  } catch (failure) {
    error.value = failure.message
  } finally {
    busy.value = false
  }
}

defineExpose({ open })
</script>

<template>
  <dialog ref="dialog" class="confirm-dialog image-registration" aria-labelledby="register-image-title"
    @cancel="busy && $event.preventDefault()" @keydown="keepDialogFocus">
    <form class="dialog-form" @submit.prevent="register">
      <h2 id="register-image-title">登记镜像</h2>
      <p class="muted">从执行节点的镜像目录登记 QCOW2 文件。来源、许可和摘要齐全后可运行实测。</p>
      <div class="image-fields">
        <div class="image-field wide"><label for="registered-image-name">镜像名称</label><input id="registered-image-name" v-model.trim="form.name" required maxlength="160" autofocus /></div>
        <div class="image-field"><label for="registered-image-backend">执行后端</label>
          <select id="registered-image-backend" v-model="form.backend" @change="selectBackend">
            <option value="kvm">KVM</option><option value="tcg">TCG（隔离诊断）</option>
          </select>
        </div>
        <div class="image-field"><label for="registered-image-arch">目标架构</label>
          <select id="registered-image-arch" v-model="form.arch"><option v-for="arch in supportedArches" :key="arch" :value="arch">{{ arch }}</option></select>
        </div>
        <div class="image-field"><label for="registered-image-path">节点镜像文件名</label>
          <input id="registered-image-path" v-model.trim="form.path" required maxlength="128" pattern="[A-Za-z0-9][A-Za-z0-9._\-]{0,127}"
            aria-describedby="image-file-help" placeholder="jammy-server-cloudimg-amd64.img" />
          <small id="image-file-help">只填写文件名，路径由执行节点配置。</small>
        </div>
        <div class="image-field"><label for="registered-image-release">系统版本</label><input id="registered-image-release" v-model.trim="form.os_version" placeholder="22.04.5" /></div>
        <div class="image-field"><label for="registered-image-source">镜像来源</label><input id="registered-image-source" v-model.trim="form.source" placeholder="发行方镜像地址" /></div>
        <div class="image-field"><label for="registered-image-license">镜像许可</label><input id="registered-image-license" v-model.trim="form.license" placeholder="Ubuntu Cloud Image" /></div>
        <div class="image-field wide"><label for="registered-image-sha">镜像 SHA-256</label>
          <input id="registered-image-sha" v-model.trim="form.sha256" class="mono" pattern="[a-fA-F0-9]{64}" maxlength="64"
            spellcheck="false" autocomplete="off" aria-describedby="image-sha-help" />
          <small id="image-sha-help">填写已按发行方校验的摘要，共 64 个十六进制字符。</small>
        </div>
      </div>
      <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
      <div class="dialog-actions">
        <button type="button" :disabled="busy" @click="dialog.close()">取消</button>
        <button class="primary" type="submit" :disabled="busy">{{ busy ? '正在登记…' : '提交登记' }}</button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
.image-registration { width: min(37rem, calc(100% - 2rem)); }
.image-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-3); }
.image-field { display: flex; flex-direction: column; gap: var(--space-1); min-width: 0; }
.image-fields .wide { grid-column: 1 / -1; }
.image-fields small { color: var(--muted); font-weight: normal; }
.image-fields .mono { font-family: var(--font-code); }
@media (max-width: 560px) { .image-fields { grid-template-columns: minmax(0, 1fr); } }
</style>
