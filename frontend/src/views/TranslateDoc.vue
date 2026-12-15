<template>
  <div class="doc-translate-container">
    <div class="page-header">
      <h2 class="page-title">文档翻译</h2>
    <p class="page-desc">支持 AI、AI + 记忆库、仅记忆库三种模式，可翻译 Word、Excel、PPT、PDF、图片、Markdown、TXT、IDML、DITA、XLF 文档</p>
    </div>

    <el-card class="config-card config-horizontal" shadow="never">
      <template #header>
        <span class="card-header-title">翻译配置</span>
      </template>
      <el-form :inline="true" size="default" class="config-form-inline">
        <el-form-item label="翻译引擎">
          <el-radio-group v-model="engine" @change="onEngineChange">
            <el-radio-button value="hybrid">AI + 记忆库</el-radio-button>
            <el-radio-button value="ai">仅 AI</el-radio-button>
            <el-radio-button value="memory">仅记忆库</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="记忆库配置" v-if="engine !== 'ai'">
          <el-select
            v-model="memoryFileIds"
            placeholder="从知识库 / 资源库 / 记忆库选择，可不选"
            clearable
            filterable
            multiple
            collapse-tags
            collapse-tags-tooltip
            :loading="memoryLibraryLoading"
            style="width: 320px"
          >
            <el-option v-for="file in memoryLibraryFiles" :key="file.id" :label="file.label" :value="file.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="AI 模型" v-if="engine !== 'memory'">
          <el-select v-model="model" style="width: 180px" :loading="providerLoading">
            <el-option
              v-for="option in availableModelOptions"
              :key="option.value"
              :label="option.label"
              :value="option.value"
            />
          </el-select>
        </el-form-item>
        <span v-if="engine !== 'memory'" class="model-status-hint">{{ providerHintText }}</span>
        <el-form-item label="语言">
          <el-select v-model="sourceLang" style="width: 100px">
            <el-option v-for="option in sourceLanguageOptions" :key="option.value" :label="option.label" :value="option.value" />
          </el-select>
          <el-icon class="swap-icon" @click="swapLanguages"><Sort /></el-icon>
          <el-select v-model="targetLang" style="width: 100px">
            <el-option v-for="option in targetLanguageOptions" :key="option.value" :label="option.label" :value="option.value" />
          </el-select>
        </el-form-item>
      </el-form>
    </el-card>

    <div class="content-grid">
      <div class="left-panel">
        <el-card class="source-card" shadow="never">
          <template #header>
            <span class="card-header-title">选择文档</span>
          </template>

          <div class="file-upload-area">
            <el-upload
              class="upload-dragger"
              drag
              :before-upload="beforeFileUpload"
              :http-request="handleFileTranslate"
              :show-file-list="true"
              :auto-upload="false"
              multiple
              ref="fileUploadRef"
              accept=".docx,.doc,.xlsx,.xls,.pptx,.ppt,.pdf,.png,.jpg,.jpeg,.md,.txt,.xlf,.xliff,.idml,.dita,.ditamap,.xml,.zip"
              :on-change="syncUploadFileCount"
              :on-remove="syncUploadFileCount"
            >
              <el-icon class="upload-icon"><UploadFilled /></el-icon>
              <div class="upload-text">
                <p class="upload-title">将文件拖到此处，或点击上传</p>
                <p class="upload-hint">支持 Word、Excel、PPT、PDF、PNG/JPG 图片、Markdown、IDML、DITA、XLF 格式</p>
                <p class="upload-tip">温馨提示：PDF直接翻译易出现排版错乱。建议先转换为Word格式上传，可获得更好的排版效果。</p>
              </div>
            </el-upload>
            <div class="upload-submit-row">
              <el-button class="upload-submit-btn" type="primary" :loading="hasActiveJobs" @click="submitFileUpload">
                <el-icon><Switch /></el-icon>
                开始翻译
              </el-button>
              <el-button class="upload-clear-btn" :disabled="hasActiveJobs || !canClearTranslation" @click="clearTranslationSession">
                <el-icon><Delete /></el-icon>
                清空
              </el-button>
            </div>
          </div>
        </el-card>
      </div>

      <div class="right-panel">
        <el-card class="result-card" shadow="never">
          <template #header>
            <span class="card-header-title">翻译结果</span>
          </template>

          <div v-if="translationJobs.length === 0" class="result-empty">
            <el-icon class="empty-icon"><FolderOpened /></el-icon>
            <p>选择一个或多个文档并翻译后，可在此分别下载译文</p>
          </div>

          <div v-else class="result-list">
            <div v-for="job in translationJobs" :key="job.jobKey" class="result-item">
              <div class="result-item-head">
                <div>
                  <div class="result-item-name">{{ job.original_filename }}</div>
                  <div class="result-item-meta">任务 #{{ job.doc_id || '待提交' }}</div>
                </div>
                <el-tag :type="statusTagType(job.status)" effect="plain">
                  {{ statusLabel(job) }}
                </el-tag>
              </div>

              <div v-if="job.status === 'submitting' || job.status === 'processing'" class="result-loading result-loading-inline">
                <div class="loading-spinner"></div>
                <p>{{ job.status === 'submitting' ? '正在提交翻译任务...' : `正在翻译... (${job.pollingCount}s)` }}</p>
                <div v-if="job.status === 'processing'" class="translation-progress">
                  <el-progress :percentage="Number(job.progress || 0)" :stroke-width="8" />
                  <span class="translation-stage">{{ stageLabel(job.stage) }}</span>
                </div>
                <el-button v-if="job.doc_id && job.status === 'processing'" class="stop-job-btn" type="warning" plain @click="cancelTranslationJob(job)">
                  停止翻译
                </el-button>
              </div>

              <div v-else-if="job.status === 'completed'" class="result-content">
                <div class="result-usage-stats">
                  <span>总字数 {{ Number(job.source_word_count || 0).toLocaleString() }}</span>
                  <span>AI {{ Number(job.ai_word_count || 0).toLocaleString() }}</span>
                  <span>记忆库 {{ Number(job.memory_word_count || 0).toLocaleString() }}</span>
                </div>
                <div class="memory-match-summary">
                  <span v-if="Number(job.memory_word_count || 0) > 0">记忆库命中 {{ Number(job.memory_word_count || 0).toLocaleString() }} 字</span>
                  <span v-else>记忆库未命中，全部由 AI 翻译</span>
                  <el-button
                    v-if="(job.memory_matches || []).length"
                    link
                    type="primary"
                    size="small"
                    @click="openMemoryMatches(job)"
                  >
                    查看 {{ job.memory_matches.length }} 条匹配详情
                  </el-button>
                  <span v-else-if="Number(job.memory_word_count || 0) > 0">均为完全匹配</span>
                </div>
                <div class="self-check-bar" :class="`is-${job.self_check?.status || 'none'}`">
                  <div class="self-check-info">
                    <el-tag :type="selfCheckTagType(job.self_check?.status)" size="small" effect="light">
                      {{ selfCheckLabel(job.self_check?.status) }}
                    </el-tag>
                    <span class="self-check-summary">{{ job.self_check?.summary || '翻译完成后将自动检查并修正漏译、错译与格式问题' }}</span>
                  </div>
                  <div class="self-check-actions">
                    <el-button link type="primary" size="small" @click="openSelfCheck(job)">查看明细</el-button>
                    <el-button
                      link
                      type="primary"
                      size="small"
                      :loading="selfCheckRunningKey === job.jobKey"
                      @click="rerunSelfCheck(job)"
                    >
                      重新自检
                    </el-button>
                  </div>
                </div>
                <el-result icon="success" title="翻译完成" :sub-title="`原文件: ${job.original_filename}`">
                  <template #extra>
                    <div class="translated-file-meta">译文: {{ job.translated_filename || job.original_filename }}</div>
                    <el-button @click="openTranslatedPreview(job)">
                      <el-icon><FolderOpened /></el-icon>
                      预览
                    </el-button>
                    <el-dropdown
                      trigger="click"
                      :disabled="exportingJobKey === job.jobKey"
                      @command="(command) => handleDownloadCommand(job, command)"
                    >
                      <el-button type="primary" :loading="exportingJobKey === job.jobKey">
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
                            v-if="bilingualSupported(job)"
                            command="source-target"
                            divided
                          >
                            <el-icon><Sort /></el-icon>
                            原文在上，译文在下
                          </el-dropdown-item>
                          <el-dropdown-item
                            v-if="bilingualSupported(job)"
                            command="target-source"
                          >
                            <el-icon><Sort /></el-icon>
                            译文在上，原文在下
                          </el-dropdown-item>
                        </el-dropdown-menu>
                      </template>
                    </el-dropdown>
                  </template>
                </el-result>
              </div>

              <div v-else-if="job.status === 'error'" class="result-error">
                <el-result icon="error" title="翻译失败" :sub-title="job.error || '翻译过程中发生错误'">
                </el-result>
              </div>

              <div v-else-if="job.status === 'canceled'" class="result-error">
                <el-result icon="warning" title="已停止翻译" :sub-title="job.error || '翻译任务已停止'">
                </el-result>
              </div>
            </div>
          </div>
        </el-card>
      </div>
    </div>
  </div>

  <el-dialog v-model="previewDialogVisible" title="译文预览" width="72%" class="translated-preview-dialog">
    <div class="preview-meta">
      <div>原文件: {{ previewJob?.original_filename || '-' }}</div>
      <div>译文: {{ previewJob?.translated_filename || previewJob?.original_filename || '-' }}</div>
    </div>
    <el-skeleton v-if="previewLoading" :rows="8" animated />
    <pre v-else class="preview-content">{{ previewContent || '暂无可预览内容' }}</pre>
  </el-dialog>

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

  <el-dialog v-model="memoryMatchDialogVisible" title="记忆库匹配详情" width="72%">
    <div v-if="memoryMatchItems.length" class="memory-match-list">
      <div v-for="(item, index) in memoryMatchItems" :key="`${item.source_text}-${index}`" class="memory-match-card">
        <div class="memory-match-head">
          <el-tag type="warning" size="small">匹配率 {{ formatMatchRate(item.match_rate) }}</el-tag>
          <span class="memory-match-reason">{{ matchReasonLabel(item.reason) }}</span>
        </div>
        <div class="memory-match-row">
          <span class="memory-match-label">当前原文</span>
          <p class="memory-match-text">{{ item.source_text }}</p>
        </div>
        <div class="memory-match-row">
          <span class="memory-match-label">记忆库原文</span>
          <p class="memory-match-text">{{ item.candidate_text }}</p>
        </div>
        <div v-if="item.translated_text" class="memory-match-row">
          <span class="memory-match-label">记忆库译文</span>
          <p class="memory-match-text">{{ item.translated_text }}</p>
        </div>
        <p v-if="(item.leftover_fragments || []).length" class="memory-match-hint">
          残留片段：{{ item.leftover_fragments.join('、') }}
        </p>
      </div>
    </div>
    <el-empty v-else description="本次翻译未命中记忆库" />
  </el-dialog>
</template>
<script setup>
import { ref, onMounted, computed, onBeforeUnmount } from 'vue'
import { ElMessage } from 'element-plus'
import { UploadFilled, Switch, FolderOpened, Download, Document, Sort, Delete, ArrowDown } from '@element-plus/icons-vue'
import { getBlobErrorMessage, knowledgeAPI, translationAPI, getKnowledgeLoadErrorMessage } from '@/api'
import { TRANSLATION_BATCH_EVENT, TRANSLATION_STATS_EVENT } from '@/constants/events'
import { extractMemoryLibraryFiles } from '@/utils/memoryLibrary'
import { bilingualDownloadFilename } from '@/utils/translationFilename'
import {
  buildAvailableTranslationModels,
  FALLBACK_TRANSLATION_MODELS,
  getTranslationProviderHint,
  TRANSLATION_SOURCE_LANGUAGE_OPTIONS,
  TRANSLATION_TARGET_LANGUAGE_OPTIONS
} from '@/utils/translationOptions'

const TRANSLATION_BATCH_STORAGE_KEY = 'translation:lastUploadBatchId'

const engine = ref('hybrid')
const model = ref('kimi')
const sourceLang = ref('auto')
const targetLang = ref('en')
const providerLoading = ref(false)
const providerStatus = ref(null)
const sourceLanguageOptions = TRANSLATION_SOURCE_LANGUAGE_OPTIONS
const targetLanguageOptions = TRANSLATION_TARGET_LANGUAGE_OPTIONS

function swapLanguages() {
  if (sourceLang.value === 'auto') {
    ElMessage.info('自动识别模式下只需要选择目标语言')
    return
  }
  const tmp = sourceLang.value
  sourceLang.value = targetLang.value
  targetLang.value = tmp
}

const memoryBank = ref('')
const memoryBanks = ref([])
const memoryFileIds = ref([])
const memoryLibraryFiles = ref([])
const memoryLibraryLoading = ref(false)
const translationJobs = ref([])
const exportingJobKey = ref('')
const pollingTimers = new Map()
const hasActiveJobs = computed(() => translationJobs.value.some(job => job.status === 'submitting' || job.status === 'processing'))
const canClearTranslation = computed(() => (
  selectedUploadCount.value > 0
  || translationJobs.value.length > 0
  || previewDialogVisible.value
))
const currentBatchId = ref('')
const availableModelOptions = computed(() => {
  const options = buildAvailableTranslationModels(providerStatus.value)
  if (options.length > 0) {
    return options
  }
  return providerStatus.value ? [] : FALLBACK_TRANSLATION_MODELS
})
const providerHintText = computed(() => {
  return getTranslationProviderHint(providerStatus.value, model.value, providerLoading.value)
})

const fileUploadRef = ref(null)

const selectedUploadCount = ref(0)
const previewDialogVisible = ref(false)
const previewLoading = ref(false)
const previewContent = ref('')
const previewJob = ref(null)
const selfCheckDialogVisible = ref(false)
const selfCheckLoading = ref(false)
const selfCheckReport = ref(null)
const selfCheckRunningKey = ref('')
const memoryMatchDialogVisible = ref(false)
const memoryMatchItems = ref([])

onMounted(async () => {
  await Promise.all([loadMemoryBanks(), loadMemoryLibraryFiles(), loadProviders()])
  await restoreLatestBatchJobs()
})

onBeforeUnmount(() => {
  for (const timer of pollingTimers.values()) {
    clearInterval(timer)
  }
  pollingTimers.clear()
})

async function loadMemoryBanks() {
  try {
    const res = await translationAPI.getMemoryBanks()
    memoryBanks.value = res.data.banks || []
  } catch (e) {
    // ignore
  }
}

async function loadMemoryLibraryFiles() {
  memoryLibraryLoading.value = true
  try {
    const res = await knowledgeAPI.getTree()
    memoryLibraryFiles.value = extractMemoryLibraryFiles(res.data || [])
  } catch (e) {
    memoryLibraryFiles.value = []
    ElMessage.warning(getKnowledgeLoadErrorMessage(e, '加载记忆库配置失败'))
  } finally {
    memoryLibraryLoading.value = false
  }
}

function syncSelectedModel() {
  if (engine.value === 'memory') {
    return
  }
  const options = availableModelOptions.value
  if (options.some((option) => option.value === model.value)) {
    return
  }
  const preferred = String(providerStatus.value?.default_provider || '').trim().toLowerCase()
  model.value = options.find((option) => option.value === preferred)?.value || options[0]?.value || 'kimi'
}

async function loadProviders() {
  providerLoading.value = true
  try {
    const res = await translationAPI.getProviderStatus()
    providerStatus.value = res.data || null
  } catch (e) {
    providerStatus.value = null
  } finally {
    providerLoading.value = false
    syncSelectedModel()
  }
}

function onEngineChange(val) {
  syncSelectedModel()
}

function appendSelectedMemoryFileIds(formData) {
  for (const memoryFileId of memoryFileIds.value) {
    formData.append('memory_file_ids', String(memoryFileId))
  }
}

function beforeFileUpload(file) {
  const ext = file.name.split('.').pop().toLowerCase()
  const allowed = ['docx', 'doc', 'xlsx', 'xls', 'pptx', 'ppt', 'pdf', 'png', 'jpg', 'jpeg', 'md', 'txt', 'xlf', 'xliff', 'idml', 'dita', 'ditamap', 'xml', 'zip']
  if (!allowed.includes(ext)) {
    ElMessage.error(`不支持的文件格式: .${ext}`)
    return false
  }
  const maxSize = 50 * 1024 * 1024
  if (file.size > maxSize) {
    ElMessage.error('文件大小不能超过 50MB')
    return false
  }
  return true
}

function submitFileUpload() {
  currentBatchId.value = createBatchId()
  sessionStorage.setItem(TRANSLATION_BATCH_STORAGE_KEY, currentBatchId.value)
  localStorage.setItem(TRANSLATION_BATCH_STORAGE_KEY, currentBatchId.value)
  window.dispatchEvent(new CustomEvent(TRANSLATION_BATCH_EVENT, { detail: { batchId: currentBatchId.value } }))
  fileUploadRef.value.submit()
}

function syncUploadFileCount(_file, fileList) {
  selectedUploadCount.value = Array.isArray(fileList) ? fileList.length : 0
}

function clearTranslationSession() {
  if (hasActiveJobs.value) {
    return
  }
  for (const jobKey of [...pollingTimers.keys()]) {
    stopPolling(jobKey)
  }
  translationJobs.value = []
  currentBatchId.value = ''
  sessionStorage.removeItem(TRANSLATION_BATCH_STORAGE_KEY)
  localStorage.removeItem(TRANSLATION_BATCH_STORAGE_KEY)
  previewDialogVisible.value = false
  previewLoading.value = false
  previewContent.value = ''
  previewJob.value = null
  fileUploadRef.value?.clearFiles()
  selectedUploadCount.value = 0
  ElMessage.success('已清空当前翻译文档')
}

function handleFileTranslate(options) {
  const job = createJob(options.file.name)
  const batchId = currentBatchId.value || createBatchId()
  if (!currentBatchId.value) {
    currentBatchId.value = batchId
    sessionStorage.setItem(TRANSLATION_BATCH_STORAGE_KEY, batchId)
    localStorage.setItem(TRANSLATION_BATCH_STORAGE_KEY, batchId)
    window.dispatchEvent(new CustomEvent(TRANSLATION_BATCH_EVENT, { detail: { batchId } }))
  }
  const formData = new FormData()
  formData.append('file', options.file)
  formData.append('engine', engine.value)
  formData.append('model', model.value)
  formData.append('source_lang', sourceLang.value)
  formData.append('target_lang', targetLang.value)
  formData.append('memory_bank', memoryBank.value || '')
  formData.append('batch_id', batchId)
  appendSelectedMemoryFileIds(formData)

  translationAPI.translateFile(formData).then(res => {
    updateJob(job.jobKey, {
      doc_id: res.data.doc_id,
      original_filename: res.data.original_filename || job.original_filename,
      status: 'processing',
      pollingCount: 0,
      error: ''
    })
    startPolling(job.jobKey, res.data.doc_id)
  }).catch(e => {
    const error = '提交翻译失败: ' + (e.response?.data?.detail || e.message)
    updateJob(job.jobKey, { status: 'error', error })
    ElMessage.error(error)
  })
}

function createJob(filename) {
  const job = {
    jobKey: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    doc_id: null,
    original_filename: filename,
    translated_filename: '',
    bilingual_filename: '',
    translated_preview: '',
    download_url: '',
    bilingual_download_url: '',
    status: 'submitting',
    error: '',
    pollingCount: 0,
    source_word_count: 0,
    ai_word_count: 0,
    memory_word_count: 0,
    self_check: null,
    memory_matches: []
  }
  translationJobs.value = [job, ...translationJobs.value]
  return job
}

async function restoreLatestBatchJobs() {
  const batchId = sessionStorage.getItem(TRANSLATION_BATCH_STORAGE_KEY) || localStorage.getItem(TRANSLATION_BATCH_STORAGE_KEY) || ''
  if (!batchId) return

  currentBatchId.value = batchId

  try {
    const res = await translationAPI.getDocs(0, 50, batchId)
    const docs = Array.isArray(res.data) ? res.data : []
    if (docs.length === 0) return

    translationJobs.value = docs.map((doc) => ({
      jobKey: `restored-${doc.id}`,
      doc_id: doc.id,
      original_filename: doc.filename,
      translated_filename: doc.translated_filename || '',
      bilingual_filename: doc.bilingual_filename || '',
      translated_preview: doc.translated_preview || '',
      download_url: doc.translated_filename ? `/api/translation/download/${doc.id}` : '',
      bilingual_download_url: doc.bilingual_filename ? `/api/translation/download/${doc.id}?variant=bilingual` : '',
      status: doc.translated_filename
        ? (String(doc.translated_filename).startsWith('ERROR:') ? 'error' : (String(doc.translated_filename).startsWith('CANCELED:') ? 'canceled' : 'completed'))
        : 'processing',
      error: String(doc.translated_filename || '').startsWith('ERROR:')
        ? String(doc.translated_filename).slice(6)
        : (String(doc.translated_filename || '').startsWith('CANCELED:') ? String(doc.translated_filename).slice(9) : ''),
      pollingCount: 0,
      source_word_count: Number(doc.source_word_count || 0),
      ai_word_count: Number(doc.ai_word_count || 0),
      memory_word_count: Number(doc.memory_word_count || 0),
      memory_matches: parseMemoryMatches(doc.memory_matches),
      self_check: doc.self_check_status
        ? { status: doc.self_check_status, summary: doc.self_check_summary || '', issues: null }
        : null
    }))

    for (const job of translationJobs.value) {
      if (job.status === 'processing' && job.doc_id) {
        startPolling(job.jobKey, job.doc_id)
      }
    }
  } catch (e) {
    console.error('恢复翻译任务失败', e)
  }
}

function createBatchId() {
  return `batch-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
}

function updateJob(jobKey, patch) {
  translationJobs.value = translationJobs.value.map(job => job.jobKey === jobKey ? { ...job, ...patch } : job)
}

function startPolling(jobKey, docId) {
  stopPolling(jobKey)

  const pollOnce = async () => {
    const currentJob = translationJobs.value.find(job => job.jobKey === jobKey)
    if (!currentJob) {
      stopPolling(jobKey)
      return
    }

    updateJob(jobKey, { pollingCount: currentJob.pollingCount + 3 })
    try {
      const res = await translationAPI.getFileStatus(docId, { _ts: Date.now() })
      const statusData = res.data
      if (statusData.status === 'completed') {
        stopPolling(jobKey)
        updateJob(jobKey, {
          doc_id: docId,
          original_filename: statusData.original_filename || '',
          translated_filename: statusData.translated_filename || '',
          bilingual_filename: statusData.bilingual_filename || '',
          translated_preview: statusData.translated_preview || currentJob.translated_preview || '',
          download_url: statusData.download_url || `/api/translation/download/${docId}`,
          bilingual_download_url: statusData.bilingual_download_url || '',
          status: 'completed',
          error: '',
          source_word_count: Number(statusData.source_word_count || 0),
          ai_word_count: Number(statusData.ai_word_count || 0),
          memory_word_count: Number(statusData.memory_word_count || 0),
          memory_matches: Array.isArray(statusData.memory_matches) ? statusData.memory_matches : [],
          self_check: statusData.self_check || null
        })
        window.dispatchEvent(new CustomEvent(TRANSLATION_STATS_EVENT, { detail: { batchId: currentBatchId.value, docId, status: 'completed' } }))
        ElMessage.success('文档翻译完成')
        return
      }

      if (statusData.status === 'error') {
        stopPolling(jobKey)
        const error = statusData.error || '翻译过程中发生错误'
        updateJob(jobKey, {
          status: 'error',
          error,
          source_word_count: Number(statusData.source_word_count || 0),
          ai_word_count: Number(statusData.ai_word_count || 0),
          memory_word_count: Number(statusData.memory_word_count || 0)
        })
        window.dispatchEvent(new CustomEvent(TRANSLATION_STATS_EVENT, { detail: { batchId: currentBatchId.value, docId, status: 'error' } }))
        ElMessage.error(error)
        return
      }

      if (statusData.status === 'canceled') {
        stopPolling(jobKey)
        updateJob(jobKey, {
          status: 'canceled',
          error: statusData.error || '翻译任务已停止',
          source_word_count: Number(statusData.source_word_count || 0),
          ai_word_count: Number(statusData.ai_word_count || 0),
          memory_word_count: Number(statusData.memory_word_count || 0)
        })
        ElMessage.info(statusData.error || '翻译任务已停止')
        return
      }

      updateJob(jobKey, {
        stage: statusData.stage || '',
        progress: Number(statusData.progress || 0)
      })

      // Safety net: backend deadline is 5 minutes by default; stop polling shortly after.
      if ((currentJob.pollingCount || 0) >= 8 * 60) {
        stopPolling(jobKey)
        const timeoutMessage = '翻译任务超时，请拆分文档后重试'
        updateJob(jobKey, { status: 'error', error: timeoutMessage })
        ElMessage.error(timeoutMessage)
        return
      }

      const timer = window.setTimeout(pollOnce, 3000)
      pollingTimers.set(jobKey, timer)
    } catch (e) {
      stopPolling(jobKey)
      updateJob(jobKey, { status: 'error', error: '查询翻译状态失败' })
      ElMessage.error('查询翻译状态失败')
    }
  }

  const timer = window.setTimeout(pollOnce, 3000)
  pollingTimers.set(jobKey, timer)
}

function stopPolling(jobKey) {
  const timer = pollingTimers.get(jobKey)
  if (timer) {
    clearInterval(timer)
    pollingTimers.delete(jobKey)
  }
}

function statusTagType(status) {
  if (status === 'completed') return 'success'
  if (status === 'canceled') return 'warning'
  if (status === 'error') return 'danger'
  return 'info'
}

function stageLabel(stage) {
  const labels = {
    preparing: '准备中',
    translating: '翻译中（记忆库匹配 + AI 补全）',
    saving: '保存结果中'
  }
  return labels[stage] || '处理中'
}

function statusLabel(job) {
  if (job.status === 'submitting') return '提交中'
  if (job.status === 'processing') return `翻译中 ${job.pollingCount}s`
  if (job.status === 'completed') return '已完成'
  if (job.status === 'canceled') return '已停止'
  if (job.status === 'error') return '失败'
  return '等待中'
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

function parseMemoryMatches(raw) {
  if (Array.isArray(raw)) return raw
  if (!raw) return []
  try {
    const parsed = JSON.parse(raw)
    return Array.isArray(parsed) ? parsed : []
  } catch (e) {
    return []
  }
}

function formatMatchRate(rate) {
  const value = Number(rate)
  if (!Number.isFinite(value)) return '—'
  return `${Number.isInteger(value) ? value : value.toFixed(1)}%`
}

function matchReasonLabel(reason) {
  const labels = {
    similarity_ranked: '整句模糊匹配',
    token_subsequence: '短语嵌入匹配'
  }
  return labels[reason] || '记忆库匹配'
}

function openMemoryMatches(job) {
  memoryMatchItems.value = Array.isArray(job?.memory_matches) ? job.memory_matches : []
  memoryMatchDialogVisible.value = true
}

async function openSelfCheck(job) {
  if (!job?.doc_id) return
  selfCheckDialogVisible.value = true
  selfCheckReport.value = job.self_check || null
  if (Array.isArray(job.self_check?.issues)) return

  selfCheckLoading.value = true
  try {
    const res = await translationAPI.getSelfCheck(job.doc_id)
    selfCheckReport.value = res.data
    updateJob(job.jobKey, { self_check: res.data })
  } catch (e) {
    ElMessage.error('加载自检报告失败')
  } finally {
    selfCheckLoading.value = false
  }
}

async function rerunSelfCheck(job) {
  if (!job?.doc_id) return
  selfCheckRunningKey.value = job.jobKey
  try {
    const res = await translationAPI.runSelfCheck(job.doc_id)
    selfCheckReport.value = res.data
    updateJob(job.jobKey, { self_check: res.data })
    selfCheckDialogVisible.value = true
    ElMessage.success(res.data.summary || '自检完成')
  } catch (error) {
    ElMessage.error(error.response?.data?.detail || '重新自检失败')
  } finally {
    selfCheckRunningKey.value = ''
  }
}

async function cancelTranslationJob(job) {
  if (!job?.doc_id) return

  try {
    const res = await translationAPI.cancelFileTranslation(job.doc_id)
    stopPolling(job.jobKey)
    updateJob(job.jobKey, {
      status: res.data.status === 'completed' ? 'completed' : 'canceled',
      translated_filename: res.data.translated_filename || job.translated_filename,
      translated_preview: res.data.translated_preview || job.translated_preview,
      download_url: res.data.download_url || job.download_url,
      error: res.data.error || '翻译任务已停止',
      source_word_count: Number(res.data.source_word_count || 0),
      ai_word_count: Number(res.data.ai_word_count || 0),
      memory_word_count: Number(res.data.memory_word_count || 0)
    })
    ElMessage.info(res.data.status === 'completed' ? '翻译已完成，无法停止' : '翻译任务已停止')
  } catch (e) {
    ElMessage.error('停止翻译失败')
  }
}

function downloadTranslatedFile(job) {
  if (!job?.download_url) return
  translationAPI.downloadTranslatedDoc(job.doc_id, job.translated_filename || job.original_filename)
    .catch(async (error) => {
      const message = await getBlobErrorMessage(error, '下载译文失败')
      ElMessage.error(message)
    })
}

async function downloadBilingualFile(job, order = 'source') {
  if (!job?.doc_id) return
  exportingJobKey.value = job.jobKey
  try {
    const sourceName = String(job.translated_filename || job.original_filename || 'document.docx')
    await translationAPI.downloadBilingualDoc(
      job.doc_id,
      bilingualDownloadFilename(sourceName, order),
      order
    )
    ElMessage.success('双语对照文档已开始下载')
  } catch (error) {
    const message = await getBlobErrorMessage(error, '导出双语对照失败')
    ElMessage.error(message)
  } finally {
    exportingJobKey.value = ''
  }
}

function handleDownloadCommand(job, command) {
  if (command === 'translated') {
    downloadTranslatedFile(job)
    return
  }
  downloadBilingualFile(job, command === 'target-source' ? 'target' : 'source')
}

// Only Office-like formats can be exported as true bilingual layouts.
const BILINGUAL_FORMATS = ['docx', 'doc', 'xlsx', 'xls', 'pptx', 'ppt']

function bilingualSupported(job) {
  const name = String(job?.original_filename || job?.translated_filename || '')
  const extension = name.split('.').pop().toLowerCase()
  return BILINGUAL_FORMATS.includes(extension)
}

async function openTranslatedPreview(job) {
  if (!job?.doc_id) return
  previewDialogVisible.value = true
  previewLoading.value = true
  previewJob.value = job
  previewContent.value = job.translated_preview || ''

  try {
    const res = await translationAPI.previewTranslatedDoc(job.doc_id)
    previewContent.value = res.data?.content || job.translated_preview || ''
    updateJob(job.jobKey, {
      translated_preview: previewContent.value,
      translated_filename: res.data?.translated_filename || job.translated_filename,
    })
    previewJob.value = translationJobs.value.find(item => item.jobKey === job.jobKey) || job
  } catch (e) {
    ElMessage.error('加载译文预览失败')
  } finally {
    previewLoading.value = false
  }
}
</script>

<style scoped>
.doc-translate-container {
  padding: 0;
  max-width: 1400px;
  margin: 0 auto;
}

.page-header {
  margin-bottom: 24px;
}

.page-title {
  font-size: 22px;
  font-weight: 600;
  color: #1f2937;
  margin-bottom: 4px;
}

.page-desc {
  font-size: 14px;
  color: #6b7280;
}

.memory-library-hint {
  font-size: 12px;
  color: #94a3b8;
  line-height: 1.5;
  margin-top: 6px;
}

.content-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 20px;
  align-items: stretch;
}

.left-panel, .right-panel {
  display: flex;
  flex-direction: column;
}

.source-card {
  flex: 1;
  display: flex;
  flex-direction: column;
}

.source-card :deep(.el-card__body) {
  flex: 1;
  display: flex;
  flex-direction: column;
}

.result-card {
  flex: 1;
  display: flex;
  flex-direction: column;
}

.result-card :deep(.el-card__body) {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.translated-file-meta {
  margin-bottom: 12px;
  color: #6b7280;
  font-size: 13px;
}

.preview-meta {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 12px;
  color: #6b7280;
  font-size: 13px;
}

.preview-content {
  max-height: 60vh;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
  margin: 0;
  padding: 16px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fafafa;
  color: #111827;
  line-height: 1.7;
}

.config-horizontal {
  margin-bottom: 16px;
}

.config-form-inline {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
}

.config-form-inline :deep(.el-form-item) {
  margin-bottom: 4px;
}

.model-status-hint {
  display: inline-flex;
  align-items: center;
  min-height: 32px;
  font-size: 12px;
  color: #6b7280;
}

.swap-icon {
  margin: 0 4px;
  cursor: pointer;
  color: var(--el-color-primary);
  font-size: 16px;
  vertical-align: middle;
  transform: rotate(90deg);
}
.swap-icon:hover {
  color: var(--el-color-primary-light-3);
}

.card-header-title {
  font-size: 15px;
  font-weight: 600;
  color: #1f2937;
}

.config-card {
  margin-bottom: 16px;
}

.file-upload-area {
  text-align: center;
}

.upload-dragger :deep(.el-upload-dragger) {
  border-radius: 12px;
  border: 2px dashed #bfdbfe;
  background: #f8fafc;
  padding: 40px 20px;
}

.upload-dragger :deep(.el-upload-dragger:hover) {
  border-color: #3b82f6;
  background: #eff6ff;
}

.upload-icon {
  font-size: 40px;
  color: #3b82f6;
  margin-bottom: 12px;
}

.upload-title {
  font-size: 15px;
  color: #374151;
  margin-bottom: 6px;
}

.upload-hint {
  font-size: 13px;
  color: #9ca3af;
}

.upload-tip {
  margin-top: 8px;
  font-size: 13px;
  line-height: 1.6;
  color: #d97706;
}

.upload-submit-btn {
  margin-top: 16px;
  width: 100%;
}

.upload-submit-row {
  margin-top: 16px;
  display: flex;
  align-items: center;
  gap: 8px;
}

.upload-submit-row .upload-submit-btn {
  margin-top: 0;
  flex: 1;
  width: auto;
}

.upload-clear-btn {
  flex-shrink: 0;
}

.result-empty {
  text-align: center;
  padding: 60px 20px;
  color: #9ca3af;
}

.empty-icon {
  font-size: 48px;
  margin-bottom: 12px;
}

.result-loading {
  text-align: center;
  padding: 60px 20px;
  color: #6b7280;
}

.result-loading-inline {
  padding: 20px;
}

.stop-job-btn {
  margin-top: 12px;
}

.translation-progress {
  max-width: 420px;
  margin: 0 auto;
}

.translation-stage {
  display: block;
  margin-top: 6px;
  font-size: 12px;
  color: #6b7280;
}

.loading-spinner {
  width: 36px;
  height: 36px;
  border: 3px solid #dbeafe;
  border-top: 3px solid #2563eb;
  border-radius: 50%;
  animation: spin 1s linear infinite;
  margin: 0 auto 16px;
}

@keyframes spin {
  0% { transform: rotate(0deg); }
  100% { transform: rotate(360deg); }
}

.result-content {
  padding: 20px 0;
}

.result-error {
  padding: 20px 0;
}

.result-list {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.result-item {
  border: 1px solid #e5e7eb;
  border-radius: 12px;
  padding: 16px;
  background: #fff;
}

.result-item-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.result-item-name {
  font-size: 14px;
  font-weight: 600;
  color: #111827;
  word-break: break-all;
}

.result-item-meta {
  margin-top: 4px;
  font-size: 12px;
  color: #6b7280;
}

.result-usage-stats {
  display: flex;
  justify-content: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
  font-size: 13px;
  color: #4b5563;
}

.memory-match-summary {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: -4px 0 12px;
  font-size: 13px;
  color: #6b7280;
}

.memory-match-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: 62vh;
  overflow-y: auto;
}

.memory-match-card {
  padding: 14px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  background: #fff;
}

.memory-match-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}

.memory-match-reason {
  font-size: 12px;
  color: #6b7280;
}

.memory-match-row {
  margin-top: 8px;
}

.memory-match-label {
  display: block;
  margin-bottom: 4px;
  font-size: 12px;
  color: #6b7280;
}

.memory-match-text {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: #f9fafb;
  font-size: 13px;
  line-height: 1.6;
  color: #111827;
  word-break: break-word;
}

.memory-match-hint {
  margin: 10px 0 0;
  font-size: 12px;
  color: #b45309;
}

.self-check-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 10px 12px;
  margin-bottom: 12px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  background: #f9fafb;
}

.self-check-bar.is-warning {
  border-color: #fcd34d;
  background: #fffbeb;
}

.self-check-bar.is-failed {
  border-color: #fca5a5;
  background: #fef2f2;
}

.self-check-info {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.self-check-summary {
  font-size: 13px;
  color: #4b5563;
}

.self-check-actions {
  display: flex;
  align-items: center;
  gap: 4px;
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

@media (max-width: 1024px) {
  .content-grid {
    grid-template-columns: 1fr;
  }
}
</style>
