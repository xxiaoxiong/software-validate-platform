<script setup lang="ts">
import { ref } from 'vue'
import { ArrowRight, Boxes, ClipboardCheck, FlaskConical, Layers3, Server } from '@lucide/vue'

defineProps<{ loading: boolean; error: string; notice?: string }>()
const emit = defineEmits<{ login: [username: string, password: string] }>()
const username = ref('admin')
const password = ref('')
const visible = ref(false)

function submit() {
  emit('login', username.value.trim(), password.value)
}
</script>

<template>
  <div class="login-layout">
    <section class="login-context" aria-labelledby="product-title">
      <div class="login-brand"><span class="brand-mark"><Layers3 :size="20" aria-hidden="true" /></span> 验证工作台</div>
      <div class="login-intro">
        <h1 id="product-title">软件交付环境仿真<br />与兼容性验证</h1>
        <p>从环境采集到实机部署，在同一项目中查看兼容性结论和验证证据。</p>
        <ul class="login-flow">
          <li><Boxes :size="19" aria-hidden="true" /> 环境与制品</li>
          <li><FlaskConical :size="19" aria-hidden="true" /> 兼容性分析</li>
          <li><Server :size="19" aria-hidden="true" /> 沙箱与部署</li>
          <li><ClipboardCheck :size="19" aria-hidden="true" /> 验收与报告</li>
        </ul>
      </div>
    </section>
    <main class="login-main">
      <form class="login-form" @submit.prevent="submit">
        <header><h2>登录工作台</h2><p class="muted">使用平台账号访问已授权的项目。</p></header>
        <label for="login-username">用户名</label>
        <input id="login-username" v-model="username" autocomplete="username" placeholder="用户名" required maxlength="64" />
        <label for="login-password">密码</label>
        <div class="password-input">
          <input id="login-password" v-model="password" autocomplete="current-password" :type="visible ? 'text' : 'password'" placeholder="密码" required :aria-invalid="Boolean(error)" :aria-describedby="error ? 'login-error' : undefined" />
          <button type="button" class="text-button" :aria-pressed="visible" @click="visible = !visible">{{ visible ? '隐藏' : '显示' }}</button>
        </div>
        <p v-if="error" id="login-error" class="inline-error" role="alert">{{ error }}</p>
        <p v-else-if="notice" class="muted" role="status">{{ notice }}</p>
        <button class="primary sign-in" :disabled="loading">
          {{ loading ? '正在登录…' : '登录' }} <ArrowRight :size="17" aria-hidden="true" />
        </button>
      </form>
    </main>
  </div>
</template>
