<template>
  <div class="translate-container">
    <div class="page-header">
      <h2 class="page-title">文本翻译</h2>
      <p class="page-desc">支持 AI、AI + 记忆库、仅记忆库三种模式，记忆库配置可从知识库资源库调用</p>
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
            <el-select v-model="model" placeholder="选择AI模型" style="width: 180px" :loading="providerLoading">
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
            <span class="card-header-title">翻译内容</span>
          </template>
          <div class="text-input-area" @paste="handlePasteImage">
            <div class="source-composer">
              <div v-if="pastedImages.length" class="pasted-image-list">
                <figure v-for="item in pastedImages" :key="item.id" class="pasted-image-item">
                  <img :src="item.url" :alt="item.name" />
                </figure>
              </div>
              <div v-if="ocrRecognizing" class="ocr-progress">正在识别图片文字...</div>
            <el-input
              v-model="inputText"
              type="textarea"
              :rows="14"
              placeholder="请输入需要翻译的文本，或直接粘贴图片识别原文..."
              resize="none"
            />
            </div>
            <div class="input-actions">
              <span class="char-count">{{ ocrRecognizing ? '正在识别图片文字...' : `${inputText.length} 字符` }}</span>
              <div class="input-action-buttons">
                <el-button type="primary" :loading="translating || ocrRecognizing" @click="translateText" :disabled="!inputText.trim() || ocrRecognizing">
                  <el-icon><Switch /></el-icon>
                  开始翻译
                </el-button>
                <el-button :disabled="translating || ocrRecognizing || !canClearTranslation" @click="clearTranslationSession">
                  <el-icon><Delete /></el-icon>
                  清空
                </el-button>
              </div>
            </div>
          </div>
        </el-card>
      </div>

      <div class="right-panel">
        <el-card class="result-card" shadow="never">
          <template #header>
            <div class="card-header-row">
              <span class="card-header-title">翻译结果</span>
              <div v-if="result" class="result-meta">
                <el-tag v-if="resultSourceTag" :type="resultSourceTag.type" size="small">{{ resultSourceTag.label }}</el-tag>
                <el-tag v-if="fuzzyMatchSummary" type="warning" size="small">{{ fuzzyMatchSummary }}</el-tag>
                <div class="result-usage-stats">
                  <span>总字数 {{ Number(result.source_word_count || 0).toLocaleString() }}</span>
                  <span>AI {{ Number(result.ai_word_count || 0).toLocaleString() }}</span>
                  <span>记忆库 {{ Number(result.memory_word_count || 0).toLocaleString() }}</span>
                </div>
              </div>
            </div>
          </template>

          <div v-if="!result && !translating" class="result-empty">
            <el-icon class="empty-icon"><Document /></el-icon>
            <p>翻译结果将显示在这里</p>
            <p class="sub-hint">选择翻译引擎并输入内容后点击开始翻译</p>
          </div>

          <div v-if="translating" class="result-loading">
            <div class="loading-spinner"></div>
            <p>正在翻译中，请稍候...</p>
          </div>

          <div v-if="result && !translating" class="result-content">
            <div class="result-usage-stats result-usage-stats-panel">
              <span>总字数 {{ Number(result.source_word_count || 0).toLocaleString() }}</span>
              <span>AI {{ Number(result.ai_word_count || 0).toLocaleString() }}</span>
              <span>记忆库 {{ Number(result.memory_word_count || 0).toLocaleString() }}</span>
            </div>
            <el-input
              v-if="editingResult"
              v-model="translatedDraft"
              type="textarea"
              :rows="10"
              resize="none"
              class="translated-editor"
            />
            <div
              v-else
              class="result-text translated-text"
              :class="{ 'has-fuzzy-match': fuzzyMatches.length > 0 }"
              v-html="highlightedTranslatedHtml"
            />
            <div v-if="!editingResult && fuzzyMatches.length" class="fuzzy-match-list">
              <div v-for="(item, index) in fuzzyMatches" :key="index" class="fuzzy-match-card">
                <div class="fuzzy-match-head">
                  <el-tag type="warning" size="small">匹配率 {{ formatMatchRate(item.match_rate) }}</el-tag>
                  <span class="fuzzy-match-reason">{{ matchReasonLabel(item.reason) }}</span>
                </div>
                <div class="fuzzy-match-row">
                  <span class="fuzzy-match-label">当前原文</span>
                  <p class="fuzzy-match-text" v-html="renderDiffHtml(item.source_spans)"></p>
                </div>
                <div class="fuzzy-match-row">
                  <span class="fuzzy-match-label">记忆库原文</span>
                  <p class="fuzzy-match-text" v-html="renderDiffHtml(item.candidate_spans)"></p>
                </div>
                <p class="fuzzy-match-hint">黄色/红色标记是与记忆库不一致的内容，请据此核对并修改译文。</p>
              </div>
            </div>
            <div class="memory-write-section">
              <span class="memory-write-label">写入目标记忆库</span>
              <el-select
                v-model="memoryWriteFileId"
                placeholder="请选择知识库管理 > 资源库 > 记忆库 下的 Excel 文件"
                filterable
                clearable
                :loading="memoryLibraryLoading"
                class="memory-write-select"
              >
                <el-option v-for="file in writableMemoryLibraryFiles" :key="file.id" :label="file.label" :value="file.id" />
              </el-select>
            </div>
            <div class="result-actions">
              <el-button v-if="!editingResult" size="small" @click="startEditResult">
                <el-icon><EditPen /></el-icon>
                编辑译文
              </el-button>
              <el-button v-if="editingResult" size="small" type="primary" @click="saveEditedResult">
                <el-icon><Check /></el-icon>
                保存修改
              </el-button>
              <el-button v-if="editingResult" size="small" @click="cancelEditResult">
                <el-icon><Close /></el-icon>
                取消编辑
              </el-button>
              <el-button size="small" type="success" :loading="writingMemory" :disabled="!canWriteMemory" @click="writeToMemoryLibrary">
                <el-icon><Plus /></el-icon>
                写入记忆库
              </el-button>
              <el-button size="small" @click="copyResult">
                <el-icon><CopyDocument /></el-icon>
                复制译文
              </el-button>
              <el-dropdown
                trigger="click"
                :disabled="exportingBilingual"
                @command="handleDownloadCommand"
              >
                <el-button size="small" :loading="exportingBilingual">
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
                    <el-dropdown-item command="source-target" divided>
                      <el-icon><Sort /></el-icon>
                      原文在上，译文在下
                    </el-dropdown-item>
                    <el-dropdown-item command="target-source">
                      <el-icon><Sort /></el-icon>
                      译文在上，原文在下
                    </el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
            <p class="memory-write-hint">写入记忆库会追加到【知识库管理】>【资源库】>【记忆库】下当前选中的 Excel 文件。</p>
            <p v-if="writableMemoryLibraryFiles.length === 0" class="memory-write-warning">当前路径下还没有可写入的 Excel 记忆库文件。</p>
            <p v-else-if="!memoryWriteFileId" class="memory-write-warning">请选择一个 Excel 记忆库文件后再写入。</p>
          </div>
        </el-card>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, onMounted, onUnmounted } from 'vue'
import { ElMessage } from 'element-plus'
import { Switch, Document, CopyDocument, Download, EditPen, Check, Close, Plus, Sort, Delete, ArrowDown } from '@element-plus/icons-vue'
import { knowledgeAPI, translationAPI, getAPIErrorMessage, getBlobErrorMessage, getKnowledgeLoadErrorMessage } from '@/api'
import { TRANSLATION_STATS_EVENT } from '@/constants/events'
import { extractMemoryLibraryFiles } from '@/utils/memoryLibrary'
import {
  buildAvailableTranslationModels,
  FALLBACK_TRANSLATION_MODELS,
  getTranslationProviderHint,
  TRANSLATION_SOURCE_LANGUAGE_OPTIONS,
  TRANSLATION_TARGET_LANGUAGE_OPTIONS
} from '@/utils/translationOptions'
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
const memoryWriteFileId = ref(null)
const memoryLibraryFiles = ref([])
const memoryLibraryLoading = ref(false)
const inputText = ref('')
const translating = ref(false)
const ocrRecognizing = ref(false)
const result = ref(null)
const editingResult = ref(false)
const translatedDraft = ref('')
const exportingBilingual = ref(false)
const writingMemory = ref(false)
const writableMemoryFileTypes = ['xlsx', 'xlsm', 'xltx', 'xltm']

const pastedImages = ref([])
const canClearTranslation = computed(() => Boolean(inputText.value.trim() || pastedImages.value.length || result.value || editingResult.value || translatedDraft.value))

const writableMemoryLibraryFiles = computed(() => {
  return memoryLibraryFiles.value.filter(file => writableMemoryFileTypes.includes(String(file.fileType || '').toLowerCase()))
})

function syncWritableMemorySelection(preferredIds = []) {
  const writableFiles = writableMemoryLibraryFiles.value
  const normalizedPreferredIds = Array.isArray(preferredIds)
    ? preferredIds.map(id => String(id))
    : []
  const preferredMatches = writableFiles.filter(file => normalizedPreferredIds.includes(String(file.id)))

  if (preferredMatches.length === 1) {
    memoryWriteFileId.value = preferredMatches[0].id
    return
  }

  const current = memoryWriteFileId.value == null || memoryWriteFileId.value === ''
    ? null
    : writableFiles.find(file => String(file.id) === String(memoryWriteFileId.value))

  if (current) {
    return
  }

  if (writableFiles.length === 1) {
    memoryWriteFileId.value = writableFiles[0].id
    return
  }

  memoryWriteFileId.value = null
}

const selectedMemoryWriteFile = computed(() => {
  const currentId = memoryWriteFileId.value
  if (currentId == null || currentId === '') {
    return null
  }
  return writableMemoryLibraryFiles.value.find(file => String(file.id) === String(currentId)) || null
})
const canWriteMemory = computed(() => Boolean(selectedMemoryWriteFile.value))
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
const currentTranslatedText = computed(() => editingResult.value ? translatedDraft.value : (result.value?.translated || ''))
const resultSourceTag = computed(() => {
  const fromMemory = Boolean(result.value?.from_memory)
  const fromAi = Boolean(result.value?.from_ai)
  if (fromMemory && fromAi) {
    return { type: 'info', label: 'AI+记忆库' }
  }
  if (fromMemory) {
    return { type: 'success', label: '来自记忆库' }
  }
  if (fromAi) {
    return { type: 'warning', label: '来自AI引擎' }
  }
  return null
})

const fuzzyMatches = computed(() => {
  const items = Array.isArray(result.value?.memory_matches) ? result.value.memory_matches : []
  return items.filter((item) => {
    const rate = Number(item?.match_rate)
    if (Number.isFinite(rate) && rate < 100) {
      return true
    }
    return String(item?.source_text || '').trim() !== String(item?.candidate_text || '').trim()
  })
})

const fuzzyMatchSummary = computed(() => {
  const items = fuzzyMatches.value
  if (!items.length) {
    return ''
  }
  if (items.length === 1) {
    return `匹配率 ${formatMatchRate(items[0].match_rate)}`
  }
  const lowest = Math.min(...items.map((item) => Number(item.match_rate) || 0))
  return `${items.length} 处非完全匹配，最低 ${formatMatchRate(lowest)}`
})

const highlightedTranslatedHtml = computed(() => highlightTranslatedText(currentTranslatedText.value, fuzzyMatches.value))

function escapeHtml(value) {
  return String(value || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function formatMatchRate(rate) {
  const value = Number(rate)
  if (!Number.isFinite(value)) {
    return '—'
  }
  return `${Number.isInteger(value) ? value : value.toFixed(1)}%`
}

function matchReasonLabel(reason) {
  const labels = {
    similarity_ranked: '整句模糊匹配',
    token_subsequence: '短语嵌入匹配'
  }
  return labels[reason] || '记忆库匹配'
}

function renderDiffHtml(spans) {
  if (!Array.isArray(spans) || !spans.length) {
    return ''
  }
  return spans.map((span) => {
    const text = escapeHtml(span.text)
    const tag = span.tag || 'equal'
    if (tag === 'equal') {
      return text
    }
    return `<mark class="diff-${tag}">${text}</mark>`
  }).join('')
}

function highlightTranslatedText(text, matches) {
  const source = String(text || '')
  if (!source) {
    return ''
  }
  const leftovers = []
  for (const item of matches || []) {
    for (const fragment of item.leftover_fragments || []) {
      if (fragment) {
        leftovers.push(fragment)
      }
    }
  }
  leftovers.sort((a, b) => b.length - a.length)
  if (!leftovers.length) {
    return escapeHtml(source)
  }
  const pattern = leftovers.map((item) => item.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')
  const splitter = new RegExp(`(${pattern})`, 'g')
  return source.split(splitter).map((part) => {
    if (leftovers.includes(part)) {
      return `<mark class="diff-leftover">${escapeHtml(part)}</mark>`
    }
    return escapeHtml(part)
  }).join('')
}

onMounted(async () => {
  await Promise.all([loadMemoryBanks(), loadMemoryLibraryFiles(), loadProviders()])
})

onUnmounted(() => {
  revokePastedImages()
})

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
    syncWritableMemorySelection(memoryFileIds.value)
  } catch (e) {
    memoryLibraryFiles.value = []
    memoryWriteFileId.value = null
    ElMessage.warning(getKnowledgeLoadErrorMessage(e, '加载记忆库配置失败'))
  } finally {
    memoryLibraryLoading.value = false
  }
}

function onEngineChange(val) {
  syncSelectedModel()
}

function revokePastedImages() {
  pastedImages.value.forEach(item => {
    if (item.url) {
      URL.revokeObjectURL(item.url)
    }
  })
  pastedImages.value = []
}

function clearTranslationSession() {
  if (translating.value || ocrRecognizing.value) {
    return
  }
  inputText.value = ''
  revokePastedImages()
  result.value = null
  editingResult.value = false
  translatedDraft.value = ''
  ElMessage.success('已清空当前翻译内容')
}

function getPastedImageFile(event) {
  const items = Array.from(event.clipboardData?.items || [])
  const imageItem = items.find(item => item.type && item.type.startsWith('image/'))
  return imageItem ? imageItem.getAsFile() : null
}

async function handlePasteImage(event) {
  const file = getPastedImageFile(event)
  if (!file) {
    return
  }
  event.preventDefault()
  if (ocrRecognizing.value || translating.value) {
    ElMessage.info('正在处理中，请稍后再粘贴图片')
    return
  }
  const filename = file.name && file.name.includes('.') ? file.name : 'pasted-image.png'
  pastedImages.value.push({
    id: `${Date.now()}-${Math.random().toString(16).slice(2)}`,
    url: URL.createObjectURL(file),
    name: filename
  })
  ocrRecognizing.value = true
  try {
    const formData = new FormData()
    formData.append('file', file, filename)
    const { data } = await translationAPI.ocrImage(formData)
    const text = String(data?.text || '').trim()
    if (!text) {
      ElMessage.warning('图片中未识别到文字')
      return
    }
    const current = inputText.value.trimEnd()
    inputText.value = current ? `${current}\n\n${text}` : text
    ElMessage.success('图片文字已识别并填入翻译内容')
  } catch (error) {
    ElMessage.error(getAPIErrorMessage(error, '图片文字识别失败'))
  } finally {
    ocrRecognizing.value = false
  }
}

async function translateText() {
  if (ocrRecognizing.value) {
    return
  }
  if (!inputText.value.trim()) {
    ElMessage.warning('请输入翻译内容')
    return
  }
  translating.value = true
  result.value = null
  try {
    const res = await translationAPI.translate({
      content: inputText.value,
      engine: engine.value,
      model: model.value,
      source_lang: sourceLang.value,
      target_lang: targetLang.value,
      memory_bank: memoryBank.value || null,
      memory_file_ids: memoryFileIds.value
    })
    result.value = res.data
    translatedDraft.value = res.data.translated || ''
    editingResult.value = false
    syncWritableMemorySelection(memoryFileIds.value)
    window.dispatchEvent(new CustomEvent(TRANSLATION_STATS_EVENT))
    ElMessage.success('翻译完成')
  } catch (e) {
    ElMessage.error('翻译失败: ' + (e.response?.data?.detail || e.message))
  } finally {
    translating.value = false
  }
}

function startEditResult() {
  translatedDraft.value = result.value?.translated || ''
  editingResult.value = true
}

function saveEditedResult() {
  const nextText = translatedDraft.value.trim()
  if (!nextText) {
    ElMessage.warning('译文内容不能为空')
    return
  }
  result.value = {
    ...result.value,
    translated: translatedDraft.value
  }
  editingResult.value = false
  ElMessage.success('译文修改已保存')
}

function cancelEditResult() {
  translatedDraft.value = result.value?.translated || ''
  editingResult.value = false
}

async function writeToMemoryLibrary() {
  if (!result.value?.original?.trim()) {
    ElMessage.warning('当前没有可写入的原文')
    return
  }
  if (!memoryWriteFileId.value) {
    ElMessage.warning('请先选择记忆库配置文件')
    return
  }
  if (!selectedMemoryWriteFile.value) {
    ElMessage.warning('请选择可写入的 Excel 记忆库文件')
    return
  }

  const translatedText = currentTranslatedText.value.trim()
  if (!translatedText) {
    ElMessage.warning('当前没有可写入的译文')
    return
  }

  writingMemory.value = true
  try {
    await translationAPI.writeMemoryFileEntry({
      memory_file_id: memoryWriteFileId.value,
      source_text: result.value.original,
      translated_text: currentTranslatedText.value,
      source_lang: sourceLang.value,
      target_lang: targetLang.value
    })
    const targetName = selectedMemoryWriteFile.value?.name || '选中的记忆库 Excel 文件'
    ElMessage.success(`已写入 ${targetName}`)
  } catch (e) {
    ElMessage.error('写入记忆库失败: ' + (e.response?.data?.detail || e.message))
  } finally {
    writingMemory.value = false
  }
}

function copyResult() {
  if (currentTranslatedText.value) {
    navigator.clipboard.writeText(currentTranslatedText.value).then(() => {
      ElMessage.success('已复制到剪贴板')
    }).catch(() => {
      ElMessage.error('复制失败')
    })
  }
}

function downloadResult() {
  if (currentTranslatedText.value) {
    const blob = new Blob([currentTranslatedText.value], { type: 'text/plain;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `translation_${Date.now()}.txt`
    a.click()
    URL.revokeObjectURL(url)
  }
}

async function downloadBilingualResult(order = 'source') {
  const originalText = String(result.value?.original || '').trim()
  const translatedText = String(currentTranslatedText.value || '').trim()
  if (!originalText && !translatedText) {
    ElMessage.warning('当前没有可导出的内容')
    return
  }
  exportingBilingual.value = true
  try {
    await translationAPI.downloadBilingualText({
      source_text: originalText,
      translated_text: translatedText,
      source_lang: sourceLang.value,
      target_lang: targetLang.value,
      filename: 'text',
      order
    }, `translate_${Date.now()}_${order === 'target' ? '译文-原文' : '原文-译文'}.docx`)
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
    downloadResult()
    return
  }
  downloadBilingualResult(command === 'target-source' ? 'target' : 'source')
}
</script>

<style scoped>
.translate-container {
  padding: 0;
  max-width: 1400px;
  margin: 0 auto;
}

.page-header {
  margin-bottom: 16px;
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
  overflow: hidden;
}

.card-header-title {
  font-size: 15px;
  font-weight: 600;
  color: #1f2937;
}

.card-header-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.text-input-area {
  flex: 1;
  display: flex;
  flex-direction: column;
}

.source-composer {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 320px;
  border: 1px solid #dcdfe6;
  border-radius: 8px;
  background: #fff;
  overflow: auto;
}

.pasted-image-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 12px 0;
}

.pasted-image-item {
  margin: 0;
}

.pasted-image-item img {
  display: block;
  max-width: 100%;
  max-height: 240px;
  width: auto;
  height: auto;
  object-fit: contain;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #f8fafc;
}

.ocr-progress {
  margin: 8px 12px 0;
  font-size: 13px;
  color: #2563eb;
}

.text-input-area :deep(.el-textarea) {
  flex: 1;
}

.text-input-area :deep(.el-textarea__inner) {
  border: none;
  box-shadow: none;
  border-radius: 0 0 8px 8px;
  font-size: 14px;
  line-height: 1.7;
  height: auto !important;
  min-height: 180px;
}

.input-actions {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-top: 12px;
}

.input-action-buttons {
  display: flex;
  align-items: center;
  gap: 8px;
}

.char-count {
  font-size: 13px;
  color: #9ca3af;
}

.result-meta {
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
}

.result-usage-stats {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  font-size: 12px;
  color: #6b7280;
}

.result-usage-stats-panel {
  margin-bottom: 12px;
  padding: 10px 12px;
  border-radius: 8px;
  background: #f8fafc;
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

.sub-hint {
  font-size: 13px;
  margin-top: 6px;
  color: #c0c4cc;
}

.result-loading {
  text-align: center;
  padding: 60px 20px;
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
  flex: 1;
  display: flex;
  flex-direction: column;
}

.translated-editor :deep(.el-textarea__inner) {
  min-height: 220px;
  border-radius: 8px;
  line-height: 1.8;
}

.translated-text {
  background: #f8fafc;
  border-radius: 8px;
  padding: 16px;
  font-size: 14px;
  line-height: 1.8;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 420px;
  overflow-y: auto;
  color: #1f2937;
  flex: 1;
}

.translated-text.has-fuzzy-match {
  border: 1px solid #fbbf24;
  background: #fffbeb;
}

.translated-text :deep(mark),
.fuzzy-match-text :deep(mark) {
  padding: 0 2px;
  border-radius: 3px;
  color: inherit;
}

.diff-replace,
.diff-delete {
  background: #fecaca;
  box-shadow: inset 0 -1px 0 #ef4444;
}

.diff-insert {
  background: #bbf7d0;
  box-shadow: inset 0 -1px 0 #22c55e;
}

.diff-leftover {
  background: #fde68a;
  box-shadow: inset 0 -1px 0 #d97706;
}

.fuzzy-match-list {
  margin-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.fuzzy-match-card {
  border: 1px solid #fde68a;
  background: #fffbeb;
  border-radius: 8px;
  padding: 12px;
}

.fuzzy-match-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.fuzzy-match-reason {
  font-size: 12px;
  color: #92400e;
}

.fuzzy-match-row {
  margin-top: 6px;
}

.fuzzy-match-label {
  display: block;
  font-size: 12px;
  color: #78716c;
  margin-bottom: 4px;
}

.fuzzy-match-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.7;
  color: #1f2937;
  white-space: pre-wrap;
  word-break: break-word;
}

.fuzzy-match-hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: #b45309;
  line-height: 1.5;
}

.memory-write-section {
  margin-top: 16px;
}

.memory-write-label {
  display: block;
  margin-bottom: 8px;
  font-size: 13px;
  color: #374151;
  font-weight: 500;
}

.memory-write-select {
  width: 100%;
}

.result-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 16px;
}

.memory-write-hint {
  margin-top: 12px;
  font-size: 12px;
  line-height: 1.6;
  color: #64748b;
}

.memory-write-warning {
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.6;
  color: #d97706;
}

.memory-library-hint {
  font-size: 12px;
  color: #94a3b8;
  line-height: 1.5;
  margin-top: 6px;
}

@media (max-width: 1024px) {
  .content-grid {
    grid-template-columns: 1fr;
  }
}
</style>
