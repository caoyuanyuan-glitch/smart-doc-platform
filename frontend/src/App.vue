<template>
  <el-config-provider :locale="zhCn">
    <div class="app-container">
    <router-view v-if="$route.path === '/login'" />
    <template v-else>
      <header class="header" :class="{ collapsed: isCollapsed }">
        <div class="header-left">
          <span class="logo">智能技术文档平台</span>
        </div>
        <div class="header-right">
          <NotificationCenter v-if="userStore.isLoggedIn" />
          <el-popover
            placement="bottom-end"
            trigger="click"
            width="360"
            popper-class="ai-status-popover"
          >
            <template #reference>
              <button class="ai-status-chip" :class="aiStatusClass" type="button" @click="fetchAIStatus">
                <span class="ai-status-dot"></span>
                <span>{{ aiStatusLabel }}</span>
              </button>
            </template>
            <div class="ai-status-panel">
              <div class="ai-status-title-row">
                <div>
                  <div class="ai-status-title">AI 调用状态</div>
                  <div class="ai-status-subtitle">{{ aiStatusSubtitle }}</div>
                </div>
                <el-button size="small" :loading="aiStatusLoading" @click="fetchAIStatus">刷新</el-button>
              </div>
              <div v-if="aiStatusError" class="ai-status-error">{{ aiStatusError }}</div>
              <div v-else class="ai-provider-list">
                <div v-for="provider in providerRows" :key="provider.name" class="ai-provider-row">
                  <span class="provider-name">{{ provider.label }}</span>
                  <span class="provider-state" :class="provider.stateClass">{{ provider.text }}</span>
                  <span class="provider-meta">{{ provider.meta }}</span>
                </div>
              </div>
              <div v-if="!aiStatusError" class="ai-visual-section">
                <div class="ai-visual-title">视觉模型（PDF 复核{{ aiStatus?.visual_verify_enabled === false ? ' 已关闭' : ` 开启·上限${aiStatus?.visual_verify_limit ?? 6}条` }}）</div>
                <div v-if="visualRows.length" class="ai-provider-list">
                  <div v-for="provider in visualRows" :key="'v-' + provider.name" class="ai-provider-row">
                    <span class="provider-name">{{ provider.label }}</span>
                    <span class="provider-state" :class="provider.stateClass">{{ provider.text }}</span>
                    <span class="provider-meta">{{ provider.meta }}</span>
                  </div>
                </div>
                <div v-else class="ai-visual-empty">未配置任何视觉 provider，PDF 视觉复核将跳过</div>
              </div>
            </div>
          </el-popover>
          <el-popover
            placement="bottom-end"
            trigger="click"
            width="560"
            popper-class="ai-usage-popover"
          >
            <template #reference>
              <button class="ai-token-chip" type="button" @click="fetchAIUsage">
                <span>Token</span>
                <strong>{{ aiUsageTotalLabel }}</strong>
              </button>
            </template>
            <div class="ai-usage-panel">
              <div class="ai-status-title-row">
                <div>
                  <div class="ai-status-title">Token 实时消耗</div>
                  <div class="ai-status-subtitle">最近 {{ aiUsage?.limit || 50 }} 次本地 AI 调用统计，供平台排障参考</div>
                </div>
                <el-button size="small" :loading="aiUsageLoading" @click="fetchAIUsage">刷新</el-button>
              </div>
              <div v-if="aiUsageError" class="ai-status-error">{{ aiUsageError }}</div>
              <template v-else>
                <div class="ai-usage-summary-grid">
                  <div class="ai-usage-card">
                    <div class="ai-usage-card-label">总 Token</div>
                    <div class="ai-usage-card-value">{{ formatNumber(aiUsageTotals.total_tokens) }}</div>
                  </div>
                  <div class="ai-usage-card">
                    <div class="ai-usage-card-label">Prompt</div>
                    <div class="ai-usage-card-value">{{ formatNumber(aiUsageTotals.prompt_tokens) }}</div>
                  </div>
                  <div class="ai-usage-card">
                    <div class="ai-usage-card-label">Completion</div>
                    <div class="ai-usage-card-value">{{ formatNumber(aiUsageTotals.completion_tokens) }}</div>
                  </div>
                  <div class="ai-usage-card">
                    <div class="ai-usage-card-label">调用次数</div>
                    <div class="ai-usage-card-value">{{ formatNumber(aiUsageTotals.calls) }}</div>
                  </div>
                </div>
                <div class="ai-usage-section">
                  <div class="ai-usage-section-title">按请求类型</div>
                  <div v-if="!aiUsageByRequest.length" class="ai-usage-empty">暂无 token 记录</div>
                  <div v-else class="ai-usage-table">
                    <div v-for="item in aiUsageByRequest" :key="item.request_label" class="ai-usage-row">
                      <span class="ai-usage-name">{{ item.request_label }}</span>
                      <span class="ai-usage-meta">{{ formatNumber(item.total_tokens) }} token · {{ item.calls }} 次</span>
                    </div>
                  </div>
                </div>
                <div class="ai-usage-section">
                  <div class="ai-usage-section-title">按 Provider</div>
                  <div v-if="!aiUsageByProvider.length" class="ai-usage-empty">暂无 provider 消耗</div>
                  <div v-else class="ai-usage-table">
                    <div v-for="item in aiUsageByProvider" :key="item.provider" class="ai-usage-row">
                      <span class="ai-usage-name">{{ providerLabels[item.provider] || item.provider }}</span>
                      <span class="ai-usage-meta">{{ formatNumber(item.total_tokens) }} token · {{ item.calls }} 次</span>
                    </div>
                  </div>
                </div>
                <div class="ai-usage-section">
                  <div class="ai-usage-section-title">最近事件</div>
                  <div v-if="!aiUsageEvents.length" class="ai-usage-empty">暂无最近事件</div>
                  <div v-else class="ai-usage-events">
                    <div v-for="(event, index) in aiUsageEvents" :key="`${event.timestamp}-${index}`" class="ai-usage-event-row">
                      <div class="ai-usage-event-main">
                        <span class="ai-usage-name">{{ event.request_label }}</span>
                        <span class="ai-usage-event-provider">{{ providerLabels[event.provider] || event.provider }}</span>
                      </div>
                      <div class="ai-usage-event-meta">
                        <span>{{ formatNumber(event.total_tokens) }} token</span>
                        <span v-if="event.review_id">review {{ event.review_id }}</span>
                        <span v-if="event.elapsed_ms">{{ event.elapsed_ms }}ms</span>
                        <span>{{ formatTimestamp(event.timestamp) }}</span>
                      </div>
                    </div>
                  </div>
                </div>
              </template>
            </div>
          </el-popover>
          <span class="user-badge" v-if="userStore.isLoggedIn">{{ userStore.user?.username }} ({{ userStore.roleLabel }})</span>
          <el-button text @click="handleLogout" class="logout-btn">退出</el-button>
        </div>
      </header>

      <aside class="sidebar" :class="{ collapsed: isCollapsed }">
        <div class="collapse-btn" @click="toggleCollapse" v-if="!isCollapsed">
          <el-icon><Fold /></el-icon>
        </div>
        <div class="collapse-btn" @click="toggleCollapse" v-else>
          <el-icon><Expand /></el-icon>
        </div>

        <div class="sidebar-content" :class="{ collapsed: isCollapsed }">
          <el-menu
            :default-active="activeMenu"
            class="sidebar-menu"
            mode="vertical"
            :collapse="isCollapsed"
            :collapse-transition="false"
            @select="handleMenuSelect"
          >
            <el-menu-item index="/">
              <el-icon><House /></el-icon>
              <template #title>首页</template>
            </el-menu-item>

            <el-sub-menu v-if="SHOW_COMPETITOR_MODULE" index="competitor-sub">
              <template #title>
                <el-icon><DataAnalysis /></el-icon>
                <span>竞品分析</span>
              </template>
              <el-menu-item index="/competitor">上传分析</el-menu-item>
              <el-menu-item index="/competitor/tasks">历史任务</el-menu-item>
              <el-menu-item index="/competitor/compare">对比分析</el-menu-item>
            </el-sub-menu>

            <el-sub-menu index="polish-sub">
              <template #title>
                <el-icon><MagicStick /></el-icon>
                <span>智能润色</span>
              </template>
              <el-menu-item index="/polish/stats">统计面板</el-menu-item>
              <el-menu-item index="/polish">文本润色</el-menu-item>
              <el-menu-item index="/polish/document">文档润色</el-menu-item>
              <el-menu-item v-if="userStore.isAdmin" index="/tools/polish-rules">润色规则</el-menu-item>
              <el-menu-item v-if="userStore.isAdmin" index="/polish/candidates">AI 诊断候补</el-menu-item>
              <el-menu-item index="/polish/history">已润色文档</el-menu-item>
            </el-sub-menu>

            <el-sub-menu index="generate-sub">
              <template #title>
                <el-icon><DocumentAdd /></el-icon>
                <span>内容生成</span>
              </template>
              <el-menu-item index="/generate/image-descriptions">图片描述生成</el-menu-item>
              <el-menu-item index="/generate/paragraph">智能续写</el-menu-item>
            </el-sub-menu>

            <el-sub-menu index="compare-sub">
              <template #title>
                <el-icon><Files /></el-icon>
                <span>文档对比</span>
              </template>
              <el-menu-item index="/compare">对比上传</el-menu-item>
              <el-menu-item index="/compare/params">参数对比</el-menu-item>
              <el-menu-item index="/compare/tasks">历史任务</el-menu-item>
            </el-sub-menu>

            <el-sub-menu index="convert-sub">
              <template #title>
                <el-icon><Refresh /></el-icon>
                <span>格式转换</span>
              </template>
              <el-menu-item index="/convert">格式转换</el-menu-item>
              <el-menu-item index="/convert/history">转换历史</el-menu-item>
            </el-sub-menu>

            <el-sub-menu index="review-sub">
              <template #title>
                <el-icon><DocumentChecked /></el-icon>
                <span>文档审核</span>
              </template>
              <el-menu-item index="/review/dashboard">统计看板</el-menu-item>
              <el-menu-item index="/review">开始审核</el-menu-item>
              <el-menu-item index="/review/tasks">历史审核任务</el-menu-item>
              <el-menu-item v-if="userStore.isAdmin" index="/review/rules">规则管理</el-menu-item>
              <el-menu-item v-if="userStore.isAdmin" index="/review/false-positive-memory">误报记忆库</el-menu-item>
              <el-sub-menu index="spell-check-sub">
                <template #title>拼写检查</template>
                <el-menu-item index="/review/spell-check">开始检查</el-menu-item>
                <el-menu-item index="/review/spell-check/history">检查历史</el-menu-item>
                <el-menu-item index="/review/spell-check/whitelist">白名单管理</el-menu-item>
              </el-sub-menu>
            </el-sub-menu>

            <el-sub-menu index="qa-sub">
              <template #title>
                <el-icon><ChatDotRound /></el-icon>
                <span>智能问答</span>
              </template>
              <el-menu-item v-if="userStore.isAdmin" index="/qa/dashboard">统计面板</el-menu-item>
              <el-menu-item index="/qa">知识库问答</el-menu-item>
              <el-menu-item index="/qa/manual">说明书问答</el-menu-item>
              <el-menu-item v-if="userStore.isAdmin" index="/qa/feedback">
                <span class="menu-item-with-badge">
                  问题反馈
                  <el-badge :value="unreadFeedbackCount" :hidden="!unreadFeedbackCount" class="feedback-menu-badge" />
                </span>
              </el-menu-item>
              <el-sub-menu v-if="userStore.isAdmin" index="qa-history-sub" class="qa-history-sub">
                <template #title><span>历史记录</span></template>
                <el-menu-item index="/qa/history/general">知识库问答历史</el-menu-item>
                <el-menu-item index="/qa/history/doc">说明书问答历史</el-menu-item>
              </el-sub-menu>
            </el-sub-menu>

            <el-sub-menu index="translate-sub">
              <template #title>
                <el-icon><Switch /></el-icon>
                <span>AI翻译</span>
              </template>
              <el-menu-item index="/translate/stats">统计面板</el-menu-item>
              <el-menu-item index="/translate">文本翻译</el-menu-item>
              <el-menu-item index="/translate/docs">文档翻译</el-menu-item>
              <el-menu-item index="/translate/history">已翻译文档</el-menu-item>
            </el-sub-menu>

            <el-sub-menu index="knowledge-sub">
              <template #title>
                <el-icon><FolderOpened /></el-icon>
                <span>知识库管理</span>
              </template>
              <el-menu-item index="/knowledge">知识库</el-menu-item>
              <el-menu-item v-if="userStore.isAdmin" index="/knowledge/stats">调用统计</el-menu-item>
            </el-sub-menu>

            <el-menu-item v-if="userStore.isAdmin" index="/users">
              <el-icon><User /></el-icon>
              <template #title>用户管理</template>
            </el-menu-item>
          </el-menu>
        </div>
      </aside>

      <main class="main-content" :class="{ collapsed: isCollapsed }">
        <router-view v-slot="{ Component }">
          <keep-alive :include="['Compare', 'CompareParams', 'QA', 'QAHistory', 'QADoc', 'PolishHistory', 'SpellCheckHistory', 'Review', 'Polish']">
            <component :is="Component" />
          </keep-alive>
        </router-view>
      </main>

      <AgentDock />
    </template>
    </div>
  </el-config-provider>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted, provide } from 'vue'
import { useRouter } from 'vue-router'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { useUserStore } from '@/store/user'
import { qaAPI, systemAPI } from '@/api'
import AgentDock from '@/components/AgentDock.vue'
import NotificationCenter from '@/components/NotificationCenter.vue'
import { SHOW_COMPETITOR_MODULE } from '@/constants/features'
import {
  House, DocumentChecked, MagicStick, ChatDotRound, DocumentAdd,
  Files, DataAnalysis, Refresh, CollectionTag, Fold, Expand, Switch, User, FolderOpened,
  Edit, Setting
} from '@element-plus/icons-vue'

const router = useRouter()
const userStore = useUserStore()
const isCollapsed = ref(false)
const unreadFeedbackCount = ref(0)
const aiStatus = ref(null)
const aiStatusLoading = ref(false)
const aiStatusError = ref('')
const aiUsage = ref(null)
const aiUsageLoading = ref(false)
const aiUsageError = ref('')
let feedbackTimer = null
let aiStatusTimer = null
let aiUsageTimer = null

const providerLabels = {
  qwen: 'Qwen',
  kimi: 'Kimi',
  qwen: 'Qwen',
  deepseek: 'DeepSeek',
  arkclaw: 'ArkClaw',
  proxy: 'Proxy',
  mcai: 'MCAI Proxy',
  visual: '视觉插槽'
}

const activeMenu = computed(() => {
  const path = router?.currentRoute?.value?.path || '/'
  if (path.startsWith('/knowledge/stats')) return '/knowledge/stats'
  if (path.startsWith('/knowledge')) return '/knowledge'
  return path
})

function handleMenuSelect(index) {
  router.push(index)
}

function toggleCollapse() {
  isCollapsed.value = !isCollapsed.value
}

function handleLogout() {
  userStore.logout()
  router.push('/login')
}

const aiStatusClass = computed(() => {
  if (aiStatusLoading.value && !aiStatus.value) return 'checking'
  if (aiStatusError.value) return 'offline'
  if (!aiStatus.value) return 'unknown'
  if (aiStatus.value.healthy && aiStatus.value.ok_providers > 0) return 'online'
  if (aiStatus.value.ok_providers > 0) return 'degraded'
  return 'offline'
})

const aiStatusLabel = computed(() => {
  if (aiStatusLoading.value && !aiStatus.value) return 'AI 检测中'
  if (aiStatusError.value) return 'AI 异常'
  if (!aiStatus.value) return 'AI 未检测'
  if (aiStatus.value.healthy && aiStatus.value.ok_providers > 0) return `AI 可用 ${aiStatus.value.ok_providers}/${aiStatus.value.total_providers}`
  if (aiStatus.value.ok_providers > 0) return `AI 部分可用 ${aiStatus.value.ok_providers}/${aiStatus.value.total_providers}`
  return 'AI 不可用'
})

const aiStatusSubtitle = computed(() => {
  if (aiStatusError.value) return '后端状态接口访问失败'
  if (!aiStatus.value) return '点击刷新检测 provider'
  const primary = aiStatus.value.primary || 'qwen'
  const primaryStatus = aiStatus.value.primary_status || 'unknown'
  const visual = visualSummary.value
  return `主 provider: ${providerLabels[primary] || primary} · ${primaryStatus}${visual ? ` | ${visual}` : ''}`
})

const providerRows = computed(() => {
  const providers = aiStatus.value?.providers || {}
  return Object.entries(providers).map(([name, item]) => {
    const status = item?.status || 'unknown'
    const model = item?.model || ''
    const latency = item?.latency_ms ? `${item.latency_ms}ms` : ''
    const reason = item?.reason || item?.error || ''
    return {
      name,
      label: providerLabels[name] || name,
      text: status === 'ok' ? '可用' : status === 'error' ? '异常' : '未配置',
      stateClass: status === 'ok' ? 'ok' : status === 'error' ? 'error' : 'unavailable',
      meta: status === 'ok' ? [model, latency].filter(Boolean).join(' · ') : reason
    }
  })
})

const visualRows = computed(() => {
  const vps = aiStatus.value?.visual_providers || {}
  return Object.entries(vps).map(([name, item]) => ({
    name,
    label: providerLabels[name] || name,
    text: item?.available ? '已配置' : '未配置',
    stateClass: item?.available ? 'ok' : 'unavailable',
    meta: item?.available
      ? `模型: ${item?.model || '未指定'}`
      : (name === 'visual' ? '缺 VISUAL_API_KEY/BASE_URL' : '缺 key')
  }))
})

const visualSummary = computed(() => {
  const chain = aiStatus.value?.visual_chain || []
  const any = aiStatus.value?.visual_any_available
  if (!chain.length) return ''
  if (aiStatus.value?.visual_verify_enabled === false) return '视觉复核已关闭'
  if (any) return `视觉已配置 (${chain.join('/')})`
  return '视觉未配置'
})

const aiUsageTotals = computed(() => aiUsage.value?.totals || {
  calls: 0,
  prompt_tokens: 0,
  completion_tokens: 0,
  total_tokens: 0
})

const aiUsageByRequest = computed(() => aiUsage.value?.by_request || [])
const aiUsageByProvider = computed(() => aiUsage.value?.by_provider || [])
const aiUsageEvents = computed(() => aiUsage.value?.recent_events || [])

const aiUsageTotalLabel = computed(() => {
  if (aiUsageLoading.value && !aiUsage.value) return '加载中'
  return formatCompactNumber(aiUsageTotals.value.total_tokens)
})

async function fetchAIStatus() {
  aiStatusLoading.value = true
  aiStatusError.value = ''
  try {
    const resp = await systemAPI.getAIStatus()
    aiStatus.value = resp.data
  } catch (e) {
    aiStatusError.value = e?.response?.data?.detail || e?.message || 'AI 状态检测失败'
  } finally {
    aiStatusLoading.value = false
  }
}

async function fetchAIUsage() {
  aiUsageLoading.value = true
  aiUsageError.value = ''
  try {
    const resp = await systemAPI.getAIUsage(50)
    aiUsage.value = resp.data
  } catch (e) {
    aiUsageError.value = e?.response?.data?.detail || e?.message || 'Token 用量获取失败'
  } finally {
    aiUsageLoading.value = false
  }
}

function formatNumber(value) {
  return new Intl.NumberFormat('zh-CN').format(Number(value || 0))
}

function formatCompactNumber(value) {
  const num = Number(value || 0)
  if (num >= 10000) {
    return `${(num / 10000).toFixed(num >= 100000 ? 0 : 1)}w`
  }
  return formatNumber(num)
}

function formatTimestamp(timestamp) {
  if (!timestamp) return '-'
  const date = new Date(Number(timestamp) * 1000)
  if (Number.isNaN(date.getTime())) return '-'
  return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}:${String(date.getSeconds()).padStart(2, '0')}`
}

async function fetchUnreadCount() {
  try {
    const resp = await qaAPI.getUnreadFeedbackCount()
    unreadFeedbackCount.value = resp.data?.count || 0
  } catch (e) {
    unreadFeedbackCount.value = 0
  }
}

provide('refreshFeedbackCount', fetchUnreadCount)

onMounted(() => {
  if (userStore.isLoggedIn) {
    fetchUnreadCount()
    fetchAIStatus()
    fetchAIUsage()
    feedbackTimer = setInterval(fetchUnreadCount, 30000)
    aiStatusTimer = setInterval(fetchAIStatus, 120000)
    aiUsageTimer = setInterval(fetchAIUsage, 15000)
  }
})

onUnmounted(() => {
  if (feedbackTimer) clearInterval(feedbackTimer)
  if (aiStatusTimer) clearInterval(aiStatusTimer)
  if (aiUsageTimer) clearInterval(aiUsageTimer)
})
</script>

<style>
* {
  margin: 0;
  padding: 0;
  box-sizing: border-box;
}

body {
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif;
  background: #f5f7fa;
}

.app-container {
  display: flex;
  width: 100%;
  min-height: 100vh;
}

.header {
  position: fixed;
  top: 0;
  left: 260px;
  right: 0;
  height: 60px;
  background: linear-gradient(90deg, #3b82f6 0%, #60a5fa 50%, #3b82f6 100%);
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 0 24px;
  box-shadow: 0 2px 8px rgba(59, 130, 246, 0.15);
  z-index: 100;
  transition: left 0.3s ease;
}

.header-left .logo {
  font-size: 18px;
  font-weight: 600;
  color: #fff;
  letter-spacing: 1px;
}

.header-right .system-info {
  color: rgba(255, 255, 255, 0.9);
  font-size: 14px;
  margin-right: 16px;
}

.header-right {
  display: flex;
  align-items: center;
  min-width: 0;
}

.ai-status-chip {
  height: 30px;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  border: 1px solid rgba(255, 255, 255, 0.28);
  border-radius: 999px;
  padding: 0 12px;
  margin-right: 14px;
  color: #fff;
  background: rgba(255, 255, 255, 0.14);
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
}

.ai-status-chip:hover {
  background: rgba(255, 255, 255, 0.22);
}

.ai-token-chip {
  height: 30px;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  border: 1px solid rgba(255, 255, 255, 0.28);
  border-radius: 999px;
  padding: 0 12px;
  margin-right: 14px;
  color: #fff;
  background: rgba(15, 23, 42, 0.18);
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
}

.ai-token-chip:hover {
  background: rgba(15, 23, 42, 0.28);
}

.ai-status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #cbd5e1;
  box-shadow: 0 0 0 3px rgba(203, 213, 225, 0.2);
}

.ai-status-chip.online .ai-status-dot {
  background: #22c55e;
  box-shadow: 0 0 0 3px rgba(34, 197, 94, 0.22);
}

.ai-status-chip.degraded .ai-status-dot,
.ai-status-chip.checking .ai-status-dot {
  background: #f59e0b;
  box-shadow: 0 0 0 3px rgba(245, 158, 11, 0.24);
}

.ai-status-chip.offline .ai-status-dot {
  background: #ef4444;
  box-shadow: 0 0 0 3px rgba(239, 68, 68, 0.24);
}

.ai-status-panel {
  color: #0f172a;
}

.ai-status-title-row {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 12px;
}

.ai-status-title {
  font-size: 15px;
  font-weight: 800;
  color: #0f172a;
}

.ai-status-subtitle {
  margin-top: 3px;
  font-size: 12px;
  color: #64748b;
}

.ai-status-error {
  padding: 10px 12px;
  border-radius: 8px;
  color: #991b1b;
  background: #fee2e2;
  font-size: 13px;
}

.ai-provider-list {
  display: grid;
  gap: 8px;
}

.ai-visual-section {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed #cbd5e1;
}

.ai-visual-title {
  font-size: 12px;
  font-weight: 800;
  color: #475569;
  margin-bottom: 8px;
}

.ai-visual-empty {
  padding: 8px 10px;
  border-radius: 8px;
  background: #f1f5f9;
  color: #64748b;
  font-size: 12px;
}

.ai-provider-row {
  display: grid;
  grid-template-columns: 96px 58px minmax(0, 1fr);
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
  font-size: 12px;
}

.provider-name {
  font-weight: 700;
  color: #1e293b;
}

.provider-state {
  justify-self: start;
  border-radius: 999px;
  padding: 2px 8px;
  font-weight: 700;
}

.provider-state.ok {
  color: #166534;
  background: #dcfce7;
}

.provider-state.error {
  color: #991b1b;
  background: #fee2e2;
}

.provider-state.unavailable {
  color: #475569;
  background: #e2e8f0;
}

.provider-meta {
  min-width: 0;
  overflow: hidden;
  color: #64748b;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ai-usage-panel {
  color: #0f172a;
}

.ai-usage-summary-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}

.ai-usage-card {
  padding: 10px 12px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
}

.ai-usage-card-label {
  font-size: 12px;
  color: #64748b;
}

.ai-usage-card-value {
  margin-top: 6px;
  font-size: 18px;
  font-weight: 800;
  color: #0f172a;
}

.ai-usage-section {
  margin-top: 14px;
}

.ai-usage-section-title {
  margin-bottom: 8px;
  font-size: 13px;
  font-weight: 800;
  color: #1e293b;
}

.ai-usage-table,
.ai-usage-events {
  display: grid;
  gap: 8px;
}

.ai-usage-row,
.ai-usage-event-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 10px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
}

.ai-usage-name {
  min-width: 0;
  font-size: 12px;
  font-weight: 700;
  color: #1e293b;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ai-usage-meta,
.ai-usage-event-meta {
  flex-shrink: 0;
  font-size: 12px;
  color: #64748b;
}

.ai-usage-event-main {
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
}

.ai-usage-event-provider {
  flex-shrink: 0;
  border-radius: 999px;
  padding: 2px 8px;
  background: #dbeafe;
  color: #1d4ed8;
  font-size: 11px;
  font-weight: 700;
}

.ai-usage-event-meta {
  display: flex;
  align-items: center;
  gap: 8px;
}

.ai-usage-empty {
  padding: 10px 12px;
  border-radius: 8px;
  background: #f8fafc;
  color: #64748b;
  font-size: 12px;
}

.logout-btn {
  color: rgba(255, 255, 255, 0.9) !important;
  font-size: 13px;
}
.logout-btn:hover { color: #fff !important; }

.user-badge {
  color: rgba(255, 255, 255, 0.85);
  font-size: 12px;
  margin-right: 12px;
  padding: 2px 10px;
  background: rgba(255, 255, 255, 0.15);
  border-radius: 10px;
}

.feedback-menu-badge {
  margin-left: 0;
  line-height: 1;
}
.menu-item-with-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.feedback-menu-badge .el-badge__content {
  position: static;
  transform: none;
  top: auto;
  right: auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 16px;
  min-width: 16px;
  padding: 0 5px;
  line-height: 16px;
  border-radius: 8px;
}

.sidebar {
  width: 260px;
  background: #eff6ff;
  min-height: 100vh;
  position: fixed;
  top: 0;
  left: 0;
  box-shadow: 2px 0 8px rgba(59, 130, 246, 0.08);
  transition: width 0.3s ease;
  z-index: 101;
  overflow: hidden;
  border-right: 1px solid #dbeafe;
  display: flex;
  flex-direction: column;
}

.sidebar.collapsed {
  width: 64px;
}

.sidebar-content {
  display: flex;
  flex-direction: column;
  height: 100vh;
  overflow-y: auto;
}

.collapse-btn {
  position: absolute;
  right: 8px;
  top: 18px;
  width: 28px;
  height: 28px;
  border-radius: 6px;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  color: #3b82f6;
  background: rgba(255, 255, 255, 0.8);
  z-index: 10;
  transition: all 0.2s;
  border: 1px solid #bfdbfe;
}

.collapse-btn:hover {
  color: #1d4ed8;
  background: #dbeafe;
}

.sidebar.collapsed .collapse-btn {
  right: auto;
  left: 50%;
  transform: translateX(-50%);
}

.sidebar-menu {
  border-right: none !important;
  padding-top: 60px;
  background: transparent !important;
  flex-shrink: 0;
}

.sidebar-menu .el-menu-item {
  height: 44px;
  line-height: 44px;
  margin: 4px 12px;
  border-radius: 8px;
  background: transparent !important;
  color: #475569 !important;
  font-size: 14px;
  border-bottom: none !important;
  padding: 0 16px !important;
  font-weight: 500;
}

.sidebar-menu .el-menu-item:hover {
  background: #dbeafe !important;
  color: #1e40af !important;
}

.sidebar-menu .el-menu-item.is-active {
  background: #2563eb !important;
  color: #fff !important;
  box-shadow: 0 2px 8px rgba(37, 99, 235, 0.25);
  font-weight: 600;
}

.sidebar-menu .el-menu-item .el-icon {
  margin-right: 10px;
  font-size: 16px;
  color: inherit;
}

.sidebar-menu .el-sub-menu__title {
  height: 44px;
  line-height: 44px;
  margin: 4px 12px;
  border-radius: 8px;
  color: #475569 !important;
  font-size: 14px;
  padding: 0 16px !important;
  font-weight: 500;
}

.sidebar-menu .el-sub-menu__title:hover {
  background: #dbeafe !important;
  color: #1e40af !important;
}

.sidebar-menu .el-sub-menu.is-active > .el-sub-menu__title {
  color: #1e40af !important;
}

.sidebar-menu .el-sub-menu__title .el-sub-menu__icon-arrow {
  color: #94a3b8;
}

.sidebar-menu .el-sub-menu__title .el-icon {
  margin-right: 10px;
  font-size: 16px;
  color: inherit;
}

.sidebar-menu .el-sub-menu .el-menu {
  background: #f0f9ff !important;
  padding: 4px 0 !important;
  margin: 0 !important;
  border: none !important;
}

.sidebar-menu .el-sub-menu .el-menu-item {
  height: 40px;
  line-height: 40px;
  margin: 2px 16px 2px 28px !important;
  padding-left: 24px !important;
  padding-right: 12px !important;
  border-radius: 6px;
  background: transparent !important;
  color: #64748b !important;
  font-size: 13px;
  border: none !important;
  min-width: auto !important;
}

.sidebar-menu .el-sub-menu .el-menu-item:hover {
  background: #dbeafe !important;
  color: #1e40af !important;
}

.sidebar-menu .el-sub-menu .el-menu-item.is-active {
  background: #2563eb !important;
  color: #fff !important;
  box-shadow: 0 2px 8px rgba(37, 99, 235, 0.25);
  font-weight: 600;
}

.sidebar-menu .el-sub-menu .el-menu-item .el-icon {
  color: inherit;
}

.sidebar.collapsed .sidebar-menu .el-menu-item,
.sidebar.collapsed .sidebar-menu .el-sub-menu__title {
  justify-content: center;
  padding: 0 !important;
  margin: 4px 8px;
}

.sidebar.collapsed .sidebar-menu .el-menu-item .el-icon,
.sidebar.collapsed .sidebar-menu .el-sub-menu__title .el-icon {
  margin: 0;
}

.main-content {
  margin-left: 260px;
  margin-top: 60px;
  flex: 1;
  padding: 24px;
  background: #f5f7fa;
  min-height: calc(100vh - 60px);
  transition: margin-left 0.3s ease;
}

.main-content.collapsed {
  margin-left: 64px;
}

.header.collapsed {
  left: 64px;
}

.el-dropdown-menu {
  border: 1px solid #e4e7ed !important;
}

@keyframes spin {
  0% { transform: rotate(0deg); }
  100% { transform: rotate(360deg); }
}

.sidebar-menu .el-menu-item-group__title {
  padding: 8px 20px;
  font-size: 12px;
  color: #94a3b8;
  font-weight: 600;
}

.sidebar-menu .qa-history-sub .el-sub-menu__title {
  height: 40px;
  line-height: 40px;
  margin: 2px 16px 2px 28px !important;
  padding: 0 12px 0 24px !important;
  border-radius: 6px;
  color: #475569 !important;
  font-size: 13px;
  font-weight: 500;
}

.sidebar-menu .qa-history-sub .el-sub-menu__title:hover {
  background: #dbeafe !important;
  color: #1e40af !important;
}

.sidebar-menu .qa-history-sub .el-menu {
  background: #e8f4ff !important;
  padding: 2px 0 !important;
  margin: 0 !important;
  border: none !important;
}

.sidebar-menu .qa-history-sub .el-menu-item {
  height: 36px;
  line-height: 36px;
  margin: 1px 16px 1px 48px !important;
  padding-left: 20px !important;
  padding-right: 12px !important;
  border-radius: 6px;
  background: transparent !important;
  color: #64748b !important;
  font-size: 13px;
  border: none !important;
  min-width: auto !important;
}

.sidebar-menu .qa-history-sub .el-menu-item:hover {
  background: #dbeafe !important;
  color: #1e40af !important;
}

.sidebar-menu .qa-history-sub .el-menu-item.is-active {
  background: #2563eb !important;
  color: #fff !important;
  box-shadow: 0 2px 8px rgba(37, 99, 235, 0.25);
  font-weight: 600;
}

/* CAT 候选句式下拉框：修复长文本被截断 */
.cat-candidate-select-popper {
  min-width: 420px !important;
  max-width: 760px !important;
}

.cat-candidate-select-popper .el-select-dropdown__item {
  max-height: none !important;
  height: auto !important;
  min-height: 56px;
  line-height: 1.5 !important;
  padding: 8px 12px !important;
  white-space: normal !important;
  overflow: visible !important;
  text-overflow: clip !important;
  display: flex;
  align-items: stretch;
}

.cat-candidate-select-popper .el-select-dropdown__wrap,
.cat-candidate-select-popper .el-scrollbar__wrap {
  max-height: 420px;
  scrollbar-width: thin;
}

.cat-candidate-select-popper .cat-candidate-option {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 10px;
  align-items: start;
  width: 100%;
  padding: 2px 0;
}

.cat-candidate-select-popper .cat-candidate-text {
  word-break: break-word;
  white-space: normal;
  line-height: 1.6;
  color: #0f172a;
  font-size: 14px;
}

.cat-candidate-select-popper .cat-candidate-score {
  font-size: 12px;
  color: #1d4ed8;
  font-weight: 700;
  line-height: 1.45;
  white-space: nowrap;
}

.cat-candidate-select-popper .issue-candidate-option {
  display: flex;
  align-items: stretch;
  justify-content: space-between;
  gap: 16px;
  width: 100%;
  padding: 4px 0;
}

.cat-candidate-select-popper .issue-candidate-option-main {
  min-width: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.cat-candidate-select-popper .issue-candidate-option-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.cat-candidate-select-popper .issue-candidate-option-text,
.cat-candidate-select-popper .issue-candidate-option-meta,
.cat-candidate-select-popper .issue-candidate-option-ai {
  white-space: normal;
  word-break: break-word;
}

.cat-candidate-select-popper .issue-candidate-option-text {
  color: #334155;
  font-weight: 500;
  line-height: 1.6;
}

.cat-candidate-select-popper .issue-candidate-option-percent,
.cat-candidate-select-popper .issue-candidate-ai-badge {
  white-space: nowrap;
}
</style>
