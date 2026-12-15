<template>
  <el-popover placement="bottom-end" trigger="click" width="380" popper-class="notification-popover" @show="fetchAll">
    <template #reference>
      <el-badge :value="unread" :hidden="!unread" class="notification-badge">
        <button class="notification-chip" type="button">
          <el-icon><Bell /></el-icon>
          <span>通知</span>
        </button>
      </el-badge>
    </template>

    <div class="notification-panel">
      <div class="notification-header">
        <span>任务通知</span>
        <el-button link type="primary" :disabled="!unread" @click="markAllRead">全部已读</el-button>
      </div>
      <div v-if="!items.length" class="notification-empty">暂无任务通知</div>
      <div v-else class="notification-list">
        <div
          v-for="item in items"
          :key="item.id"
          class="notification-item"
          :class="{ unread: !item.is_read, failed: item.title.includes('失败') }"
          @click="openItem(item)"
        >
          <span class="notification-dot"></span>
          <div class="notification-body">
            <div class="notification-title">{{ item.title }}</div>
            <div class="notification-content">{{ item.content || '点击查看任务详情' }}</div>
            <div class="notification-time">{{ formatTime(item.created_at) }}</div>
          </div>
        </div>
      </div>
    </div>
  </el-popover>
</template>

<script setup>
import { onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Bell } from '@element-plus/icons-vue'
import { notificationAPI } from '@/api'

const router = useRouter()
const items = ref([])
const unread = ref(0)
let timer = null

async function fetchAll() {
  try {
    const [listResp, countResp] = await Promise.all([
      notificationAPI.list(50),
      notificationAPI.unreadCount()
    ])
    items.value = listResp.data?.items || []
    unread.value = countResp.data?.count || 0
  } catch (e) {
    items.value = []
    unread.value = 0
  }
}

async function markAllRead() {
  try {
    await notificationAPI.markAllRead()
    await fetchAll()
  } catch (e) {
    // 忽略：下拉列表里保持原状态即可
  }
}

async function openItem(item) {
  try {
    if (!item.is_read) await notificationAPI.markRead(item.id)
    await fetchAll()
  } catch (e) {
    // 忽略：仍尝试跳转
  }
  if (item.related_review_id) router.push('/review/tasks')
}

function formatTime(value) {
  if (!value) return ''
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return ''
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

onMounted(() => {
  fetchAll()
  timer = setInterval(fetchAll, 30000)
})

onUnmounted(() => {
  if (timer) clearInterval(timer)
})
</script>

<style scoped>
/* 与顶栏 .ai-status-chip / .ai-token-chip 保持同一胶囊样式，避免通知按钮像裸文字 */
.notification-chip {
  height: 30px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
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
.notification-chip:hover {
  background: rgba(255, 255, 255, 0.22);
}
.notification-panel { max-height: 420px; overflow: auto; }
.notification-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-weight: 600;
  margin-bottom: 6px;
}
.notification-empty { padding: 24px 0; text-align: center; color: #909399; }
.notification-item {
  display: flex;
  gap: 8px;
  padding: 10px 6px;
  border-top: 1px solid #ebeef5;
  cursor: pointer;
}
.notification-item.unread { background: #f4f8ff; }
.notification-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  margin-top: 6px;
  background: #c0c4cc;
  flex: none;
}
.notification-item.unread .notification-dot { background: #409eff; }
.notification-item.failed .notification-dot { background: #f56c6c; }
.notification-body { min-width: 0; }
.notification-title { font-size: 13px; font-weight: 600; }
.notification-content {
  font-size: 12px;
  color: #606266;
  line-height: 1.5;
  /* 通知含文档名+说明，单行会被文档名挤掉后半句；允许两行 */
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.notification-time { font-size: 11px; color: #a8abb2; margin-top: 2px; }
</style>
