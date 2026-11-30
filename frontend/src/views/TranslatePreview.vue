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
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { ArrowLeft, Download, Loading, WarningFilled, Document, Sort, ArrowDown } from '@element-plus/icons-vue'
import { getBlobErrorMessage, translationAPI } from '@/api'

const route = useRoute()
const router = useRouter()
const loading = ref(true)
const error = ref('')
const preview = ref({})
const objectUrl = ref('')
const exportingBilingual = ref(false)
const previewVariant = ref('monolingual')
const hasBilingual = ref(false)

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

async function handleDownload(variant = 'monolingual') {
  const id = route.params.id
  if (!id) return
  try {
    let filename = preview.value.translated_filename || preview.value.filename
    if (variant === 'bilingual') {
      const meta = await translationAPI.getDoc(id)
      filename = meta.data?.bilingual_filename || filename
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
    const sourceName = String(preview.value.filename || preview.value.translated_filename || 'document.docx')
    const baseName = sourceName.replace(/\.[^.]+$/, '')
    const extension = (sourceName.match(/\.[^.]+$/) || ['.docx'])[0]
    const suffix = order === 'target' ? '译文-原文' : '原文-译文'
    await translationAPI.downloadBilingualDoc(id, `${baseName}_${suffix}${extension}`, order)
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
