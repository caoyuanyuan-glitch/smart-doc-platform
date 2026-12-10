<template>
  <div class="convert-container">
    <div v-if="currentView === 'convert'">
      <h2 class="page-title">格式转换</h2>

      <div v-if="converting || taskResult" class="panel">
        <div class="panel-header">
          <span>{{ converting ? '转换进度' : '转换结果' }}</span>
          <el-button v-if="converting" size="small" @click="cancelPolling">停止查看</el-button>
        </div>
        <el-steps :active="activeStep" finish-status="success" align-center class="pipeline-steps">
          <el-step
            v-for="(step, idx) in pipelineSteps"
            :key="idx"
            :title="step.name"
            :status="step.status === 'failed' ? 'error' : (idx < activeStep ? 'success' : (idx === activeStep && converting ? 'process' : 'wait'))"
          >
            <template #description>
              <span v-if="step.status === 'processing'">进行中...</span>
              <span v-else-if="step.status === 'done'">完成</span>
              <span v-else-if="step.status === 'failed'">失败</span>
            </template>
          </el-step>
        </el-steps>
        <div v-if="converting" class="progress-compact">
          <el-progress :percentage="taskProgress" :color="progressColor" :stroke-width="8" />
        </div>

        <div v-if="taskResult && converting === false" class="result-section">
          <div v-if="taskResult.overall === 'passed'" class="result-banner success">
            <el-icon><CircleCheck /></el-icon>
            <span v-if="conversionDetail.length">转换完成！共生成 {{ conversionDetail.length }} 个{{ resultItemLabel }}，点击下方下载{{ downloadSuffixLabel }}</span>
            <span v-else>转换完成！点击下方下载{{ downloadSuffixLabel }}</span>
          </div>
          <div v-else-if="taskResult.overall === 'failed'" class="result-banner warning">
            <el-icon><Warning /></el-icon>
            <span>转换失败{{ convertError ? '：' + convertError : '，请检查源文件、模板后再次转换' }}</span>
          </div>
          <div v-else-if="taskResult.overall === 'detached'" class="result-banner warning">
            <el-icon><Warning /></el-icon>
            <span>已停止查看，任务仍在后台进行，可在转换历史查看结果</span>
          </div>
          <div v-else class="result-banner warning">
            <el-icon><Warning /></el-icon>
            <span>转换完成，但存在验证警告</span>
          </div>

          <div v-if="report && report.checks && report.checks.length" class="verify-report">
            <h4>验证报告</h4>
            <div v-if="report.active_rules && report.active_rules.length" class="active-rules">
              <p>本次生效规则 {{ report.active_rules.length }} 条</p>
              <ul>
                <li v-for="rule in report.active_rules" :key="rule.rule_number">
                  <span class="rule-num">{{ rule.rule_number }}</span>
                  <span class="rule-cat">{{ rule.category }}</span>
                  {{ rule.description }}
                </li>
              </ul>
            </div>
            <div
              v-for="(item, idx) in report.checks"
              :key="idx"
              class="check-item"
              :class="{
                'check-pass': item.status === 'passed',
                'check-warn': item.status === 'warning',
                'check-fail': item.status === 'failed'
              }"
            >
              <span>{{ checkStatusLabel(item.status) }} {{ item.name }}</span>
              <span v-if="item.detail" class="check-detail">{{ item.detail }}</span>
            </div>
          </div>

          <div v-if="conversionDetail.length" class="topic-list">
            <h4>生成条目（{{ conversionDetail.length }}）</h4>
            <el-table :data="conversionDetail" size="small" border max-height="280">
              <el-table-column prop="source_section" label="源章节" min-width="160" />
              <el-table-column prop="target_type" label="类型" width="120" />
              <el-table-column prop="topic_file" label="输出文件" min-width="160" />
            </el-table>
          </div>

          <div class="result-actions">
            <div v-if="taskResult.overall === 'passed' || packageReady" class="download-row">
              <span class="download-label">文件名：</span>
              <el-input v-model="customFilename" size="small" style="width: 260px;" :placeholder="downloadPlaceholder" />
              <span class="download-ext">{{ downloadExtLabel }}</span>
              <el-button type="primary" @click="downloadZip" :disabled="!customFilename.trim()">
                <el-icon><Download /></el-icon>
                {{ downloadButtonLabel }}
              </el-button>
            </div>
            <el-button @click="resetConvert">
              <el-icon><Refresh /></el-icon>
              {{ sourceFiles.length ? '用当前文件再转一次' : '重新转换' }}
            </el-button>
            <el-button @click="changeSource">更换文件</el-button>
          </div>

          <div v-if="showConvertFeedback" class="feedback-panel" tabindex="0" @paste="onScreenshotPaste">
            <div class="panel-header">
              <span>按 IME 反馈调整</span>
            </div>
            <div class="form-tip">填写 IME 导入报错或要改的结构。可只改当前这份 DITA 包，或从已保存的源文件按反馈重新转换后再套用反馈。</div>
            <el-input
              v-model="convertFeedback"
              type="textarea"
              :rows="4"
              placeholder="例如：DTO41003.dita 缺少 cms:imesofttype；列表项和表格单元格要包 p；把安装改成安装步骤"
            />
            <div class="upload-area upload-area-small" @click="triggerScreenshotUpload"
              @dragover.prevent @drop.prevent="onScreenshotDrop"
              @paste="onScreenshotPaste">
              <input ref="screenshotInput" type="file" accept="image/*" style="display:none"
                @change="onScreenshotChange" />
              <p v-if="!convertScreenshot">
                <el-icon><Upload /></el-icon>
                可粘贴、拖拽或点击上传报错截图
              </p>
              <div v-else class="file-info">
                <el-icon><Document /></el-icon>
                <span>{{ convertScreenshot.name }}</span>
                <el-button size="small" type="danger" link @click.stop="convertScreenshot = null">移除</el-button>
              </div>
            </div>
            <div class="feedback-actions">
              <el-button class="feedback-submit" :disabled="!convertFeedback.trim()" @click="reviseConvert('patch')">
                只改当前包
              </el-button>
              <el-button type="primary" class="feedback-submit" :disabled="!convertFeedback.trim()" @click="reviseConvert('reconvert')">
                按反馈重新转换
              </el-button>
            </div>
          </div>
        </div>
      </div>

      <div v-if="!converting && !taskResult" class="panel">
        <div class="panel-header">
          <span>上传文档并选择目标格式</span>
        </div>
        <el-form label-width="130px" style="max-width: 800px;">
          <el-form-item label="源文件">
            <div class="upload-area" @click="triggerSourceUpload" @dragover.prevent @drop.prevent="onSourceDrop">
              <input ref="sourceInput" type="file" multiple accept=".md,.markdown,.csv,.docx,.wps,.zip,.idml,.svg,.png,.jpg,.jpeg,.gif,.bmp,.webp" style="display:none"
                @change="onSourceChange" />
              <el-icon v-if="!sourceFiles.length" class="upload-icon"><Upload /></el-icon>
              <p v-if="!sourceFiles.length">拖拽或点击上传，可多选。Word/WPS 可同时选配图 zip 或图片；IDML 转 DITA 可同时选 .idml 和 SVG/Links 的 .zip（每个 &le; 50MB）</p>
              <div v-else class="source-file-list" @click.stop>
                <div v-for="file in sourceFiles" :key="file.name + file.size" class="file-info">
                  <el-icon><Document /></el-icon>
                  <span>{{ file.name }}</span>
                  <span class="file-size">({{ formatSize(file.size) }})</span>
                  <el-button size="small" type="danger" link @click.stop="removeSourceFile(file)">移除</el-button>
                </div>
                <el-button size="small" type="primary" link @click.stop="triggerSourceUpload">继续添加</el-button>
              </div>
            </div>
            <div v-if="sourceFiles.length && !hasSourceDocument" class="form-tip warning-tip">当前只有配图或资产文件，请再添加一个 Word/WPS、IDML、Markdown、CSV 或 IDML zip 作为源文件。</div>
            <div v-if="isIdmlSource" class="form-tip">IDML 带图可同时上传 .idml 和 SVG zip，也可继续上传含 Links 的同一个 zip。</div>
            <div v-if="isWordSource" class="form-tip">Word 需要替换正文配图时，可同时上传配图 zip 或图片；按文件名中的图号替换。</div>
          </el-form-item>

          <el-form-item label="目标格式">
            <el-radio-group v-model="targetFormat">
              <el-radio v-for="option in availableTargetFormats" :key="option.value" :label="option.value">
                {{ option.label }}
              </el-radio>
            </el-radio-group>
          </el-form-item>

          <el-form-item v-if="showDitaOptions" label="参考模板">
            <div class="upload-area upload-area-small" @click="triggerTemplateUpload"
              @dragover.prevent @drop.prevent="onTemplateDrop">
              <input ref="templateInput" type="file" accept=".zip" style="display:none"
                @change="onTemplateChange" />
              <p v-if="!templateFile">
                <el-icon><FolderOpened /></el-icon>
                拖拽或点击上传 (.zip, IME平台导出的DITA包)
              </p>
              <div v-else class="file-info">
                <el-icon><FolderOpened /></el-icon>
                <span>{{ templateFile.name }}</span>
                <el-button size="small" type="danger" link @click.stop="templateFile = null">移除</el-button>
              </div>
            </div>
            <el-alert
              class="convert-rule-alert"
              title="本次转换规则"
              type="info"
              :closable="false"
              show-icon
            >
              <template #default>
                <div class="rule-list">
                  <div v-for="(item, idx) in convertRuleItems" :key="idx">{{ item }}</div>
                </div>
              </template>
            </el-alert>
          </el-form-item>

          <el-form-item v-if="showDitaOptions" label="输出语言">
            <el-select v-model="outputLanguage" placeholder="自动识别" style="width: 260px;">
              <el-option v-for="option in outputLanguageOptions" :key="option.value" :label="option.label" :value="option.value" />
            </el-select>
            <div class="form-tip">建议英文手册显式选择 English (en-US)，避免 topic 语言与源文件不一致。</div>
          </el-form-item>

          <el-form-item v-else label="转换说明">
            <div class="form-tip">md 转 csv 使用逐行无损映射，可完整回转；csv 转 markdown 优先按平台导出的无损 CSV 还原原文。</div>
          </el-form-item>

          <el-form-item>
            <el-button type="primary" size="large" :loading="converting" :disabled="!hasSourceDocument"
              @click="startConvert">
              {{ converting ? '转换中...' : '开始转换' }}
            </el-button>
            <el-button v-if="converting" size="large" @click="cancelPolling">停止查看</el-button>
          </el-form-item>
        </el-form>
      </div>
    </div>

    <div v-if="currentView === 'history'">
      <h2 class="page-title">转换历史</h2>
      <div class="panel">
        <el-table :data="history" border style="width: 100%" v-loading="historyLoading" :header-cell-style="tableHeaderStyle">
          <el-table-column prop="source_filename" label="源文件" min-width="160" />
          <el-table-column prop="target_format" label="目标格式" width="100">
            <template #default="scope">
              <el-tag size="small">{{ scope.row.target_format?.toUpperCase() }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="template_filename" label="模板包" min-width="140">
            <template #default="scope">
              {{ scope.row.template_filename || '—' }}
            </template>
          </el-table-column>
          <el-table-column prop="status" label="状态" width="100">
            <template #default="scope">
              <el-tag :type="statusTagType(scope.row.status)" size="small">{{ statusText(scope.row.status) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="topic_count" label="条目" width="80">
            <template #default="scope">
              {{ scope.row.topic_count || '—' }}
            </template>
          </el-table-column>
          <el-table-column label="文件大小" width="110">
            <template #default="scope">
              {{ scope.row.output_size ? formatSize(scope.row.output_size) : '—' }}
            </template>
          </el-table-column>
          <el-table-column prop="created_at" label="时间" width="180">
            <template #default="scope">
              {{ formatTime(scope.row.created_at) }}
            </template>
          </el-table-column>
          <el-table-column label="操作" width="160">
            <template #default="scope">
              <el-button v-if="scope.row.status === 'completed'" size="small" type="primary" link
                @click="downloadHistoryZip(scope.row)">下载</el-button>
              <el-button size="small" type="danger" link @click="deleteTask(scope.row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div v-if="history.length === 0 && !historyLoading" class="empty-hint">暂无转换历史</div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { convertAPI } from '@/api'
import { Upload, Document, FolderOpened, CircleCheck, Warning, Download, Refresh } from '@element-plus/icons-vue'

const route = useRoute()

const MAX_UPLOAD_SIZE = 50 * 1024 * 1024
const SOURCE_EXTENSIONS = new Set(['.md', '.markdown', '.csv', '.docx', '.wps', '.zip', '.idml'])
const ASSET_EXTENSIONS = new Set(['.zip', '.svg', '.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp'])
const UPLOAD_EXTENSIONS = new Set([...SOURCE_EXTENSIONS, ...ASSET_EXTENSIONS])

const currentView = computed(() => (route.path === '/convert/history' ? 'history' : 'convert'))

const sourceInput = ref(null)
const sourceFiles = ref([])
const templateInput = ref(null)
const templateFile = ref(null)
const targetFormat = ref('dita')
const outputLanguage = ref('')
const convertError = ref('')

function fileExtOf(file) {
  const name = file?.name || ''
  const match = name.toLowerCase().match(/(\.[^.]+)$/)
  return match ? match[1] : ''
}

function pickPrimarySource(files) {
  if (!files.length) return null
  const byExt = (exts) => files.find(f => exts.includes(fileExtOf(f)))
  return byExt(['.idml'])
    || byExt(['.md', '.markdown', '.docx', '.wps', '.csv'])
    || byExt(['.zip'])
    || files[0]
}

const sourceFile = computed(() => pickPrimarySource(sourceFiles.value))
const extraSourceFiles = computed(() => {
  const primary = sourceFile.value
  if (!primary) return []
  const ext = fileExtOf(primary)
  const others = sourceFiles.value.filter(f => f !== primary)
  if (ext === '.idml' || ext === '.zip') return others
  if (ext === '.docx' || ext === '.wps') {
    return others.filter(f => ASSET_EXTENSIONS.has(fileExtOf(f)))
  }
  return []
})

const outputLanguageOptions = [
  { value: 'en-US', label: 'English (en-US)' },
  { value: 'zh-CN', label: '中文 (zh-CN)' },
  { value: '', label: '自动识别' },
]

const sourceExt = computed(() => {
  const name = sourceFile.value?.name || ''
  const match = name.toLowerCase().match(/\.([^.]+)$/)
  return match ? `.${match[1]}` : ''
})
const hasSourceDocument = computed(() => SOURCE_EXTENSIONS.has(sourceExt.value))

const availableTargetFormats = computed(() => {
  if (sourceExt.value === '.csv') {
    return [
      { value: 'markdown', label: 'Markdown ZIP' },
    ]
  }
  if (sourceExt.value === '.md' || sourceExt.value === '.markdown') {
    return [
      { value: 'dita', label: 'DITA (默认)' },
      { value: 'markdown', label: 'Markdown ZIP' },
      { value: 'csv', label: 'CSV' },
    ]
  }
  return [
    { value: 'dita', label: 'DITA (默认)' },
    { value: 'markdown', label: 'Markdown ZIP' },
  ]
})

const showDitaOptions = computed(() => targetFormat.value === 'dita')

const isMarkdownSource = computed(() => sourceExt.value === '.md' || sourceExt.value === '.markdown')
const isIdmlSource = computed(() => sourceExt.value === '.idml' || sourceExt.value === '.zip')
const isWordSource = computed(() => sourceExt.value === '.docx' || sourceExt.value === '.wps')

const convertRuleItems = computed(() => {
  if (!sourceExt.value) {
    return [
      '封面 sCoverTopic，章级 chapterTopic，其余 sDitaTopic + DTO。',
      '参考包只复用 Cover 和 booklists/toc。',
      '列表项、单元格、正文和 Note 句段包 p。',
      'Word、IDML、Markdown 均可转 DITA；IDML 带图可同时上传 .idml 和 SVG zip。',
    ]
  }
  if (isMarkdownSource.value) {
    return [
      '封面 sCoverTopic，章级 chapterTopic，其余 sDitaTopic + DTO。',
      'Markdown 按 ATX/Setext 标题层级拆 topic；无标题文档输出为单个 topic。',
      '加粗、斜体、链接、围栏代码块会转成对应 DITA 标记；格式名如 .fq.gz 转为斜体。',
      '列表项、单元格、正文和 Note 句段包 p；引用块中的注意/提示/警告按 note 输出。',
      '参考包只复用 Cover 和 booklists/toc。',
    ]
  }
  if (isIdmlSource.value) {
    return [
      '封面 sCoverTopic，章级 chapterTopic，其余 sDitaTopic + DTO。',
      '参考包只复用 Cover 和 booklists/toc。',
      '交叉引用输出空 xref，页码由 IME 生成；斜体样式转 i。',
      '表格列宽按 IDML 占比输出；提示框表格转 note。',
      '列表项、单元格、正文和 Note 句段包 p。',
      '带图可同时上传 .idml 和 SVG/Links zip。',
    ]
  }
  return [
    '封面 sCoverTopic，章级 chapterTopic，其余 sDitaTopic + DTO。',
    '参考包只复用 Cover 和 booklists/toc。',
    'Manufacturer information 按源 Word 生成。',
    '章节层级按 Word 原始结构对齐。',
    '列表项、单元格、正文和 Note 句段包 p；步骤中的加粗、上标、下标保留。',
    '重复表头、页码、note 图标会自动清理。',
    '需要替换正文配图时，可同时上传配图 zip 或图片。',
  ]
})

const resultItemLabel = computed(() => {
  if (targetFormat.value === 'csv') return 'CSV 文件'
  if (targetFormat.value === 'markdown') return 'Markdown 文件'
  return 'topic'
})

const isDirectFileDownload = computed(() => {
  return (sourceExt.value === '.md' || sourceExt.value === '.markdown') && targetFormat.value === 'csv'
    || sourceExt.value === '.csv' && targetFormat.value === 'markdown'
})
const showConvertFeedback = computed(() => {
  return targetFormat.value === 'dita'
    && taskResult.value
    && converting.value === false
    && (taskResult.value.overall === 'passed' || packageReady.value)
})

const downloadExtLabel = computed(() => {
  if (targetFormat.value === 'csv') return '.csv'
  if (isDirectFileDownload.value) return '.md'
  return '.zip'
})

const downloadPlaceholder = computed(() => `output${downloadExtLabel.value}`)
const downloadButtonLabel = computed(() => (isDirectFileDownload.value ? '下载文件' : '下载 ZIP'))
const downloadSuffixLabel = computed(() => (isDirectFileDownload.value ? '文件' : ' ZIP'))

const converting = ref(false)
const taskId = ref('')
const taskProgress = ref(0)
const taskResult = ref(null)
const customFilename = ref('')
const convertFeedback = ref('')
const convertScreenshot = ref(null)
const screenshotInput = ref(null)
const packageReady = ref(false)
const pipelineSteps = ref([
  { name: '解析', status: 'pending' },
  { name: '结构映射', status: 'pending' },
  { name: '内容替换', status: 'pending' },
  { name: '验证', status: 'pending' },
  { name: '打包', status: 'pending' },
])

const activeStep = computed(() => {
  for (let i = pipelineSteps.value.length - 1; i >= 0; i--) {
    if (pipelineSteps.value[i].status === 'done') return i + 1
    if (pipelineSteps.value[i].status === 'processing') return i
  }
  return 0
})

const report = ref(null)
const conversionDetail = ref([])
let pollTimer = null
let pollInFlight = false
let pollFailures = 0

const history = ref([])
const historyLoading = ref(false)
const tableHeaderStyle = {
  background: '#f8fafc',
  color: '#111827',
  fontWeight: '600'
}

const progressColor = computed(() => {
  if (taskResult.value && taskResult.value.overall === 'warning') return '#e6a23c'
  if (taskResult.value && taskResult.value.overall === 'failed') return '#dc2626'
  return '#67c23a'
})


function triggerSourceUpload() { sourceInput.value?.click() }
function triggerTemplateUpload() { templateInput.value?.click() }

function getTemplatePayload() {
  return showDitaOptions.value ? templateFile.value : null
}

function getOutputLanguagePayload() {
  return showDitaOptions.value ? (outputLanguage.value || null) : null
}

function clearTaskState() {
  stopPolling()
  taskId.value = ''
  taskProgress.value = 0
  taskResult.value = null
  report.value = null
  conversionDetail.value = []
  customFilename.value = ''
  convertFeedback.value = ''
  convertScreenshot.value = null
  pipelineSteps.value = pipelineSteps.value.map(s => ({ ...s, status: 'pending' }))
  converting.value = false
  convertError.value = ''
  packageReady.value = false
}

function addSourceFiles(fileList) {
  const incoming = Array.from(fileList || [])
  if (!incoming.length) return
  let added = 0
  incoming.forEach((file) => {
    if (!UPLOAD_EXTENSIONS.has(fileExtOf(file))) {
      ElMessage.warning(`${file.name} 不是支持的源文件格式，已跳过`)
      return
    }
    if (file.size > MAX_UPLOAD_SIZE) {
      ElMessage.warning(`${file.name} 超过 50MB，已跳过`)
      return
    }
    const idx = sourceFiles.value.findIndex(existing => existing.name === file.name)
    if (idx >= 0) sourceFiles.value.splice(idx, 1, file)
    else sourceFiles.value.push(file)
    added += 1
  })
  if (added) clearTaskState()
}

function removeSourceFile(file) {
  sourceFiles.value = sourceFiles.value.filter(item => item !== file)
  clearTaskState()
}

function onSourceChange(e) {
  addSourceFiles(e.target.files)
  e.target.value = ''
}

function onSourceDrop(e) {
  addSourceFiles(e.dataTransfer.files)
}

function setTemplateFile(f) {
  if (!f) return
  if (fileExtOf(f) !== '.zip') {
    ElMessage.warning('参考模板必须是 IME 导出的 ZIP 包')
    return
  }
  if (f.size > MAX_UPLOAD_SIZE) {
    ElMessage.warning(`${f.name} 超过 50MB，已跳过`)
    return
  }
  templateFile.value = f
}

function onTemplateChange(e) {
  setTemplateFile(e.target.files[0])
  e.target.value = ''
}

function onTemplateDrop(e) {
  setTemplateFile(e.dataTransfer.files[0])
}

async function startConvert() {
  if (!hasSourceDocument.value) { ElMessage.info('请至少选择一个源文件（.docx、.wps、.idml、.md、.csv 或 .zip）'); return }
  stopPolling()
  taskId.value = ''
  convertError.value = ''
  converting.value = true
  taskResult.value = null
  taskProgress.value = 0
  report.value = null
  conversionDetail.value = []
  packageReady.value = false
  convertFeedback.value = ''
  convertScreenshot.value = null
  const baseName = sourceFile.value.name.replace(/\.[^.]+$/, '')
  customFilename.value = `output_${baseName}`
  pipelineSteps.value = pipelineSteps.value.map(s => ({ ...s, status: 'pending' }))

  try {
    const resp = await convertAPI.convert(
      sourceFile.value,
      targetFormat.value,
      getTemplatePayload(),
      null,
      getOutputLanguagePayload(),
      null,
      null,
      extraSourceFiles.value
    )
    taskId.value = resp.data.task_id
    ElMessage.success('转换任务已提交')
    startPolling()
  } catch (e) {
    ElMessage.error('启动转换失败: ' + (e.response?.data?.detail || e.message))
    converting.value = false
  }
}

function startPolling() {
  pollFailures = 0
  pollTimer = setInterval(async () => {
    if (pollInFlight) return
    pollInFlight = true
    const progressTaskId = taskId.value
    try {
      const resp = await convertAPI.getProgress(progressTaskId)
      if (progressTaskId !== taskId.value) return
      const data = resp.data
      pollFailures = 0
      taskProgress.value = data.progress
      pipelineSteps.value = data.steps.map(s => ({
        name: s.name,
        status: s.status,
      }))

      if (data.status === 'completed') {
        stopPolling()
        converting.value = false
        if (!taskResult.value) taskResult.value = { overall: 'passed' }
        packageReady.value = true
        await loadTaskResult()
        ElMessage.success('转换完成')
      } else if (data.status === 'failed') {
        stopPolling()
        converting.value = false
        convertError.value = data.error_message || ''
        taskResult.value = { overall: 'failed' }
        ElMessage.error(convertError.value || '转换失败')
      }
    } catch (e) {
      pollFailures += 1
      if (pollFailures >= 3) {
        stopPolling()
        converting.value = false
        taskResult.value = { overall: 'detached' }
        loadHistory()
        ElMessage.error('无法获取转换进度，任务可能仍在后台运行，请稍后查看转换历史')
      }
    } finally {
      pollInFlight = false
    }
  }, 1500)
}

function stopPolling() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
  pollInFlight = false
}

function cancelPolling() {
  stopPolling()
  converting.value = false
  taskResult.value = { overall: 'detached' }
  loadHistory()
  ElMessage.info('已停止查看，任务仍在后台进行，可在转换历史查看结果')
}

async function loadTaskResult() {
  try {
    const [detailResp, reportResp] = await Promise.all([
      convertAPI.getDetail(taskId.value).catch(() => ({ data: null })),
      convertAPI.getReport(taskId.value).catch(() => ({ data: null })),
    ])
    if (detailResp.data && detailResp.data.detail) {
      conversionDetail.value = detailResp.data.detail
    }
    if (reportResp.data) {
      report.value = reportResp.data
      taskResult.value = { overall: reportResp.data.overall || 'passed' }
    } else if (!taskResult.value) {
      taskResult.value = { overall: 'passed' }
    }
    loadHistory()
  } catch (e) {
    console.error('加载任务结果失败', e)
    if (!taskResult.value) {
      taskResult.value = { overall: 'passed' }
    }
  }
}

function saveBlobResponse(resp, filename) {
  const url = window.URL.createObjectURL(new Blob([resp.data]))
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => window.URL.revokeObjectURL(url), 1000)
}

function withDownloadExt(filename, ext) {
  if (!ext) return filename
  const normalizedExt = ext.startsWith('.') ? ext : `.${ext}`
  return filename.toLowerCase().endsWith(normalizedExt.toLowerCase())
    ? filename
    : `${filename}${normalizedExt}`
}

function serverDownloadExt(serverFilename, fallback) {
  if (!serverFilename) return fallback
  const match = serverFilename.match(/(\.[^.]+)$/)
  return match ? match[1] : fallback
}

async function downloadZip() {
  if (!taskId.value) return
  const filename = customFilename.value.trim() || `output_${taskId.value}`
  try {
    const resp = await convertAPI.download(taskId.value)
    const serverFilename = getFilenameFromHeaders(resp.headers)
    const ext = serverDownloadExt(serverFilename, downloadExtLabel.value)
    saveBlobResponse(resp, withDownloadExt(filename, ext))
    ElMessage.success('下载已开始')
  } catch (e) {
    ElMessage.error('下载失败')
  }
}

async function downloadHistoryZip(row) {
  try {
    const resp = await convertAPI.download(row.task_id)
    const serverFilename = getFilenameFromHeaders(resp.headers)
    const ext = serverDownloadExt(serverFilename, inferHistoryDownloadExt(row))
    const baseName = row.source_filename ? row.source_filename.replace(/\.[^.]+$/, '') : `output_${row.task_id}`
    saveBlobResponse(resp, withDownloadExt(`${baseName}_${row.target_format || 'output'}`, ext))
    ElMessage.success('下载已开始')
  } catch (e) {
    ElMessage.error('下载失败')
  }
}

function inferHistoryDownloadExt(row) {
  if (row.target_format === 'csv') return '.csv'
  if (row.source_format === 'csv' && row.target_format === 'markdown') return '.md'
  return '.zip'
}

function resetConvert() {
  if (hasSourceDocument.value) {
    startConvert()
    return
  }
  clearTaskState()
}

function changeSource() {
  clearTaskState()
  sourceFiles.value = []
}

function triggerScreenshotUpload() { screenshotInput.value?.click() }

function onScreenshotChange(e) {
  setScreenshotFile(e.target.files[0])
  e.target.value = ''
}

function onScreenshotDrop(e) {
  setScreenshotFile(e.dataTransfer.files[0])
}

function setScreenshotFile(f) {
  if (!f) return false
  if (!f.type.startsWith('image/')) {
    ElMessage.warning('请上传图片格式的报错截图')
    return false
  }
  if (f.size > MAX_UPLOAD_SIZE) {
    ElMessage.warning(`${f.name} 超过 50MB，已跳过`)
    return false
  }
  convertScreenshot.value = f
  return true
}

function onScreenshotPaste(e) {
  const items = e.clipboardData?.items
  if (!items) return
  for (const item of items) {
    if (item.kind === 'file' && item.type.startsWith('image/')) {
      if (setScreenshotFile(item.getAsFile())) {
        e.preventDefault()
        ElMessage.success('已粘贴截图')
      }
      return
    }
  }
}

async function reviseConvert(mode = 'patch') {
  if (!taskId.value) {
    ElMessage.info('请先完成一次转换')
    return
  }
  const feedback = convertFeedback.value.trim()
  if (!feedback) {
    ElMessage.info('请填写反馈内容')
    return
  }
  stopPolling()
  convertError.value = ''
  converting.value = true
  taskResult.value = null
  taskProgress.value = 0
  report.value = null
  conversionDetail.value = []
  packageReady.value = false
  pipelineSteps.value = pipelineSteps.value.map(s => ({ ...s, status: 'pending' }))
  try {
    await convertAPI.revise(taskId.value, feedback, convertScreenshot.value, mode)
    ElMessage.success(mode === 'reconvert' ? '正在按反馈重新转换' : '正在按反馈修改转换包')
    startPolling()
  } catch (e) {
    converting.value = false
    convertError.value = e.response?.data?.detail || e.message || '按反馈修改失败'
    taskResult.value = { overall: 'failed' }
    ElMessage.error(convertError.value)
  }
}

async function loadHistory() {
  historyLoading.value = true
  try {
    const resp = await convertAPI.list()
    if (resp.data && Array.isArray(resp.data)) {
      history.value = resp.data
    }
  } catch (e) {
    console.error('加载历史失败', e)
  } finally {
    historyLoading.value = false
  }
}

async function deleteTask(row) {
  try {
    await ElMessageBox.confirm(`确定要删除任务 "${row.source_filename}" 吗？`, '确认删除', {
      confirmButtonText: '确定', cancelButtonText: '取消', type: 'warning'
    })
    await convertAPI.delete(row.task_id)
    ElMessage.success('已删除')
    loadHistory()
  } catch (e) {
    if (e !== 'cancel' && e !== 'close') ElMessage.error('删除失败')
  }
}

function formatSize(bytes) {
  if (!bytes) return '0B'
  if (bytes < 1024) return bytes + 'B'
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + 'KB'
  return (bytes / (1024 * 1024)).toFixed(1) + 'MB'
}

function formatTime(t) {
  if (!t) return ''
  return new Date(t).toLocaleString()
}

function statusTagType(status) {
  if (status === 'completed') return 'success'
  if (status === 'failed') return 'danger'
  return 'warning'
}

function statusText(status) {
  if (status === 'completed') return '成功'
  if (status === 'failed') return '失败'
  return '处理中'
}

function checkStatusLabel(status) {
  if (status === 'passed') return '通过'
  if (status === 'failed') return '失败'
  return '警告'
}

function getFilenameFromHeaders(headers) {
  const contentDisposition = headers?.['content-disposition'] || headers?.['Content-Disposition'] || ''
  const utf8Match = contentDisposition.match(/filename\*=UTF-8''([^;]+)/i)
  if (utf8Match?.[1]) return decodeURIComponent(utf8Match[1])
  const normalMatch = contentDisposition.match(/filename="?([^";]+)"?/i)
  return normalMatch?.[1] || ''
}

watch(currentView, (val) => {
  if (val === 'history') loadHistory()
})

watch(availableTargetFormats, (options) => {
  const supported = options.map(item => item.value)
  if (!supported.includes(targetFormat.value)) {
    targetFormat.value = supported[0] || 'markdown'
  }
})

watch(targetFormat, (val) => {
  if (val !== 'dita') {
    templateFile.value = null
    outputLanguage.value = ''
  }
})

onMounted(() => {
  if (currentView.value === 'history') loadHistory()
})

onBeforeUnmount(() => stopPolling())
</script>

<style>
.convert-container { padding: 0; }

.convert-container .el-form-item__label {
  white-space: nowrap;
}

.page-title {
  font-size: 20px;
  font-weight: 600;
  color: #1f2937;
  margin-bottom: 20px;
}

.panel {
  background: #fff;
  border-radius: 10px;
  padding: 20px;
  margin-bottom: 20px;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.05);
}

.panel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
  padding-bottom: 12px;
  border-bottom: 1px solid #f0f0f0;
  font-weight: 600;
  color: #1f2937;
}

.upload-area {
  border: 2px dashed #d1d5db;
  border-radius: 8px;
  padding: 20px;
  text-align: center;
  cursor: pointer;
  transition: border-color 0.2s;
  width: 100%;
  color: #6b7280;
}

.upload-area:hover { border-color: #3b82f6; color: #3b82f6; }

.upload-area-small { padding: 12px; }

.upload-icon { font-size: 32px; margin-bottom: 8px; }

.convert-rule-alert {
  margin-top: 12px;
}

.rule-list {
  display: grid;
  gap: 6px;
  line-height: 1.5;
  color: #4b5563;
}

.rule-list code {
  padding: 0 4px;
  border-radius: 4px;
  background: #eef2ff;
  color: #3730a3;
}

.source-file-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
  text-align: left;
}

.file-info {
  display: flex;
  align-items: center;
  gap: 8px;
  color: #1f2937;
  font-weight: 500;
}

.file-size { color: #9ca3af; font-weight: 400; }

.form-tip { color: #9ca3af; font-size: 12px; margin-top: 4px; }
.warning-tip { color: #e6a23c; }

.pipeline-steps {
  max-width: 720px;
  margin: 0 auto;
}
.progress-compact {
  max-width: 240px;
  margin: 16px auto 0;
}

.result-overview { margin: 12px 0; }

.result-status {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 18px;
  font-weight: 600;
}

.result-status.passed { color: #16a34a; }
.result-status.warning { color: #e6a23c; }
.result-status.failed { color: #dc2626; }

.status-icon { font-size: 22px; }

.result-meta { margin-top: 8px; color: #6b7280; font-size: 13px; }

.verify-report {
  background: #f9fafb;
  padding: 16px;
  border-radius: 8px;
  margin: 16px 0;
}

.verify-report h4 { margin-bottom: 12px; color: #374151; }

.check-item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 0;
  font-size: 14px;
}

.check-pass { color: #16a34a; }
.check-warn { color: #e6a23c; }

.check-fail { color: #dc2626; }

.topic-list {
  margin: 16px 0;
}

.topic-list h4 {
  margin-bottom: 12px;
  color: #374151;
}

.active-rules {
  margin-bottom: 12px;
  padding: 10px;
  background: #ecfdf5;
  border-radius: 6px;
  border: 1px solid #bbf7d0;
}
.active-rules p { display: flex; align-items: center; gap: 4px; font-size: 13px; color: #166534; margin-bottom: 8px; }
.active-rules ul { list-style: none; padding: 0; }
.active-rules li { padding: 3px 0; font-size: 12px; color: #374151; }
.rule-num { display: inline-block; background: #166534; color: #fff; padding: 1px 6px; border-radius: 3px; font-size: 11px; margin-right: 4px; }
.rule-cat { color: #6b7280; margin-right: 4px; }

.check-detail { color: #9ca3af; font-size: 12px; margin-left: auto; }

.unmapped-warn {
  margin-top: 12px;
  padding: 10px;
  background: #fef3c7;
  border-radius: 6px;
  border-left: 4px solid #f59e0b;
}

.unmapped-warn p { font-size: 14px; color: #92400e; }
.unmapped-warn ul { padding-left: 20px; margin: 4px 0; }
.unmapped-warn li { font-size: 13px; color: #92400e; }

.suggestion { font-size: 13px; color: #92400e; margin-top: 6px; }

.result-actions {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 16px 0;
  padding: 12px 0;
  border-top: 1px solid #f0f0f0;
}
.result-actions > .el-button {
  align-self: flex-start;
}

.download-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.download-label {
  font-weight: 500;
  color: #374151;
  font-size: 14px;
}

.download-ext {
  color: #6b7280;
  font-weight: 500;
}

.empty-hint {
  text-align: center;
  color: #9ca3af;
  padding: 40px;
}

.feedback-panel {
  margin-top: 8px;
  padding: 16px;
  background: #f8fafc;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.feedback-panel .panel-header {
  margin-bottom: 0;
}
.feedback-submit {
  align-self: flex-start;
}
.feedback-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.feedback-panel:focus {
  outline: none;
}
.result-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 16px;
  border-radius: 8px;
  margin-bottom: 12px;
  font-weight: 600;
}

.result-banner.success {
  background: #ecfdf5;
  color: #166534;
}

.result-banner.warning {
  background: #fef3c7;
  color: #92400e;
}
</style>
