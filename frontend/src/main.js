import { createApp } from 'vue'
import App from './App.vue'
import { router } from './app/router'
import { initTheme } from './app/theme'
import './styles/tokens.css'
import './style.css'
import './styles/motion.css'

initTheme()

const app = createApp(App)
app.use(router)
router.isReady().then(() => app.mount('#app'))
