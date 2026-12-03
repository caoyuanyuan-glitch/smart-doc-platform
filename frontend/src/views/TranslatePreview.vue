<template>
  <div class="preview-page">
    <div v-if="loading" class="loading-container">
      <el-icon class="is-loading" :size="40"><Loading /></el-icon>
      <p>加载中...</p>
    </div>

    <div v-else-if="error" class="error-container">
      <el-icon :size="60" color="#9ca3af"><WarningFilled /></el-icon>
      <p class="error-text">{{ error }}</p>
      <el-button @click="goBack">返回已翻译文档列表</el-button>
    </div>

    <div v-else class="preview-content">
      <div class="preview-header">
        <el-button @click="goBack">
          <el-icon><ArrowLeft /></el-icon>
          返回列表
        </el-button>
        <div class="header-title">
          <h3>{{ preview.translated_filename || preview.filename || '译文预览' }}</h3>
          <el-tag type="info">{{ preview.file_type || '文档' }}</el-tag>
        </div>
        <div class="header-actions">
          <el-tag
            v-if="selfCheck?.status"
            class="self-check-tag"
            :type="selfCheckTagType(selfCheck.status)"
            effect="light"
            @click="openSelfCheck"
          >
            {{ selfCheckLabel(selfCheck.status) }}
          </el-tag>
          <el-radio-group v-if="hasBilingual" v-model="previewVariant" size="small" @change="loadPreview">
            <el-radio-button value="monolingual">单语</el-radio-button>
            <el-radio-button value="bilingual">双语</el-radio-button>
          </el-radio-group>
          <el-dropdown
            trigger="click"
            :disabled="exportingBilingual"
            @command="handleDownloadCommand"
          >
            <el-button type="primary" :loading="exportingBilingual">
              <el-icon><Download /></el-icon>
              下载
              <el-icon class="el-icon--right"><ArrowDown /></el-icon>
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="translated">
                  <el-icon><Document /></el-icon>
                  下载译文
                </el-dropdown-item>
                <el-dropdown-item
                  command="source-target"
                  divided
                  :disabled="preview.bilingual_available === false"
                >
                  <el-icon><Sort /></el-icon>
                  原文在上，译文在下
                </el-dropdown-item>
                <el-dropdown-item
                  command="target-source"
                  :disabled="preview.bilingual_available === false"
                >
                  <el-icon><Sort /></el-icon>
                  译文在上，原文在下
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </div>

      <div class="preview-body">
        <div v-if="preview.type === 'text'" class="text-preview-wrapper">
          <pre class="text-content">{{ preview.content || '暂无可预览内容' }}</pre>
        </div>
        <div v-else-if="preview.type === 'image'" class="image-preview-wrapper">
          <img v-if="objectUrl" :src="objectUrl" alt="译文预览" class="preview-image" />
        </div>
        <div v-else-if="preview.type === 'pdf'" class="pdf-preview-wrapper">
          <iframe v-if="objectUrl" :src="objectUrl" class="pdf-frame" frameborder="0"></iframe>
        </div>
        <div v-else class="unsupported-preview">
          <el-icon :size="60" color="#9ca3af"><Document /></el-icon>
          <p>{{ preview.content || '该文件类型暂不支持在线预览，请下载查看' }}</p>
        </div>
      </div>
    </div>

    <el-dialog v-model="selfCheckDialogVisible" title="翻译自检报告" width="72%">
      <el-skeleton v-if="selfCheckLoading" :rows="6" animated />
      <template v-else>
        <div v-if="selfCheckReport" class="self-check-overview">
          <el-tag :type="selfCheckTagType(selfCheckReport.status)" effect="light">
            {{ selfCheckLabel(selfCheckReport.status) }}
          </el-tag>
          <el-tag v-if="selfCheckReport.auto_fix?.changed" type="success" effect="light">
            已自动修正 {{ selfCheckReport.auto_fix.changed_pairs || 0 }} 段
          </el-tag>
          <span v-if="selfCheckReport.auto_fix?.changed" class="self-check-fix-detail">
            问题 {{ selfCheckReport.auto_fix.before_issue_count }} → {{ selfCheckReport.auto_fix.after_issue_count }}
          </span>
          <span>{{ selfCheckReport.summary || '暂无自检结论' }}</span>
        </div>
        <div v-if="(selfCheckReport?.issues || []).length" class="self-check-issue-list">
          <div v-for="(issue, index) in selfCheckReport.issues" :key="`${issue.kind}-${index}`" class="self-check-issue">
            <div class="self-check-issue-head">
              <el-tag :type="severityTagType(issue.severity)" size="small" effect="plain">
                {{ severityLabel(issue.severity) }}
              </el-tag>
              <span class="self-check-issue-location">{{ issue.location || '全局' }}</span>
              <span class="self-check-issue-message">{{ issue.message }}</span>
            </div>
            <div v-if="issue.source_text" class="self-check-issue-text">原文：{{ issue.source_text }}</div>
            <div v-if="issue.target_text" class="self-check-issue-text">译文：{{ issue.target_text }}</div>
          </div>
        </div>
        <el-empty v-else description="未发现漏译、错译或格式问题" />
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { ArrowLeft, Download, Loading, WarningFilled, Document, Sort, ArrowDown } from '@element-plus/icons-vue'
import { getBlobErrorMessage, translationAPI } from '@/api'
import { bilingualDownloadFilename } from '@/utils/translationFilename'

const route = useRoute()
const router = useRouter()
const loading = ref(true)
const error = ref('')
const preview = ref({})
const objectUrl = ref('')
const exportingBilingual = ref(false)
const previewVariant = ref('monolingual')
const hasBilingual = ref(false)
const selfCheck = ref(null)
const selfCheckDialogVisible = ref(false)
const selfCheckLoading = ref(false)
const selfCheckReport = ref(null)

function goBack() {
  router.push({ name: 'TranslateHistory' })
}

function clearObjectUrl() {
  if (objectUrl.value) {
    URL.revokeObjectURL(objectUrl.value)
    objectUrl.value = ''
  }
}

async function loadPreview() {
  const id = route.params.id
  if (!id) {
    error.value = '未提供文档 ID'
    loading.value = false
    return
  }

  loading.value = true
  error.value = ''
  clearObjectUrl()
  try {
    const resp = await translationAPI.previewTranslatedDoc(id, previewVariant.value)
    preview.value = resp.data || {}
    const meta = await translationAPI.getDoc(id)
    hasBilingual.value = Boolean(meta.data?.bilingual_filename)
    selfCheck.value = meta.data?.self_check_status
      ? { status: meta.data.self_check_status, summary: meta.data.self_check_summary || '' }
      : null
    if (preview.value.type === 'image' || preview.value.type === 'pdf') {
      const raw = await translationAPI.previewTranslatedDocRaw(id)
      objectUrl.value = URL.createObjectURL(raw.data)
    }
  } catch (e) {
    error.value = e.response?.data?.detail || '加载预览数据失败'
  } finally {
    loading.value = false
  }
}

function selfCheckTagType(status) {
  if (status === 'passed') return 'success'
  if (status === 'warning') return 'warning'
  if (status === 'failed') return 'danger'
  return 'info'
}

function selfCheckLabel(status) {
  if (status === 'passed') return '自检通过'
  if (status === 'warning') return '需复核'
  if (status === 'failed') return '发现问题'
  return '未自检'
}

function severityTagType(severity) {
  if (severity === 'high') return 'danger'
  if (severity === 'medium') return 'warning'
  return 'info'
}

function severityLabel(severity) {
  if (severity === 'high') return '高'
  if (severity === 'medium') return '中'
  return '低'
}

async function openSelfCheck() {
  const id = route.params.id
  if (!id) return
  selfCheckDialogVisible.value = true
  selfCheckLoading.value = true
  try {
    const res = await translationAPI.getSelfCheck(id)
    selfCheckReport.value = res.data
    selfCheck.value = { status: res.data.status, summary: res.data.summary }
  } catch (e) {
    ElMessage.error('加载自检报告失败')
  } finally {
    selfCheckLoading.value = false
  }
}

async function handleDownload(variant = 'monolingual') {
  const id = route.params.id
  if (!id) return
  try {
    let filename = preview.value.translated_filename || preview.value.filename
    if (variant === 'bilingual') {
      const meta = await translationAPI.getDoc(id)
      filename = bilingualDownloadFilename(
        meta.data?.translated_filename || preview.value.translated_filename || filename,
        'source'
      )
    }
    await translationAPI.downloadTranslatedDoc(id, filename, variant)
    ElMessage.success('下载已开始')
  } catch (error) {
    const message = await getBlobErrorMessage(error, '下载译文失败')
    ElMessage.error(message)
  }
}

async function handleBilingualDownload(order = 'source') {
  const id = route.params.id
  if (!id) return
  exportingBilingual.value = true
  try {
    const sourceName = String(
      preview.value.translated_filename || preview.value.filename || 'document.docx'
    )
    await translationAPI.downloadBilingualDoc(
      id,
      bilingualDownloadFilename(sourceName, order),
      order
    )
    ElMessage.success('双语对照文档已开始下载')
  } catch (error) {
    const message = await getBlobErrorMessage(error, '导出双语对照失败')
    ElMessage.error(message)
  } finally {
    exportingBilingual.value = false
  }
}

function handleDownloadCommand(command) {
  if (command === 'translated') {
    handleDownload()
    return
  }
  handleBilingualDownload(command === 'target-source' ? 'target' : 'source')
}

onMounted(() => {
  loadPreview()
})

onBeforeUnmount(() => {
  clearObjectUrl()
})
</script>

<style scoped>
.preview-page {
  height: calc(100vh - 108px);
  display: flex;
  flex-direction: column;
  background: #f9fafb;
}

.loading-container,
.error-container {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 16px;
  color: #6b7280;
}

.error-container {
  text-align: center;
}

.error-text {
  font-size: 14px;
  margin-top: 8px;
  color: #ef4444;
}

.preview-content {
  flex: 1;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.preview-header {
  display: flex;
  align-items: center;
  padding: 12px 20px;
  border-bottom: 1px solid #e5e7eb;
  background: #fff;
  flex-shrink: 0;
  gap: 12px;
}

.header-title {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.header-title h3 {
  font-size: 16px;
  font-weight: 600;
  color: #1f2937;
  margin: 0;
}

.header-actions {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 10px;
}

.self-check-tag {
  cursor: pointer;
}

.self-check-overview {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 14px;
  margin-bottom: 16px;
  border-radius: 10px;
  background: #f9fafb;
  color: #374151;
}

.self-check-fix-detail {
  font-size: 12px;
  color: #047857;
}

.self-check-issue-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 60vh;
  overflow-y: auto;
}

.self-check-issue {
  padding: 12px 14px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
}

.self-check-issue-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.self-check-issue-location {
  font-size: 12px;
  color: #6b7280;
}

.self-check-issue-message {
  font-size: 13px;
  font-weight: 600;
  color: #111827;
}

.self-check-issue-text {
  margin-top: 6px;
  font-size: 12px;
  color: #6b7280;
  word-break: break-word;
}

.preview-body {
  flex: 1;
  overflow: auto;
}

.text-preview-wrapper {
  height: 100%;
  padding: 20px;
}

.text-content {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  background: #fff;
  border-radius: 8px;
  padding: 20px;
  min-height: 100%;
  font-size: 14px;
  line-height: 1.7;
  color: #111827;
}

.image-preview-wrapper,
.pdf-preview-wrapper,
.unsupported-preview {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}

.preview-image {
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
  background: #fff;
}

.pdf-frame {
  width: 100%;
  height: 100%;
  background: #fff;
}

.unsupported-preview {
  flex-direction: column;
  gap: 12px;
  color: #6b7280;
}
</style>
